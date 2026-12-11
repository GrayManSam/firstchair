"""What the console changes. Each action is a Firstchair CLI command.

Long-running work (a score, a delegate worker) is started as a detached
``firstchair conduct run`` or ``firstchair delegate run`` process, so it keeps
going when the console closes and shows up in every other view the same way
as work a lead session started. Its output goes to a private log under
``$XDG_STATE_HOME/firstchair/console/``, next to the console's settings and a
record of what it launched (used to resume a score and to read a worker's
reply).
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .. import cswap
from ..strict_json import load_json
from .engine import Job, Score

# One lead-session ID for everything this console process starts.
SESSION = "console-" + secrets.token_hex(4)
LEADS = ("claude", "codex", "grok", "copilot", "agy")
WORKER_PROVIDERS = ("codex", "claude", "grok", "copilot", "agy")


class ControlError(Exception):
    """A refusal to show the person, without a traceback."""


# -- the console's private state ------------------------------------------------------


def console_dir() -> Path:
    """``$XDG_STATE_HOME/firstchair/console``, private to this user."""
    from ..accounts import private_directory, profile_root

    directory = profile_root().parent / "console"
    private_directory(directory.parent, create=True)
    private_directory(directory, create=True)
    return directory


def _read(path: Path) -> dict:
    try:
        data = load_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: dict) -> None:
    from ..workflow import save

    save(path, data)


def load_settings() -> dict:
    try:
        return _read(console_dir() / "settings.json")
    except (OSError, ValueError):
        return {}


def save_setting(key: str, value: object) -> None:
    path = console_dir() / "settings.json"
    settings = _read(path)
    settings[key] = value
    _write(path, settings)


def _launch_key(root: Path, name: str) -> str:
    return f"{root}::{name}"


def launches() -> dict[str, dict]:
    try:
        records = _read(console_dir() / "launches.json")
    except (OSError, ValueError):
        return {}
    return {key: value for key, value in records.items() if isinstance(value, dict)}


def _remember(root: Path, name: str, record: dict) -> None:
    path = console_dir() / "launches.json"
    records = _read(path)
    records[_launch_key(root, name)] = {**record, "at": int(time.time())}
    # Keep the newest 200 launches.
    newest = sorted(records.items(), key=lambda item: item[1].get("at", 0) if isinstance(item[1], dict) else 0)
    _write(path, dict(newest[-200:]))


def _private_file(path: Path) -> int:
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)


def _start(argv: list[str], cwd: Path, log: Path) -> int:
    """Start a detached Firstchair process writing to ``log``. Returns its PID."""
    descriptor = _private_file(log)
    try:
        process = subprocess.Popen(
            argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=descriptor, stderr=descriptor,
            start_new_session=True, close_fds=True,
        )
    finally:
        os.close(descriptor)
    return process.pid


def _firstchair() -> list[str]:
    """This same Firstchair, whichever way it was installed."""
    return [sys.executable, "-m", "firstchair"]


# -- scores ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScorePlan:
    root: Path
    score_path: Path
    lead: str
    name: str
    limit: int
    rotate: bool
    parts: tuple[dict, ...]
    team: tuple[str, ...] | None = None  # None: every provider


def team_for(lead: str, chosen: tuple[str, ...] | list[str] | None) -> tuple[str, ...] | None:
    """The providers a score may use: the chosen ones plus the lead, or None for all five."""
    if chosen is None:
        return None
    names = {name for name in chosen if name in WORKER_PROVIDERS} | {lead}
    return None if len(names) == len(WORKER_PROVIDERS) else tuple(n for n in WORKER_PROVIDERS if n in names)


def plan_score(
    root: Path, score_path: Path, lead: str, name: str, limit: int | None = None, rotate: bool = False,
    team: tuple[str, ...] | None = None,
) -> ScorePlan:
    """Check a score the way ``conduct run`` will, without starting anything."""
    from ..conductor import (
        _check_after, _preflight, _waves, board_path, check_limit, plan_score as resolve, read_score,
    )
    from ..delegation import DelegateError, check_name

    try:
        score_path = score_path.expanduser()
        if not score_path.is_absolute():
            score_path = (root / score_path).resolve()
        check_name(name)
        score = read_score(score_path)
        chosen = check_limit(limit if limit is not None else (score.limit or 1))
        if board_path(root, name).parent.exists():
            raise DelegateError(f"score {name} already exists in {root.name}; choose another name")
        _preflight(root, score.parts)
        planned = resolve(lead, score.parts, team=frozenset(team) if team else None)
        _check_after(score.parts, _waves(list(range(len(score.parts))), chosen))
    except (DelegateError, ValueError) as error:
        raise ControlError(str(error)) from None
    raw = planned["parts"]
    parts = tuple(item for item in raw if isinstance(item, dict)) if isinstance(raw, list) else ()
    return ScorePlan(root, score_path, lead, name, chosen, rotate, parts, team)


def launch_score(plan: ScorePlan) -> Path:
    """``firstchair conduct run`` in the background. Returns the log path."""
    log = console_dir() / f"score-{plan.root.name}-{plan.name}.log"
    argv = [
        *_firstchair(), "conduct", "--repo", str(plan.root), "--session", SESSION,
        "run", "--lead", plan.lead, "--name", plan.name, "--score", str(plan.score_path),
        "--limit", str(plan.limit), *(["--rotate-accounts"] if plan.rotate else []),
        *(["--providers", ",".join(plan.team)] if plan.team else ["--providers", "all"]),
    ]
    _start(argv, plan.root, log)
    _remember(plan.root, plan.name, {
        "kind": "score", "score": str(plan.score_path), "lead": plan.lead,
        "limit": plan.limit, "rotate": plan.rotate, "log": str(log),
    })
    return log


def can_resume(score: Score) -> bool:
    record = launches().get(_launch_key(score.root, score.name))
    return bool(record and record.get("kind") == "score" and Path(str(record.get("score"))).is_file())


def resume_score(score: Score) -> Path:
    """``firstchair conduct resume`` for a score this console started."""
    record = launches().get(_launch_key(score.root, score.name))
    if not record or record.get("kind") != "score":
        raise ControlError(
            f"The console did not start {score.name}, so it does not know its score file. "
            f"Run firstchair conduct resume --name {score.name} --score FILE"
        )
    score_file = Path(str(record["score"]))
    if not score_file.is_file():
        raise ControlError(f"score file {score_file} is gone")
    log = console_dir() / f"score-{score.root.name}-{score.name}.log"
    argv = [
        *_firstchair(), "conduct", "--repo", str(score.root),
        *(["--session", score.session] if score.session else []),
        "resume", "--name", score.name, "--score", str(score_file),
        "--limit", str(record.get("limit") or 1),
        *(["--rotate-accounts"] if record.get("rotate") else []),
    ]
    _start(argv, score.root, log)
    return log


def cancel_score(score: Score) -> dict[str, object]:
    """``firstchair conduct cancel NAME --session OWNER``. The console asks first."""
    from ..conductor import cancel_score as cancel

    return cancel(score.root, score.name, score.session)


# -- delegate workers -------------------------------------------------------------------


def dispatch_worker(
    root: Path, provider: str, mode: str, task: str, name: str | None = None, lead: str = "claude",
) -> str:
    """``firstchair delegate run PROVIDER`` in the background. Returns the job name."""
    from ..delegation import DelegateError, check_name, default_name, delegation_dir

    if provider not in WORKER_PROVIDERS:
        raise ControlError(f"unknown worker {provider}")
    if mode not in ("read", "write"):
        raise ControlError("mode must be read or write")
    if provider == "grok" and mode == "write":
        raise ControlError("A Grok write worker has terminal and network access. Start it from the CLI.")
    if not task.strip():
        raise ControlError("Type the task for the worker.")
    name = name or default_name(provider)
    try:
        check_name(name)
    except DelegateError as error:
        raise ControlError(str(error)) from None
    if delegation_dir(root, name).exists():
        raise ControlError(f"a delegate job named {name} already exists; choose another name")
    directory = console_dir()
    prompt = directory / f"task-{root.name}-{name}.txt"
    descriptor = _private_file(prompt)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(task.strip() + "\n")
    output = directory / f"reply-{root.name}-{name}.json"
    log = directory / f"worker-{root.name}-{name}.log"
    argv = [
        *_firstchair(), "delegate", "--repo", str(root), "--session", SESSION,
        "run", provider, "--lead", lead, "--mode", mode, "--name", name,
        "--prompt-file", str(prompt), "--output", str(output),
    ]
    _start(argv, root, log)
    _remember(root, name, {"kind": "worker", "output": str(output), "log": str(log), "task": str(prompt)})
    return name


def worker_reply(job: Job) -> str | None:
    """The reply of a worker this console started, once it has finished."""
    record = launches().get(_launch_key(job.root, job.name))
    if not record or record.get("kind") != "worker":
        return None
    data = _read(Path(str(record.get("output"))))
    reply = data.get("reply")
    if not isinstance(reply, str):
        return None
    changes = data.get("changes")
    status = changes.get("status") if isinstance(changes, dict) else None
    extra = ""
    if isinstance(status, str) and status.strip():
        extra = f"\n\nChanged files (branch {data.get('branch')}):\n{status.rstrip()}"
    warning = data.get("warning")
    if isinstance(warning, str):
        extra += f"\n\nWarning: {warning}"
    return reply.strip() + extra


def launch_log(root: Path, name: str) -> str | None:
    """The end of a console-started process's output, for a failure or a running job."""
    record = launches().get(_launch_key(root, name))
    if not record:
        return None
    try:
        data = Path(str(record.get("log"))).read_bytes()[-6000:]
    except OSError:
        return None
    return data.decode("utf-8", errors="replace").strip() or None


def early_failure(root: Path, name: str) -> str | None:
    """The CLI's refusal, when a process the console started stopped before doing any work.

    Firstchair commands report a refusal as one JSON object with an ``error``
    key on stderr, which the launch log holds.
    """
    text = launch_log(root, name)
    if not text:
        return None
    for line in reversed(text.splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get("error"), str):
            return data["error"]
    return None


# -- accounts -----------------------------------------------------------------------------


def clear_cooldown(key: str) -> list[str]:
    """``firstchair auth clear-cooldown KEY``."""
    from .. import rotation

    return rotation.clear_cooldowns(rotation.ledger_path(), [key])


def switch_account(provider: str, profile: str) -> dict[str, object]:
    """Manually switch a provider's active sign-in to ``profile`` when the auto-switch engine is stopped."""
    from .. import accounts, switcher
    from ..provider import ProviderError

    if provider in switcher.PROVIDERS and switcher.engine_pid() is not None:
        configured = switcher.load_settings().get("providers")
        if not isinstance(configured, list) or provider in configured:
            raise ControlError(
                "The auto-switch engine is running. Stop it first (u → g) to switch accounts manually."
            )
    if provider == "claude":
        if not cswap.is_cswap_profile(provider, profile):
            raise ControlError(f"cannot switch claude profile {profile}; use cswap")
        try:
            return cswap.switch_profile(profile)
        except (OSError, ValueError, ProviderError) as error:
            raise ControlError(str(error)) from None
    try:
        result = accounts.use_signin(
            provider, profile, None, strict=False, source="user", reason="manual switch from console",
        )
    except (OSError, ValueError, ProviderError) as error:
        raise ControlError(str(error)) from None
    note = switcher.session_note(provider, result.get("runningPids"))
    if note:
        result = {**result, "sessionNote": note.lstrip(" ;")}
    return result


def refresh_free_usage() -> list[str]:
    """Ask for real usage where asking sends no prompt: on POSIX, every reader.

    Plain Claude Code sign-ins are skipped: their only reader sends a prompt
    and spends a little usage (``firstchair auth usage --refresh`` does that).
    """
    from .. import rotation
    from ..accounts import list_profiles
    from ..quota import PROBE_COSTS_USAGE, read_quota

    targets: list[tuple[str, str | None]] = [(p["provider"], p["profile"]) for p in list_profiles()]
    for provider in WORKER_PROVIDERS:
        if shutil.which(provider):
            targets.append((provider, None))
    readings = {}
    for provider, profile in targets:
        free = provider not in PROBE_COSTS_USAGE or cswap.is_cswap_profile(provider, profile)
        if free and (quota := read_quota(provider, profile)) is not None:
            readings[rotation.account_key(provider, profile)] = quota
    if readings:
        rotation.store_quota(rotation.ledger_path(), readings)
    return sorted(readings)


def describe(data: object) -> str:
    """Pretty JSON for an output panel."""
    return json.dumps(data, indent=2)


# -- setting up providers ----------------------------------------------------------------

# Where to get each CLI. Firstchair installs nothing itself.
INSTALL_HINTS = {
    "codex": "https://github.com/openai/codex",
    "claude": "https://docs.claude.com/en/docs/claude-code",
    "grok": "https://docs.x.ai/build/cli",
    "copilot": "https://github.com/github/copilot-cli",
    "agy": "https://antigravity.google",
}
TEST_PROMPT = "Reply with exactly FIRSTCHAIR_SETUP_OK and nothing else. Use no tools."
TEST_FAILURES = {
    "provider_exit": "the CLI stopped with an error; it may be signed out or out of usage or credits. "
                     "Open it directly to see its message",
    "provider_turn_failed": "the provider refused the turn; it may be out of usage or credits",
    "authorization_failed": "the sign-in was refused; press l to sign in again",
    "consent_required": "it stopped to ask for your consent (an account or terms question). Open it "
                        "in a terminal on this sign-in once and answer; Firstchair never answers for you",
    "rate_limited": "out of usage or credits; try again after its reset, or add credits",
    "provider_timeout": "no answer within 3 minutes",
    "unsupported_provider_version": "Firstchair does not support this version",
    "provider_unavailable": "the CLI could not be started",
}


@dataclass(frozen=True)
class SetupStatus:
    """One provider's setup: installed, a version Firstchair accepts, signed in, tested."""

    provider: str
    installed: bool = False
    version: str | None = None
    contract: str | None = None  # verified | compatible | an error code | None (not asked)
    signed_in: bool | None = None  # None: not checked yet
    test: str | None = None  # "ok", an error code, or None (not run)
    detail: str = ""

    @property
    def supported(self) -> bool:
        return self.contract in ("verified", "compatible")

    @property
    def next_step(self) -> str:
        """install, update, sign-in, check, test or ready."""
        if self.contract is None:
            return "check"
        if not self.installed:
            return "install"
        if not self.supported:
            return "update"
        if self.signed_in is None:
            return "check"
        if not self.signed_in:
            return "sign-in"
        return "ready" if self.test == "ok" else "test"


def check_setup(provider: str, previous: SetupStatus | None = None) -> SetupStatus:
    """Ask the CLI its version, then whether it is signed in. No prompt is sent.

    Being signed in is read from the CLI's own usage screen or status, the way
    ``firstchair auth usage --refresh`` reads it, which needs a working sign-in.
    """
    from ..live import readiness
    from ..quota import PROBE_COSTS_USAGE, read_quota

    if provider not in WORKER_PROVIDERS:
        raise ControlError(f"unknown provider {provider}")
    report = readiness(provider)
    installed = report.get("executable") is not None
    version = report.get("version") if isinstance(report.get("version"), str) else None
    contract = report.get("contract") if isinstance(report.get("contract"), str) else None
    test = previous.test if previous is not None and previous.version == version else None
    if not installed:
        return SetupStatus(provider, contract="missing",
                           detail=f"not on PATH · get it from {INSTALL_HINTS[provider]}")
    status = SetupStatus(provider, True, version, contract, None, test)
    if contract not in ("verified", "compatible"):
        return status
    if provider in PROBE_COSTS_USAGE:
        return SetupStatus(provider, True, version, contract, None, test,
                           "checking the sign-in here would send a prompt; run a test instead")
    signed_in = read_quota(provider, None) is not None
    return SetupStatus(provider, True, version, contract, signed_in, test if signed_in else None)


def login_argv(provider: str) -> list[str]:
    """The provider CLI's own sign-in for the default account.

    Setup checks that default account. ``firstchair auth login`` needs a
    profile name and exits before any sign-in.
    """
    if provider not in WORKER_PROVIDERS:
        raise ControlError(f"unknown provider {provider}")
    from ..accounts import LOGIN
    return list(LOGIN[provider])


def login_hint(provider: str) -> str:
    """What to tell the operator before Antigravity's own sign-in opens."""
    from ..accounts import LOGIN_HINTS
    return LOGIN_HINTS.get(provider, "")


def test_provider(provider: str) -> tuple[str, str]:
    """One tiny read-only prompt through the live adapter: ("ok" or an error code, detail)."""
    from ..live import LiveLimits, LiveProvider
    from ..provider import ProviderError

    if provider not in WORKER_PROVIDERS:
        raise ControlError(f"unknown provider {provider}")
    started = time.monotonic()
    try:
        reply = LiveProvider(provider, limits=LiveLimits(timeout=180.0)).ask(TEST_PROMPT)
    except ProviderError as error:
        code = str(error) or "provider_error"
        return code, TEST_FAILURES.get(code, f"the test prompt failed ({code})")
    elapsed = time.monotonic() - started
    if "FIRSTCHAIR_SETUP_OK" not in reply.text:
        return "unexpected_reply", f"answered in {elapsed:.0f}s, but not with the test word"
    tokens = ""
    if reply.usage.provenance == "measured" and reply.usage.input_tokens is not None:
        tokens = f" · {reply.usage.input_tokens + (reply.usage.output_tokens or 0):,} tokens"
    return "ok", f"answered in {elapsed:.0f}s{tokens}"


# -- the auto-switch engine ------------------------------------------------------------


def switch_view() -> dict[str, object]:
    """What the Switch screen shows. Reads the engine's files only; never probes a provider."""
    from .. import switcher

    try:
        directory = switcher.switch_dir()
    except (OSError, ValueError) as error:
        raise ControlError(f"cannot open the switch engine's folder: {error}") from None
    return {
        "state": switcher.read_state(directory),
        "settings": switcher.load_settings(directory),
        "pid": switcher.engine_pid(directory),
        "events": switcher.read_events(directory, limit=300),
    }


def switch_setting(key: str, value: object) -> dict[str, object]:
    from .. import switcher

    try:
        return switcher.save_settings({key: value})
    except (OSError, ValueError) as error:
        raise ControlError(str(error)) from None


def switch_engine(start: bool) -> int | None:
    """Start the engine in the background, or stop it. Returns the PID it acted on."""
    from .. import switcher

    try:
        return switcher.start_background() if start else switcher.stop_engine()
    except (OSError, ValueError) as error:
        raise ControlError(str(error)) from None


def switch_poke() -> None:
    from .. import switcher

    try:
        switcher.poke()
    except OSError as error:
        raise ControlError(str(error)) from None
