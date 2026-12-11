"""The console's engine: one read-only snapshot of everything Firstchair is doing.

The console never keeps state of its own. Each refresh reads what the CLI
already writes:

* score boards under ``<project>/.firstchair/conduct/<name>/board.json``,
* delegate job records under ``<project>/.firstchair/delegations/``,
* workflow run records under ``<project>/.firstchair/*.json``,
* the account ledger in ``$XDG_STATE_HOME/firstchair/account-ledger.json``,
* ``cswap list --json`` when the claude-swap bridge is on.

Like ``conduct status``, nothing here returns task or reply text. Reads are
split in two lanes so a slow one never holds up the other: :func:`work`
(boards, jobs, runs; cheap, every couple of seconds) and :func:`accounts`
(the ledger and cswap; slower). :func:`seats` asks each provider for its
version and only runs when the console starts or the person asks.

Nothing here changes state. Actions live in ``control.py``.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .. import cswap
from ..strict_json import load_json

STATE_DIR = ".firstchair"
# Projects searched below a directory that is not itself a checkout.
MAX_PROJECTS = 64
WINDOW_LABELS = {300: "5h", 1440: "1d", 7 * 1440: "7d", 30 * 1440: "30d"}


# -- snapshot types -------------------------------------------------------------


@dataclass(frozen=True)
class Part:
    name: str
    seat: str
    provider: str
    mode: str
    status: str
    after: str | None = None
    elapsed_seconds: int | None = None  # running time so far, or the whole run once it ended
    ended_at: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    usage_provenance: str = "unknown"


@dataclass(frozen=True)
class Score:
    project: str
    root: Path
    name: str
    lead: str
    status: str
    conductor: str  # live | gone | unknown | "" when the score is not running
    session: str | None
    limit: int | None
    parts: tuple[Part, ...]

    @property
    def ended_at(self) -> float | None:
        """When the last part ended, for a score that is over."""
        if self.running:
            return None
        return max((p.ended_at for p in self.parts if p.ended_at is not None), default=None)

    @property
    def tokens(self) -> int:
        return sum((p.input_tokens or 0) + (p.output_tokens or 0) for p in self.parts)

    @property
    def done(self) -> int:
        # A part its condition skipped is done, like a completed one.
        return sum(1 for part in self.parts if part.status in {"completed", "skipped"})

    @property
    def running(self) -> bool:
        return self.status == "running"


@dataclass(frozen=True)
class Job:
    project: str
    root: Path
    name: str
    provider: str
    mode: str
    status: str
    session: str | None
    elapsed_seconds: int | None
    started_at: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True)
class Run:
    project: str
    run_id: str
    status: str
    stage: str
    session: str | None
    pattern: str | None = None


@dataclass(frozen=True)
class UsageWindow:
    label: str
    used_percent: int
    resets_in_seconds: int | None


@dataclass(frozen=True)
class Account:
    key: str  # "codex", "claude:cswap-2", ...
    provider: str
    profile: str | None
    status: str  # ready | over_budget | exhausted | cooling_down
    used_percent: int | None
    usage_source: str  # provider | counted
    reading_age_seconds: int | None
    windows: tuple[UsageWindow, ...]
    tokens: int
    calls: int
    cooldown_seconds: int
    last_error: str | None
    active: bool = False
    switchable: bool = False
    label: str | None = None


@dataclass(frozen=True)
class Seat:
    provider: str
    installed: bool
    version: str | None = None
    contract: str | None = None  # verified | compatible | unsupported | None (not asked)

    @property
    def ready(self) -> bool:
        return self.contract in ("verified", "compatible")


@dataclass(frozen=True)
class WorkView:
    projects: tuple[tuple[str, Path], ...] = ()
    scores: tuple[Score, ...] = ()
    jobs: tuple[Job, ...] = ()
    runs: tuple[Run, ...] = ()
    errors: tuple[str, ...] = ()
    taken_at: float = 0.0


@dataclass(frozen=True)
class AccountsView:
    accounts: tuple[Account, ...] = ()
    switch_percent: int = 90
    cswap: bool = False
    errors: tuple[str, ...] = ()
    taken_at: float = 0.0
    engine_pid: int | None = None


@dataclass
class Snapshot:
    """What the console shows. Each lane replaces its own part."""

    work: WorkView = field(default_factory=WorkView)
    accounts: AccountsView = field(default_factory=AccountsView)
    seats: tuple[Seat, ...] = ()
    seats_checked: bool = False


# -- projects -------------------------------------------------------------------


def _checkout_root(start: Path) -> Path | None:
    """The main checkout holding ``start``, found by walking up to ``.git``.

    A linked worktree's ``.git`` is a file naming the main repository, and
    Firstchair keeps every job's state in the main checkout, so follow it.
    """
    for directory in (start, *start.parents):
        marker = directory / ".git"
        if marker.is_dir():
            return directory
        if marker.is_file():
            try:
                text = marker.read_text(encoding="utf-8").strip()
            except OSError:
                return directory
            target = Path(text.removeprefix("gitdir:").strip())
            if not target.is_absolute():
                target = (directory / target).resolve()
            # <main>/.git/worktrees/<name>
            if target.parent.name == "worktrees" and target.parent.parent.name == ".git":
                return target.parent.parent.parent
            return directory
    return None


def discover_projects(start: Path, extra: tuple[Path, ...] = ()) -> tuple[tuple[str, Path], ...]:
    """The projects to watch, as (name, main checkout) pairs.

    Inside a checkout, that checkout. Elsewhere, every checkout directly
    below ``start`` that has Firstchair state, so a console opened in a
    folder of projects watches all of them. Paths from ``extra`` are added.
    """
    found: list[Path] = []
    start = start.resolve()
    root = _checkout_root(start)
    if root is not None:
        found.append(root)
    else:
        try:
            children = sorted(start.iterdir())
        except OSError:
            children = []
        for child in children:
            if len(found) >= MAX_PROJECTS:
                break
            try:
                if (child / STATE_DIR).is_dir() and (child / ".git").exists():
                    found.append(child)
            except OSError:
                continue
    for path in extra:
        candidate = _checkout_root(path.expanduser().resolve()) or path.expanduser().resolve()
        if candidate not in found:
            found.append(candidate)
    return tuple((path.name, path) for path in found)


# -- score boards ---------------------------------------------------------------


def _flocked(path: Path) -> bool | None:
    """Does any process hold a ``flock`` on ``path``? None when it cannot be told.

    Reads ``/proc/locks`` instead of trying the lock, so watching a score
    never races a conductor that is starting or resuming it.
    """
    try:
        info = path.stat()
        with open("/proc/locks", encoding="ascii", errors="replace") as stream:
            lines = stream.read().splitlines()
    except OSError:
        return None
    major, minor = os.major(info.st_dev), os.minor(info.st_dev)
    for line in lines:
        fields = line.split()
        # "1: FLOCK  ADVISORY  WRITE 1234 fd:01:5678 0 EOF" (blocked waiters have "->").
        if "FLOCK" not in fields or "->" in fields:
            continue
        ident = next((f for f in fields if f.count(":") == 2), None)
        if ident is None:
            continue
        dev_major, dev_minor, inode = ident.split(":")
        try:
            if (int(dev_major, 16), int(dev_minor, 16), int(inode)) == (major, minor, info.st_ino):
                return True
        except ValueError:
            continue
    return False


def conductor_state(board_dir: Path) -> str:
    """``live`` while a conductor holds the score's lock, ``gone`` when none does."""
    lock = board_dir / "lock"
    if not lock.exists():
        return "gone"
    held = _flocked(lock)
    if held is None:
        # No /proc/locks (macOS): try the lock for an instant, as `conduct status` does.
        held = _try_lock(lock)
    if held is None:
        return "unknown"
    return "live" if held else "gone"


def _try_lock(path: Path) -> bool | None:
    """Is ``path`` locked? Takes and drops a non-blocking flock; None without flock."""
    try:
        import fcntl
    except ImportError:
        return None
    try:
        with open(path, "rb") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            except OSError:
                return None
            fcntl.flock(handle, fcntl.LOCK_UN)
            return False
    except OSError:
        return None


def _timestamp(value: object) -> float | None:
    """A board's ISO time ("2026-11-30T14:02:11+00:00") as Unix seconds."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _int_or_none(value: object) -> int | None:
    return value if type(value) is int else None


def read_part(row: dict, now: float) -> Part:
    raw_usage = row.get("usage")
    usage: dict = raw_usage if isinstance(raw_usage, dict) else {}
    status = str(row.get("status") or "queued")
    elapsed = _int_or_none(row.get("elapsed_seconds"))
    ended = _timestamp(row.get("ended_at"))
    started = _timestamp(row.get("started_at"))
    if elapsed is None and started is not None:
        elapsed = max(0, round((now if status == "running" or ended is None else ended) - started))
    after = row.get("after")
    return Part(
        name=str(row.get("name") or "?"),
        seat=str(row.get("seat") or "?"),
        provider=str(row.get("provider") or row.get("seat") or "?"),
        mode=str(row.get("mode") or "?"),
        status=status,
        after=after if isinstance(after, str) else None,
        elapsed_seconds=elapsed,
        ended_at=None if status == "running" else ended,
        input_tokens=_int_or_none(usage.get("input_tokens")),
        output_tokens=_int_or_none(usage.get("output_tokens")),
        usage_provenance=str(usage.get("provenance") or "unknown"),
    )


def read_scores(project: str, root: Path, now: float) -> list[Score]:
    conduct = root / STATE_DIR / "conduct"
    try:
        directories = sorted(path for path in conduct.iterdir() if path.is_dir())
    except OSError:
        return []
    scores = []
    for directory in directories:
        try:
            board = load_json((directory / "board.json").read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        if not isinstance(board, dict) or board.get("name") != directory.name:
            continue
        status = str(board.get("status") or "unknown")
        raw_rows = board.get("parts")
        rows: list = raw_rows if isinstance(raw_rows, list) else []
        session = board.get("session")
        scores.append(Score(
            project=project,
            root=root,
            name=directory.name,
            lead=str(board.get("lead") or "?"),
            status=status,
            conductor=conductor_state(directory) if status == "running" else "",
            session=session if isinstance(session, str) else None,
            limit=_int_or_none(board.get("limit")),
            parts=tuple(read_part(row, now) for row in rows if isinstance(row, dict)),
        ))
    return scores


# -- delegate jobs and runs -------------------------------------------------------


def read_jobs(project: str, root: Path) -> list[Job]:
    from ..delegation import read_status

    directory = root / STATE_DIR / "delegations"
    try:
        entries = sorted(path for path in directory.iterdir() if path.is_dir())
    except OSError:
        return []
    now = int(time.time())
    jobs = []
    for entry in entries:
        saved = read_status(entry)
        if not saved:
            continue
        started = saved.get("started_at")
        elapsed = _int_or_none(saved.get("elapsed_seconds"))
        if saved.get("status") == "running" and type(started) is int:
            elapsed = max(0, now - started)
        session = saved.get("session")
        raw_usage = saved.get("usage")
        usage: dict = raw_usage if isinstance(raw_usage, dict) else {}
        jobs.append(Job(
            project=project,
            root=root,
            name=str(saved.get("name") or entry.name),
            provider=str(saved.get("provider") or "?"),
            mode=str(saved.get("mode") or "?"),
            status=str(saved.get("status") or "unknown"),
            session=session if isinstance(session, str) else None,
            elapsed_seconds=elapsed,
            started_at=started if type(started) is int else None,
            input_tokens=_int_or_none(usage.get("input_tokens")),
            output_tokens=_int_or_none(usage.get("output_tokens")),
        ))
    return jobs


def read_runs(project: str, root: Path) -> list[Run]:
    from ..state_listing import list_runs

    return [
        Run(project, item["run_id"], item["status"], item["stage"], item.get("session"), item.get("pattern"))
        for item in list_runs(root / STATE_DIR)
    ]


def work(projects: tuple[tuple[str, Path], ...]) -> WorkView:
    """The work lane: score boards, delegate jobs and runs of every project."""
    now = time.time()
    scores: list[Score] = []
    jobs: list[Job] = []
    runs: list[Run] = []
    errors: list[str] = []
    for name, root in projects:
        try:
            scores.extend(read_scores(name, root, now))
            jobs.extend(read_jobs(name, root))
            runs.extend(read_runs(name, root))
        except Exception as error:  # One broken project must not blank the others.
            errors.append(f"{name}: {error}")
    # Running work first, then the most recent.
    scores.sort(key=lambda s: (not s.running, -(s.ended_at or 0), s.project, s.name))
    jobs.sort(key=lambda j: (j.status != "running", -(j.started_at or 0), j.project, j.name))
    return WorkView(projects, tuple(scores), tuple(jobs), tuple(runs), tuple(errors), now)


# -- accounts ---------------------------------------------------------------------


def _windows(quota_record: object, now: float) -> tuple[UsageWindow, ...]:
    from ..quota import read_record

    try:
        quota = read_record(quota_record)
    except (TypeError, ValueError):
        return ()
    shown = []
    for window in quota.windows:
        if window.resets_at is not None and window.resets_at <= now:
            continue  # Already reset: the reading no longer applies.
        base = WINDOW_LABELS.get(window.minutes or 0) or (
            f"{window.minutes}m" if window.minutes else "use"
        )
        label = f"{window.pool} {base}" if window.pool else base
        resets = None if window.resets_at is None else max(0, round(window.resets_at - now))
        shown.append(UsageWindow(label, window.used_percent, resets))
    return tuple(shown)


PROVIDER_ORDER = ("codex", "claude", "grok", "copilot", "agy")
_CSWAP_META = threading.local()


def _cswap_readings(now: float) -> dict[str, dict | None]:
    """Every cswap slot and its quota record (None when cswap's reading is stale).

    One ``cswap list --json`` call. It sends no prompt and costs no usage.
    """
    _CSWAP_META.active_key = None
    _CSWAP_META.labels = {}
    if not cswap.enabled():
        return {}
    try:
        command = cswap.require_cswap()
    except Exception:
        return {}
    readings = {}
    labels: dict[str, str] = {}
    active_key: str | None = None
    document = cswap._list_json(command, dict(os.environ), cswap.LIST_TIMEOUT_S)
    active_num = document.get("activeAccountNumber") if isinstance(document, dict) else None
    for row in cswap._accounts(document):
        number = row["number"]
        key = f"claude:{cswap.PROFILE_PREFIX}{number}"
        quota = cswap.quota_from_row(row, now)
        readings[key] = None if quota is None else quota.as_record()
        if row.get("active") is True or (isinstance(active_num, int) and number == active_num):
            active_key = key
        alias = row.get("alias")
        email = row.get("email")
        if isinstance(alias, str) and alias:
            labels[key] = f"{alias} ({email})" if isinstance(email, str) and email else alias
        elif isinstance(email, str) and email:
            labels[key] = email
    _CSWAP_META.active_key = active_key
    _CSWAP_META.labels = labels
    return readings


def _account_sort_key(provider: str, profile: str | None) -> tuple[object, ...]:
    group = PROVIDER_ORDER.index(provider) if provider in PROVIDER_ORDER else len(PROVIDER_ORDER)
    if profile is None:
        return (group, provider, 2, 0, "")
    if provider == "claude" and profile.startswith(cswap.PROFILE_PREFIX):
        suffix = profile.removeprefix(cswap.PROFILE_PREFIX)
        if suffix.isdigit():
            return (group, provider, 0, int(suffix), profile)
    return (group, provider, 1, 0, profile)


def accounts() -> AccountsView:
    """The accounts lane: every sign-in Firstchair knows and where it stands."""
    from .. import accounts as fc_accounts, rotation, switcher
    from ..accounts import list_profiles

    now = time.time()
    errors: list[str] = []
    policy = rotation.Policy()
    try:
        ledger = rotation.read_ledger(rotation.ledger_path())
    except (OSError, ValueError) as error:
        ledger = {}
        errors.append(f"account ledger: {error}")
    try:
        profiles = list_profiles(include_cswap=False)  # cswap slots come from one list below.
    except (OSError, ValueError) as error:
        profiles = []
        errors.append(f"profiles: {error}")
    profile_keys = {rotation.account_key(p["provider"], p["profile"]) for p in profiles}
    providers_with_profiles = {p["provider"] for p in profiles}
    active_by_provider: dict[str, str | None] = {}
    for provider in fc_accounts.SWITCHABLE:
        if provider not in providers_with_profiles:
            continue
        try:
            current = fc_accounts.current_signin(provider)
            active_profile = current.get("profile")
            active_by_provider[provider] = active_profile if isinstance(active_profile, str) else None
        except (OSError, ValueError):
            active_by_provider[provider] = None

    _CSWAP_META.active_key = None
    _CSWAP_META.labels = {}
    cswap_readings = _cswap_readings(now)
    cswap_active: str | None = getattr(_CSWAP_META, "active_key", None)
    cswap_labels: dict[str, str] = dict(getattr(_CSWAP_META, "labels", {}) or {})

    keys = {*ledger, *profile_keys, *cswap_readings}
    # cswap measured these already. Show them without writing the ledger.
    view = {key: dict(entry) for key, entry in ledger.items()}
    for key, record in cswap_readings.items():
        if record is not None:
            view.setdefault(key, {})["quota"] = record

    known_keys = profile_keys | set(cswap_readings)
    rows = []
    ordered_keys = sorted(
        keys,
        key=lambda k: _account_sort_key(k.partition(":")[0], k.partition(":")[2] or None),
    )
    for key in ordered_keys:
        provider, _, profile_text = key.partition(":")
        profile = profile_text or None
        # Hide redundant bare default key once named profiles (or an active cswap slot) cover the active sign-in.
        if profile is None and (
            (provider in providers_with_profiles and active_by_provider.get(provider) is not None)
            or (provider == "claude" and cswap_active is not None)
        ):
            continue
        stand = rotation.standing(key, view, policy, now)
        quota_record = view.get(key, {}).get("quota")
        if (
            key not in known_keys
            and profile is not None
            and quota_record is None
            and int(stand["tokens"]) == 0  # type: ignore[call-overload]
            and int(stand["calls"]) == 0  # type: ignore[call-overload]
            and int(stand["cooldown_seconds"]) == 0  # type: ignore[call-overload]
        ):
            continue
        is_cswap = key in cswap_readings or cswap.is_cswap_profile(provider, profile)
        is_active = (
            (cswap_active == key)
            if provider == "claude"
            else (
                (profile is not None and active_by_provider.get(provider) == profile)
                or (profile is None and provider in providers_with_profiles and active_by_provider.get(provider) is None)
            )
        )
        switchable = (key in profile_keys and provider in fc_accounts.SWITCHABLE) or is_cswap
        rows.append(Account(
            key=key,
            provider=provider,
            profile=profile,
            status=str(stand["status"]),
            used_percent=stand["used_percent"],  # type: ignore[arg-type]
            usage_source=str(stand["usage_source"]),
            reading_age_seconds=stand["reading_age_seconds"],  # type: ignore[arg-type]
            windows=_windows(quota_record, now) if quota_record is not None else (),
            tokens=int(stand["tokens"]),  # type: ignore[call-overload]
            calls=int(stand["calls"]),  # type: ignore[call-overload]
            cooldown_seconds=int(stand["cooldown_seconds"]),  # type: ignore[call-overload]
            last_error=stand["last_error"],  # type: ignore[arg-type]
            active=is_active,
            switchable=switchable,
            label=cswap_labels.get(key),
        ))
    try:
        pid = switcher.engine_pid()
    except (OSError, ValueError):
        pid = None
    return AccountsView(tuple(rows), policy.switch_percent, cswap.enabled(), tuple(errors), now, pid)


# -- seats ------------------------------------------------------------------------


def seats_offline() -> tuple[Seat, ...]:
    """Which provider CLIs are on PATH, without running them."""
    from ..inventory import provider_inventory
    from ..live import PROVIDERS

    inventory = provider_inventory()
    return tuple(Seat(name, inventory[name]["discovery"] == "installed") for name in PROVIDERS)


def seats() -> tuple[Seat, ...]:
    """Each provider's version and contract, as ``firstchair doctor`` reports them."""
    from ..live import PROVIDERS, readiness
    from ..parallel import run_bounded

    def probe(name: str) -> Seat:
        report = readiness(name)
        version = report.get("version")
        contract = report.get("contract")
        return Seat(
            name,
            report.get("executable") is not None,
            version if isinstance(version, str) else None,
            contract if isinstance(contract, str) else None,
        )

    offline = {seat.provider: seat for seat in seats_offline()}
    probed = run_bounded(
        [lambda name=name: probe(name) if offline[name].installed else offline[name] for name in PROVIDERS],
        limit=len(PROVIDERS),
    )
    return tuple(probed)


# -- what changed between two snapshots -----------------------------------------------

FAILED = ("failed", "timeout", "interrupted", "terminated", "abandoned")


def changes(old: WorkView, new: WorkView) -> list[tuple[str, str]]:
    """(severity, message) for work that finished since the last snapshot.

    Severity is ``information`` or ``error``. Nothing is reported for the
    first snapshot, so opening the console does not replay old results.
    """
    if not old.taken_at:
        return []
    events: list[tuple[str, str]] = []
    before = {(s.project, s.name): s for s in old.scores}
    for score in new.scores:
        prior = before.get((score.project, score.name))
        if prior is None:
            if score.running:
                events.append(("information", f"Score {score.name} started in {score.project}"))
            continue
        old_parts = {p.name: p.status for p in prior.parts}
        for part in score.parts:
            if old_parts.get(part.name) == "running" and part.status != "running":
                failed = part.status in FAILED
                events.append((
                    "error" if failed else "information",
                    f"{score.name}: part {part.name} {part.status.replace('_', ' ')}",
                ))
        if prior.running and not score.running:
            failed = score.status in FAILED
            events.append((
                "error" if failed else "information",
                f"Score {score.name} {score.status.replace('_', ' ')} · {score.done}/{len(score.parts)} parts",
            ))
    jobs = {(j.project, j.name): j.status for j in old.jobs}
    for job in new.jobs:
        prior_status = jobs.get((job.project, job.name))
        if prior_status is None and job.status == "running":
            events.append(("information", f"Worker {job.name} started on {job.provider}"))
        elif prior_status == "running" and job.status != "running":
            failed = job.status in FAILED
            events.append(("error" if failed else "information", f"Worker {job.name} {job.status}"))
    return events


# -- text helpers -----------------------------------------------------------------


def format_duration(seconds: float | None) -> str:
    """``42s``, ``3m 05s``, ``2h 13m``, ``4d 6h``."""
    if seconds is None:
        return ""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes:02d}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h"


def format_ago(moment: float | None, now: float | None = None) -> str:
    """``3m ago``: when something happened, to the minute after the first one."""
    if moment is None:
        return ""
    age = max(0.0, (now if now is not None else time.time()) - moment)
    if age < 60:
        return "just now"
    return f"{format_duration(age).split()[0]} ago"


def format_tokens(count: int | None) -> str:
    if count is None:
        return "?"
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 10_000:
        return f"{count / 1000:.0f}k"
    if count >= 1000:
        return f"{count / 1000:.1f}k"
    return str(count)
