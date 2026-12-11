"""Read an account's real remaining usage from the provider's own CLI.

Firstchair asks the signed-in CLI and never opens a credential file itself.

- Codex CLI: ``codex app-server`` answers the JSON-RPC request
  ``account/rateLimits/read`` with the percent used and the reset time of
  each usage window. Checked against codex-cli 0.171.0 and its generated
  schema (``codex app-server generate-json-schema``). No prompt is sent.
- Claude Code: a print-mode call with ``--output-format stream-json`` emits
  a ``rate_limit_event`` whose ``unifiedWindows`` hold the utilization and
  reset time of the five-hour and seven-day windows. Checked against Claude
  Code 2.1.330. Claude Code has no usage command, so this reader sends one
  short fixed prompt with no tools. That prompt uses a little of the account.
- Grok Build 1.0.77: ``grok usage --json`` refuses to show plan usage
  outside an interactive session, even with a leader running. The reader
  starts Grok's own interactive session in a private pseudo-terminal, types
  ``/usage``, reads the "Usage limit" panel (for example "Weekly limit
  (SuperGrok) ... 100% ... Resets: November 30, 18:38") and quits. No prompt
  is sent and no model runs, but the session takes several seconds to start,
  so readings are kept as long as Claude's. POSIX only.

A reader that fails for any reason reports nothing. Callers then fall back
to what Firstchair counted itself.
"""

from __future__ import annotations

import json
import math
import os
import re
import selectors
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass

from .provider import ProviderError
from .versions import check_version

_READ_LIMIT = 1024 * 1024
READERS = ("codex", "claude", "grok", "copilot", "agy")
# Reading these spends a little of the account, so they are refreshed less often. Claude Code
# only on platforms without pseudo-terminals, where the prompt reader is the fallback.
PROBE_COSTS_USAGE = () if os.name == "posix" else ("claude",)
# Reading these is free but slow (a whole interactive session), so they are refreshed less often too.
SLOW_READERS = ("grok", "claude", "copilot", "agy")
_CLAUDE_WINDOW_MINUTES = {"five_hour": 300, "seven_day": 7 * 1440}
_CLAUDE_PROBE = (
    "-p", "Reply with exactly FIRSTCHAIR_USAGE_OK. Do not use any tools.",
    "--tools", "", "--setting-sources", "", "--no-session-persistence",
    "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
    "--output-format", "stream-json", "--verbose",
)


@dataclass(frozen=True)
class Window:
    used_percent: int
    minutes: int | None
    resets_at: int | None
    pool: str | None = None


@dataclass(frozen=True)
class Quota:
    """One reading. ``allowed`` is the provider's own verdict when it gives one."""

    windows: tuple[Window, ...]
    allowed: bool | None
    observed_at: float

    def as_record(self) -> dict[str, object]:
        return {
            "windows": [
                [w.used_percent, w.minutes, w.resets_at, w.pool]
                if w.pool is not None
                else [w.used_percent, w.minutes, w.resets_at]
                for w in self.windows
            ],
            "allowed": self.allowed,
            "observed_at": self.observed_at,
        }


def _whole(value: object, *, optional: bool) -> int | None:
    if value is None and optional:
        return None
    if type(value) is not int or not 0 <= value < 1 << 53:
        raise ValueError("invalid quota")
    return value


def read_record(saved: object) -> Quota:
    """Rebuild a saved reading. Anything unexpected is refused."""
    if not isinstance(saved, dict) or set(saved) != {"windows", "allowed", "observed_at"}:
        raise ValueError("invalid quota")
    windows, allowed, observed = saved["windows"], saved["allowed"], saved["observed_at"]
    if not isinstance(windows, list) or len(windows) > 16 or not (allowed is None or type(allowed) is bool):
        raise ValueError("invalid quota")
    if type(observed) not in (int, float) or not math.isfinite(observed):
        raise ValueError("invalid quota")
    parsed = []
    for item in windows:
        if not isinstance(item, list) or len(item) not in (3, 4):
            raise ValueError("invalid quota")
        pool = item[3] if len(item) == 4 else None
        if pool is not None and (not isinstance(pool, str) or not pool or len(pool) > 32):
            raise ValueError("invalid quota")
        parsed.append(Window(
            _whole(item[0], optional=False) or 0, _whole(item[1], optional=True), _whole(item[2], optional=True),
            pool,
        ))
    return Quota(tuple(parsed), allowed, float(observed))


def parse_codex_rate_limits(result: object, now: float) -> Quota:
    """Read the reply to ``account/rateLimits/read``. The account ID is not kept."""
    if not isinstance(result, dict) or not isinstance(result.get("rateLimits"), dict):
        raise ValueError("invalid quota")
    allowed = result.get("ordinaryUsageAllowed")
    if not (allowed is None or type(allowed) is bool):
        raise ValueError("invalid quota")
    windows = []
    for name in ("primary", "secondary"):
        window = result["rateLimits"].get(name)
        if window is None:
            continue
        if not isinstance(window, dict):
            raise ValueError("invalid quota")
        windows.append(Window(
            _whole(window.get("usedPercent"), optional=False) or 0,
            _whole(window.get("windowDurationMins"), optional=True),
            _whole(window.get("resetsAt"), optional=True),
        ))
    if not windows and allowed is None:
        raise ValueError("invalid quota")
    return Quota(tuple(windows), allowed, now)


class QuotaProblem(ValueError):
    """A quota read failure with a short reason code for PROBLEMS."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


def _rpc(argv: list[str], env: dict[str, str], requests: list[dict[str, object]], answer_id: int, timeout: float) -> object:
    """Send newline-delimited JSON-RPC and return the result for ``answer_id``."""
    process = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=env, start_new_session=os.name == "posix",
    )
    try:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write("".join(json.dumps(item) + "\n" for item in requests).encode())
        process.stdin.flush()
        deadline = time.monotonic() + timeout
        buffer = b""
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline and len(buffer) <= _READ_LIMIT:
                if not selector.select(max(0.0, min(0.5, deadline - time.monotonic()))):
                    if process.poll() is not None:
                        break
                    continue
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                buffer += chunk
                *lines, buffer = buffer.split(b"\n")
                for line in lines:
                    try:
                        message = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(message, dict) and message.get("id") == answer_id:
                        if "result" not in message:
                            err = message.get("error")
                            detail = str(err.get("message") or "") if isinstance(err, dict) else ""
                            lower = detail.lower()
                            if any(
                                token in lower
                                for token in (
                                    "401 unauthorized",
                                    "token has expired",
                                    "invalid_token",
                                    "please sign in",
                                    "not logged in",
                                    "authentication expired",
                                )
                            ):
                                raise QuotaProblem("auth_expired", "sign-in expired; run firstchair auth login")
                            raise ValueError("invalid quota")
                        return message["result"]
        raise ValueError("invalid quota")
    finally:
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except (ProcessLookupError, PermissionError):
            pass
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        process.wait()


_CODEX_HELLO = (
    {"id": 1, "method": "initialize",
     "params": {"clientInfo": {"name": "firstchair", "title": "Firstchair", "version": "0"}}},
    {"method": "initialized"},
)


def codex_default_model(
    executable: str, env: dict[str, str], cwd: str | None = None, *, timeout: float = 5.0,
) -> str | None:
    """The model Codex picks when none is requested. No prompt is sent.

    ``config/read`` gives the configured ``model`` for this home and folder.
    Without one, ``model/list`` marks a single default. Codex 0.172.0's
    ``exec`` header named that same default. Anything else reads as unknown.
    """
    from .claude_json import MODEL_NAME

    try:
        params = {"cwd": cwd} if cwd else {}
        config = _rpc(
            [executable, "app-server"], env,
            [*_CODEX_HELLO, {"id": 2, "method": "config/read", "params": params}], 2, timeout,
        )
        settings = config.get("config") if isinstance(config, dict) else None
        model = settings.get("model") if isinstance(settings, dict) else None
        if model is not None:
            return model if isinstance(model, str) and MODEL_NAME.fullmatch(model) else None
        listed = _rpc(
            [executable, "app-server"], env,
            [*_CODEX_HELLO, {"id": 2, "method": "model/list", "params": {}}], 2, timeout,
        )
        data = listed.get("data") if isinstance(listed, dict) else None
        if not isinstance(data, list):
            return None
        defaults = [item.get("id") for item in data if isinstance(item, dict) and item.get("isDefault") is True]
        if len(defaults) == 1 and isinstance(defaults[0], str) and MODEL_NAME.fullmatch(defaults[0]):
            return defaults[0]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def read_codex_quota(executable: str, env: dict[str, str], *, timeout: float = 15.0) -> Quota:
    result = _rpc(
        [executable, "app-server"], env,
        [
            {"id": 1, "method": "initialize",
             "params": {"clientInfo": {"name": "firstchair", "title": "Firstchair", "version": "0"}}},
            {"method": "initialized"},
            {"id": 2, "method": "account/rateLimits/read"},
        ],
        2, timeout,
    )
    return parse_codex_rate_limits(result, time.time())


def parse_claude_stream(output: bytes, now: float) -> Quota:
    """Read the last ``rate_limit_event`` of a stream-json run."""
    info: dict[str, object] | None = None
    refused = False
    for line in output.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        if message.get("type") == "rate_limit_event" and isinstance(message.get("rate_limit_info"), dict):
            info = message["rate_limit_info"]
        elif message.get("type") == "result" and message.get("api_error_status") == 429:
            refused = True
    if info is None:
        if refused:
            return Quota((), False, now)
        raise ValueError("invalid quota")
    windows = []
    unified = info.get("unifiedWindows")
    if unified is not None and not isinstance(unified, dict):
        raise ValueError("invalid quota")
    for name, window in sorted((unified or {}).items()):
        if not isinstance(window, dict):
            raise ValueError("invalid quota")
        used = window.get("utilization")
        if type(used) not in (int, float) or not math.isfinite(used) or not 0 <= used <= 100:
            raise ValueError("invalid quota")
        windows.append(Window(
            min(100, round(used * 100)), _CLAUDE_WINDOW_MINUTES.get(name),
            _whole(window.get("resetsAt"), optional=True),
        ))
    status = info.get("status")
    if not isinstance(status, str):
        raise ValueError("invalid quota")
    if status == "rejected" and not windows:
        # No window detail: keep the reset time the event itself carries.
        windows.append(Window(100, None, _whole(info.get("resetsAt"), optional=True)))
    return Quota(tuple(windows), False if refused or status == "rejected" else True, now)


def read_claude_quota(executable: str, env: dict[str, str], *, timeout: float = 60.0) -> Quota:
    with tempfile.TemporaryDirectory(prefix="firstchair-quota-") as scratch:
        process = subprocess.Popen(
            [executable, *_CLAUDE_PROBE], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=env, cwd=scratch, start_new_session=os.name == "posix",
        )
        try:
            output, _ = process.communicate(timeout=timeout)
        finally:
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except (ProcessLookupError, PermissionError):
                pass
            process.wait()
    if len(output) > _READ_LIMIT:
        raise ValueError("invalid quota")
    return parse_claude_stream(output, time.time())


# -- Grok Build: the /usage panel of an interactive session -------------------------

# The panel: "Weekly limit (SuperGrok)" ... "100%" ... "Resets: November 30, 18:38"
# --minimal prints it inline: "Weekly limit: 100%" / "Next reset: November 30, 18:38"
_GROK_WINDOW = re.compile(
    r"(?P<label>Weekly|Daily|Monthly|Hourly|(?P<hours>\d{1,3})[- ]hour)\s+limit"
    r"(?:\s*\((?P<plan>[^)\n]{1,40})\))?"
    r"(?P<between>.{0,600}?)(?P<pct>\d{1,3}(?:\.\d+)?)\s*%"
    r"(?:.{0,300}?(?:Resets|Next reset):\s*(?P<reset>[A-Z][a-z]{2,8}\s+\d{1,2}(?:,\s*\d{4})?,\s*\d{1,2}:\d{2}))?",
    re.DOTALL | re.IGNORECASE,
)
_GROK_MINUTES = {"weekly": 7 * 1440, "daily": 1440, "monthly": 30 * 1440, "hourly": 60}
_GROK_METER = re.compile(r"\d+(?:\.\d+)?[KM]? / \d+(?:\.\d+)?[KM]")
_GROK_ARGS = ("--no-auto-update", "--no-alt-screen", "--minimal", "--disable-web-search", "--no-subagents")
# Grok Build 1.0.77 asks whether to trust a folder it hasn't seen, so the reader
# runs in one fixed empty folder, trusted the first time, instead of a new
# temporary folder that would ask (and be remembered) on every read.
GROK_PROBE_FOLDER = "grok-usage-probe"
_GROK_TRUST = "Do you trust the contents of this directory"
_GROK_UPGRADE = ("unlock all features with supergrok", "upgrade to supergrok")


def _grok_reset(text: str, now: float) -> int | None:
    """``November 30, 18:38`` in local time, as Unix seconds. The panel often leaves out the year.

    Without one, the reset is the first such moment from two days ago on: a
    January reset read in December is next year's.
    """
    from datetime import datetime

    cleaned = re.sub(r"\s+", " ", text.strip())
    this_year = datetime.fromtimestamp(now).year
    for layout in ("%B %d, %Y, %H:%M", "%b %d, %Y, %H:%M"):
        try:
            return int(datetime.strptime(cleaned, layout).timestamp())
        except ValueError:
            pass
    for layout in ("%Y %B %d, %H:%M", "%Y %b %d, %H:%M"):
        for year in (this_year, this_year + 1):
            try:
                moment = datetime.strptime(f"{year} {cleaned}", layout)
            except ValueError:
                continue  # Not this layout, or 29 February in a year without one.
            if moment.timestamp() >= now - 2 * 86400:
                return int(moment.timestamp())
    return None


def parse_grok_usage(screen: str, now: float) -> Quota:
    """Read the "Usage limit" panel of Grok's /usage. Anything else is refused."""
    windows = []
    for match in _GROK_WINDOW.finditer(screen):
        if "limit" in match.group("between").lower():
            continue  # The percentage belongs to a later window.
        pct = float(match.group("pct"))
        if not 0 <= pct <= 100:
            raise ValueError("invalid quota")
        label = match.group("label").lower()
        minutes = int(match.group("hours")) * 60 if match.group("hours") else _GROK_MINUTES[label]
        reset = _grok_reset(match.group("reset"), now) if match.group("reset") else None
        window = Window(min(100, round(pct)), minutes, reset)
        if window not in windows:
            windows.append(window)
    if not windows:
        lower = screen.lower()
        if any(phrase in lower for phrase in _GROK_UPGRADE):
            raise QuotaProblem("no_usage_panel", "Grok /usage shows an upgrade prompt instead of usage limits")
        raise ValueError("invalid quota")
    return Quota(tuple(windows), None, now)


def _forget_grok_session(env: dict[str, str], folder: str) -> None:
    """Remove the empty session Grok filed for the reader's own temporary folder.

    Grok keeps sessions under ``$GROK_HOME/sessions/<working folder, URL-encoded>``.
    Only the folder named after this reader's private temporary directory is
    removed, and only when it sits directly in that sessions directory.
    """
    import shutil
    from pathlib import Path
    from urllib.parse import quote

    home = Path(env.get("GROK_HOME") or Path(env.get("HOME", str(Path.home()))) / ".grok")
    sessions = home / "sessions"
    if not (Path(folder).name.startswith("firstchair-tty-") or Path(folder).name == GROK_PROBE_FOLDER):
        return
    # Grok files the session under the folder's real path: on macOS the temporary
    # /var/folders/... is /private/var/folders/..., so try both spellings.
    for spelling in {folder, os.path.realpath(folder)}:
        target = sessions / quote(spelling, safe="")
        if target.parent == sessions and target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, ignore_errors=True)


def read_grok_quota(executable: str, env: dict[str, str], *, timeout: float = 45.0) -> Quota:
    """Open Grok's interactive session in a pseudo-terminal, ask /usage, and close it."""
    from .tty_probe import ConsentRequired, ProbeError, ask

    try:
        screen = ask(
            (executable, *_GROK_ARGS), env, "/usage",
            # The status bar ("· /help", "1.3K / 256K") is drawn once the session is up.
            ready=lambda text: "❯" in text and ("/help" in text or bool(_GROK_METER.search(text))),
            answered=lambda text: (
                "Resets:" in text
                or "Next reset:" in text
                or any(phrase in text.lower() for phrase in _GROK_UPGRADE)
            ),
            timeout=timeout,
            cwd=probe_folder(GROK_PROBE_FOLDER),
            respond=((_GROK_TRUST, (b"y",)),),
            after=lambda folder: _forget_grok_session(env, folder),
        )
    except ConsentRequired:
        raise
    except ProbeError:
        raise ValueError("invalid quota") from None
    return parse_grok_usage(screen, time.time())


# -- Claude Code: the Usage tab of its own /usage, no prompt sent ----------------------

# "Current session ██ 12% used Resets 8:50pm (America/New_York)"
# "Current week (all models) █ 2% used Resets Dec 5, 7pm (America/New_York)"
_CLAUDE_TUI_WINDOW = re.compile(
    r"Current\s+(?P<kind>session|week\s*\((?P<scope>[^)]{1,40})\))"
    r"(?P<between>.{0,200}?)(?P<pct>\d{1,3})%\s*used"
    r"(?:\s*Resets?\s*(?P<reset>[A-Za-z]{3,9}\s+\d{1,2},\s*\d{1,2}(?::\d{2})?\s*[ap]m|\d{1,2}(?::\d{2})?\s*[ap]m)"
    r"\s*\((?P<zone>[A-Za-z_]+(?:/[A-Za-z_+-]+)*)\))?",
    re.DOTALL | re.IGNORECASE,
)
CLAUDE_PROBE_FOLDER = "claude-usage-probe"  # Under $XDG_STATE_HOME/firstchair: one trusted, empty folder.
_CLAUDE_TUI_ARGS = ("--setting-sources", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}')


def _claude_reset(text: str, zone: str | None, now: float) -> int | None:
    """``8:50pm`` (the next such time) or ``Dec 5, 7pm`` (the next such date), in ``zone``."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        tz = ZoneInfo(zone) if zone else None
    except (ZoneInfoNotFoundError, ValueError):
        return None
    current = datetime.fromtimestamp(now, tz)
    cleaned = re.sub(r"\s+", " ", text.strip()).lower().replace(" am", "am").replace(" pm", "pm")
    clock = cleaned.rsplit(" ", 1)[-1] if "," in cleaned else cleaned
    try:
        moment = datetime.strptime(clock, "%I:%M%p" if ":" in clock else "%I%p")
    except ValueError:
        return None
    if "," in cleaned:
        day_text = cleaned.split(",", 1)[0]
        for year in (current.year, current.year + 1):
            try:
                day = datetime.strptime(f"{year} {day_text}", "%Y %b %d")
            except ValueError:
                continue
            candidate = day.replace(hour=moment.hour, minute=moment.minute, tzinfo=tz)
            if candidate >= current - timedelta(days=2):
                return int(candidate.timestamp())
        return None
    candidate = current.replace(hour=moment.hour, minute=moment.minute, second=0, microsecond=0)
    if candidate < current - timedelta(minutes=1):
        candidate += timedelta(days=1)
    return int(candidate.timestamp())


def parse_claude_usage(screen: str, now: float) -> Quota:
    """Read the session and all-models weekly windows from Claude Code's /usage.

    Per-model weekly windows ("Current week (Opus)") are left out, as the
    stream-json reader leaves them out: one model's limit does not stop the account.
    """
    windows: dict[int, Window] = {}
    for match in _CLAUDE_TUI_WINDOW.finditer(screen):
        if "current" in match.group("between").lower():
            continue  # The percentage belongs to a later window.
        scope = (match.group("scope") or "").strip().lower()
        if match.group("kind").lower() != "session" and scope != "all models":
            continue
        pct = int(match.group("pct"))
        if pct > 100:
            raise ValueError("invalid quota")
        minutes = 300 if match.group("kind").lower() == "session" else 7 * 1440
        reset = _claude_reset(match.group("reset"), match.group("zone"), now) if match.group("reset") else None
        windows[minutes] = Window(pct, minutes, reset)  # A redraw replaces an earlier frame.
    if not windows:
        raise ValueError("invalid quota")
    return Quota(tuple(windows[m] for m in sorted(windows)), None, now)


def claude_probe_folder() -> str:
    """The one empty, private folder the Claude probe runs in, so it is trusted once."""
    from .accounts import private_directory, profile_root

    folder = profile_root().parent / CLAUDE_PROBE_FOLDER
    private_directory(folder.parent, create=True)
    private_directory(folder, create=True)
    if any(folder.iterdir()):
        raise ValueError("the Claude usage probe folder must stay empty")
    return str(folder)


def read_claude_tui_quota(executable: str, env: dict[str, str], *, timeout: float = 45.0) -> Quota:
    """Open Claude Code's session in a pseudo-terminal, ask /usage, and close it. No prompt is sent.

    Settings, hooks, plugins and MCP servers are switched off for the probe
    (``--setting-sources ""``, an empty strict MCP config). It runs in one fixed
    empty folder, and accepts the trust prompt for that folder the first time.
    """
    from .tty_probe import ConsentRequired, ProbeError, ask

    def answered(text: str) -> bool:
        try:
            return len(parse_claude_usage(text, time.time()).windows) >= 2
        except ValueError:
            return False

    try:
        screen = ask(
            (executable, *_CLAUDE_TUI_ARGS), env, "/usage",
            ready=lambda text: "Claude Code v" in text and "/effort" in text,
            answered=answered,
            timeout=timeout,
            cwd=claude_probe_folder(),
            respond=(("trust this folder", (b"\x1b[B", b"\r")),),
        )
    except ConsentRequired:
        raise
    except ProbeError:
        raise ValueError("invalid quota") from None
    return parse_claude_usage(screen, time.time())


# -- GitHub Copilot CLI: the "Active account/provider usage" rows of /usage --------------

# "Plan ■■■■ 0% used • resets in 30 days 0 / 1,500 AIC", and "Session" and "Weekly"
# rows with the same shape on plans that have rate limits.
_COPILOT_ROW = re.compile(
    r"\b(?P<label>Plan|Session|Weekly)\b(?P<between>[^%\n]{0,160}?)(?P<pct>\d{1,3}(?:\.\d+)?)%\s*used"
    r"(?:\s*[•·]\s*resets\s+in\s+(?P<count>\d{1,4})\s*(?P<unit>minute|hour|day|week|month)s?)?",
    re.IGNORECASE,
)
_UNIT_SECONDS = {"minute": 60, "hour": 3600, "day": 86400, "week": 7 * 86400, "month": 30 * 86400}
# The plan budget is monthly and the weekly limit is a week. Copilot does not say
# how long its session window is, so that stays unknown.
_COPILOT_MINUTES = {"plan": 30 * 1440, "weekly": 7 * 1440, "session": None}
_COPILOT_TUI_ARGS = ("--no-auto-update", "--no-color", "--disable-builtin-mcps")
COPILOT_PROBE_FOLDER = "copilot-usage-probe"


def parse_copilot_usage(screen: str, now: float) -> Quota:
    """Read the Plan, Session and Weekly rows of Copilot's /usage. Anything else is refused."""
    windows: dict[str, Window] = {}
    for match in _COPILOT_ROW.finditer(screen):
        pct = float(match.group("pct"))
        if not 0 <= pct <= 100:
            raise ValueError("invalid quota")
        label = match.group("label").lower()
        reset = None
        if match.group("count"):
            reset = int(now + int(match.group("count")) * _UNIT_SECONDS[match.group("unit").lower()])
        windows[label] = Window(min(100, round(pct)), _COPILOT_MINUTES[label], reset)  # A redraw wins.
    if not windows:
        raise ValueError("invalid quota")
    return Quota(tuple(windows[label] for label in ("session", "weekly", "plan") if label in windows), None, now)


# -- Antigravity CLI: the "Models & Quota" panel of /usage ---------------------------------

# "GEMINI MODELS  Models within this group: Gemini 4 Neon, ..."
# "  Weekly Limit Remaining [███] 84.11%  Refreshes in 6d 20h 9m"
# "  Five Hour Limit Remaining [███] 39.14%  Refreshes in 1h 9m"
# "CLAUDE AND GPT MODELS  Models within this group: Claude Opus 5.5, Claude Sonnet 5.5"
_AGY_GROUP_HEADER = re.compile(
    r"(?P<group>[A-Z][A-Z0-9 .-]{0,40}?)\s+MODELS\s+Models within this group:\s*(?P<models>[^\n]{1,300})",
)
_AGY_LIMIT = re.compile(
    r"(?P<kind>Weekly|Five\s+Hour|5[- ]?Hour|Daily|Hourly)\s+Limit\s+Remaining"
    r"(?P<bar>.{0,300}?)(?P<pct>\d{1,3}(?:\.\d+)?)%"
    r"(?:.{0,120}?Refreshes\s+in\s+(?P<refresh>(?:\d+\s*[dhm]\s*)+))?",
    re.DOTALL | re.IGNORECASE,
)
_AGY_REFRESH_PART = re.compile(r"(\d+)\s*([dhm])", re.IGNORECASE)
_AGY_REFRESH_UNIT = {"d": 86400, "h": 3600, "m": 60}
_AGY_WINDOW_MINUTES = {
    "weekly": 7 * 1440,
    "five hour": 300,
    "5-hour": 300,
    "5 hour": 300,
    "5hour": 300,
    "daily": 1440,
    "hourly": 60,
}
AGY_PROBE_FOLDER = "agy-usage-probe"


def _agy_pool_name(group: str) -> str:
    """Short pool label from a group header: 'GEMINI' -> 'gemini', 'CLAUDE AND GPT' -> 'claude'."""
    lower = re.sub(r"\s+", " ", group.strip().lower())
    if "gemini" in lower:
        return "gemini"
    if "claude" in lower:
        return "claude"
    if "gpt" in lower or "openai" in lower:
        return "gpt"
    first = re.sub(r"[^a-z0-9-]+", "", lower.split(" ", 1)[0])
    return first[:16] or "pool"


def _agy_refresh_at(text: str | None, now: float) -> int | None:
    if not text:
        return None
    total = sum(int(count) * _AGY_REFRESH_UNIT[unit.lower()] for count, unit in _AGY_REFRESH_PART.findall(text))
    return int(now + total) if total > 0 else None


def parse_agy_usage(screen: str, now: float) -> Quota:
    """Read every model pool's limits (e.g. Gemini and Claude/GPT, 5h and 7d) from Antigravity's /usage.

    Each model group has its own separate quota pool, shown as percent remaining
    along with optional refresh countdowns. Every pool and window is kept so the
    engine and console see both Gemini and Claude/Sonnet pools separately.
    """
    headers = list(_AGY_GROUP_HEADER.finditer(screen))
    if not headers:
        raise ValueError("invalid quota")
    footer = re.search(r"Within each group|esc Close", screen)
    end_limit = footer.start() if footer else len(screen)
    windows: list[Window] = []
    for index, header in enumerate(headers):
        start = header.end()
        end = headers[index + 1].start() if index + 1 < len(headers) else end_limit
        block = screen[start:max(start, end)]
        pool = _agy_pool_name(header.group("group"))
        pool_windows: dict[int, Window] = {}
        for match in _AGY_LIMIT.finditer(block):
            if "Limit Remaining" in match.group("bar"):
                continue  # The percentage belongs to a later limit row.
            remaining = float(match.group("pct"))
            if not 0 <= remaining <= 100:
                raise ValueError("invalid quota")
            kind = re.sub(r"\s+", " ", match.group("kind").strip().lower())
            minutes = _AGY_WINDOW_MINUTES[kind]
            resets_at = _agy_refresh_at(match.group("refresh"), now)
            pool_windows[minutes] = Window(min(100, round(100 - remaining)), minutes, resets_at, pool)
        for minutes in sorted(pool_windows):
            windows.append(pool_windows[minutes])
    if not windows:
        raise ValueError("invalid quota")
    return Quota(tuple(windows), None, now)


def probe_folder(name: str) -> str:
    """One empty, private folder under $XDG_STATE_HOME/firstchair for a usage probe."""
    from .accounts import private_directory, profile_root

    folder = profile_root().parent / name
    private_directory(folder.parent, create=True)
    private_directory(folder, create=True)
    if any(folder.iterdir()):
        raise ValueError("a usage probe folder must stay empty")
    return str(folder)


def _forget_copilot_probe_sessions(env: dict[str, str], folder: str) -> None:
    """Remove the empty sessions Copilot saved for the usage probe's own folder."""
    from pathlib import Path

    from .copilot_jsonl import forget_sessions

    if Path(folder).name == COPILOT_PROBE_FOLDER:
        forget_sessions(env, folder, empty_only=True)


def _copilot_ready(screen: str) -> bool:
    """The prompt is drawn with the status bar under it ("/help" or "? help", by version)."""
    return "❯" in screen and ("/help" in screen or "? help" in screen)


def read_copilot_tui_quota(executable: str, env: dict[str, str], *, timeout: float = 45.0) -> Quota:
    """Open Copilot's session in a pseudo-terminal, ask /usage, and close it. No prompt is sent.

    Built-in MCP servers are off. It runs in one fixed empty folder and trusts
    that folder for the session when asked.
    """
    from .tty_probe import ConsentRequired, ProbeError, ask

    def answered(text: str) -> bool:
        return "% used" in text and "Plan" in text

    try:
        screen = ask(
            (executable, *_COPILOT_TUI_ARGS), env, "/usage",
            ready=_copilot_ready,
            answered=answered,
            timeout=timeout,
            cwd=probe_folder(COPILOT_PROBE_FOLDER),
            respond=(("trust the files in this folder", (b"\r",)),),
            after=lambda folder: _forget_copilot_probe_sessions(env, folder),
        )
    except ConsentRequired:
        raise
    except ProbeError:
        raise ValueError("invalid quota") from None
    return parse_copilot_usage(screen, time.time())


def read_agy_tui_quota(executable: str, env: dict[str, str], *, timeout: float = 45.0) -> Quota:
    """Open Antigravity's session in a pseudo-terminal, ask /usage, and close it. No prompt is sent."""
    from .tty_probe import ConsentRequired, ProbeError, ask

    def answered(text: str) -> bool:
        return (
            bool(re.search(r"Weekly Limit Remaining.{0,300}?\d%", text, re.DOTALL))
            and ("esc Close" in text or "Within each group" in text)
        )

    try:
        screen = ask(
            (executable,), env, "/usage",
            ready=lambda text: "for shortcuts" in text,
            answered=answered,
            timeout=timeout,
            cwd=probe_folder(AGY_PROBE_FOLDER),
        )
    except ConsentRequired:
        raise
    except ProbeError:
        raise ValueError("invalid quota") from None
    return parse_agy_usage(screen, time.time())


# Why the last read of an account failed, when the reason is one the person must act on.
# Keyed by (provider, profile); cleared by the next good read.
PROBLEMS: dict[tuple[str, str | None], str] = {}


def last_problem(provider: str, profile: str | None) -> str | None:
    return PROBLEMS.get((provider, profile))


def read_quota(provider: str, profile: str | None, *, timeout: float = 15.0) -> Quota | None:
    """The account's real usage, or None when this provider cannot be asked."""
    from .tty_probe import ConsentRequired

    try:
        reading = _read_quota(provider, profile, timeout=timeout)
    except ConsentRequired:
        PROBLEMS[(provider, profile)] = "consent_required"
        return None
    except QuotaProblem as problem:
        PROBLEMS[(provider, profile)] = problem.code
        return None
    if reading is not None:
        PROBLEMS.pop((provider, profile), None)
    return reading


def _read_quota(provider: str, profile: str | None, *, timeout: float = 15.0) -> Quota | None:
    from . import cswap

    if cswap.is_cswap_profile(provider, profile):
        # cswap already measured it: read its report instead of probing.
        return cswap.read_quota(profile)
    if provider not in READERS:
        return None
    from .live import find_executable, live_environment, provider_version  # live imports rotation.

    try:
        env = live_environment(provider, profile)
        executable = find_executable(provider, env)
        check_version(provider, provider_version(provider, env, executable))
        if provider == "claude":
            if os.name == "posix":
                # Claude Code's own /usage: no prompt, no usage spent.
                return read_claude_tui_quota(executable, env, timeout=max(timeout, 45.0))
            return read_claude_quota(executable, env, timeout=max(timeout, 60.0))
        if provider == "grok":
            if os.name != "posix":
                return None
            return read_grok_quota(executable, env, timeout=max(timeout, 45.0))
        if provider in {"copilot", "agy"}:
            if os.name != "posix":
                return None
            if provider == "agy" and profile is not None:
                # Antigravity reads its single active sign-in from the desktop keyring, not $HOME.
                # Probing an inactive profile would read the active account's quota and misattribute it.
                from . import accounts as fc_accounts
                try:
                    active = fc_accounts.current_signin("agy").get("profile")
                except (OSError, ValueError):
                    return None
                if active != profile:
                    return None
            reader = read_copilot_tui_quota if provider == "copilot" else read_agy_tui_quota
            return reader(executable, env, timeout=max(timeout, 45.0))
        return read_codex_quota(executable, env, timeout=timeout)
    except QuotaProblem:
        raise
    except (OSError, ValueError, ProviderError, subprocess.SubprocessError):
        return None
