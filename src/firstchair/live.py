"""Read-only live adapters for Codex CLI, Claude Code, Grok Build, GitHub Copilot CLI and Antigravity CLI.

Each stage launches one bounded, non-interactive provider process. The
controller chooses the executable, flags, working directory, environment and
limits. Provider output is parsed fail-closed by a version-gated parser.
"""

import asyncio
import json
import os
import shutil
import subprocess
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic
from typing import BinaryIO
from typing import Any

from . import cswap
from .accounts import CREDENTIAL_OVERRIDES, HOME_VARIABLE, account_environment, profile_home
from .fallback import is_account_failure, is_transient
from .rotation import Rotation, account_key
from .agy_json import forget_agy_conversation, parse_agy_json
from .claude_json import parse_claude_stream_reply
from .codex_jsonl import parse_codex_jsonl
from .copilot_jsonl import forget_sessions as forget_copilot_sessions
from .copilot_jsonl import parse_copilot_jsonl
from .grok_jsonl import parse_grok_jsonl
from .provider import ProviderError, _subprocess_environment, run_bounded
from .redaction import _is_secret_name
from .usage import Reply, Usage
from .versions import SUPPORTED_CONTRACTS, check_version, read_version, support_note

PROVIDERS = ("codex", "claude", "grok", "copilot", "agy")
# Every stage name a run record may hold, across all run patterns.
STAGE_NAMES = (
    "plan", "review", "synthesize", "answer", "draft", "judge", "escalate",
    "critic-1", "critic-2", "critic-3", "revise",
)
# A read-only Grok turn. The delegate and conduct read workers use this same list.
GROK_READ_TOOLS = "read_file,list_dir,grep"
GROK_READ_DENY = ("mcp__*", "Edit", "Write", "Bash", "run_terminal_command", "WebFetch")
MAX_PROMPT_BYTES = 256 * 1024
# Names a signed-in CLI needs to find its own login, config and caches.
_LIVE_ENV_NAMES = frozenset({
    "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "TZ",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
})
_PARSERS: dict[str, Callable[..., Reply]] = {
    "codex": parse_codex_jsonl,
    "claude": parse_claude_stream_reply,
    "grok": parse_grok_jsonl,
    "copilot": parse_copilot_jsonl,
    "agy": parse_agy_json,
}


@dataclass(frozen=True)
class LiveLimits:
    timeout: float = 600.0
    output_bytes: int = 8 * 1024 * 1024
    input_bytes: int = MAX_PROMPT_BYTES

    def __post_init__(self) -> None:
        if not 0 < self.timeout <= 3600:
            raise ValueError("live stage timeout must be greater than 0 and at most 3600 seconds")
        if type(self.output_bytes) is not int or not 1024 <= self.output_bytes <= 64 * 1024 * 1024:
            raise ValueError("live output limit must be between 1024 and 67108864 bytes")
        if type(self.input_bytes) is not int or not 1 <= self.input_bytes <= MAX_PROMPT_BYTES:
            raise ValueError(f"live prompt limit must be between 1 and {MAX_PROMPT_BYTES} bytes")


def live_environment(provider: str, profile: str | None = None) -> dict[str, str]:
    """Allowlisted environment plus what the CLI needs to find its own login.

    API keys never pass through, so each CLI uses its native sign-in.
    """
    source = account_environment(provider, profile) if profile is not None else dict(os.environ)
    # Test-prefixed names pass for fake CLIs, but never a secret-looking one.
    environment = {
        name: value for name, value in _subprocess_environment().items()
        if not _is_secret_name(name)
    }
    own_home = (HOME_VARIABLE[provider],) if provider in HOME_VARIABLE else ()
    for name in (*_LIVE_ENV_NAMES, *own_home):
        if name in source and name not in CREDENTIAL_OVERRIDES:
            environment[name] = source[name]
    environment["NO_COLOR"] = "1"
    return environment


def find_executable(provider: str, env: dict[str, str]) -> str:
    """Resolve the CLI once to an absolute path, so probe and stages run the same file."""
    executable = shutil.which(provider, path=env.get("PATH"))
    if executable is None:
        raise ProviderError("provider_unavailable")
    return os.path.abspath(executable)


def provider_version(provider: str, env: dict[str, str] | None = None, executable: str | None = None) -> str:
    """Run `PROVIDER --version` with bounded output and deadline, and return X.Y.Z."""
    env = env if env is not None else live_environment(provider)
    executable = executable or find_executable(provider, env)
    argv = (executable, "--version") if provider != "grok" else (executable, "--no-auto-update", "--version")
    try:
        with TemporaryDirectory(prefix="firstchair-version-") as cwd:
            returncode, output = asyncio.run(_bounded(
                argv, subprocess.DEVNULL, 64 * 1024, cwd, env, 20, "provider_unavailable",
            ))
    except OSError:
        raise ProviderError("provider_unavailable") from None
    except ProviderError:
        raise ProviderError("provider_unavailable") from None
    if returncode:
        raise ProviderError("provider_unavailable")
    return read_version(provider, output.decode("utf-8", errors="replace"))


@dataclass(frozen=True)
class Probe:
    """One fresh version check of a provider CLI.

    Doctor, dry runs and the gate before a run all use ``probe``, so they
    cannot disagree about the same binary. Nothing is cached: a CLI that
    updates itself in place (Antigravity does) is judged as it is now.
    """

    executable: str | None
    version: str | None
    contract: str  # verified | compatible | missing | an error code

    @property
    def supported(self) -> bool:
        return self.contract in SUPPORTED_CONTRACTS


def probe(provider: str, env: dict[str, str]) -> Probe:
    """Run ``PROVIDER --version`` now and judge the answer against the gate."""
    try:
        executable = find_executable(provider, env)
    except ProviderError:
        return Probe(None, None, "missing")
    try:
        version = provider_version(provider, env, executable)
    except ProviderError as error:
        return Probe(executable, None, str(error))
    try:
        return Probe(executable, version, check_version(provider, version))
    except ProviderError as error:
        return Probe(executable, version, str(error))


def readiness(provider: str, profile: str | None = None) -> dict[str, object]:
    """Report executable, version and contract support without running a model."""
    found = probe(provider, live_environment(provider, profile))
    return {"executable": found.executable, "version": found.version, "contract": found.contract}


def build_command(provider: str, workspace: Path | None, prompt_file: Path) -> tuple[tuple[str, ...], bool]:
    """Return a read-only argv and whether the prompt goes to stdin."""
    argv: tuple[str, ...]
    if provider == "codex":
        argv = (
            "codex", "--ask-for-approval", "never", "exec", "--ephemeral",
            "--sandbox", "read-only", "--skip-git-repo-check", "--color", "never",
            # Drop user-configured MCP servers so tools cannot reach outside the sandbox.
            # Plugins bring their own MCP servers, which mcp_servers={} does not remove
            # (seen on 0.172.0 with a marketplace plugin), so plugins and apps are off too.
            "--config", "mcp_servers={}", "--config", "features.plugins=false",
            "--config", "features.apps=false", "--json",
        )
        return (*argv, "-"), True
    if provider == "claude":
        tools = "Read,Grep,Glob" if workspace is not None else ""
        argv = (
            # stream-json carries the same result envelope as json, plus the
            # rate_limit_event that reports the account's real usage.
            "claude", "-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
            "--setting-sources", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--tools", tools, "--permission-mode", "dontAsk",
        )
        return argv, True
    if provider == "grok":
        # Grok's read-only sandbox needs bubblewrap. Landlock `workspace` plus
        # deny-by-default permissions and an explicit read-only tool list
        # keeps writes and MCP calls out of reach.
        tools = GROK_READ_TOOLS if workspace is not None else ""
        argv = (
            "grok", "--no-auto-update", "--prompt-file", str(prompt_file),
            "--output-format", "streaming-json", "--no-subagents", "--disable-web-search",
            "--sandbox", "workspace", "--permission-mode", "dontAsk",
            "--tools", tools, *(flag for rule in GROK_READ_DENY for flag in ("--deny", rule)),
        )
        return argv, False
    if provider == "copilot":
        # Shell, writes, URLs and memory denied; deny rules win over any allow,
        # and a prompt-mode request no rule allows is denied. The prompt file is
        # the only path outside the workspace it may read.
        argv = (
            "copilot", "-p", f"Your full instructions are in the file {prompt_file}. Read that file first and follow it.",
            "--output-format", "json", "--no-auto-update", "--no-color", "--disable-builtin-mcps",
            "--no-ask-user", "--disallow-temp-dir", "--add-dir", str(prompt_file.parent),
            "--usage-output-file", str(prompt_file.parent / "usage.json"),
            "--deny-tool", "shell", "--deny-tool", "write", "--deny-tool", "url", "--deny-tool", "memory",
        )
        return argv, False
    if provider == "agy":
        # The prompt on stdin. Antigravity's own deny rules for this run override
        # the user's settings.json allow list.
        settings = '{"permissions":{"allow":[],"deny":["command(*)","write_file(/)","read_url(*)","execute_url(*)","mcp(*)"]}}'
        argv = ("agy", "--output-format", "json", "--disable-slash-commands", "--settings", settings)
        return argv, True
    raise ValueError(f"unknown live provider {provider}")


@dataclass
class LiveProvider:
    """Run one read-only provider turn per call under shared limits."""

    provider: str
    limits: LiveLimits = field(default_factory=LiveLimits)
    workspace: Path | None = None
    profile: str | None = None
    deadline: float | None = None
    version: str | None = None
    executable: str | None = None
    cswap_executable: str | None = None  # set by prepare() for a cswap-N profile
    probed: Probe | None = None  # the last version check prepare() ran

    def __post_init__(self) -> None:
        if self.provider not in PROVIDERS:
            raise ValueError(f"unknown live provider {self.provider}")
        if self.profile is not None and not cswap.is_cswap_profile(self.provider, self.profile):
            profile_home(self.provider, self.profile)  # Reject unknown or unsafe profiles early.
        if self.workspace is not None:
            self.workspace = self.workspace.resolve()
            if not self.workspace.is_dir():
                raise ValueError("workspace must be an existing directory")

    def prepare(self) -> str:
        """Check the installed version once before any stage runs."""
        if self.version is None:
            env = live_environment(self.provider, self.profile)
            self.probed = found = probe(self.provider, env)
            if found.contract == "missing":
                raise ProviderError("provider_unavailable")
            if not found.supported or found.executable is None or found.version is None:
                raise ProviderError(found.contract)
            executable, version = found.executable, found.version
            if cswap.is_cswap_profile(self.provider, self.profile):
                # Gate cswap as strictly as the provider: refuse before any stage.
                self.cswap_executable = cswap.require_cswap(env)
            self.executable, self.version = executable, version
        return self.version

    def not_ready(self, error: ProviderError) -> str:
        """Why the gate refused this seat, with the supported versions when that is the reason."""
        detail = ""
        if str(error) == "unsupported_provider_version":
            found = self.probed.version if self.probed is not None else None
            detail = f" ({support_note(self.provider, found)})"
        return f"{self.provider} is not ready: {error}{detail}. Run firstchair doctor"

    def ask(self, prompt: str) -> Reply:
        version = self.prepare()
        payload = prompt.encode("utf-8")
        if len(payload) > self.limits.input_bytes:
            raise ProviderError("input_limit")
        timeout = self.limits.timeout
        timeout_error = "provider_timeout"
        if self.deadline is not None:
            remaining = self.deadline - monotonic()
            if remaining <= 0:
                raise ProviderError("budget_exhausted")
            if remaining <= timeout:
                timeout, timeout_error = remaining, "budget_exhausted"
        env = live_environment(self.provider, self.profile)
        try:
            with TemporaryDirectory(prefix="firstchair-live-") as scratch:
                prompt_file = Path(scratch) / "prompt.txt"
                prompt_file.write_bytes(payload)
                argv, use_stdin = build_command(self.provider, self.workspace, prompt_file)
                argv = (self.executable or find_executable(self.provider, env), *argv[1:])
                if self.profile is not None and cswap.is_cswap_profile(self.provider, self.profile):
                    # Same claude arguments, launched on the cswap slot. A seat
                    # built with a known version skipped prepare(), so find cswap now.
                    launcher = self.cswap_executable or cswap.require_cswap(env)
                    argv = tuple(cswap.wrap_command(argv, self.profile, launcher))
                cwd = str(self.workspace) if self.workspace is not None else scratch
                with TemporaryFile() as request:
                    if use_stdin:
                        request.write(payload)
                        request.seek(0)
                    returncode, output = asyncio.run(_tracked(
                        _bounded(argv, request, self.limits.output_bytes, cwd, env, timeout, timeout_error)
                    ))
                if self.provider == "agy":
                    # Antigravity saves each headless run as a conversation; drop this one.
                    forget_agy_conversation(argv[0], env, output)
                if self.provider == "copilot" and self.workspace is None:
                    # The run's folder is this temporary one, so its saved session is ours.
                    forget_copilot_sessions(env, scratch, empty_only=False)
                if self.provider == "copilot":
                    # Token counts come from the usage file Copilot writes as it ends.
                    usage_path = Path(scratch) / "usage.json"
                    usage_file = usage_path.read_bytes()[:1024 * 1024] if usage_path.is_file() else None
                    return parse_copilot_jsonl(output, version=version, returncode=returncode, usage_file=usage_file)
        except OSError:
            raise ProviderError("provider_unavailable") from None
        return _PARSERS[self.provider](output, version=version, returncode=returncode)


# Asks in flight in this process, so a Ctrl-C in the main thread can stop the
# ones running in worker threads (parallel critics), which never see it.
_RUNNING: set[tuple[asyncio.AbstractEventLoop, asyncio.Task[Any]]] = set()
_RUNNING_LOCK = threading.Lock()


async def _tracked[T](work: Awaitable[T]) -> T:
    task = asyncio.current_task()
    assert task is not None
    entry = (asyncio.get_running_loop(), task)
    with _RUNNING_LOCK:
        _RUNNING.add(entry)
    try:
        return await work
    finally:
        with _RUNNING_LOCK:
            _RUNNING.discard(entry)


def cancel_running_asks() -> int:
    """Cancel every ask in flight. Each kills and reaps its process group. Returns how many."""
    with _RUNNING_LOCK:
        entries = list(_RUNNING)
    cancelled = 0
    for loop, task in entries:
        try:
            loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:  # Its loop closed after the snapshot: it already ended.
            continue
        cancelled += 1
    return cancelled


async def _bounded(
    argv: tuple[str, ...], request: BinaryIO | int, output_bytes: int, cwd: str,
    env: dict[str, str], timeout: float, timeout_error: str,
) -> tuple[int, bytes]:
    try:
        async with asyncio.timeout(timeout):
            return await run_bounded(argv, request, output_bytes, cwd=cwd, env=env)
    except TimeoutError:
        raise ProviderError(timeout_error) from None


PLAN_PROMPT = """You are the lead engineer in a multi-model review. Do not modify files.
Write a concise, concrete plan for the task below: the approach, the steps,
the files or areas likely involved, and how to verify the result.

Task:
{task}
"""

REVIEW_PROMPT = """You are an independent reviewer. Do not modify files.
Critically review the lead's plan for the task below. List concrete problems,
missing steps, risks and a better alternative where one exists. Be specific
and brief. If the plan is sound, say so and name the single most important
verification step.

Task:
{task}

Lead's plan:
{plan}
"""

SYNTHESIS_PROMPT = """You are the lead engineer. Do not modify files.
Produce the final answer for the task below. Incorporate the reviewer's
valid points, reject invalid ones with a short reason, and end with a
numbered list of next actions.

Task:
{task}

Your plan:
{plan}

Reviewer's feedback:
{review}
"""


@dataclass
class LiveSession:
    """Lead plans and synthesizes; the reviewer critiques the plan.

    A seat that is out of usage, unavailable, or timed out is skipped. The
    next named seat finishes that stage and the ones that follow. One
    remaining seat can do the whole run. A seat is one provider under one
    sign-in, so a second account of the same provider that the user named
    is a separate seat and can take over.
    """

    lead: LiveProvider
    reviewer: LiveProvider
    extras: tuple[LiveProvider, ...] = ()
    task: str = ""
    plan_text: str = ""
    stages: dict[str, dict[str, object]] = field(default_factory=dict)
    attempted: int = 0
    exhausted: list[dict[str, object]] = field(default_factory=list)
    rotation: Rotation | None = None
    selections: list[dict[str, object]] = field(default_factory=list)
    # Critics ask in parallel threads; this guards the shared bookkeeping.
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)

    def seats(self) -> list[LiveProvider]:
        chosen: list[LiveProvider] = []
        seen: set[tuple[str, str | None]] = set()
        for seat in (self.lead, self.reviewer, *self.extras):
            key = (seat.provider, seat.profile)
            if key not in seen:
                seen.add(key)
                chosen.append(seat)
        return chosen

    def restore(self, record: dict[str, object]) -> None:
        """Reload finished stages so a stopped run does not repeat them."""
        task = record.get("task")
        if not isinstance(task, str) or not task.strip():
            raise ValueError("run has no saved task")
        self.task = task
        self.stages = _saved_stages(record.get("stages"))
        plan = self.stages.get("plan")
        plan_text = plan.get("text") if isinstance(plan, dict) else None
        if isinstance(plan_text, str):
            self.plan_text = plan_text
        else:
            outputs = record.get("stage_outputs")
            saved = outputs.get("plan") if isinstance(outputs, dict) else None
            if isinstance(saved, str):
                self.plan_text = saved
            elif plan is not None:
                raise ValueError("invalid plan stage")
        self.exhausted = _saved_exhausted(record.get("exhausted", []))
        saved = record.get("selection", [])
        if not isinstance(saved, list) or not all(isinstance(item, dict) for item in saved):
            raise ValueError("invalid selection record")
        self.selections = list(saved)
        if "attempted" not in record:
            self.attempted = 0
        else:
            attempted = record["attempted"]
            if type(attempted) is not int or attempted < 0:
                raise ValueError("invalid attempt count")
            self.attempted = attempted

    def spent(self) -> set[tuple[object, object]]:
        """Seats retired for this run, as (provider, profile)."""
        return {(item.get("provider"), item.get("profile")) for item in self.exhausted}

    def roster(self) -> list[dict[str, object]]:
        """Each seat with the roles it holds, so a resume keeps the same roles."""
        entries: list[dict[str, object]] = []
        for seat in self.seats():
            key = (seat.provider, seat.profile)
            roles = [
                role for role, holder in (("lead", self.lead), ("reviewer", self.reviewer))
                if (holder.provider, holder.profile) == key
            ]
            entries.append({"provider": seat.provider, "profile": seat.profile, "roles": roles})
        return entries

    def _available(self, preferred: LiveProvider, avoid: str | None = None) -> list[LiveProvider]:
        """Seats not retired yet: the preferred one first, seats of `avoid`'s provider last."""
        spent = self.spent()
        available = [seat for seat in self.seats() if (seat.provider, seat.profile) not in spent]
        key = (preferred.provider, preferred.profile)
        first = [seat for seat in available if (seat.provider, seat.profile) == key]
        rest = [seat for seat in available if (seat.provider, seat.profile) != key]
        return first + [seat for seat in rest if seat.provider != avoid] + [
            seat for seat in rest if seat.provider == avoid
        ]

    def _ask(self, stage: str, prompt: str, preferred: LiveProvider, avoid: str | None = None) -> str:
        with self._lock:
            seats = self._available(preferred, avoid)
            candidates: list[dict[str, object]] | None = None
            if self.rotation is not None and seats:
                seats, candidates = self.rotation.choose(seats, preferred)
            if not seats:
                code = self.exhausted[-1].get("error") if self.exhausted else (
                    "rate_limited" if candidates else "provider_unavailable"
                )
                raise ProviderError(str(code))
            selection: dict[str, object] | None = None
            if candidates is not None:
                # Why this account: every candidate's standing when the stage began.
                selection = {
                    "stage": stage,
                    "account": account_key(seats[0].provider, seats[0].profile),
                    "candidates": candidates,
                }
                self.selections.append(selection)
        error: ProviderError | None = None
        # After a sign-in failure only that provider's other accounts may answer.
        only_provider: str | None = None
        for seat in seats:
            if only_provider is not None and seat.provider != only_provider:
                continue
            with self._lock:
                self.attempted += 1
            started, clock = datetime.now(UTC), monotonic()
            try:
                reply = seat.ask(prompt)
            except ProviderError as caught:
                code = str(caught)
                with self._lock:
                    if self.rotation is not None:
                        self.rotation.observe(seat, None, code)
                    account_failure = is_account_failure(code)
                    if not account_failure and not is_transient(code):
                        raise
                    # Every account tried is on the record, with its error.
                    self.exhausted.append({
                        "provider": seat.provider,
                        "profile": seat.profile,
                        "error": code,
                        "stage": stage,
                    })
                if account_failure:
                    only_provider = seat.provider
                error = caught
                continue
            with self._lock:
                if self.rotation is not None:
                    self.rotation.observe(seat, reply.usage, None, reply.quota)
                    if selection is not None:
                        selection["account"] = account_key(seat.provider, seat.profile)
                return self._record(stage, seat, reply, started, monotonic() - clock)
        if error is None:
            raise ProviderError("provider_unavailable")
        raise error

    def _record(
        self, stage: str, provider: LiveProvider, reply: Reply,
        started: datetime | None = None, seconds: float | None = None,
    ) -> str:
        entry: dict[str, object] = {
            "profile": provider.profile,
            "provider": provider.provider,
            "version": provider.version,
            "text": reply.text,
            "usage": reply.usage.as_record(),
            "model": reply.model,
        }
        if started is not None and seconds is not None:
            entry["started_at"] = started.isoformat(timespec="seconds")
            entry["seconds"] = round(seconds, 3)
        self.stages[stage] = entry
        return reply.text

    def plan(self, task: str) -> str:
        self.task = task
        self.plan_text = self._ask("plan", PLAN_PROMPT.format(task=task), self.lead)
        return self.plan_text

    def review(self, plan: str) -> str:
        prompt = REVIEW_PROMPT.format(task=self.task, plan=plan)
        return self._ask("review", prompt, self.reviewer)

    def synthesize(self, review: str) -> str:
        prompt = SYNTHESIS_PROMPT.format(task=self.task, plan=self.plan_text, review=review)
        return self._ask("synthesize", prompt, self.lead)

    def details(self) -> dict[str, object]:
        rotating: dict[str, object] = {}
        if self.rotation is not None:
            rotating = {"rotation": self.rotation.policy.as_record(), "selection": self.selections}
        return {
            **rotating,
            "stages": self.stages,
            "usage": total_usage(self.stages, self.attempted),
            "roster": self.roster(),
            "exhausted": self.exhausted,
            "attempted": self.attempted,
            "task": self.task,
            "workspace": str(self.lead.workspace) if self.lead.workspace is not None else None,
        }


def _saved_stages(stages: object) -> dict[str, dict[str, object]]:
    """Keep finished live stages only when each one has text and usage."""
    if stages is None:
        return {}
    if not isinstance(stages, dict):
        raise ValueError("invalid stage record")
    cleaned: dict[str, dict[str, object]] = {}
    for name in STAGE_NAMES:
        if name not in stages:
            continue
        stage = stages[name]
        if not isinstance(stage, dict) or not isinstance(stage.get("text"), str):
            raise ValueError("invalid stage record")
        usage = stage.get("usage")
        if not isinstance(usage, dict) or usage.get("provenance") not in {"measured", "unknown", "partial"}:
            raise ValueError("invalid stage record")
        for key in ("input_tokens", "output_tokens"):
            if key not in usage or not (usage[key] is None or type(usage[key]) is int):
                raise ValueError("invalid stage record")
        if usage["provenance"] == "measured" and (
            usage["input_tokens"] is None or usage["output_tokens"] is None
        ):
            raise ValueError("invalid stage record")
        cleaned[name] = dict(stage)
    return cleaned


def _saved_exhausted(exhausted: object) -> list[dict[str, object]]:
    """Reject an entry that would not match a seat and would let that seat run again."""
    if not isinstance(exhausted, list):
        raise ValueError("invalid exhausted provider list")
    cleaned: list[dict[str, object]] = []
    for item in exhausted:
        if not isinstance(item, dict):
            raise ValueError("invalid exhausted provider list")
        provider = item.get("provider")
        profile = item.get("profile")
        error = item.get("error")
        if (
            provider not in PROVIDERS
            or (profile is not None and not isinstance(profile, str))
            or not isinstance(error, str)
            or not error
        ):
            raise ValueError("invalid exhausted provider list")
        cleaned.append(dict(item))
    return cleaned


def stage_calls(stage: dict[str, object]) -> int:
    """Model calls a stage's usage covers: 1, or more when the stage asked again (a judge retry)."""
    calls = stage.get("calls", 1)
    return calls if type(calls) is int and calls >= 1 else 1


def merge_usage(first: dict[str, Any], second: dict[str, Any]) -> dict[str, object]:
    """The usage of two calls in one stage. Measured only when both were measured."""
    known = [usage for usage in (first, second) if usage.get("provenance") in {"measured", "partial"}]
    if not known:
        return Usage().as_record()

    def add(key: str) -> int | None:
        values = [value for usage in known if isinstance(value := usage.get(key), int) and type(value) is int]
        return sum(values) if values else None

    both = all(usage.get("provenance") == "measured" for usage in (first, second))
    return {
        "provenance": "measured" if both else "partial",
        "input_tokens": add("input_tokens"),
        "output_tokens": add("output_tokens"),
    }


def total_usage(stages: dict[str, dict[str, object]], attempted: int | None = None) -> dict[str, object]:
    """Sum measured counts. Mark the total partial when any attempted call lacks counts."""
    entries: list[tuple[dict[str, Any], int]] = [
        (stage["usage"], stage_calls(stage)) for stage in stages.values()  # type: ignore[misc]
    ]
    measured = [(usage, calls) for usage, calls in entries if usage["provenance"] == "measured"]
    if not measured:
        return Usage().as_record()
    measured_calls = sum(calls for _, calls in measured)
    all_calls = sum(calls for _, calls in entries)
    return {
        "provenance": "measured" if measured_calls == max(all_calls, attempted or 0) else "partial",
        "input_tokens": sum(usage["input_tokens"] for usage, _ in measured),
        "output_tokens": sum(usage["output_tokens"] for usage, _ in measured),
    }


def describe(providers: dict[str, LiveProvider]) -> dict[str, object]:
    """Dry-run view of the live roles."""
    return {
        role: {
            "provider": provider.provider,
            "workspace": str(provider.workspace) if provider.workspace else "temporary",
            "profile": provider.profile,
            **{
                key: value for key, value in readiness(provider.provider, provider.profile).items()
                if key != "executable"
            },
        }
        for role, provider in providers.items()
    }


def dumps(value: object) -> str:
    return json.dumps(value, indent=2)
