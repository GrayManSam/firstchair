"""auth add (like cswap add) for every switchable provider, and Antigravity's keyring switching."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from firstchair import accounts, agy_signin
from firstchair.cli import main
from tests.test_auth_use import codex_auth, grok_auth


def agy_secret(email: str, refresh: str, expiry: str = "2026-12-09T12:00:00Z") -> bytes:
    return json.dumps({"auth_method": "oauth", "id_token_email": email, "token": {
        "access_token": "SENTINEL-TOKEN-a", "refresh_token": "SENTINEL-TOKEN-" + refresh,
        "expiry": expiry, "token_type": "Bearer", "expires_in": 3599}}).encode()


class FakeKeyring:
    def __init__(self) -> None:
        self.value: bytes | None = None

    def read(self) -> bytes | None:
        return self.value

    def write(self, data: bytes) -> None:
        self.value = data.strip()


@unittest.skipUnless(hasattr(os, "getuid"), "POSIX account permissions")
class AuthAddTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.state = base / "state"
        self.state.mkdir(mode=0o700)
        self.home = base / "home"
        self.codex_home = self.home / ".codex"
        self.grok_home = self.home / ".grok"
        self.copilot_home = self.home / ".copilot"
        env = patch.dict(os.environ, {
            "HOME": str(self.home), "XDG_STATE_HOME": str(self.state), "CODEX_HOME": str(self.codex_home),
            "GROK_HOME": str(self.grok_home), "COPILOT_HOME": str(self.copilot_home),
        })
        env.start()
        self.addCleanup(env.stop)
        for name in ("running_sessions", "calling_sessions"):
            patcher = patch(f"firstchair.accounts.{name}", return_value=[])
            patcher.start()
            self.addCleanup(patcher.stop)
        self.keyring = FakeKeyring()
        for name in ("read", "write"):
            patcher = patch.object(agy_signin, name, getattr(self.keyring, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.root = self.state / "firstchair/accounts"

    def run_cli(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(["auth", *argv])
        return code, out.getvalue()

    def signin(self, home: Path, data: bytes, name: str = "auth.json") -> None:
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        (home / name).write_bytes(data)

    def test_codex_add_names_profile_from_email_and_does_not_duplicate(self) -> None:
        self.signin(self.codex_home, codex_auth("ws1", "Hello.County@example.com", "r1", user="u1"))
        result = accounts.add_signin("codex")
        self.assertEqual(result, {"provider": "codex", "profile": "hello-county",
                                  "email": "Hello.County@example.com", "added": True})
        saved = self.root / "codex/hello-county/auth.json"
        self.assertEqual(saved.read_bytes(), (self.codex_home / "auth.json").read_bytes())
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        again = accounts.add_signin("codex")
        self.assertFalse(again["added"])
        self.assertEqual(again["profile"], "hello-county")

    def test_second_account_with_same_local_part_gets_a_suffix(self) -> None:
        self.signin(self.codex_home, codex_auth("ws1", "sam@one.example", "r1", user="u1"))
        accounts.add_signin("codex")
        self.signin(self.codex_home, codex_auth("ws2", "sam@two.example", "r2", user="u2"))
        self.assertEqual(accounts.add_signin("codex")["profile"], "sam-2")

    def test_named_add_and_switch_back_and_forth(self) -> None:
        self.signin(self.grok_home, grok_auth(("u1", "a@example.com")))
        accounts.add_signin("grok", "work")
        self.signin(self.grok_home, grok_auth(("u2", "b@example.com")))
        accounts.add_signin("grok", "home")
        accounts.use_signin("grok", "work", None)
        self.assertIn(b"a@example.com", (self.grok_home / "auth.json").read_bytes())

    def test_copilot_add_keeps_only_its_user(self) -> None:
        config = {"lastLoggedInUser": {"host": "https://github.com", "login": "octo"},
                  "loggedInUsers": [{"host": "https://github.com", "login": "octo"},
                                    {"host": "https://github.com", "login": "other"}], "theme": "dark"}
        self.signin(self.copilot_home, b"// header\n" + json.dumps(config).encode(), "config.json")
        result = accounts.add_signin("copilot")
        self.assertEqual(result["profile"], "octo")
        saved = json.loads((self.root / "copilot/octo/config.json").read_text())
        self.assertEqual(saved["loggedInUsers"], [config["lastLoggedInUser"]])
        self.assertNotIn("theme", saved)

    def test_agy_add_and_switch_through_the_keyring(self) -> None:
        first = agy_secret("first@example.com", "one")
        self.keyring.value = first
        self.assertEqual(accounts.add_signin("agy")["profile"], "first")
        second = agy_secret("second@example.com", "two")
        self.keyring.value = second
        self.assertEqual(accounts.add_signin("agy")["profile"], "second")
        switched = accounts.use_signin("agy", "first", None, source="auto", reason="test")
        self.assertEqual(self.keyring.value, first)
        self.assertEqual(switched["previous"], {"profile": "second", "email": "second@example.com"})
        record = json.loads((self.root / "agy/.last-use.json").read_text())
        self.assertEqual((record["source"], record["reason"]), ("auto", "test"))
        self.assertEqual(accounts.current_signin("agy")["profile"], "first")

    def test_agy_add_repairs_existing_folder_missing_signin_file(self) -> None:
        accounts.profile_home("agy", "scharles", create=True)
        secret = agy_secret("scharles@example.com", "one")
        self.keyring.value = secret
        result = accounts.add_signin("agy", "scharles")
        self.assertTrue(result["added"])
        self.assertEqual(result["profile"], "scharles")
        self.assertEqual((self.root / "agy/scharles/agy-signin.json").read_bytes(), secret)
        self.assertEqual(accounts.current_signin("agy")["profile"], "scharles")

    def test_agy_switch_saves_refreshed_tokens_back_first(self) -> None:
        self.keyring.value = agy_secret("first@example.com", "one", "2026-12-09T10:00:00Z")
        accounts.add_signin("agy")
        self.keyring.value = agy_secret("second@example.com", "two")
        accounts.add_signin("agy")
        accounts.use_signin("agy", "first", None)
        refreshed = agy_secret("first@example.com", "one-rotated", "2026-12-09T20:00:00Z")
        self.keyring.value = refreshed
        accounts.use_signin("agy", "second", None)
        self.assertEqual((self.root / "agy/first/agy-signin.json").read_bytes(), refreshed)

    def test_agy_use_prefers_target_when_multiple_profiles_share_identity(self) -> None:
        secret = agy_secret("shared@example.com", "one", "2026-12-09T10:00:00Z")
        for name in ("alpha", "beta"):
            home = accounts.profile_home("agy", name, create=True)
            (home / "agy-signin.json").write_bytes(secret)
        self.keyring.value = agy_secret("shared@example.com", "one-new", "2026-12-09T11:00:00Z")
        result = accounts.use_signin("agy", "beta", None)
        self.assertTrue(result["already"])
        self.assertEqual(result["previous"]["profile"], "beta")

    def test_not_signed_in_gives_the_login_hint(self) -> None:
        result = accounts.add_signin("codex")
        self.assertFalse(result["added"])
        self.assertIn("codex login", result["hint"])

    def test_cli_adds_every_provider(self) -> None:
        self.signin(self.codex_home, codex_auth("ws1", "c@example.com", "r1", user="u1"))
        self.keyring.value = agy_secret("g@example.com", "g")
        code, out = self.run_cli("add")
        self.assertEqual(code, 0)
        self.assertIn("added c@example.com as c", out)
        self.assertIn("added g@example.com as g", out)
        self.assertIn("not signed in", out)  # grok and copilot
        code, out = self.run_cli("add", "codex", "--json")
        self.assertFalse(json.loads(out)["results"][0]["added"])


class AgyIdentityTests(unittest.TestCase):
    def test_identity_and_freshness(self) -> None:
        older = agy_secret("x@example.com", "a", "2026-12-09T10:00:00Z")
        newer = agy_secret("X@example.com", "b", "2026-12-09T11:00:00Z")
        self.assertTrue(accounts.identify("agy", older).matches(accounts.identify("agy", newer)))
        self.assertGreater(accounts._freshness("agy", newer), accounts._freshness("agy", older))
        self.assertIsNone(accounts.identify("agy", b"not json"))


class RememberedReadingTests(unittest.TestCase):
    def test_inactive_agy_accounts_are_never_read_and_resets_count(self) -> None:
        from firstchair import switcher
        from tests.test_switcher import NOW, FakeEngine

        with tempfile.TemporaryDirectory() as folder:
            engine = FakeEngine(Path(folder), {"agy": {"a": [(95, 300, NOW + 3600)], "b": []}}, {"agy": "a"})
            # b's last reading, from when it was active a day ago: used up, but that window has reset.
            engine.ledger["agy:b"] = {"quota": {"windows": [[100, 300, NOW - 10]], "allowed": True,
                                                "observed_at": NOW - 86400}}
            engine.poll(switcher.parse_settings({"providers": ["agy"], "live": True}))
            self.assertNotIn(("agy", "b"), engine.reads)
            self.assertEqual(engine.uses, [("agy", "b")])


class ReasonTests(unittest.TestCase):
    def test_reasons_are_short_single_lines(self) -> None:
        from firstchair.switcher import REASON_LIMIT, short_reason

        self.assertEqual(short_reason("a:  over\n5h line"), "a: over 5h line")
        long = short_reason("x" * 300)
        self.assertEqual(len(long), REASON_LIMIT)
        self.assertTrue(long.endswith("…"))
        self.assertIsNone(short_reason("  "))


if __name__ == "__main__":
    unittest.main()
