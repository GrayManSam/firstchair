"""Auto-switch the default Codex, Grok and Copilot sign-in, the way cswap does for Claude.

``firstchair auth watch`` runs this engine. Every poll it reads each provider's
default sign-in (``auth current``) and the real usage of every named sign-in
(the same readers as ``auth usage --refresh``), scores them, and decides:

* The active account is over the switch line on any usage window, refused by
  the provider, or resting after a failure: move to the best ready account.
* With the ``balance`` strategy, also move when another ready account's score
  beats the active one by the margin, at most once per dwell time, and only
  while no session of that provider runs on the default sign-in (a running
  session keeps its old account and may write it back).

An account's score is how much quota it has left per hour until that quota
resets, on its tightest window, times its weight, times 1000. A high score
means quota that would otherwise go unused before the window resets.

The engine starts in dry-run: it logs what it would do and changes nothing.
Live, it switches through ``auth use``, which saves the replaced sign-in's
tokens back into its profile first.

Everything the engine sees goes to ``$XDG_STATE_HOME/firstchair/switch/``:
``state.json`` (the latest reading of every provider), ``events.jsonl`` (the
decision log) and ``settings.json`` (live or dry-run, threshold, strategy).
The console's Switch screen and ``auth watch --status`` read those files, so
watching costs nothing and never probes a provider.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import signal
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

PROVIDERS = ("codex", "grok", "copilot", "agy")
STRATEGIES = ("balance", "threshold")
DEFAULTS: dict[str, object] = {
    "live": False,
    "threshold": 70,
    "poll_seconds": 60,
    "strategy": "balance",
    "margin": 25,
    "dwell_seconds": 300,
    "providers": list(PROVIDERS),
    "weights": {},
}
# What a session already running on the default sign-in does after a switch,
# checked against each CLI (see docs/auto-switch.md):
# - Grok Build hot-reloads ~/.grok/auth.json and uses the new account on its
#   next API call, mid-conversation, like Claude Code under cswap.
# - Codex keeps its sign-in in memory. It re-reads auth.json only before a
#   refresh (tokens last 10 days) or after a 401, and adopts it only within the
#   same ChatGPT workspace. So a running session finishes on the old account,
#   never interrupted, and never writes the old account back. A new session,
#   or `codex resume --last`, uses the new one.
# - Copilot is treated like Codex (not verified to reload).
HOT_RELOAD = ("grok",)
# Antigravity keeps one sign-in in the keyring for every $HOME, so only the active
# account can be read. The others keep the reading taken while they were active,
# with every window whose reset time has passed counted as unused again.
ACTIVE_ONLY = ("agy",)
RESUME_HINT = {
    "codex": "codex resume --last continues a conversation on the new account",
    "copilot": "copilot --continue continues a conversation on the new account",
}
# Reading Grok or Copilot opens a whole interactive session, so other accounts
# of those are read at most this often. The active account is read every poll.
SLOW_READ_SECONDS = 300
MAX_EVENTS_BYTES = 1 << 20
EVENTS_KEPT = 2000
TIMELINE_KEPT = 500
_HOUR = 3600.0


# -- files ---------------------------------------------------------------------------


def switch_dir(*, create: bool = True) -> Path:
    from .accounts import private_directory, profile_root

    directory = profile_root().parent / "switch"
    if create:
        private_directory(directory.parent, create=True)
        private_directory(directory, create=True)
    return directory


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, RecursionError):
        return None


def _write_json(path: Path, data: object) -> None:
    from .accounts import _write_private

    _write_private(path, json.dumps(data, indent=1, sort_keys=True).encode())


def parse_settings(saved: object) -> dict[str, object]:
    """The saved settings over the defaults. A value of the wrong kind is ignored."""
    settings = dict(DEFAULTS)
    if not isinstance(saved, dict):
        return settings
    if type(saved.get("live")) is bool:
        settings["live"] = saved["live"]
    for key, low, high in (("threshold", 1, 100), ("poll_seconds", 15, 3600), ("margin", 0, 1000),
                           ("dwell_seconds", 0, 86400)):
        value = saved.get(key)
        if type(value) is int and low <= value <= high:
            settings[key] = value
    if saved.get("strategy") in STRATEGIES:
        settings["strategy"] = saved["strategy"]
    providers = saved.get("providers")
    if isinstance(providers, list) and providers and all(p in PROVIDERS for p in providers):
        settings["providers"] = [p for p in PROVIDERS if p in providers]
    weights = saved.get("weights")
    if isinstance(weights, dict) and all(type(v) is int and 0 <= v <= 100 for v in weights.values()):
        settings["weights"] = {str(k): v for k, v in weights.items()}
    return settings


def load_settings(directory: Path | None = None) -> dict[str, object]:
    return parse_settings(_read_json((directory or switch_dir()) / "settings.json"))


def save_settings(changes: dict[str, object], directory: Path | None = None) -> dict[str, object]:
    """Merge changes into the saved settings, check them, and return the result."""
    directory = directory or switch_dir()
    current = _read_json(directory / "settings.json")
    merged = {**(current if isinstance(current, dict) else {}), **changes}
    checked = parse_settings(merged)
    for key, value in changes.items():
        if checked.get(key) != value:
            raise ValueError(f"invalid setting {key}={value!r}")
    _write_json(directory / "settings.json", merged)
    return checked


def append_event(directory: Path, event: dict[str, object]) -> None:
    path = directory / "events.jsonl"
    line = json.dumps(event, sort_keys=True) + "\n"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(descriptor, line.encode())
    finally:
        os.close(descriptor)
    with contextlib.suppress(OSError):
        if path.stat().st_size > MAX_EVENTS_BYTES:
            kept = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[-EVENTS_KEPT:]
            from .accounts import _write_private

            _write_private(path, "".join(kept).encode())


def read_events(directory: Path | None = None, limit: int = 400) -> list[dict[str, object]]:
    """The newest events, oldest first. Reads only the end of the file."""
    try:
        directory = directory or switch_dir(create=False)
        path = directory / "events.jsonl"
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 256 * 1024))
            tail = handle.read().decode("utf-8", errors="replace").splitlines()
    except (OSError, ValueError):
        return []
    if size > 256 * 1024:
        tail = tail[1:]  # The first line may be cut.
    events = []
    for line in tail[-limit:]:
        with contextlib.suppress(ValueError, RecursionError):
            event = json.loads(line)
            if isinstance(event, dict) and isinstance(event.get("at"), (int, float)):
                events.append(event)
    return events


def read_state(directory: Path | None = None) -> dict[str, object]:
    try:
        directory = directory or switch_dir(create=False)
    except (OSError, ValueError):
        return {}
    state = _read_json(directory / "state.json")
    return state if isinstance(state, dict) else {}


def engine_pid(directory: Path | None = None) -> int | None:
    """The PID of the running engine, or None. Asks the lock, never the PID file alone."""
    try:
        directory = directory or switch_dir(create=False)
        path = directory / "engine.lock"
        if not path.exists():
            return None
        import fcntl

        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except (OSError, ValueError, ImportError):
        return None
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            text = os.pread(handle, 32, 0).decode(errors="replace").strip()
            return int(text) if text.isdigit() else -1
        fcntl.flock(handle, fcntl.LOCK_UN)
        return None
    finally:
        os.close(handle)


@contextlib.contextmanager
def engine_lock(directory: Path) -> Iterator[None]:
    import fcntl

    handle = os.open(directory / "engine.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            text = os.pread(handle, 32, 0).decode(errors="replace").strip()
            raise ValueError(f"the switch engine already runs (PID {text or '?'}); stop it with "
                             "firstchair auth watch --stop") from None
        os.ftruncate(handle, 0)
        os.pwrite(handle, str(os.getpid()).encode(), 0)
        yield
    finally:
        os.close(handle)


def stop_engine(directory: Path | None = None, *, wait: float = 5.0) -> int | None:
    """Ask the running engine to stop. Returns its PID, or None when none ran."""
    pid = engine_pid(directory)
    if pid is None or pid <= 0:
        return None
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and engine_pid(directory) is not None:
        time.sleep(0.1)
    return pid


def poke(directory: Path | None = None) -> None:
    """Ask the running engine to poll now instead of at its next interval."""
    directory = directory or switch_dir()
    (directory / "poke").touch(mode=0o600)


# -- scoring ---------------------------------------------------------------------------


def window_label(minutes: int | None, pool: str | None = None) -> str:
    if not minutes:
        base = "window"
    elif minutes % 1440 == 0:
        base = f"{minutes // 1440}d"
    elif minutes % 60 == 0:
        base = f"{minutes // 60}h"
    else:
        base = f"{minutes}m"
    return f"{pool} {base}" if pool else base


def _window_parts(window: list[object]) -> tuple[int | None, int | None, int | None, str | None]:
    used = window[0] if isinstance(window[0], int) and not isinstance(window[0], bool) else None
    minutes = window[1] if isinstance(window[1], int) and not isinstance(window[1], bool) else None
    resets = window[2] if isinstance(window[2], (int, float)) and not isinstance(window[2], bool) else None
    pool = window[3] if len(window) == 4 and isinstance(window[3], str) and window[3] else None
    return used, minutes, int(resets) if resets is not None else None, pool


@dataclass
class Candidate:
    """One named sign-in of a provider, as the engine sees it."""

    profile: str
    windows: list[list[object]] = field(default_factory=list)  # [used, minutes, resets_at(, pool)]
    allowed: bool | None = None
    observed_at: float | None = None
    resting_until: float | None = None
    weight: int = 1
    score: float | None = None
    flag: str | None = None  # Why it can't take over, or None when ready.
    problem: str | None = None  # consent_required or not_signed_in.

    @property
    def ready(self) -> bool:
        return self.flag is None and self.score is not None

    def as_record(self) -> dict[str, object]:
        return {
            "profile": self.profile, "windows": self.windows, "allowed": self.allowed,
            "observed_at": self.observed_at, "resting_until": self.resting_until, "weight": self.weight,
            "score": None if self.score is None else round(self.score, 1), "flag": self.flag,
        }


def score(windows: list[list[object]], weight: int, now: float) -> float | None:
    """Weighted quota left per hour until reset, on the tightest window, times 1000."""
    rates = []
    for window in windows:
        used, minutes, resets_at, _ = _window_parts(window)
        if used is None:
            continue
        left = max(0.0, 100.0 - used) / 100.0
        if resets_at is not None and resets_at > now:
            hours = (resets_at - now) / _HOUR
        elif minutes:
            hours = minutes / 60.0
        else:
            hours = 1.0
        rates.append(left / max(hours, 0.25))
    if not rates:
        return None
    return weight * min(rates) * 1000.0


def assess(
    candidate: Candidate, threshold: int, now: float, stale_after: float | None = None,
    *, allow_unread: bool = False,
) -> Candidate:
    """Score an account and say why it can't take over, if it can't.

    stale_after: a reading older than this many seconds is not trusted. A
    reader that keeps failing (an expired sign-in, say) must not leave an old
    reading deciding where the next switch goes.
    allow_unread: for active-only providers (Antigravity) whose inactive
    profiles cannot be read until switched to, mark an unread linked profile as
    ``unread`` so it can still take over when the active account is exhausted.
    """
    candidate.score = score(candidate.windows, candidate.weight, now)
    old = (stale_after is not None and candidate.observed_at is not None
           and now - candidate.observed_at > stale_after)
    if candidate.problem == "consent_required":
        # Its CLI is waiting on a question only the person may answer (consent.py).
        candidate.flag = "needs consent"
    elif candidate.problem == "not_signed_in":
        candidate.flag = "not signed in"
    elif candidate.problem == "auth_expired":
        candidate.flag = "sign-in expired"
    elif candidate.problem == "no_usage_panel":
        candidate.flag = "no usage panel"
    elif candidate.resting_until and candidate.resting_until > now:
        candidate.flag = "resting"
    elif candidate.allowed is False:
        candidate.flag = "refused"
    elif candidate.weight == 0:
        candidate.flag = "weight 0"
    elif candidate.observed_at is None or not candidate.windows:
        candidate.flag = "unread" if allow_unread else "no reading"
    elif old:
        candidate.flag = "stale reading"
    else:
        over = [w for w in candidate.windows if (u := _window_parts(w)[0]) is not None and u >= threshold]
        if over:
            _, minutes, _, pool = _window_parts(over[0])
            candidate.flag = f"over {window_label(minutes, pool)} line"
        else:
            candidate.flag = None
    return candidate


@dataclass(frozen=True)
class Decision:
    kind: str  # "switch", "hold" or "none"
    target: str | None
    reason: str


def decide(
    active: Candidate | None, others: list[Candidate], settings: dict[str, object], *,
    running: int | None, now: float, last_switch: dict[str, object] | None, hot: bool = False,
    reverted: bool = False, stale_running: int | None = None,
) -> Decision:
    """What to do for one provider. Pure: every input is passed in.

    hot: running sessions move to the new account (Grok). Then a balance move
    waits for them, since moving mid-conversation throws away the provider's
    prompt cache for no need. Sessions that keep their account (Codex) never
    hold a move back: they finish where they are.
    """
    ready = sorted((c for c in others if c.ready), key=lambda c: -(c.score or 0.0))
    unread = [c for c in others if c.flag == "unread"]
    best = ready[0] if ready else None
    fallback = best or (unread[0] if unread else None)
    dwell = float(settings["dwell_seconds"])  # type: ignore[arg-type]
    if active is None:
        return Decision("none", None, "the default sign-in is not a named profile; "
                        "run firstchair auth use PROVIDER NAME --save-current CURRENT once")
    recent = (
        last_switch is not None and last_switch.get("from") == active.profile
        and now - float(last_switch.get("at", 0)) < dwell  # type: ignore[arg-type]
    )
    if not active.ready and active.flag not in ("no reading", "stale reading", "needs consent"):
        if fallback is None:
            return Decision("none", None, f"active {active.flag}, and no other account is ready")
        if recent:
            return Decision("hold", fallback.profile, (
                f"the last switch away from {active.profile} was undone, most likely by a session "
                "still running on it; retrying after the dwell time"))
        if reverted and stale_running is not None and stale_running > 0:
            return Decision("hold", fallback.profile, (
                f"the last switch away from {active.profile} was undone by open session(s) still on it; "
                "quit them or switch manually once they close"))
        # Every switch reloads the browser's tabs (Lockstep), so an account is
        # held for the dwell time unless the active one can't work at all.
        out = active.flag in ("refused", "resting") or any(
            (u := _window_parts(w)[0]) is not None and u >= 100 for w in active.windows)
        since = now - float(last_switch.get("at", 0)) if last_switch else None  # type: ignore[arg-type]
        if since is not None and since < dwell and not out:
            return Decision("hold", fallback.profile, f"active {active.flag}; holding {int(dwell - since)}s more "
                            "before switching again")
        note = f"active {active.flag}; trying unread {fallback.profile}" if fallback.flag == "unread" else f"active {active.flag}"
        return Decision("switch", fallback.profile, note)
    if active.flag == "needs consent":
        # The person's own terminal can answer it; switching away would only move the question.
        return Decision("none", None, "the active account's CLI is asking for your consent; open it in "
                        "a terminal and answer it. Firstchair never answers for you")
    if active.flag in ("no reading", "stale reading"):
        return Decision("none", None, f"{active.flag} for the active account; its sign-in may need "
                        "firstchair auth login" if active.flag == "stale reading" else "no reading for the active account yet")
    if settings["strategy"] != "balance" or best is None:
        why = "threshold strategy" if settings["strategy"] != "balance" else "no other account is ready"
        return Decision("none", None, f"active under the line; {why}")
    margin = int(settings["margin"])  # type: ignore[call-overload]
    need = (active.score or 0.0) * (1 + margin / 100.0)
    scores = ", ".join(_score_text(c) for c in [active, *others])
    if (best.score or 0.0) < need or (best.score or 0.0) <= (active.score or 0.0):
        return Decision("none", None, f"balanced (scores {scores}); need +{margin}% to move")
    if last_switch is not None and now - float(last_switch.get("at", 0)) < dwell:  # type: ignore[arg-type]
        left = dwell - (now - float(last_switch.get("at", 0)))  # type: ignore[arg-type]
        return Decision("hold", best.profile, f"{best.profile} scores higher; dwell {int(left)}s left")
    if running and hot:
        return Decision("hold", best.profile, (
            f"{best.profile} scores higher, but {running} session(s) are working on the default sign-in "
            "and would move with it; balance moves wait for them"))
    return Decision("switch", best.profile, f"balance: {best.profile} {best.score:.1f} beats "
                    f"{active.profile} {active.score or 0:.1f} by over {margin}%")


def _score_text(candidate: Candidate) -> str:
    value = "-" if candidate.score is None else f"{candidate.score:.1f}"
    return f"{candidate.profile} {value}" + (f" ({candidate.flag})" if candidate.flag else "")


def usage_text(candidate: Candidate) -> str:
    if not candidate.windows:
        return "?"
    parts = []
    for window in candidate.windows:
        used, minutes, _, pool = _window_parts(window)
        parts.append(f"{window_label(minutes, pool)} {used}%")
    return " · ".join(parts)


# -- the engine ---------------------------------------------------------------------------


Reader = Callable[[str, str | None], object]


def _saved_switches(saved: object) -> dict[str, dict[str, object]]:
    """Last switches with a finite time and profile names that are text or None."""
    if not isinstance(saved, dict):
        return {}
    kept: dict[str, dict[str, object]] = {}
    for provider, entry in saved.items():
        if not isinstance(provider, str) or not isinstance(entry, dict) or not finite(entry.get("at")):
            continue
        if not all(entry.get(key) is None or isinstance(entry.get(key), str) for key in ("from", "to")):
            continue
        kept[provider] = dict(entry)
    return kept


def _saved_timeline(saved: object) -> dict[str, list[list[object]]]:
    """Each provider's [time, profile] points, in order, with damaged points dropped."""
    if not isinstance(saved, dict):
        return {}
    kept: dict[str, list[list[object]]] = {}
    for provider, line in saved.items():
        if not isinstance(provider, str) or not isinstance(line, list):
            continue
        kept[provider] = [
            [point[0], point[1]] for point in line
            if isinstance(point, list) and len(point) == 2 and finite(point[0])
            and (point[1] is None or isinstance(point[1], str))
        ][-TIMELINE_KEPT:]
    return kept


class Engine:
    """One provider loop over shared files. Every outside call can be replaced in tests."""

    def __init__(
        self, directory: Path, *, clock: Callable[[], float] = time.time,
        reader: Reader | None = None, emit: Callable[[str], None] | None = None,
    ) -> None:
        self.directory = directory
        self.clock = clock
        self.reader = reader
        self.emit = emit or (lambda _line: None)
        state = read_state(directory)
        # state.json is this engine's own file, but a damaged entry must not stop
        # every poll: what cannot be read is dropped and rebuilt from live reads.
        self.last_switch: dict[str, dict[str, object]] = _saved_switches(state.get("last_switch"))
        self.timeline: dict[str, list[list[object]]] = _saved_timeline(state.get("timeline"))
        self.providers: dict[str, dict[str, object]] = {}
        self.attempted: dict[str, float] = {}
        self.failed_reads: set[str] = set()
        self.problems: dict[str, str] = {}
        self._last_logged: dict[str, tuple[str, str, str | None, str]] = {}
        self.activity_reader: object = None

    # Outside calls, each in one place.
    def _profiles(self, provider: str) -> list[str]:
        from .accounts import list_profiles

        return [p["profile"] for p in list_profiles(include_cswap=False) if p["provider"] == provider]

    def _signed_in(self, provider: str, profile: str) -> bool:
        from .accounts import auth_file, profile_home

        try:
            return (profile_home(provider, profile) / auth_file(provider)).is_file()
        except (OSError, ValueError):
            return False

    def _current(self, provider: str) -> dict[str, object]:
        from .accounts import current_signin

        return current_signin(provider)

    def _sync(self, provider: str) -> None:
        from .accounts import sync_signin

        with contextlib.suppress(OSError, ValueError):
            sync_signin(provider)

    def _use(self, provider: str, profile: str, reason: str = "") -> dict[str, object]:
        from .accounts import use_signin

        # Always through auth use, so .last-use.json records every change and
        # Lockstep sees a switch, not a stale session writing its login back.
        # Lockstep shows the reason as is in the browser's sign-in history: keep it short.
        return use_signin(provider, profile, None, source="auto", reason=short_reason(reason))

    def _read(self, provider: str, profile: str | None) -> object:
        if self.reader is not None:
            return self.reader(provider, profile)
        from .quota import read_quota

        return read_quota(provider, profile)

    def _problem(self, provider: str, profile: str | None) -> str | None:
        if self.reader is not None:
            return None
        from .quota import last_problem

        return last_problem(provider, profile)

    def _ledger(self) -> dict[str, dict[str, object]]:
        from .rotation import ledger_path, read_ledger

        try:
            return read_ledger(ledger_path())
        except (OSError, ValueError):
            return {}

    def _store(self, readings: dict[str, object]) -> None:
        from .rotation import ledger_path, store_quota

        with contextlib.suppress(OSError, ValueError):
            store_quota(ledger_path(), readings)  # type: ignore[arg-type]

    def log(self, kind: str, text: str, provider: str | None = None, **extra: object) -> None:
        event: dict[str, object] = {"at": round(self.clock(), 3), "kind": kind, "text": text, **extra}
        if provider:
            event["provider"] = provider
        append_event(self.directory, event)
        stamp = time.strftime("%H:%M:%S", time.localtime(float(event["at"])))  # type: ignore[arg-type]
        self.emit(f"{stamp}  {provider + ': ' if provider else ''}{text}")

    # One provider, one poll.
    def tick(self, provider: str, settings: dict[str, object]) -> None:
        from .rotation import account_key

        now = self.clock()
        live = bool(settings["live"])
        threshold = int(settings["threshold"])  # type: ignore[call-overload]
        try:
            profiles = self._profiles(provider)
        except (OSError, ValueError) as error:
            self.providers[provider] = {"error": str(error), "accounts": []}
            self.log("error", f"cannot list profiles: {error}", provider)
            return
        if not profiles:
            self.providers[provider] = {"accounts": [], "active": None, "decision": "no named sign-ins"}
            return
        if provider != "copilot":
            self._sync(provider)  # Keep the profile's copy of the active account's tokens current.
        try:
            current = self._current(provider)
        except (OSError, ValueError) as error:
            self.providers[provider] = {"error": str(error), "accounts": []}
            self.log("error", f"cannot read the default sign-in: {error}", provider)
            return
        profile, count = current.get("profile"), current.get("running")
        active_name = profile if isinstance(profile, str) else None
        running = count if isinstance(count, int) else None
        self._observe(provider, active_name, now)

        ledger = self._ledger()
        readings: dict[str, object] = {}
        candidates: list[Candidate] = []
        weights = settings["weights"]
        assert isinstance(weights, dict)
        slow = provider in ("grok", "copilot", "agy")
        for profile in profiles:
            key = account_key(provider, profile)
            entry = ledger.get(key) or {}
            saved = entry.get("quota") if isinstance(entry, dict) else None
            observed = saved.get("observed_at") if isinstance(saved, dict) else None
            interval = float(settings["poll_seconds"]) if (profile == active_name or not slow) else SLOW_READ_SECONDS  # type: ignore[arg-type]
            persistent_problem = self.problems.get(key) in ("auth_expired", "no_usage_panel", "consent_required")
            slow_failure = key in self.failed_reads and (persistent_problem or profile != active_name or slow)
            backoff = max(SLOW_READ_SECONDS, interval) if slow_failure else interval
            fresh = isinstance(observed, (int, float)) and now - observed < interval - 5
            # A reader that just failed waits longer too, so a slow failure isn't retried every poll.
            tried = self.attempted.get(key)
            remembered = provider in ACTIVE_ONLY and profile != active_name
            signed_in = True if profile == active_name else self._signed_in(provider, profile)
            if signed_in and not fresh and not remembered and (tried is None or now - tried >= backoff - 5):
                # The active account is read through the default home, whose tokens are the live ones.
                quota = self._read(provider, None if profile == active_name else profile)
                self.attempted[key] = self.clock()
                if quota is not None:
                    self.failed_reads.discard(key)
                    readings[key] = quota
                    saved = quota.as_record()  # type: ignore[attr-defined]
                    self.problems.pop(key, None)
                else:
                    self.failed_reads.add(key)
                    problem = self._problem(provider, None if profile == active_name else profile)
                    if problem:
                        self.problems[key] = problem
            candidate = Candidate(profile, weight=int(weights.get(f"{provider}:{profile}", 1)))
            candidate.problem = "not_signed_in" if not signed_in else self.problems.get(key)
            if isinstance(saved, dict):
                windows = saved.get("windows")
                if isinstance(windows, list):
                    candidate.windows = [list(w) for w in windows if isinstance(w, list) and len(w) in (3, 4)]
                candidate.allowed = saved.get("allowed") if type(saved.get("allowed")) is bool else None
                obs = saved.get("observed_at")
                candidate.observed_at = float(obs) if isinstance(obs, (int, float)) else None
            rest = entry.get("cooldown_until") if isinstance(entry, dict) else None
            candidate.resting_until = float(rest) if isinstance(rest, (int, float)) else None
            if remembered:
                for window in candidate.windows:
                    if isinstance(window[2], (int, float)) and window[2] <= now:
                        window[0] = 0
            candidates.append(assess(
                candidate, threshold, now,
                stale_after=None if remembered else 3 * interval + 60,
                allow_unread=remembered and signed_in,
            ))
        if readings:
            self._store(readings)

        active = next((c for c in candidates if c.profile == active_name), None)
        others = [c for c in candidates if c.profile != active_name]
        stale_count = current.get("staleRunning")
        decision = decide(
            active, others, settings, running=running, now=now,
            last_switch=self.last_switch.get(provider), hot=provider in HOT_RELOAD,
            reverted=bool(current.get("reverted")),
            stale_running=stale_count if isinstance(stale_count, int) else None,
        )
        summary = self._summary(active, others, threshold, current)
        signature = (summary, decision.kind, decision.target, re.sub(r"\b\d+s\b", "Ns", decision.reason))
        text = decision.reason
        moved = None
        if decision.kind == "switch" and decision.target and live:
            self.log("tick", summary, provider)
            try:
                switched = self._use(provider, decision.target, f"{active_name}: {decision.reason}")
            except (OSError, ValueError) as error:
                text = f"switch to {decision.target} failed: {error}"
                self.log("error", text, provider)
                self._last_logged.pop(provider, None)
            else:
                note = session_note(provider, switched.get("runningPids"))
                text = f"switched {active_name} → {decision.target} ({decision.reason}){note}"
                self.last_switch[provider] = {"at": now, "from": active_name, "to": decision.target}
                self._observe(provider, decision.target, now)
                moved = decision.target
                self.log("switch", text, provider, target=decision.target, previous=active_name)
                self._last_logged.pop(provider, None)
        else:
            if decision.kind == "switch" and decision.target:
                text = f"would switch {active_name} → {decision.target} ({decision.reason})"
            if self._last_logged.get(provider) != signature:
                self.log("tick", summary, provider)
                if decision.kind == "switch" and decision.target:
                    self.log("would", text, provider, target=decision.target)
                else:
                    self.log("hold" if decision.kind == "hold" else "none",
                             f"no switch: {decision.reason}", provider)
                self._last_logged[provider] = signature
        self.providers[provider] = {
            "active": moved or active_name,
            "email": current.get("email") if not moved else None,
            "running": running,
            "reverted": bool(current.get("reverted")),
            "accounts": [c.as_record() for c in sorted(
                candidates, key=lambda c: (c.profile != (moved or active_name), -(c.score or -1.0)))],
            "decision": text,
            "decision_kind": "switch" if moved else decision.kind,
            "checked_at": now,
        }

    def _summary(self, active: Candidate | None, others: list[Candidate], threshold: int,
                 current: dict[str, object]) -> str:
        if active is None:
            head = f"default {current.get('email') or 'sign-in'} (no profile)"
        else:
            head = f"{active.profile}: {usage_text(active)} used"
        rest = ", ".join(f"{c.profile}: {usage_text(c)}" for c in others)
        return f"{head} (switch at {threshold}%)" + (f" | others: {rest}" if rest else "")

    def _observe(self, provider: str, profile: str | None, now: float) -> None:
        line = self.timeline.setdefault(provider, [])
        if not line or line[-1][1] != profile:
            line.append([now, profile])
            del line[:-TIMELINE_KEPT]

    def write_state(self, settings: dict[str, object], activity: dict[str, object] | None = None) -> None:
        state = {
            "at": self.clock(), "pid": os.getpid(), "settings": settings,
            "providers": self.providers, "last_switch": self.last_switch, "timeline": self.timeline,
        }
        if activity is not None:
            state["activity"] = activity
        _write_json(self.directory / "state.json", state)

    def poll(self, settings: dict[str, object]) -> None:
        for provider in settings["providers"]:  # type: ignore[attr-defined]
            try:
                self.tick(provider, settings)
            except Exception as error:  # noqa: BLE001 - one provider must not stop the others.
                self.providers[provider] = {"error": str(error), "accounts": []}
                self.log("error", f"poll failed: {type(error).__name__}: {error}", provider)
        activity = None
        try:
            from .activity import ActivityReader

            if self.activity_reader is None:
                self.activity_reader = ActivityReader()
            activity = self.activity_reader.summary(self.timeline, self.clock())  # type: ignore[attr-defined]
        except Exception as error:  # noqa: BLE001 - activity is extra; never stop switching for it.
            self.log("error", f"activity: {type(error).__name__}: {error}")
        self.write_state(settings, activity)


def session_note(provider: str, running: object) -> str:
    """What the sessions already open do after a switch, for the log."""
    count = len(running) if isinstance(running, list) else 0
    if not count:
        return ""
    if provider in HOT_RELOAD:
        return f"; {count} open session(s) move to it on their next request"
    hint = RESUME_HINT.get(provider)
    return (f"; {count} open session(s) finish their work on the old account, uninterrupted"
            + (f" ({hint})" if hint else ""))


REASON_LIMIT = 120


def short_reason(reason: str) -> str | None:
    """A switch reason for .last-use.json: one line, at most REASON_LIMIT characters."""
    text = " ".join(reason.split())
    if len(text) > REASON_LIMIT:
        text = text[: REASON_LIMIT - 1].rstrip() + "…"
    return text or None


def mode_text(settings: dict[str, object]) -> str:
    mode = "LIVE (will switch accounts)" if settings["live"] else "DRY-RUN (watching only)"
    return (f"{mode} · threshold {settings['threshold']}% · poll every {settings['poll_seconds']}s · "
            f"strategy {settings['strategy']} (margin {settings['margin']}%, dwell "
            f"{int(settings['dwell_seconds']) // 60}m)")  # type: ignore[call-overload]


def run(*, once: bool = False, emit: Callable[[str], None] | None = None,
        directory: Path | None = None, engine: Engine | None = None) -> int:
    """The engine loop. Holds the engine lock; re-reads settings every second."""
    directory = directory or switch_dir()
    stop = {"now": False}

    def stopping(_signum: int, _frame: object) -> None:
        stop["now"] = True

    previous = {sig: signal.signal(sig, stopping) for sig in (signal.SIGTERM, signal.SIGINT)} if not once else {}
    try:
        with engine_lock(directory):
            engine = engine or Engine(directory, emit=emit)
            settings = load_settings(directory)
            engine.log("start", f"engine started: {mode_text(settings)}")
            mtime = _mtime(directory / "settings.json")
            while True:
                engine.poll(settings)
                if once:
                    break
                deadline = time.monotonic() + float(settings["poll_seconds"])  # type: ignore[arg-type]
                while time.monotonic() < deadline and not stop["now"]:
                    time.sleep(1.0)
                    changed = _mtime(directory / "settings.json")
                    poked = directory / "poke"
                    if changed != mtime:
                        mtime = changed
                        fresh = load_settings(directory)
                        if fresh != settings:
                            settings = fresh
                            engine._last_logged.clear()
                            engine.log("start", f"settings changed: {mode_text(settings)}")
                            break
                    if poked.exists():
                        with contextlib.suppress(OSError):
                            poked.unlink()
                        break
                if stop["now"]:
                    break
            if not once:
                engine.log("stop", "engine stopped")
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return 0


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def start_background(directory: Path | None = None) -> int:
    """Start the engine as a detached process that outlives the caller. Returns its PID."""
    import subprocess

    directory = directory or switch_dir()
    if (pid := engine_pid(directory)) is not None:
        raise ValueError(f"the switch engine already runs (PID {pid})")
    log = os.open(directory / "engine.out", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        process = subprocess.Popen(
            [sys.executable, "-m", "firstchair", "auth", "watch", "--quiet"],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, close_fds=True,
        )
    finally:
        os.close(log)
    return process.pid


SERVICE = """[Unit]
Description=Firstchair account auto-switch engine (Codex, Grok, Copilot)

[Service]
ExecStart={python} -m firstchair auth watch --quiet
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
"""


def service_text() -> str:
    return SERVICE.format(python=sys.executable)


def finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
