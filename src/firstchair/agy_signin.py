"""Antigravity's default sign-in, which it keeps in the system keyring, not in a file.

Antigravity CLI 1.5.24 stores one sign-in: a JSON secret (auth_method, id_token_email and an
OAuth token with a refresh token) under the keyring item service "gemini", username
"antigravity". There is one such item per desktop session, whatever $HOME says, so a named
Antigravity sign-in is a 0600 copy of that secret in its profile (agy-signin.json), and a switch
writes the profile's copy into the keyring. The secret is read and written through
`secret-tool` (libsecret) on stdin and stdout; it never appears on a command line or in a log.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys

SERVICE = "gemini"
USERNAME = "antigravity"
LABEL = f"Password for '{USERNAME}' on '{SERVICE}'"
FILE = "agy-signin.json"
MAX_BYTES = 1 << 16


def _tool() -> str:
    if not sys.platform.startswith("linux"):
        raise ValueError("switching Antigravity sign-ins needs the Linux keyring (secret-tool) for now")
    tool = shutil.which("secret-tool")
    if tool is None:
        raise ValueError("switching Antigravity sign-ins needs secret-tool (package libsecret-tools)")
    return tool


def read() -> bytes | None:
    """The default sign-in's secret, or None when Antigravity is signed out."""
    result = subprocess.run([_tool(), "lookup", "service", SERVICE, "username", USERNAME],
                            capture_output=True, timeout=15, check=False)
    data = result.stdout.strip()
    if result.returncode != 0 or not data:
        return None
    if len(data) > MAX_BYTES:
        raise ValueError("Antigravity's keyring item is too large to be a sign-in")
    return data


def write(data: bytes) -> None:
    """Make data the default sign-in (the keyring item Antigravity reads)."""
    if email(data) is None:
        raise ValueError("not an Antigravity sign-in")
    result = subprocess.run([_tool(), "store", f"--label={LABEL}", "service", SERVICE, "username", USERNAME],
                            input=data, capture_output=True, timeout=15, check=False)
    if result.returncode != 0:
        raise ValueError("the keyring refused the Antigravity sign-in; is the desktop keyring unlocked?")
    if read() != data.strip():
        raise ValueError("the keyring did not keep the Antigravity sign-in")


def email(data: bytes) -> str | None:
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError, UnicodeError):
        return None
    value = payload.get("id_token_email") if isinstance(payload, dict) else None
    return value if isinstance(value, str) and "@" in value else None


def freshness(data: bytes) -> str | None:
    """The token's expiry, to tell which of two copies of one account is newer."""
    try:
        token = json.loads(data).get("token")
    except (ValueError, RecursionError, UnicodeError, AttributeError):
        return None
    value = token.get("expiry") if isinstance(token, dict) else None
    return value if isinstance(value, str) else None
