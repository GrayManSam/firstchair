import base64
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from firstchair.accounts import profile_home
from firstchair.cli import main

SECRET = "SENTINEL-TOKEN-"


def _jwt(claims: dict[str, object]) -> str:
    def part(value: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(claims)}.{SECRET}signature"


def codex_auth(account: str, email: str, refresh: str, *, nested: bool = False) -> bytes:
    claims: dict[str, object] = (
        {"https://api.openai.com/profile": {"email": email}} if nested else {"email": email}
    )
    return json.dumps({
        "OPENAI_API_KEY": None,
        "tokens": {
            "id_token": _jwt(claims), "access_token": SECRET + "access-" + account,
            "refresh_token": SECRET + refresh, "account_id": account,
        },
        "last_refresh": "2026-12-01T00:00:00Z",
    }).encode()


def grok_auth(*people: tuple[str, str], refresh: str = "grok") -> bytes:
    return json.dumps({
        f"https://auth.example.com::{user}": {
            "user_id": user, "email": email, "refresh_token": SECRET + refresh + user,
        }
        for user, email in people
    }).encode()


@unittest.skipUnless(hasattr(os, "getuid"), "POSIX account permissions")
class AuthUseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.state = base / "state"
        self.state.mkdir(mode=0o700)
        self.codex_home = base / "home/.codex"
        self.grok_home = base / "home/.grok"
        environment = patch.dict(os.environ, {
            "HOME": str(base / "home"), "XDG_STATE_HOME": str(self.state),
            "CODEX_HOME": str(self.codex_home), "GROK_HOME": str(self.grok_home),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.root = self.state / "firstchair/accounts"

    def profile(self, provider: str, name: str, data: bytes | None = None, *, age: float = 0) -> Path:
        path = profile_home(provider, name, create=True) / "auth.json"
        if data is not None:
            path.write_bytes(data)
            path.chmod(0o600)
            if age:
                stamp = time.time() - age
                os.utime(path, (stamp, stamp))
        return path

    def default(self, provider: str, data: bytes, *, age: float = 0) -> Path:
        home = self.codex_home if provider == "codex" else self.grok_home
        home.mkdir(parents=True, exist_ok=True)
        path = home / "auth.json"
        path.write_bytes(data)
        if age:
            stamp = time.time() - age
            os.utime(path, (stamp, stamp))
        return path

    def run_cli(self, *argv: str) -> tuple[int, dict, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["auth", *argv])
        self.assertNotIn(SECRET, out.getvalue())
        self.assertNotIn(SECRET, err.getvalue())
        payload = json.loads(out.getvalue()) if out.getvalue() else {}
        return code, payload, err.getvalue()

    def assertPrivate(self, path: Path):
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_switch_writes_a_rotated_token_back_to_its_profile(self):
        work = self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "old-w"), age=600)
        home = self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"), age=600)
        # The default sign-in is "work", and Codex has since rotated its refresh token.
        rotated = codex_auth("acct-w", "work@example.com", "rotated-w")
        default = self.default("codex", rotated)

        code, payload, err = self.run_cli("use", "codex", "home")
        self.assertEqual(code, 0)
        self.assertEqual(payload, {
            "provider": "codex", "profile": "home", "email": "home@example.com",
            "previous": {"profile": "work", "email": "work@example.com"},
            "savedBack": True, "already": False,
        })
        self.assertIn("Start new sessions", err)
        self.assertEqual(work.read_bytes(), rotated)
        self.assertEqual(default.read_bytes(), home.read_bytes())
        backup = self.root / "codex/.last-default.json"
        self.assertEqual(backup.read_bytes(), rotated)
        for path in (work, default, backup, self.root / "codex/.use.lock"):
            self.assertPrivate(path)

        code, payload, _ = self.run_cli("current", "codex")
        self.assertEqual((code, payload), (0, {"provider": "codex", "email": "home@example.com", "profile": "home"}))
        # The lock and backup do not show up as profiles.
        code, payload, _ = self.run_cli("list")
        self.assertEqual(sorted(item["profile"] for item in payload["profiles"]), ["home", "work"])

    def test_already_on_target_refreshes_the_profile(self):
        target = self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "old"), age=600)
        fresher = codex_auth("acct-w", "work@example.com", "new", nested=True)
        default = self.default("codex", fresher)
        code, payload, _ = self.run_cli("use", "codex", "work")
        self.assertEqual(code, 0)
        self.assertTrue(payload["already"])
        self.assertTrue(payload["savedBack"])
        self.assertEqual(payload["previous"]["profile"], "work")
        self.assertEqual(target.read_bytes(), fresher)
        self.assertEqual(default.read_bytes(), fresher)
        self.assertFalse((self.root / "codex/.last-default.json").exists())

    def test_a_profile_refreshed_after_the_default_is_not_overwritten(self):
        newer = codex_auth("acct-w", "work@example.com", "worker-refreshed")
        work = self.profile("codex", "work", newer)
        self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"))
        self.default("codex", codex_auth("acct-w", "work@example.com", "stale"), age=600)
        code, payload, _ = self.run_cli("use", "codex", "home")
        self.assertEqual(code, 0)
        self.assertFalse(payload["savedBack"])
        self.assertEqual(work.read_bytes(), newer)

    def test_unknown_default_is_refused_then_saved(self):
        self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w"))
        stranger = codex_auth("acct-s", "stranger@example.com", "s")
        default = self.default("codex", stranger)
        code, payload, err = self.run_cli("use", "codex", "work")
        self.assertEqual(code, 2)
        self.assertIn("stranger@example.com", err)
        self.assertIn("--save-current", err)
        self.assertEqual(default.read_bytes(), stranger)

        code, payload, _ = self.run_cli("current", "codex")
        self.assertEqual(payload, {"provider": "codex", "email": "stranger@example.com", "profile": None})

        code, _, err = self.run_cli("use", "codex", "work", "--save-current", "work")
        self.assertEqual(code, 2)
        self.assertIn("already exists", err)
        code, _, err = self.run_cli("use", "codex", "work", "--save-current", "Bad Name")
        self.assertEqual(code, 2)

        code, payload, _ = self.run_cli("use", "codex", "work", "--save-current", "spare")
        self.assertEqual(code, 0)
        self.assertEqual(payload["previous"], {"profile": "spare", "email": "stranger@example.com"})
        self.assertTrue(payload["savedBack"])
        saved = self.root / "codex/spare/auth.json"
        self.assertEqual(saved.read_bytes(), stranger)
        self.assertPrivate(saved)
        self.assertEqual((self.root / "codex/spare").stat().st_mode & 0o777, 0o700)

    def test_unreadable_default_needs_save_current(self):
        self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w"))
        default = self.default("codex", b"not json " + SECRET.encode())
        code, _, err = self.run_cli("use", "codex", "work")
        self.assertEqual(code, 2)
        self.assertIn("cannot read", err)
        code, payload, _ = self.run_cli("current", "codex")
        self.assertEqual(payload, {"provider": "codex", "email": None, "profile": None})
        code, payload, _ = self.run_cli("use", "codex", "work", "--save-current", "junk")
        self.assertEqual(code, 0)
        self.assertEqual(payload["previous"], {"profile": "junk", "email": None})
        self.assertEqual((self.root / "codex/junk/auth.json").read_bytes(), b"not json " + SECRET.encode())
        self.assertIn(b"acct-w", default.read_bytes())

    def test_missing_or_unreadable_target_is_refused(self):
        code, _, err = self.run_cli("use", "codex", "nobody")
        self.assertEqual(code, 2)
        self.assertIn("unknown account profile", err)
        self.profile("codex", "empty")
        code, _, err = self.run_cli("use", "codex", "empty")
        self.assertEqual(code, 2)
        self.assertIn("no codex sign-in", err)
        self.profile("codex", "apikey", json.dumps({"OPENAI_API_KEY": SECRET}).encode())
        code, _, err = self.run_cli("use", "codex", "apikey")
        self.assertEqual(code, 2)
        self.assertIn("cannot read", err)
        self.assertFalse((self.codex_home / "auth.json").exists())

    def test_first_use_creates_a_private_default_home(self):
        self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w"))
        code, payload, _ = self.run_cli("use", "codex", "work")
        self.assertEqual(code, 0)
        self.assertEqual(payload["previous"], {"profile": None, "email": None})
        self.assertFalse(payload["savedBack"])
        self.assertEqual(self.codex_home.stat().st_mode & 0o777, 0o700)
        self.assertPrivate(self.codex_home / "auth.json")

    def test_grok_files_with_several_entries(self):
        team = self.profile("grok", "team", grok_auth(("u-1", "one@example.com"), ("u-2", "two@example.com")),
                            age=600)
        solo = self.profile("grok", "solo", grok_auth(("u-3", "three@example.com")))
        refreshed = grok_auth(("u-2", "two@example.com"), ("u-1", "one@example.com"), refresh="new")
        default = self.default("grok", refreshed)
        code, payload, _ = self.run_cli("current", "grok")
        self.assertEqual(payload["profile"], "team")
        code, payload, _ = self.run_cli("use", "grok", "solo")
        self.assertEqual(code, 0)
        self.assertEqual(payload["previous"]["profile"], "team")
        self.assertEqual(payload["email"], "three@example.com")
        self.assertEqual(team.read_bytes(), refreshed)
        self.assertEqual(default.read_bytes(), solo.read_bytes())
        self.assertPrivate(default)

    def test_unsupported_providers_are_refused(self):
        for provider, hint in (("claude", "cswap"), ("copilot", "codex and grok"), ("agy", "codex and grok")):
            for argv in (("use", provider, "work"), ("current", provider)):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, 2)
                self.assertIn(hint, err)

    def test_default_home_inside_profiles_is_refused(self):
        work = self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w"))
        with patch.dict(os.environ, {"CODEX_HOME": str(work.parent)}):
            code, _, err = self.run_cli("use", "codex", "work")
        self.assertEqual(code, 2)
        self.assertIn("unset it", err)


if __name__ == "__main__":
    unittest.main()
