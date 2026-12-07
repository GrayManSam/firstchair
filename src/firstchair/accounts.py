"""Named provider homes and native sign-in, with no Firstchair credential store."""

import argparse
import base64
import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Generator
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
    status = data.get("api_error_status")
    if status == 429:
        return "rate_limited"
    if status in (401, 403):
        return "authorization_failed"
    return "provider_exit"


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
                    profile_home(provider, candidate.name)
                    profiles.append({"provider": provider, "profile": candidate.name})
    # claude-swap slots, when the bridge is enabled (FIRSTCHAIR_CSWAP=1).
    from . import cswap

    if include_cswap:
        profiles.extend(cswap.list_profiles())
    return profiles


# `auth use` and `auth current`: which named sign-in is the provider's default.
# Claude's default sign-in is switched with cswap; the others keep it elsewhere.
SWITCHABLE = {"codex": ".codex", "grok": ".grok"}
AUTH_FILE = "auth.json"
MAX_AUTH_BYTES = 1 << 20
SESSION_NOTE = (
    "A Codex or Grok session already running on the default sign-in keeps its old account "
    "in memory and may write its tokens back when it refreshes. Start new sessions after a switch."
)


@dataclass(frozen=True)
class Identity:
    """Who a credential file belongs to. Holds no tokens."""

    ids: frozenset[str]
    emails: frozenset[str]
    email: str | None

    def matches(self, other: "Identity") -> bool:
        # Account or user id first. Codex account ids can be shared by a
        # workspace, so when both sides also name an email it must agree too.
        if self.ids and other.ids:
            if not self.ids & other.ids:
                return False
            return not (self.emails and other.emails) or bool(self.emails & other.emails)
        return bool(self.emails & other.emails)


def _switchable(provider: str) -> str:
    if provider == "claude":
        raise ValueError("claude switches its default sign-in with cswap, not firstchair auth use")
    if provider not in SWITCHABLE:
        raise ValueError(f"{provider} cannot switch its default sign-in; auth use supports codex and grok")
    return provider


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
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    ids: list[str] = []
    emails: list[str] = []
    if provider == "codex":
        tokens = payload.get("tokens")
        if isinstance(tokens, dict):
            if isinstance(tokens.get("account_id"), str) and tokens["account_id"]:
                ids.append(tokens["account_id"])
            claims = _jwt_payload(tokens.get("id_token"))
            profile = claims.get("https://api.openai.com/profile")
            for email in (claims.get("email"), profile.get("email") if isinstance(profile, dict) else None):
                if isinstance(email, str) and email:
                    emails.append(email)
    else:
        # Grok: {"<issuer>::<uuid>": {"user_id": ..., "email": ..., ...}, ...}
        for entry in payload.values():
            if isinstance(entry, dict):
                if isinstance(entry.get("user_id"), str) and entry["user_id"]:
                    ids.append(entry["user_id"])
                if isinstance(entry.get("email"), str) and entry["email"]:
                    emails.append(entry["email"])
    if not ids and not emails:
        return None
    return Identity(frozenset(ids), frozenset(email.lower() for email in emails), emails[0] if emails else None)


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
        yield folder
    finally:
        os.close(handle)


def _profile_identities(provider: str) -> list[tuple[str, Path, Identity]]:
    found: list[tuple[str, Path, Identity]] = []
    for item in list_profiles(include_cswap=False):
        if item["provider"] != provider:
            continue
        path = profile_home(provider, item["profile"]) / AUTH_FILE
        with contextlib.suppress(ValueError, OSError):
            current = _read_auth(path, follow=False)
            identity = identify(provider, current[0]) if current else None
            if identity is not None:
                found.append((item["profile"], path, identity))
    return found


def current_signin(provider: str) -> dict[str, object]:
    provider = _switchable(provider)
    current = _read_auth(default_home(provider) / AUTH_FILE, follow=True)
    identity = identify(provider, current[0]) if current else None
    profile = None
    if identity is not None:
        profile = next((name for name, _, known in _profile_identities(provider) if known.matches(identity)), None)
    return {"provider": provider, "email": identity.email if identity else None, "profile": profile}


def use_signin(provider: str, target: str, save_current: str | None) -> dict[str, object]:
    provider = _switchable(provider)
    if save_current is not None and not PROFILE_NAME.fullmatch(save_current):
        raise ValueError("profile names use 1–32 lowercase letters, digits, hyphens, or underscores")
    home = default_home(provider)
    with _use_lock(provider) as folder:
        target_path = profile_home(provider, target) / AUTH_FILE
        chosen = _read_auth(target_path, follow=False)
        if chosen is None:
            raise ValueError(f"profile {target} has no {provider} sign-in; run firstchair auth login {provider} {target}")
        target_identity = identify(provider, chosen[0])
        if target_identity is None:
            raise ValueError(f"profile {target} holds a {provider} sign-in Firstchair cannot read")
        default_path = home / AUTH_FILE
        current = _read_auth(default_path, follow=True)
        previous: dict[str, object] = {"profile": None, "email": None}
        saved_back = already = False
        install = True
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
                for name, path in matches:
                    copy = _read_auth(path, follow=False)
                    # Keep a profile's copy when it was refreshed after the
                    # default one, for example by a worker run on that profile.
                    if copy is not None and (copy[0] == data or copy[1] > modified):
                        continue
                    _write_private(path, data)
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
        if install:
            home.mkdir(mode=0o700, parents=True, exist_ok=True)
            _write_private(default_path, chosen[0])
    return {
        "provider": provider, "profile": target, "email": target_identity.email,
        "previous": previous, "savedBack": saved_back, "already": already,
    }


def configure_parser(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="auth_command", required=True)
    login = commands.add_parser("login", help="Sign in through the provider CLI")
    login.add_argument("provider", choices=LOGIN)
    login.add_argument("profile")
    login.add_argument(
        "--device-auth", action="store_true", help="Use device-code sign-in over SSH (Codex, Grok and Copilot)",
    )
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
        "current", help="Show which account and profile the default Codex or Grok sign-in is",
    )
    current.add_argument("provider", choices=LOGIN)
    use = commands.add_parser(
        "use", help="Make a named Codex or Grok sign-in the default one",
        description=(
            "Copy a named sign-in into the provider's default home ($CODEX_HOME or ~/.codex, "
            "$GROK_HOME or ~/.grok). The sign-in it replaces is saved back into its own profile "
            "first, so a refreshed token is kept. " + SESSION_NOTE
        ),
    )
    use.add_argument("provider", choices=LOGIN)
    use.add_argument("profile")
    use.add_argument(
        "--save-current", metavar="NAME",
        help="Keep a default sign-in that no profile holds as a new profile NAME",
    )


def execute(args: argparse.Namespace) -> int:
    try:
        if args.auth_command == "list":
            print(json.dumps({"profiles": list_profiles()}, indent=2))
            return 0
        if args.auth_command == "current":
            print(json.dumps(current_signin(args.provider), indent=2))
            return 0
        if args.auth_command == "use":
            print(json.dumps(use_signin(args.provider, args.profile, args.save_current), indent=2))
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
                if provider in LOGIN_HINTS:
                    print(LOGIN_HINTS[provider], file=sys.stderr)
                command = (*LOGIN[provider], DEVICE_AUTH[provider]) if args.device_auth else LOGIN[provider]
                if subprocess.run(command, cwd=cwd, env=env, umask=0o077).returncode != 0:
                    return 1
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
