"""Named provider homes and native sign-in, with no Firstchair credential store."""

import argparse
import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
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
                    profile_home(provider, candidate.name)
                    profiles.append({"provider": provider, "profile": candidate.name})
    # claude-swap slots, when the bridge is enabled (FIRSTCHAIR_CSWAP=1).
    from . import cswap

    if include_cswap:
        profiles.extend(cswap.list_profiles())
    return profiles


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


def execute(args: argparse.Namespace) -> int:
    try:
        if args.auth_command == "list":
            print(json.dumps({"profiles": list_profiles()}, indent=2))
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
