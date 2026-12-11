"""Named provider homes and native sign-in, with no Firstchair credential store."""

import argparse
import base64
import contextlib
import datetime
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path

from .redaction import _is_secret_name

# Antigravity CLI has no variable for its config home, but it keeps its sign-in
# and state under $HOME (~/.gemini and ~/.config/antigravity), so a named
# Antigravity sign-in gets a private HOME of its own, with the XDG folders in it.
HOME_VARIABLE = {
    "codex": "CODEX_HOME", "claude": "CLAUDE_CONFIG_DIR", "grok": "GROK_HOME", "copilot": "COPILOT_HOME",
    "agy": "HOME",
}
XDG_INSIDE_HOME = {
    "XDG_CONFIG_HOME": ".config", "XDG_DATA_HOME": ".local/share",
    "XDG_STATE_HOME": ".local/state", "XDG_CACHE_HOME": ".cache",
}
LOGIN = {
    "codex": ("codex", "login"),
    "claude": ("claude", "auth", "login", "--claudeai"),
    "grok": ("grok", "login"),
    "copilot": ("copilot", "login"),
    # Antigravity has no login command: its own session asks for terms and sign-in on first run.
    "agy": ("agy",),
}
LOGIN_HINTS = {
    "agy": "Antigravity opens its own session. Accept the terms, sign in, then quit it (Ctrl+C).",
}
# Each CLI's own flag for a device-code sign-in over SSH.
DEVICE_AUTH = {"codex": "--device-auth", "grok": "--device-auth", "copilot": "--device-code"}
# Checked through the account panel of the CLI's own /usage screen, which needs
# a working sign-in and sends no prompt.
USAGE_CHECKED = ("copilot", "agy")
CLAUDE_PROBE = (
    "claude", "-p", "Reply with exactly FIRSTCHAIR_SMOKE_OK. Do not use any tools.",
    "--tools", "", "--setting-sources", "", "--no-session-persistence",
    "--output-format", "json",
)
CHECK = {
    "codex": ("codex", "login", "status"),
    "claude": ("claude", "auth", "status", "--json"),
    "grok": ("grok", "--no-auto-update", "-p", "Reply exactly FIRSTCHAIR_AUTH_OK. Use no tools.",
             "--output-format", "plain", "--tools", "", "--no-subagents"),
    "copilot": (),
    "agy": (),
}
CREDENTIAL_OVERRIDES = {
    "OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN", "XAI_API_KEY", "GROK_API_KEY",
    "COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "GEMINI_API_KEY", "GOOGLE_API_KEY",
}
PROFILE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


def profile_root() -> Path:
    if not hasattr(os, "getuid"):
        raise ValueError("named accounts require POSIX directory permissions")
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    if not state.is_absolute():
        raise ValueError("XDG_STATE_HOME must be absolute")
    state = state.resolve()
    if state.exists():
        info = state.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("XDG state directory must be owned by you and protected from other writers")
    root = state / "firstchair" / "accounts"
    markers = (parent / ".git" for parent in (root, *root.parents))
    if any(marker.is_file() or (marker / "HEAD").is_file() for marker in markers):
        raise ValueError("account storage must be outside Git checkouts")
    return root


def private_directory(path: Path, *, create: bool) -> None:
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("account directories must be owned by you, private, and free of symlinks")


def profile_home(provider: str, name: str, *, create: bool = False) -> Path:
    if not PROFILE_NAME.fullmatch(name):
        raise ValueError("profile names use 1–32 lowercase letters, digits, hyphens, or underscores")
    root = profile_root()
    home = root / provider / name
    for directory in (root.parent, root, home.parent, home):
        try:
            private_directory(directory, create=create)
        except FileNotFoundError:
            raise ValueError("unknown account profile; sign in with firstchair auth login") from None
    return home


def account_environment(provider: str, name: str, *, create: bool = False) -> dict[str, str]:
    from . import cswap

    if cswap.is_cswap_profile(provider, name):
        # A claude-swap slot: cswap owns the login and `cswap run` sets the
        # config home, so only the credential overrides are removed here.
        if create:
            raise ValueError("cswap accounts are added with `cswap add`, not firstchair auth login")
        return {
            key: value for key, value in cswap.environment().items()
            if key not in CREDENTIAL_OVERRIDES
        }
    if provider not in HOME_VARIABLE:
        raise ValueError(f"{provider} has no named sign-ins yet; it uses its default sign-in")
    home = profile_home(provider, name, create=create)
    # Login uses this environment as-is. Drop credential files as well as API keys,
    # or a named sign-in inherits the lead's GOOGLE_APPLICATION_CREDENTIALS.
    env = {
        key: value for key, value in os.environ.items()
        if key not in CREDENTIAL_OVERRIDES and not _is_secret_name(key)
    }
    env.update({HOME_VARIABLE[provider]: str(home)})
    if HOME_VARIABLE[provider] == "HOME":
        env.update({name: str(home / folder) for name, folder in XDG_INSIDE_HOME.items()})
    return env


def claude_failure(stdout: str) -> str:
    """Report a recognized HTTP status without exposing the provider payload."""
    try:
        data = json.loads(stdout)
    except (ValueError, RecursionError):
        return "provider_exit"
    if not isinstance(data, dict) or data.get("type") != "result" or data.get("is_error") is not True:
        return "provider_exit"
    from . import consent

    if consent.detect(str(data.get("result") or "")):
        return consent.CODE
    from .claude_json import status_code

    return status_code(data.get("api_error_status")) or "provider_exit"


def list_profiles(*, include_cswap: bool = True) -> list[dict[str, str]]:
    """Every named sign-in on this machine, by provider then name.

    ``include_cswap=False`` leaves out claude-swap slots, for a caller that
    reads ``cswap list`` itself.
    """
    root = profile_root()
    profiles: list[dict[str, str]] = []
    if root.exists() or root.is_symlink():
        private_directory(root.parent, create=False)
        private_directory(root, create=False)
        for provider in LOGIN:
            directory = root / provider
            if directory.exists() or directory.is_symlink():
                private_directory(directory, create=False)
                for candidate in sorted(directory.iterdir()):
                    if candidate.name.startswith("."):
                        continue  # `auth use` keeps its lock and backup here; no profile starts with a dot.
                    if not PROFILE_NAME.fullmatch(candidate.name) or not candidate.is_dir() or candidate.is_symlink():
                        continue  # A stray file or folder isn't a profile, and mustn't break every command.
                    profile_home(provider, candidate.name)
                    profiles.append({"provider": provider, "profile": candidate.name})
    # claude-swap slots, when the bridge is enabled (FIRSTCHAIR_CSWAP=1).
    from . import cswap

    if include_cswap:
        profiles.extend(cswap.list_profiles())
    return profiles


# `auth use` and `auth current`: which named sign-in is the provider's default.
# Claude's default sign-in is switched with cswap; the others keep it elsewhere.
# Antigravity keeps its one sign-in in the system keyring (agy_signin.py); its "home" is $HOME.
SWITCHABLE = {"codex": ".codex", "grok": ".grok", "copilot": ".copilot", "agy": "."}
AUTH_FILE = "auth.json"
# Copilot CLI keeps its signed-in GitHub users in config.json (JSON with leading
# // comments) and their tokens in the system keyring, keyed by host and login.
# Its default sign-in is the config's lastLoggedInUser, so a switch changes that
# one entry and keeps everything else in the file.
COPILOT_CONFIG = "config.json"
MAX_AUTH_BYTES = 1 << 20
SESSION_NOTE = (
    "A Codex, Grok or Copilot session already running on the default sign-in keeps its old account "
    "in memory and may write its tokens back when it refreshes. Start new sessions after a switch."
)
STALE_NOTE = (
    "They keep the old account until you restart them. If one writes it back when it refreshes, "
    "run auth use again (Lockstep does this for you); `auth sync` keeps every profile's tokens current."
)


@dataclass(frozen=True)
class Identity:
    """Who a credential file belongs to. Holds no tokens.

    ids are per-user ids (Codex: the ChatGPT user id; Grok: each entry's
    user_id). workspace is Codex's tokens.account_id, which everyone in a
    ChatGPT workspace shares, so it can only tell two logins apart, never
    show they're the same.
    """

    ids: frozenset[str]
    emails: frozenset[str]
    email: str | None
    workspace: str | None = None

    def matches(self, other: "Identity") -> bool:
        if self.workspace and other.workspace and self.workspace != other.workspace:
            return False  # One email in two workspaces is two logins.
        # ids are "claim:value". The strongest claim both sides carry decides
        # (sub names the sign-in method, so one user can have several), and it
        # must name the same set: a Grok file naming two accounts is neither alone.
        for claim in ("chatgpt_user_id", "user_id", "sub"):
            mine = {i for i in self.ids if i.startswith(claim + ":")}
            theirs = {i for i in other.ids if i.startswith(claim + ":")}
            if mine and theirs:
                return mine == theirs
        if self.emails and other.emails:
            return self.emails == other.emails
        return False  # Nothing that names a person on one side: never guess.


def _switchable(provider: str) -> str:
    if provider == "claude":
        raise ValueError("claude switches its default sign-in with cswap, not firstchair auth use")
    if provider not in SWITCHABLE:
        raise ValueError(
            f"{provider} cannot switch its default sign-in; auth use supports codex, grok, copilot and agy"
        )
    return provider


def auth_file(provider: str) -> str:
    """The file in a provider home that names its signed-in account."""
    if provider == "agy":
        from . import agy_signin

        return agy_signin.FILE
    return COPILOT_CONFIG if provider == "copilot" else AUTH_FILE


def _default_auth(provider: str, home: Path) -> tuple[bytes, int] | None:
    """The default sign-in's contents and when it was read: Antigravity's from the keyring."""
    if provider == "agy":
        from . import agy_signin

        data = agy_signin.read()
        return None if data is None else (data, time.time_ns())
    return _read_auth(home / auth_file(provider), follow=True)


def split_jsonc(data: bytes) -> tuple[bytes, dict[str, object]]:
    """Copilot's config.json: its leading // comment lines, and the JSON object after them."""
    text = data.decode("utf-8")
    lines = text.splitlines(keepends=True)
    header: list[str] = []
    while lines and (lines[0].lstrip().startswith("//") or not lines[0].strip()):
        header.append(lines.pop(0))
    body = "".join(lines).strip()
    payload = json.loads(body) if body else {}
    if not isinstance(payload, dict):
        raise ValueError("Copilot's config.json must hold a JSON object")
    return "".join(header).encode("utf-8"), payload


def _copilot_user(payload: dict[str, object]) -> dict[str, str] | None:
    user = payload.get("lastLoggedInUser")
    if not isinstance(user, dict):
        return None
    host, login = user.get("host"), user.get("login")
    if not (isinstance(host, str) and host and isinstance(login, str) and login):
        return None
    return {key: value for key, value in user.items() if isinstance(value, str)}


def default_home(provider: str) -> Path:
    value = os.environ.get(HOME_VARIABLE[provider])
    home = Path(value) if value else Path.home() / SWITCHABLE[provider]
    if not home.is_absolute():
        raise ValueError(f"{HOME_VARIABLE[provider]} must be absolute")
    root = profile_root()
    if home.resolve() == root or root in home.resolve().parents:
        raise ValueError(f"{HOME_VARIABLE[provider]} points into Firstchair's profiles; unset it to switch")
    return home


def _jwt_payload(token: object) -> dict[str, object]:
    """The middle segment of a JWT, decoded without verification. Never returns the token."""
    if not isinstance(token, str) or token.count(".") != 2:
        return {}
    segment = token.split(".")[1]
    try:
        payload = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
    except (ValueError, RecursionError):
        return {}
    return payload if isinstance(payload, dict) else {}


def identify(provider: str, data: bytes) -> Identity | None:
    """The account a provider's auth.json belongs to, or None when it names none."""
    if provider == "agy":
        from . import agy_signin

        found = agy_signin.email(data)
        # Antigravity names its account only by the id token's email.
        return None if found is None else Identity(frozenset(), frozenset({found.lower()}), found)
    try:
        payload = split_jsonc(data)[1] if provider == "copilot" else json.loads(data)
    except (ValueError, RecursionError, UnicodeError):
        return None
    if not isinstance(payload, dict):
        return None
    ids: list[str] = []
    emails: list[str] = []
    workspace: str | None = None
    if provider == "copilot":
        user = _copilot_user(payload)
        if user is None:
            return None
        # A GitHub login is unique per host; it is all Copilot names an account by.
        name = f"{user['host'].rstrip('/')}/{user['login']}".lower()
        return Identity(frozenset({f"user_id:{name}"}), frozenset(), user["login"])
    if provider == "codex":
        tokens = payload.get("tokens")
        if isinstance(tokens, dict):
            if isinstance(tokens.get("account_id"), str) and tokens["account_id"]:
                workspace = tokens["account_id"]
            claims = _jwt_payload(tokens.get("id_token"))
            profile = claims.get("https://api.openai.com/profile")
            auth = claims.get("https://api.openai.com/auth")
            auth = auth if isinstance(auth, dict) else {}
            # Every per-user id the token names, tagged by claim, so two copies
            # compare like with like whichever claims each carries.
            for claim, key in (("chatgpt_user_id", auth.get("chatgpt_user_id")),
                               ("user_id", auth.get("user_id")), ("sub", claims.get("sub"))):
                if isinstance(key, str) and key:
                    ids.append(f"{claim}:{key}")
            for email in (claims.get("email"), profile.get("email") if isinstance(profile, dict) else None):
                if isinstance(email, str) and email:
                    emails.append(email)
    else:
        # Grok: {"<issuer>::<uuid>": {"user_id": ..., "email": ..., ...}, ...}
        for entry in payload.values():
            if isinstance(entry, dict):
                if isinstance(entry.get("user_id"), str) and entry["user_id"]:
                    ids.append(f"user_id:{entry['user_id']}")
                if isinstance(entry.get("email"), str) and entry["email"]:
                    emails.append(entry["email"])
    if not ids and not emails:
        return None
    return Identity(
        frozenset(ids), frozenset(email.lower() for email in emails), emails[0] if emails else None, workspace,
    )


def _freshness(provider: str, data: bytes) -> float | None:
    """When a sign-in's tokens were last refreshed, from its contents, or None.

    Codex writes last_refresh on every refresh; failing that, the id token's
    issue time. A file's mtime only says when it was last written, which a
    copy or restore also changes.
    """
    if provider == "agy":
        from . import agy_signin

        expiry = agy_signin.freshness(data)
        if expiry is None:
            return None
        with contextlib.suppress(ValueError):
            return datetime.datetime.fromisoformat(expiry).timestamp()
        return None
    if provider != "codex":
        return None
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    stamp = payload.get("last_refresh")
    if isinstance(stamp, str):
        with contextlib.suppress(ValueError):
            return datetime.datetime.fromisoformat(stamp).timestamp()
    tokens = payload.get("tokens")
    issued = _jwt_payload(tokens.get("id_token")).get("iat") if isinstance(tokens, dict) else None
    return float(issued) if isinstance(issued, (int, float)) and not isinstance(issued, bool) else None


def _read_auth(path: Path, *, follow: bool) -> tuple[bytes, int] | None:
    """Bytes and mtime of a credential file, or None when there is none."""
    try:
        info = path.stat() if follow else path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{path.name} in a sign-in folder must be a regular file")
    if info.st_size > MAX_AUTH_BYTES:
        raise ValueError(f"{path.name} is too large to be a sign-in file")
    return path.read_bytes(), info.st_mtime_ns


def _write_private(path: Path, data: bytes) -> None:
    """Replace path with data atomically: a 0600 temp file beside it, fsync, rename."""
    descriptor, temporary = tempfile.mkstemp(prefix=".firstchair-", suffix=".tmp", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise
    with contextlib.suppress(OSError):
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


@contextlib.contextmanager
def _use_lock(provider: str) -> Generator[Path]:
    import fcntl

    folder = profile_root() / provider
    for directory in (folder.parent.parent, folder.parent, folder):
        private_directory(directory, create=True)
    handle = os.open(folder / ".use.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with _refresh_lock(provider):
            yield folder
    finally:
        os.close(handle)


# The lock each CLI takes around its own token refresh, in its default home.
# Grok Build takes a blocking flock on auth.json.lock (it logs "auth lock:
# acquired via blocking flock") and hot-reloads auth.json on its next API call.
# Codex keeps auth.json.lock beside auth.json. Holding the CLI's lock while a
# switch runs means a running session's refresh can't land in the middle of it
# and write the old account back: it waits, then re-reads the file it finds.
REFRESH_LOCK = {"grok": "auth.json.lock", "codex": "auth.json.lock"}
REFRESH_LOCK_WAIT_S = 10.0


@contextlib.contextmanager
def _refresh_lock(provider: str) -> Generator[None]:
    import fcntl

    name = REFRESH_LOCK.get(provider)
    try:
        home = default_home(provider) if name else None
    except ValueError:
        home = None
    if name is None or home is None or not home.is_dir():
        yield
        return
    path = home / name
    try:
        # Opened, never replaced or truncated: the CLI keeps its holder PID in it.
        handle = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        yield  # Can't open it (a link, permissions): switch as before, unguarded.
        return
    try:
        deadline = time.monotonic() + REFRESH_LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ValueError(
                        f"a {provider} session has held {path} for over {int(REFRESH_LOCK_WAIT_S)}s "
                        "while refreshing its sign-in; try the switch again shortly"
                    ) from None
                time.sleep(0.1)
        yield
    finally:
        os.close(handle)


class SessionsRunning(ValueError):
    """Provider sessions are running on the default home, so a switch could be undone."""

    def __init__(self, provider: str, pids: list[int]) -> None:
        self.pids = pids
        super().__init__(
            f"{len(pids)} {provider} session(s) are running on the default sign-in (PIDs "
            f"{', '.join(map(str, pids))}) and could write their old account back. Quit them, "
            "or leave out --strict and restart them after the switch"
        )


def _is_provider_command(provider: str, argv: list[str], executable: str) -> bool:
    if not argv:
        return False
    names = {os.path.basename(argv[0]), os.path.basename(executable)}
    if provider in names:
        return True  # Native binary, including `codex app-server` and ~/.grok/bin/grok.
    # Grok Build runs as ~/.grok/downloads/grok-<os>-<arch>, reached through the
    # ~/.grok/bin/grok and ~/.grok/bin/agent links.
    if provider == "grok" and (
        any(re.fullmatch(r"grok-[a-z0-9]+-[a-z0-9_]+(\.exe)?", name) for name in names)
        or "/.grok/bin/" in argv[0]
    ):
        return True
    if provider in {"codex", "copilot"} and any(name.startswith("node") for name in names):
        script = next((argument for argument in argv[1:] if not argument.startswith("-")), "")
        if provider == "copilot":
            # npm's @github/copilot runs as node .../@github/copilot/npm-loader.js (or index.js).
            return "/@github/copilot/" in script or script.endswith("/copilot")
        return script.endswith(("/codex", "/codex.js"))
    return False


def _uses_default_home(provider: str, environment: dict[str, str], home: Path) -> bool:
    value = environment.get(HOME_VARIABLE[provider])
    if not value or not os.path.isabs(value):
        return True  # Unset is the default home; a relative one is counted to be safe.
    return Path(value).resolve() == home.resolve()


def _ancestors(proc_root: Path) -> set[int]:
    pids = {os.getpid()}
    pid = os.getpid()
    for _ in range(64):
        try:
            status = (proc_root / str(pid) / "status").read_text(errors="replace")
        except OSError:
            break
        parent = next((int(line.split()[1]) for line in status.splitlines()
                       if line.startswith("PPid:") and line.split()[1:2] and line.split()[1].isdigit()), 0)
        if parent <= 1 or parent in pids:
            break
        pids.add(parent)
        pid = parent
    return pids


def _scan_proc(provider: str, home: Path, proc_root: Path, *, callers: bool = False) -> list[int]:
    """Sessions on the default home: other processes, or (callers) the ones this command runs under."""
    ancestors = _ancestors(proc_root)
    found: list[int] = []
    for entry in proc_root.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        if (int(entry.name) in ancestors) != callers:
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            argv = [part.decode(errors="replace") for part in (entry / "cmdline").read_bytes().split(b"\0") if part]
        except OSError:
            continue  # Gone, or not ours to read.
        try:
            executable = os.readlink(entry / "exe")
        except OSError:
            executable = ""
        if not _is_provider_command(provider, argv, executable):
            continue
        try:
            raw = (entry / "environ").read_bytes()
        except FileNotFoundError:
            continue
        except OSError:
            found.append(int(entry.name))  # Ours but unreadable: count it.
            continue
        environment: dict[str, str] = {}
        for part in raw.split(b"\0"):
            key, equals, value = part.decode(errors="replace").partition("=")
            if equals:
                environment.setdefault(key, value)
        if _uses_default_home(provider, environment, home):
            found.append(int(entry.name))
    return sorted(found)


def _run_ps() -> str:
    return subprocess.run(
        ("ps", "-E", "-ww", "-U", str(os.getuid()), "-o", "pid=,command="),
        stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=10, check=True,
    ).stdout


def _ps_parent(pid: int) -> int:
    output = subprocess.run(
        ("ps", "-o", "ppid=", "-p", str(pid)),
        stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=10, check=False,
    ).stdout.strip()
    return int(output) if output.isdigit() else 0


def _ps_ancestors(parent_of: Callable[[int], int] = _ps_parent) -> set[int]:
    """This process and its parents, through `ps` (macOS has no /proc)."""
    pids = {os.getpid()}
    pid = os.getpid()
    for _ in range(64):
        try:
            parent = parent_of(pid)
        except (OSError, subprocess.SubprocessError):
            break
        if parent <= 1 or parent in pids:
            break
        pids.add(parent)
        pid = parent
    return pids


def _scan_ps(
    provider: str, home: Path, output: str, *, ancestors: set[int] | None = None, callers: bool = False,
) -> list[int]:
    """Best effort for macOS: `ps -E` appends the environment to the command, split by spaces.

    Other sessions, or (callers) the ones this command runs under.
    """
    family = ancestors if ancestors is not None else {os.getpid(), os.getppid()}
    found: list[int] = []
    for line in output.splitlines():
        pid, _, command = line.strip().partition(" ")
        if not pid.isdigit() or int(pid) == os.getpid() or (int(pid) in family) != callers:
            continue
        words = command.split()
        environment: dict[str, str] = {}
        argv: list[str] = []
        for word in words:
            key, equals, value = word.partition("=")
            if equals and re.fullmatch(r"[A-Z_][A-Z0-9_]*", key):
                environment[key] = value
            elif not environment:
                argv.append(word)
        if _is_provider_command(provider, argv, "") and _uses_default_home(provider, environment, home):
            found.append(int(pid))
    return sorted(found)


def running_sessions(
    provider: str, *, home: Path | None = None, proc_root: Path = Path("/proc"),
    platform: str = sys.platform, run_ps: Callable[[], str] = _run_ps,
) -> list[int] | None:
    """PIDs of the provider's CLI sessions on the default home, or None when unknown."""
    home = home or default_home(provider)
    try:
        if proc_root.is_dir() and platform.startswith("linux"):
            return _scan_proc(provider, home, proc_root)
        if platform == "darwin":
            return _scan_ps(provider, home, run_ps(), ancestors=_ps_ancestors())
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def process_started(
    pid: int, *, proc_root: Path = Path("/proc"), platform: str = sys.platform,
    run_ps: Callable[[int], str] | None = None,
) -> str | None:
    """When a process started, as an opaque string, so a reused PID isn't mistaken for it."""
    try:
        if proc_root.is_dir() and platform.startswith("linux"):
            fields = (proc_root / str(pid) / "stat").read_text(errors="replace").rpartition(")")[2].split()
            if len(fields) <= 19:
                return None
            # starttime (field 22) counts from boot, so the boot id keeps a reboot apart.
            try:
                boot = (proc_root / "sys/kernel/random/boot_id").read_text().strip()
            except OSError:
                boot = ""
            return f"{boot}:{fields[19]}" if boot else fields[19]
        if platform == "darwin":
            output = (run_ps or _ps_started)(pid).strip()
            return output or None
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def _ps_started(pid: int) -> str:
    return subprocess.run(
        ("ps", "-o", "lstart=", "-p", str(pid)),
        stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=10, check=False,
        env={**os.environ, "TZ": "UTC"},  # lstart is local time: pin it, or a time zone change looks like a new process
    ).stdout


def _stale_record(pids: list[int]) -> list[dict[str, object]]:
    return [{"pid": pid, "started": process_started(pid)} for pid in pids]


def stale_running(record: dict[str, object] | None, **options: object) -> int | None:
    """How many sessions a switch left on the old account still run, or None when it wasn't known."""
    stale = record.get("stale") if record else None
    if not isinstance(stale, list):
        return None
    alive = 0
    for entry in stale:
        if not isinstance(entry, dict) or not isinstance(entry.get("pid"), int):
            continue
        started = process_started(entry["pid"], **options)  # type: ignore[arg-type]
        recorded = entry.get("started")
        if started is None or not isinstance(recorded, str):
            continue
        # 0.1.0a4 recorded the Linux start tick without the boot id.
        if started == recorded or (":" not in recorded and started.rpartition(":")[2] == recorded):
            alive += 1
    return alive


def calling_sessions(provider: str, *, home: Path | None = None, proc_root: Path = Path("/proc")) -> list[int]:
    """A Codex or Grok session on the default home that this command runs under (Linux and macOS).

    It doesn't block the switch: it asked for it. But it keeps its old account in
    memory like any other session, so it must be restarted afterwards.
    """
    home = home or default_home(provider)
    try:
        if proc_root.is_dir() and sys.platform.startswith("linux"):
            return _scan_proc(provider, home, proc_root, callers=True)
        if sys.platform == "darwin":
            return _scan_ps(provider, home, _run_ps(), ancestors=_ps_ancestors(), callers=True)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return []


def _last_use(folder: Path) -> dict[str, object] | None:
    try:
        record = json.loads((folder / ".last-use.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, RecursionError):
        return None
    return record if isinstance(record, dict) else None


def _profile_identities(provider: str) -> list[tuple[str, Path, Identity]]:
    found: list[tuple[str, Path, Identity]] = []
    for item in list_profiles(include_cswap=False):
        if item["provider"] != provider:
            continue
        path = profile_home(provider, item["profile"]) / auth_file(provider)
        with contextlib.suppress(ValueError, OSError):
            current = _read_auth(path, follow=False)
            identity = identify(provider, current[0]) if current else None
            if identity is not None:
                found.append((item["profile"], path, identity))
    return found


BACKUPS_KEPT = 5


def _keep_backup(folder: Path, data: bytes, *, unclaimed: bool = False) -> None:
    """Keep a sign-in that is about to be dropped, so no refresh token is ever lost.

    In a profile: .replaced-<ns>.json, 0600, the newest BACKUPS_KEPT distinct
    copies. A sign-in no profile holds goes to the provider folder as
    .unclaimed-<ns>.json and is never pruned: it may be an account's only copy.
    """
    prefix = ".unclaimed-" if unclaimed else ".replaced-"
    existing = sorted(folder.glob(f"{prefix}*.json"))
    for path in existing:
        with contextlib.suppress(OSError):
            if path.read_bytes() == data:
                return  # Already kept.
    _write_private(folder / f"{prefix}{time.time_ns()}.json", data)
    if not unclaimed:
        for old in sorted(folder.glob(f"{prefix}*.json"))[:-BACKUPS_KEPT]:
            with contextlib.suppress(OSError):
                old.unlink()


def _newer(provider: str, data: bytes, modified: int, copy: tuple[bytes, int]) -> bool:
    """Whether data holds fresher tokens than copy: by content, then by mtime."""
    mine, theirs = _freshness(provider, data), _freshness(provider, copy[0])
    if mine is not None and theirs is not None and mine != theirs:
        return mine > theirs
    return modified >= copy[1]


def _save_back(
    provider: str, matches: list[tuple[str, Path]], data: bytes, modified: int,
) -> list[str]:
    """Copy the default sign-in into the profiles that hold its account; the names written.

    A profile's copy that looks fresher is kept, for example after a worker
    ran on that profile; then the default is kept too, as a backup in that
    profile, and so is any profile copy the default replaces.
    """
    written = []
    for name, path in matches:
        copy = _read_auth(path, follow=False)
        if copy is not None and copy[0] == data:
            continue
        if copy is not None and not _newer(provider, data, modified, copy):
            _keep_backup(path.parent, data)
            continue
        if copy is not None:
            _keep_backup(path.parent, copy[0])
        _write_private(path, data)
        written.append(name)
    return written


def sync_signin(provider: str) -> dict[str, object]:
    """Save the default sign-in's current tokens into its own profile.

    A provider rotates refresh tokens, so the copy in the default home is
    the only live one until it is saved. Run often, this means a session
    that writes an old account back can't cost the account it replaced.
    """
    provider = _switchable(provider)
    home = default_home(provider)
    if provider == "copilot":
        # Copilot's tokens live in the system keyring, not in a file to save back.
        current = _read_auth(home / COPILOT_CONFIG, follow=True)
        identity = identify(provider, current[0]) if current else None
        profile = None
        if identity is not None:
            profile = next((name for name, _, known in _profile_identities(provider) if known.matches(identity)), None)
        return {"provider": provider, "email": identity.email if identity else None, "profile": profile, "saved": []}
    with _use_lock(provider) as folder:
        if provider != "agy":
            _recover_aside(provider, folder, home)
        current = _default_auth(provider, home)
        identity = identify(provider, current[0]) if current else None
        if current is None or identity is None:
            return {"provider": provider, "email": None, "profile": None, "saved": []}
        matches = [(name, path) for name, path, known in _profile_identities(provider) if known.matches(identity)]
        saved = _save_back(provider, matches, *current)
    return {
        "provider": provider, "email": identity.email,
        "profile": matches[0][0] if matches else None, "saved": saved,
    }


def current_signin(provider: str) -> dict[str, object]:
    provider = _switchable(provider)
    home = default_home(provider)
    if provider != "agy" and (
        (home / ".firstchair-outgoing.json").exists() or (home / ".firstchair-outgoing.json").is_symlink()
    ):
        with _use_lock(provider) as folder:
            _recover_aside(provider, folder, home)
    current = _default_auth(provider, home)
    identity = identify(provider, current[0]) if current else None
    known = _profile_identities(provider)
    profile = None
    if identity is not None:
        profile = next((name for name, _, other in known if other.matches(identity)), None)
    last = _last_use(profile_root() / provider)
    reverted = False
    if identity is not None and last is not None:
        def holds(side: object) -> bool:
            if not isinstance(side, dict):
                return False
            name, email = side.get("profile"), side.get("email")
            named = [other for found, _, other in known if found == name]
            if named:  # The profile decides, workspace and all.
                return any(other.matches(identity) for other in named)
            # Gone or unreadable since: the recorded email is all there is.
            return isinstance(email, str) and email.lower() in identity.emails

        reverted = holds(last.get("previous")) and not holds(last)
    still = stale_running(last)
    if reverted and still is not None:
        # A switch that left no session on the old account can't be undone by
        # one; going back to it is the user's own sign-in.
        reverted = still > 0
    running = running_sessions(provider, home=home)
    return {
        "provider": provider, "email": identity.email if identity else None, "profile": profile,
        "lastUse": last, "reverted": reverted, "staleRunning": still,
        "running": None if running is None else len(running),
    }


def active_profile_name(provider: str) -> str | None:
    """Read-only lookup of the profile matching ``provider``'s default sign-in.

    Never acquires ``_use_lock``, modifies auth files, or scans running processes.
    """
    provider = _switchable(provider)
    home = default_home(provider)
    current = _default_auth(provider, home)
    identity = identify(provider, current[0]) if current else None
    if identity is None:
        return None
    known = _profile_identities(provider)
    return next((name for name, _, other in known if other.matches(identity)), None)


def _absorb(provider: str, folder: Path, data: bytes, modified: int) -> None:
    """Save a sign-in that turned up mid-switch into its profile, or keep it as a backup."""
    identity = identify(provider, data)
    matches = [
        (name, path) for name, path, known in _profile_identities(provider)
        if identity is not None and known.matches(identity)
    ]
    if not matches:
        _keep_backup(folder, data, unclaimed=True)
    elif not _save_back(provider, matches, data, modified):
        pass  # Already the same as its profile, or kept beside it by _save_back.


def _put_back(provider: str, folder: Path, aside: Path, default_path: Path) -> None:
    """Return a default sign-in taken aside; if a newer one was written meanwhile, save it instead."""
    try:
        os.link(aside, default_path)
        aside.unlink()
        return
    except FileExistsError:
        pass
    except OSError:  # No hard links here.
        if not default_path.exists():
            os.replace(aside, default_path)
            return
    left = _read_auth(aside, follow=False)
    if left is not None:
        _absorb(provider, folder, *left)
    aside.unlink()


def _recover_aside(provider: str, folder: Path, home: Path) -> None:
    """A switch cut short (killed, power loss) can leave the default taken aside.

    Put it back when no default exists, else save it into its profile. Runs
    under the use lock, from every command that reads or writes sign-ins.
    """
    aside = home / ".firstchair-outgoing.json"
    if not (aside.exists() or aside.is_symlink()):
        return
    try:
        _put_back(provider, folder, aside, home / AUTH_FILE)
    except (OSError, ValueError) as error:
        raise ValueError(
            f"{aside} was left by an interrupted switch and can't be restored ({error}); "
            f"move it back to {home / AUTH_FILE} or out of the way"
        ) from None


def _install(provider: str, folder: Path, data: bytes, default_path: Path, aside: Path) -> None:
    """Install data as the default sign-in only where none exists, so nothing is overwritten.

    A provider session may write its tokens back while a switch runs. Such a
    login is taken aside and saved into its profile before trying again.
    """
    for attempt in range(5):
        descriptor, temporary = tempfile.mkstemp(prefix=".firstchair-", suffix=".tmp", dir=default_path.parent)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temporary, default_path)
                return
            except FileExistsError:
                pass
            except OSError:
                # No hard links on this filesystem: replace only while no default
                # exists. A write in the instant between check and replace can
                # still be lost here; nothing better is possible without links.
                if not default_path.exists():
                    os.replace(temporary, default_path)
                    return
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)
        if attempt == 4:
            # Still being written: leave the provider's own file in place, saved, and stop.
            latest = _read_auth(default_path, follow=False)
            if latest is not None:
                _absorb(provider, folder, *latest)
            raise ValueError(
                f"the default {provider} sign-in keeps changing; it was left as the {provider} session wrote it. "
                f"Quit the {provider} sessions and retry"
            )
        try:
            os.rename(default_path, aside)
        except FileNotFoundError:
            continue  # Gone again before it could be taken: just try the install again.
        left = _read_auth(aside, follow=False)
        if left is not None:
            _absorb(provider, folder, *left)
        aside.unlink()
    raise AssertionError("unreachable")


def _use_copilot(
    target: str, save_current: str | None, *, strict: bool, source: str = "user", reason: str | None = None,
) -> dict[str, object]:
    """Make a named Copilot sign-in the default: point lastLoggedInUser at its GitHub user.

    The token stays in the keyring where Copilot keeps it. Every other entry
    of the default config.json is kept, and its signed-in users only grow.
    """
    provider = "copilot"
    home = default_home(provider)
    with _use_lock(provider) as folder:
        running = running_sessions(provider, home=home)
        if running and strict:
            raise SessionsRunning(provider, running)
        callers = calling_sessions(provider, home=home)
        chosen = _read_auth(profile_home(provider, target) / COPILOT_CONFIG, follow=False)
        if chosen is None:
            raise ValueError(f"profile {target} has no copilot sign-in; run firstchair auth login copilot {target}")
        try:
            _, target_config = split_jsonc(chosen[0])
        except (ValueError, UnicodeError, RecursionError):
            raise ValueError(f"profile {target} holds a copilot config Firstchair cannot read") from None
        user = _copilot_user(target_config)
        target_identity = identify(provider, chosen[0])
        if user is None or target_identity is None:
            raise ValueError(f"profile {target} has no signed-in copilot user; run firstchair auth login copilot {target}")
        default_path = home / COPILOT_CONFIG
        if default_path.is_symlink():
            raise ValueError(f"{default_path} is a symbolic link; make it a regular file first")
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        current = _read_auth(default_path, follow=False)
        header, config = b"", {}
        if current is not None:
            try:
                header, config = split_jsonc(current[0])
            except (ValueError, UnicodeError, RecursionError):
                raise ValueError(f"{default_path} is not a config Firstchair can read; it was left as it is") from None
        previous: dict[str, object] = {"profile": None, "email": None}
        identity = identify(provider, current[0]) if current else None
        if identity is not None:
            previous["email"] = identity.email
            previous["profile"] = next(
                (name for name, _, known in _profile_identities(provider) if known.matches(identity)), None,
            )
            if previous["profile"] is None and save_current is not None:
                if (folder / save_current).exists() or (folder / save_current).is_symlink():
                    raise ValueError(f"profile {save_current} already exists")
                kept = {"lastLoggedInUser": config["lastLoggedInUser"], "loggedInUsers": [config["lastLoggedInUser"]]}
                _write_private(
                    profile_home(provider, save_current, create=True) / COPILOT_CONFIG,
                    json.dumps(kept, indent=2).encode(),
                )
                previous["profile"] = save_current
            elif previous["profile"] is None:
                raise ValueError(
                    f"the default copilot sign-in is {identity.email}, which no profile holds; "
                    "pass --save-current NAME to keep it as a profile first"
                )
        already = identity is not None and identity.matches(target_identity)
        install = not already
        if install:
            users = config.get("loggedInUsers")
            users = [item for item in users if isinstance(item, dict)] if isinstance(users, list) else []

            def same(item: dict[str, object]) -> bool:
                return (str(item.get("host", "")).rstrip("/").lower() == user["host"].rstrip("/").lower()
                        and str(item.get("login", "")).lower() == user["login"].lower())

            if not any(same(item) for item in users):
                users.append(dict(user))
            config["loggedInUsers"] = users
            config["lastLoggedInUser"] = dict(user)
            # A token Copilot had to keep in the file (no keyring) moves with its user.
            for key, value in target_config.items():
                if "token" in key.lower() and isinstance(value, dict):
                    merged = config.get(key) if isinstance(config.get(key), dict) else {}
                    config[key] = {**merged, **value}  # type: ignore[dict-item]
            if current is not None:
                _keep_backup(folder, current[0])
            _write_private(default_path, header + json.dumps(config, indent=2).encode() + b"\n")
        stale: list[dict[str, object]] | None = None
        if running is not None:
            stale = _stale_record(sorted({*running, *callers})) if install else []
        record: dict[str, object] = {
            "at": int(time.time()), "profile": target, "email": target_identity.email,
            "previous": previous, "stale": stale, "source": source,
        }
        if reason:
            record["reason"] = reason
        _write_private(folder / ".last-use.json", json.dumps(record).encode())
    return {
        "provider": provider, "profile": target, "email": target_identity.email,
        "previous": previous, "savedBack": False, "already": already,
        "runningPids": running, "callerPids": callers,
    }


def _use_agy(
    target: str, save_current: str | None, *, strict: bool, source: str = "user", reason: str | None = None,
) -> dict[str, object]:
    """Make a named Antigravity sign-in the default: write its secret into the keyring.

    The secret it replaces is saved back into the profile that holds its account
    first (Antigravity refreshes it in place), or kept as a backup.
    """
    from . import agy_signin

    provider = "agy"
    home = default_home(provider)
    with _use_lock(provider) as folder:
        running = running_sessions(provider, home=home)
        if running and strict:
            raise SessionsRunning(provider, running)
        callers = calling_sessions(provider, home=home)
        target_path = profile_home(provider, target) / agy_signin.FILE
        chosen = _read_auth(target_path, follow=False)
        if chosen is None:
            raise ValueError(f"profile {target} has no agy sign-in; sign in with agy, quit it, then run "
                             f"firstchair auth add agy {target}")
        target_identity = identify(provider, chosen[0])
        if target_identity is None:
            raise ValueError(f"profile {target} holds an agy sign-in Firstchair cannot read")
        current = _default_auth(provider, home)
        previous: dict[str, object] = {"profile": None, "email": None}
        saved_back = already = False
        install = True
        if current is not None:
            data, modified = current
            identity = identify(provider, data)
            previous["email"] = identity.email if identity else None
            matches = [(name, path) for name, path, known in _profile_identities(provider)
                       if identity is not None and known.matches(identity)]
            if identity is not None and target_identity.matches(identity):
                matches = [(target, target_path), *((name, path) for name, path in matches if name != target)]
            if matches:
                previous["profile"] = matches[0][0]
                already = matches[0][0] == target
                for name in _save_back(provider, matches, data, modified):
                    saved_back = True
                    if name == target:
                        chosen = (data, modified)
                install = chosen[0] != data
            elif save_current is not None:
                if (folder / save_current).exists() or (folder / save_current).is_symlink():
                    raise ValueError(f"profile {save_current} already exists")
                _write_private(profile_home(provider, save_current, create=True) / agy_signin.FILE, data)
                previous["profile"] = save_current
                saved_back = True
            else:
                who = (identity.email or "an unnamed account") if identity else "a sign-in Firstchair cannot read"
                raise ValueError(f"the default agy sign-in is {who}, which no profile holds; "
                                 "run firstchair auth add agy first, or pass --save-current NAME")
            if install:
                _keep_backup(folder, data)
        if install:
            agy_signin.write(chosen[0])
        stale: list[dict[str, object]] | None = None
        if running is not None:
            stale = _stale_record(sorted({*running, *callers})) if install else []
        record: dict[str, object] = {
            "at": int(time.time()), "profile": target, "email": target_identity.email,
            "previous": previous, "stale": stale, "source": source,
        }
        if reason:
            record["reason"] = reason
        _write_private(folder / ".last-use.json", json.dumps(record).encode())
    return {
        "provider": provider, "profile": target, "email": target_identity.email,
        "previous": previous, "savedBack": saved_back, "already": already,
        "runningPids": running, "callerPids": callers,
    }


def _name_for(email: str | None, taken: set[str]) -> str:
    """A profile name from an account's email, like cswap: its local part, made unique."""
    base = re.sub(r"[^a-z0-9_-]+", "-", (email or "account").split("@")[0].lower()).strip("-_") or "account"
    base = base if base[0].isalnum() else f"a{base}"
    base = base[:28]
    name, number = base, 2
    while name in taken:
        name, number = f"{base}-{number}", number + 1
    return name


def add_signin(provider: str, name: str | None = None) -> dict[str, object]:
    """Keep the account you just signed in with as a named profile, like `cswap add`.

    Sign in with the provider's own CLI (codex login, grok login, copilot's /login,
    or agy's first run), quit it, then add. An account a profile already holds is
    not added twice: its fresh tokens are saved into that profile instead.
    """
    provider = _switchable(provider)
    if name is not None and not PROFILE_NAME.fullmatch(name):
        raise ValueError("profile names use 1–32 lowercase letters, digits, hyphens, or underscores")
    home = default_home(provider)
    synced = sync_signin(provider)
    if synced["profile"] is not None:
        if name is not None and name != synced["profile"]:
            raise ValueError(f"{synced['email']} is already saved as {synced['profile']}")
        return {"provider": provider, "profile": synced["profile"], "email": synced["email"],
                "added": False, "refreshed": bool(synced["saved"])}
    with _use_lock(provider) as folder:
        current = _default_auth(provider, home)
        identity = identify(provider, current[0]) if current else None
        if current is None or identity is None:
            hint = " ".join(LOGIN[provider])
            return {"provider": provider, "profile": None, "email": None, "added": False,
                    "signedIn": False, "hint": f"sign in with `{hint}`, quit it, then run firstchair auth add {provider}"}
        taken = {item.name for item in folder.iterdir() if item.is_dir()}
        chosen = name or _name_for(identity.email, taken)
        if chosen in taken:
            existing = _read_auth(folder / chosen / auth_file(provider), follow=False)
            existing_id = identify(provider, existing[0]) if existing else None
            if existing_id is not None and not existing_id.matches(identity):
                raise ValueError(f"profile {chosen} already exists and holds another account; pick another NAME")
        data = current[0]
        if provider == "copilot":
            _, config = split_jsonc(data)
            data = json.dumps({"lastLoggedInUser": config["lastLoggedInUser"],
                               "loggedInUsers": [config["lastLoggedInUser"]]}, indent=2).encode()
        _write_private(profile_home(provider, chosen, create=True) / auth_file(provider), data)
    return {"provider": provider, "profile": chosen, "email": identity.email, "added": True}


def use_signin(
    provider: str, target: str, save_current: str | None, *, strict: bool = False,
    source: str = "user", reason: str | None = None,
) -> dict[str, object]:
    """Make a named sign-in the provider's default.

    source is "user" for a switch someone asked for and "auto" for the switch
    engine's; reason says why. Both go into .last-use.json, which Lockstep
    reads to tell a switch from a stale session writing its old login back.
    """
    provider = _switchable(provider)
    if save_current is not None and not PROFILE_NAME.fullmatch(save_current):
        raise ValueError("profile names use 1–32 lowercase letters, digits, hyphens, or underscores")
    if provider == "copilot":
        return _use_copilot(target, save_current, strict=strict, source=source, reason=reason)
    if provider == "agy":
        return _use_agy(target, save_current, strict=strict, source=source, reason=reason)
    home = default_home(provider)
    with _use_lock(provider) as folder:
        running = running_sessions(provider, home=home)
        if running and strict:
            raise SessionsRunning(provider, running)
        callers = calling_sessions(provider, home=home)
        target_path = profile_home(provider, target) / AUTH_FILE
        chosen = _read_auth(target_path, follow=False)
        if chosen is None:
            raise ValueError(f"profile {target} has no {provider} sign-in; run firstchair auth login {provider} {target}")
        target_identity = identify(provider, chosen[0])
        if target_identity is None:
            raise ValueError(f"profile {target} holds a {provider} sign-in Firstchair cannot read")
        default_path = home / AUTH_FILE
        if default_path.is_symlink():
            raise ValueError(
                f"{default_path} is a symbolic link; auth use would replace it with a file. "
                "Make it a regular file first"
            )
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        _recover_aside(provider, folder, home)
        # Check the default can be read before moving anything: an unreadable
        # one is refused where it is.
        _read_auth(default_path, follow=False)
        # Take the default aside first, so a provider writing it during the
        # switch creates a new file instead of being overwritten unseen.
        aside = home / ".firstchair-outgoing.json"
        current: tuple[bytes, int] | None = None
        try:
            os.rename(default_path, aside)
        except FileNotFoundError:
            pass
        else:
            try:
                current = _read_auth(aside, follow=False)
            except BaseException:
                _put_back(provider, folder, aside, default_path)
                raise
        previous: dict[str, object] = {"profile": None, "email": None}
        saved_back = already = False
        install = True
        try:
            if current is not None:
                data, modified = current
                identity = identify(provider, data)
                previous["email"] = identity.email if identity else None
                matches = [
                    (name, path) for name, path, known in _profile_identities(provider)
                    if identity is not None and known.matches(identity)
                ]
                if identity is not None and target_identity.matches(identity):
                    matches = [(target, target_path), *((name, path) for name, path in matches if name != target)]
                if matches:
                    previous["profile"] = matches[0][0]
                    already = matches[0][0] == target
                    for name in _save_back(provider, matches, data, modified):
                        saved_back = True
                        if name == target:
                            chosen = (data, modified)
                    install = chosen[0] != data
                elif save_current is None:
                    who = (identity.email or "an unnamed account") if identity else "a sign-in Firstchair cannot read"
                    raise ValueError(
                        f"the default {provider} sign-in is {who}, which no profile holds; "
                        "pass --save-current NAME to keep it as a profile first"
                    )
                else:
                    if (folder / save_current).exists() or (folder / save_current).is_symlink():
                        raise ValueError(f"profile {save_current} already exists")
                    _write_private(profile_home(provider, save_current, create=True) / AUTH_FILE, data)
                    previous["profile"] = save_current
                    saved_back = True
                if install:
                    _write_private(folder / ".last-default.json", data)
        except BaseException:
            if current is not None:
                _put_back(provider, folder, aside, default_path)
            raise
        if install:
            try:
                _install(provider, folder, chosen[0], default_path, aside)
            except BaseException:
                _recover_aside(provider, folder, home)
                raise
            # Saved already: into a profile, --save-current, or .last-default.json.
            with contextlib.suppress(FileNotFoundError):
                aside.unlink()
        elif current is not None:
            _put_back(provider, folder, aside, default_path)
        # The sessions left on the old account, so a later revert can be told
        # apart from the user signing back in. None when they couldn't be found.
        stale: list[dict[str, object]] | None = None
        if running is not None:
            stale = _stale_record(sorted({*running, *callers})) if install else []
        record: dict[str, object] = {
            "at": int(time.time()), "profile": target, "email": target_identity.email,
            "previous": previous, "stale": stale, "source": source,
        }
        if reason:
            record["reason"] = reason
        _write_private(folder / ".last-use.json", json.dumps(record).encode())
    return {
        "provider": provider, "profile": target, "email": target_identity.email,
        "previous": previous, "savedBack": saved_back, "already": already,
        "runningPids": running, "callerPids": callers,
    }


def configure_parser(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="auth_command", required=True)
    login = commands.add_parser("login", help="Sign in through the provider CLI")
    login.add_argument("provider", choices=LOGIN)
    login.add_argument("profile")
    login.add_argument(
        "--device-auth", action="store_true",
        help="Use device-code sign-in (default for named Codex, Grok and Copilot profiles)",
    )
    login.add_argument(
        "--web", action="store_true",
        help="Open the default browser instead of device-code sign-in (may reuse existing browser cookies)",
    )
    add = commands.add_parser(
        "add", help="Save the account you just signed in with as a named account (like cswap add)",
        description=(
            "Like `cswap add` for Claude. Sign in with the provider's own CLI (codex login, grok login, "
            "copilot then /login, or agy's first run), quit it, then run this. The signed-in account is "
            "saved as a named profile (its email's name unless you give NAME), so `auth use`, the switch "
            "engine and workers can use it. With no PROVIDER, every provider's current sign-in is added. "
            "An account already saved just gets its fresh tokens."
        ),
    )
    add.add_argument("provider", nargs="?", choices=sorted(SWITCHABLE))
    add.add_argument("name", nargs="?")
    add.add_argument("--json", action="store_true", help="Print JSON instead of a summary")
    check = commands.add_parser("check", help="Check a login without printing account information")
    check.add_argument("provider", choices=CHECK)
    check.add_argument("profile", nargs="?")
    check.add_argument("--probe", action="store_true", help="Also test Claude inference with a fixed prompt")
    commands.add_parser("list", help="List local profile aliases")
    usage = commands.add_parser("usage", help="Show what Firstchair sent through each account, and cooldowns")
    usage.add_argument("--window", type=float, default=5 * 3600.0, help="Seconds to look back (default 18000)")
    usage.add_argument(
        "--refresh", action="store_true",
        help="Ask each provider for real usage now, from its own usage screen or command. No prompt is sent",
    )
    clear = commands.add_parser("clear-cooldown", help="Let accounts in a cooldown be used again")
    clear.add_argument("account", nargs="*", help="PROVIDER or PROVIDER:PROFILE (default: all)")
    current = commands.add_parser(
        "current", help="Show which account and profile the default Codex, Grok, Copilot or Antigravity sign-in is",
    )
    current.add_argument("provider", choices=LOGIN)
    use = commands.add_parser(
        "use", help="Make a named Codex, Grok, Copilot or Antigravity sign-in the default one",
        description=(
            "Copy a named sign-in into the provider's default home ($CODEX_HOME or ~/.codex, "
            "$GROK_HOME or ~/.grok). The sign-in it replaces is saved back into its own profile "
            "first, so a refreshed token is kept. For Copilot ($COPILOT_HOME or ~/.copilot) only "
            "config.json's lastLoggedInUser changes; the token stays in the system keyring. "
            "A session already running on the "
            "default home keeps its old account in memory until restarted, and may write its tokens "
            "back when it refreshes, undoing the switch. auth use names those sessions and records "
            "them; `auth current` reports a revert while one of them still runs, and running auth "
            "use again repairs it. --strict refuses instead."
        ),
    )
    use.add_argument("provider", choices=LOGIN)
    use.add_argument("profile")
    use.add_argument(
        "--save-current", metavar="NAME",
        help="Keep a default sign-in that no profile holds as a new profile NAME",
    )
    use.add_argument(
        "--strict", action="store_true",
        help="Refuse while a Codex, Grok or Copilot session runs on the default sign-in",
    )
    sync = commands.add_parser(
        "sync", help="Save the default Codex or Grok sign-in's current tokens into its profile",
    )
    sync.add_argument("provider", choices=LOGIN)
    watch = commands.add_parser(
        "watch", help="Auto-switch the default Codex, Grok and Copilot sign-in on real usage (like cswap)",
        description=(
            "Run the switch engine: every poll, read each provider's default sign-in and the real usage "
            "of its named sign-ins, score them and switch with auth use when the active one crosses the "
            "threshold (or, with the balance strategy, when another scores higher by the margin). It "
            "starts in dry-run and only logs what it would do; --live lets it switch. Settings given here "
            "are saved and picked up by a running engine. Watch it live in fchair (key u)."
        ),
    )
    mode = watch.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="Switch accounts (saved)")
    mode.add_argument("--dry-run", action="store_true", help="Only log what it would do (saved; the default)")
    watch.add_argument("--threshold", type=int, metavar="PCT", help="Switch at this percent used (saved; default 70)")
    watch.add_argument("--strategy", choices=("balance", "threshold"), help="balance also moves to a better-scoring account")
    watch.add_argument("--margin", type=int, metavar="PCT", help="How much higher a score must be to move (default 25)")
    watch.add_argument("--dwell", type=int, metavar="SECONDS", help="Least time between balance moves (default 300)")
    watch.add_argument("--poll", type=int, metavar="SECONDS", help="Seconds between polls (15-3600; default 60)")
    watch.add_argument("--provider", action="append", choices=("codex", "grok", "copilot", "agy"),
                       help="Watch only these providers (saved; repeatable)")
    watch.add_argument("--weight", action="append", metavar="PROVIDER:PROFILE=N",
                       help="Multiply an account's score by N (0 never moves to it; saved)")
    action = watch.add_mutually_exclusive_group()
    action.add_argument("--once", action="store_true", help="Poll once and exit")
    action.add_argument("--status", action="store_true", help="Print the engine's latest state as JSON and exit")
    action.add_argument("--start", action="store_true", help="Start the engine in the background and exit")
    action.add_argument("--stop", action="store_true", help="Stop the running engine")
    action.add_argument("--service", action="store_true",
                        help="Print a systemd user unit that keeps the engine running")
    watch.add_argument("--quiet", action="store_true", help="Don't print the log (it still goes to events.jsonl)")


def _watch(args: argparse.Namespace) -> int:
    from . import switcher

    changes: dict[str, object] = {}
    if args.live or args.dry_run:
        changes["live"] = bool(args.live)
    for key, value in (("threshold", args.threshold), ("strategy", args.strategy), ("margin", args.margin),
                       ("dwell_seconds", args.dwell), ("poll_seconds", args.poll)):
        if value is not None:
            changes[key] = value
    if args.provider:
        changes["providers"] = [p for p in switcher.PROVIDERS if p in args.provider]
    if args.weight:
        weights = dict(switcher.load_settings()["weights"])  # type: ignore[call-overload]
        for item in args.weight:
            name, equals, number = item.partition("=")
            provider, colon, profile = name.partition(":")
            if not (equals and colon and provider in switcher.PROVIDERS and PROFILE_NAME.fullmatch(profile)
                    and number.isdigit()):
                raise ValueError(f"--weight takes PROVIDER:PROFILE=N, not {item}")
            weights[name] = int(number)
        changes["weights"] = weights
    if changes:
        settings = switcher.save_settings(changes)
        print(f"saved: {switcher.mode_text(settings)}", file=sys.stderr)
    if args.status:
        state = switcher.read_state()
        print(json.dumps({"running": switcher.engine_pid(), "settings": switcher.load_settings(),
                          "providers": state.get("providers", {}), "at": state.get("at")}, indent=2))
        return 0
    if args.stop:
        pid = switcher.stop_engine()
        print(json.dumps({"stopped": pid}))
        return 0
    if args.start:
        pid = switcher.start_background()
        print(json.dumps({"started": pid}))
        return 0
    if args.service:
        print(switcher.service_text(), end="")
        print("# Save as ~/.config/systemd/user/firstchair-watch.service, then:\n"
              "#   systemctl --user daemon-reload && systemctl --user enable --now firstchair-watch",
              file=sys.stderr)
        return 0
    emit = None if args.quiet else (lambda line: print(line, flush=True))
    return switcher.run(once=args.once, emit=emit)


def _add(args: argparse.Namespace) -> int:
    if args.name and not args.provider:
        raise ValueError("give a PROVIDER with a NAME")
    providers = [args.provider] if args.provider else sorted(SWITCHABLE)
    results: list[dict[str, object]] = []
    for provider in providers:
        try:
            results.append(add_signin(provider, args.name))
        except (ValueError, OSError) as error:
            if args.provider:
                raise
            results.append({"provider": provider, "error": str(error)})
    if args.json:
        print(json.dumps({"results": results}, indent=2))
    else:
        for item in results:
            who = item.get("email") or ""
            if item.get("error"):
                line = f"skipped: {item['error']}"
            elif item.get("added"):
                line = f"added {who} as {item['profile']}"
            elif item.get("profile"):
                line = f"{who} is already saved as {item['profile']}" + (" (tokens refreshed)" if item.get("refreshed") else "")
            else:
                line = f"not signed in: {item.get('hint')}"
            print(f"{item['provider']:8} {line}")
        if any(item.get("added") for item in results):
            print("\nSwitch with `firstchair auth use PROVIDER NAME`, or let the engine do it: "
                  "`firstchair auth watch` (fchair, key u).")
    return 0 if args.provider is None or not results[0].get("error") else 1


def execute(args: argparse.Namespace) -> int:
    try:
        if args.auth_command == "watch":
            return _watch(args)
        if args.auth_command == "add":
            return _add(args)
        if args.auth_command == "list":
            print(json.dumps({"profiles": list_profiles()}, indent=2))
            return 0
        if args.auth_command == "current":
            print(json.dumps(current_signin(args.provider), indent=2))
            return 0
        if args.auth_command == "sync":
            print(json.dumps(sync_signin(args.provider), indent=2))
            return 0
        if args.auth_command == "use":
            try:
                switched = use_signin(args.provider, args.profile, args.save_current, strict=args.strict)
            except SessionsRunning as error:
                print(json.dumps({"error": str(error), "running": len(error.pids), "pids": error.pids}),
                      file=sys.stderr)
                return 2
            print(json.dumps(switched, indent=2))
            if switched["callerPids"] and not switched["already"]:
                print(f"The {args.provider} session that ran this command still holds the old account. "
                      "Restart it, or it may write that account back.", file=sys.stderr)
            left = switched["runningPids"]
            if isinstance(left, list) and left and not switched["already"]:
                pids = ", ".join(map(str, left))
                print(f"{len(left)} {args.provider} session(s) still run on the old "
                      f"sign-in (PIDs {pids}). {STALE_NOTE}", file=sys.stderr)
            elif switched["runningPids"] is None:
                print(SESSION_NOTE, file=sys.stderr)
            return 0
        if args.auth_command in {"usage", "clear-cooldown"}:
            from . import rotation  # Imported here: rotation imports this module.

            path = rotation.ledger_path()
            if args.auth_command == "clear-cooldown":
                cleared = rotation.clear_cooldowns(path, args.account or None)
                print(json.dumps({"cleared": cleared}, indent=2))
                return 0
            policy = rotation.Policy(window_seconds=args.window)
            if args.refresh:
                from .quota import READERS, read_quota

                # Named sign-ins, plus the default sign-in of each provider that can be asked.
                targets = [(item["provider"], item["profile"]) for item in list_profiles()]
                targets += [(provider, None) for provider in READERS if shutil.which(provider)]
                readings = {
                    rotation.account_key(provider, profile): quota
                    for provider, profile in targets
                    if (quota := read_quota(provider, profile)) is not None
                }
                rotation.store_quota(path, readings)
            ledger = rotation.read_ledger(path)
            keys = sorted({
                *ledger,
                *(rotation.account_key(item["provider"], item["profile"]) for item in list_profiles()),
            })
            now = rotation.time.time()
            print(json.dumps({
                "window_seconds": policy.window_seconds,
                "accounts": [rotation.standing(key, ledger, policy, now) for key in keys],
            }, indent=2))
            return 0
        provider = args.provider
        if shutil.which(provider) is None:
            raise ValueError(f"{provider} is not installed")
        login = args.auth_command == "login"
        if login and args.device_auth and provider not in DEVICE_AUTH:
            raise ValueError(f"{provider} uses its native sign-in URL and browser code over SSH")
        if not login and provider in USAGE_CHECKED:
            if args.probe:
                raise ValueError("--probe is available for Claude Code")
            from .quota import read_quota

            ready = read_quota(provider, args.profile) is not None
            print(json.dumps({"provider": provider, "status": "authenticated" if ready else "unverified"}))
            return int(not ready)
        if login and not sys.stdin.isatty():
            raise ValueError("open a terminal to complete the provider's interactive sign-in")
        probe = not login and args.probe
        if probe and provider != "claude":
            raise ValueError("--probe is available for Claude Code")
        env = account_environment(provider, args.profile, create=login) if args.profile is not None else None
        with tempfile.TemporaryDirectory(prefix="firstchair-auth-") as cwd:
            if login:
                if provider == "agy":
                    # Save the current keyring sign-in back into its profile first so no refreshed token is lost.
                    with contextlib.suppress(OSError, ValueError):
                        sync_signin("agy")
                if provider in LOGIN_HINTS:
                    print(LOGIN_HINTS[provider], file=sys.stderr)
                use_device = provider in DEVICE_AUTH and (args.device_auth or not getattr(args, "web", False))
                if use_device and not args.device_auth:
                    print(
                        f"Using device-code login for {provider}:{args.profile} so your default browser's "
                        f"existing session doesn't auto-sign-in the wrong account. Open the link in an "
                        f"incognito window or the browser profile for {args.profile} (pass --web to open "
                        f"the default browser).",
                        file=sys.stderr,
                    )
                command = (*LOGIN[provider], DEVICE_AUTH[provider]) if use_device else LOGIN[provider]
                if subprocess.run(command, cwd=cwd, env=env, umask=0o077).returncode != 0:
                    return 1
                if provider == "agy":
                    from . import agy_signin

                    secret = agy_signin.read()
                    if secret is None or agy_signin.email(secret) is None:
                        print(
                            "Warning: Antigravity did not leave a sign-in in the keyring; "
                            f"profile {args.profile} has no saved agy-signin.json.",
                            file=sys.stderr,
                        )
                    else:
                        _write_private(profile_home("agy", args.profile, create=True) / agy_signin.FILE, secret)
                if provider in SWITCHABLE:
                    saved = _read_auth(profile_home(provider, args.profile) / auth_file(provider), follow=False)
                    signed_id = identify(provider, saved[0]) if saved else None
                    if signed_id is not None:
                        who = signed_id.email or "unknown"
                        print(f"Signed in {provider}:{args.profile} as {who}.", file=sys.stderr)
                        dups = [
                            other_name for other_name, _, known in _profile_identities(provider)
                            if other_name != args.profile and known.matches(signed_id)
                        ]
                        if dups:
                            print(
                                f"Warning: {who} is already saved as {', '.join(dups)}. "
                                f"If you meant a different account for {args.profile}, sign in again using "
                                f"an incognito window or another browser profile.",
                                file=sys.stderr,
                            )
                from . import rotation  # Imported here: rotation imports this module.

                # A fresh sign-in ends a rest that a refused sign-in started.
                with contextlib.suppress(OSError, ValueError):
                    rotation.clear_cooldowns(
                        rotation.ledger_path(), [rotation.account_key(provider, args.profile)],
                    )
                return 0
            result = subprocess.run(
                CLAUDE_PROBE if probe else CHECK[provider], cwd=cwd, env=env,
                stdin=subprocess.DEVNULL, capture_output=True,
                text=True, errors="replace", timeout=30, umask=0o077 if env is not None else -1,
            )
        if probe:
            reason = claude_failure(result.stdout)
            try:
                data = json.loads(result.stdout)
            except (ValueError, RecursionError):
                data = None
            ready = (result.returncode == 0 and isinstance(data, dict)
                     and data.get("type") == "result" and data.get("is_error") is False
                     and data.get("result") == "FIRSTCHAIR_SMOKE_OK")
            status = "ready" if ready else reason
            print(json.dumps({"provider": provider, "status": status}))
            return int(not ready)
        if provider == "claude":
            data = json.loads(result.stdout)
            if not isinstance(data, dict) or type(data.get("loggedIn")) is not bool:
                raise ValueError("Claude login status returned an unexpected response")
            ready = result.returncode == 0 and data["loggedIn"]
        elif provider == "grok":
            ready = result.returncode == 0 and result.stdout.strip() == "FIRSTCHAIR_AUTH_OK"
        else:
            ready = result.returncode == 0
        print(json.dumps({"provider": provider, "status": "authenticated" if ready else "unverified"}))
        return int(not ready)
    except subprocess.TimeoutExpired:
        print(json.dumps({"error": "provider authentication check timed out"}), file=sys.stderr)
    except (OSError, ValueError) as error:
        message = str(error) if type(error) is ValueError else "could not read account state or start provider"
        print(json.dumps({"error": message}), file=sys.stderr)
    return 2
