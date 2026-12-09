import base64
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from firstchair.accounts import calling_sessions, process_started, profile_home, running_sessions
from firstchair.cli import main

SECRET = "SENTINEL-TOKEN-"


def _jwt(claims: dict[str, object]) -> str:
    def part(value: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(claims)}.{SECRET}signature"


def codex_auth(
    account: str, email: str | None, refresh: str, *, nested: bool = False, user: str | None = None,
    refreshed: str = "2026-12-01T00:00:00Z",
) -> bytes:
    """A Codex auth.json. account is the workspace (tokens.account_id); user the ChatGPT user id."""
    claims: dict[str, object] = {}
    if email:
        claims = {"https://api.openai.com/profile": {"email": email}} if nested else {"email": email}
    if user:
        claims["https://api.openai.com/auth"] = {"chatgpt_user_id": user, "chatgpt_account_id": account}
    return json.dumps({
        "OPENAI_API_KEY": None,
        "tokens": {
            "id_token": _jwt(claims), "access_token": SECRET + "access-" + account,
            "refresh_token": SECRET + refresh, "account_id": account,
        },
        "last_refresh": refreshed,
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
        # No real session on this machine may count; scanner tests use a fake /proc.
        self.sessions: list[int] | None = []
        scanner = patch("firstchair.accounts.running_sessions", side_effect=lambda *a, **k: self.sessions)
        scanner.start()
        self.addCleanup(scanner.stop)
        self.callers: list[int] = []
        caller = patch("firstchair.accounts.calling_sessions", side_effect=lambda *a, **k: self.callers)
        caller.start()
        self.addCleanup(caller.stop)
        # Start times of the fake sessions; a PID missing here has exited.
        self.started: dict[int, str] = {}
        clock = patch("firstchair.accounts.process_started", side_effect=lambda pid, **k: self.started.get(pid))
        clock.start()
        self.addCleanup(clock.stop)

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
            "savedBack": True, "already": False, "runningPids": [], "callerPids": [],
        })
        self.assertEqual(err, "")  # No session was found on the default home.
        self.assertEqual(work.read_bytes(), rotated)
        self.assertEqual(default.read_bytes(), home.read_bytes())
        backup = self.root / "codex/.last-default.json"
        self.assertEqual(backup.read_bytes(), rotated)
        for path in (work, default, backup, self.root / "codex/.use.lock"):
            self.assertPrivate(path)

        code, payload, _ = self.run_cli("current", "codex")
        self.assertEqual(code, 0)
        last = payload.pop("lastUse")
        self.assertEqual(payload, {"provider": "codex", "email": "home@example.com", "profile": "home",
                                   "reverted": False, "staleRunning": 0, "running": 0})
        self.assertIsInstance(last.pop("at"), int)
        self.assertEqual(last, {"profile": "home", "email": "home@example.com",
                                "previous": {"profile": "work", "email": "work@example.com"}, "stale": [], "source": "user"})
        self.assertPrivate(self.root / "codex/.last-use.json")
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
        self.assertEqual(payload, {"provider": "codex", "email": "stranger@example.com", "profile": None,
                                   "lastUse": None, "reverted": False, "staleRunning": None, "running": 0})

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
        self.assertEqual(payload, {"provider": "codex", "email": None, "profile": None,
                                   "lastUse": None, "reverted": False, "staleRunning": None, "running": 0})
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

    def test_a_switch_waits_for_the_cli_refresh_lock_and_leaves_its_file_alone(self):
        import fcntl
        import threading

        self.profile("grok", "work", grok_auth(("u-w", "work@example.com")))
        self.profile("grok", "home", grok_auth(("u-h", "home@example.com")))
        self.default("grok", grok_auth(("u-h", "home@example.com")))
        lock = self.grok_home / "auth.json.lock"
        lock.write_text("4242\n")
        handle = os.open(lock, os.O_RDWR)
        self.addCleanup(os.close, handle)
        fcntl.flock(handle, fcntl.LOCK_EX)
        with patch("firstchair.accounts.REFRESH_LOCK_WAIT_S", 0.3):
            code, _, err = self.run_cli("use", "grok", "work")
        self.assertEqual(code, 2)
        self.assertIn("refreshing its sign-in", err)
        self.assertIn(b"u-h", (self.grok_home / "auth.json").read_bytes())  # Nothing moved.
        # Released mid-wait (a refresh finishing), the switch goes through.
        threading.Timer(0.2, fcntl.flock, (handle, fcntl.LOCK_UN)).start()
        code, payload, _ = self.run_cli("use", "grok", "work")
        self.assertEqual((code, payload["profile"]), (0, "work"))
        self.assertEqual(lock.read_text(), "4242\n")

    def test_unsupported_providers_are_refused(self):
        for provider, hint in (("claude", "cswap"), ("agy", "codex, grok and copilot")):
            for argv in (("use", provider, "work"), ("current", provider)):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, 2)
                self.assertIn(hint, err)

    def test_running_sessions_are_named_and_recorded_but_do_not_block(self):
        self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w"))
        self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"))
        self.default("codex", codex_auth("acct-h", "home@example.com", "h"))
        self.sessions, self.started = [4343, 4242], {4242: "100", 4343: "200"}
        code, payload, err = self.run_cli("use", "codex", "work")
        self.assertEqual(code, 0)
        self.assertEqual(payload["runningPids"], [4343, 4242])
        self.assertIn("2 codex session(s) still run on the old sign-in (PIDs 4343, 4242)", err)
        self.assertIn(b"acct-w", (self.codex_home / "auth.json").read_bytes())
        record = json.loads((self.root / "codex/.last-use.json").read_text())
        self.assertEqual(record["stale"], [{"pid": 4242, "started": "100"}, {"pid": 4343, "started": "200"}])
        code, payload, _ = self.run_cli("current", "codex")
        self.assertEqual((payload["staleRunning"], payload["running"]), (2, 2))

    def test_strict_refuses_while_sessions_run(self):
        self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w"))
        self.sessions = [4242, 4343]
        code, _, err = self.run_cli("use", "codex", "work", "--strict")
        self.assertEqual(code, 2)
        error = json.loads(err)
        self.assertEqual((error["running"], error["pids"]), (2, [4242, 4343]))
        self.assertIn("--strict", error["error"])
        self.assertFalse((self.codex_home / "auth.json").exists())
        self.assertFalse((self.root / "codex/.last-use.json").exists())
        self.sessions = []
        self.assertEqual(self.run_cli("use", "codex", "work", "--strict")[0], 0)

    def test_unknown_sessions_switch_with_the_general_warning(self):
        self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w"))
        self.sessions = None
        code, payload, err = self.run_cli("current", "codex")
        self.assertIsNone(payload["running"])
        code, payload, err = self.run_cli("use", "codex", "work")
        self.assertEqual((code, payload["runningPids"]), (0, None))
        self.assertIn("Start new sessions", err)
        self.assertIsNone(json.loads((self.root / "codex/.last-use.json").read_text())["stale"])

    def test_the_session_that_asked_for_the_switch_is_told_to_restart(self):
        self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w"))
        self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"))
        self.callers = [777]  # A Codex on the default home ran `firstchair auth use`.
        code, payload, err = self.run_cli("use", "codex", "work")
        self.assertEqual((code, payload["callerPids"]), (0, [777]))
        self.assertIn("still holds the old account", err)
        code, payload, err = self.run_cli("use", "codex", "work")  # Already there: nothing to restart.
        self.assertTrue(payload["already"])
        self.assertNotIn("still holds", err)

    def test_a_session_that_writes_back_is_reported_and_repaired(self):
        work = self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w1"), age=600)
        home = self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"), age=600)
        default = self.default("codex", codex_auth("acct-w", "work@example.com", "w2"), age=300)
        self.sessions, self.started = [4242], {4242: "100"}  # A Codex terminal on "work" stays open.
        self.assertEqual(self.run_cli("use", "codex", "home")[0], 0)
        self.assertIn(b"w2", work.read_bytes())

        # That terminal refreshes and writes its account back.
        reverted = codex_auth("acct-w", "work@example.com", "w3")
        default.write_bytes(reverted)
        code, payload, _ = self.run_cli("current", "codex")
        self.assertEqual((payload["profile"], payload["reverted"], payload["staleRunning"]), ("work", True, 1))
        self.assertEqual(payload["lastUse"]["profile"], "home")

        # Running auth use again keeps w3 in "work" and puts "home" back.
        code, payload, _ = self.run_cli("use", "codex", "home")
        self.assertEqual(code, 0)
        self.assertTrue(payload["savedBack"])
        self.assertEqual(payload["previous"]["profile"], "work")
        self.assertEqual(work.read_bytes(), reverted)
        self.assertEqual(default.read_bytes(), home.read_bytes())
        code, payload, _ = self.run_cli("current", "codex")
        self.assertEqual((payload["profile"], payload["reverted"]), ("home", False))

    def test_signing_back_in_is_not_a_revert_once_the_old_sessions_are_gone(self):
        self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w1"))
        self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"))
        default = self.default("codex", codex_auth("acct-w", "work@example.com", "w1"))
        self.sessions, self.started = [4242], {4242: "100"}
        self.run_cli("use", "codex", "home")
        default.write_bytes(codex_auth("acct-w", "work@example.com", "w2"))
        self.started = {4242: "999"}  # PID 4242 now belongs to some later process.
        payload = self.run_cli("current", "codex")[1]
        self.assertEqual((payload["reverted"], payload["staleRunning"]), (False, 0))
        # No session was left on the old account at all: also the user's own sign-in.
        self.sessions = []
        self.run_cli("use", "codex", "home")
        default.write_bytes(codex_auth("acct-w", "work@example.com", "w3"))
        payload = self.run_cli("current", "codex")[1]
        self.assertEqual((payload["reverted"], payload["staleRunning"]), (False, 0))

    def test_sync_saves_rotated_tokens_into_the_matching_profile(self):
        work = self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w1"), age=600)
        home = self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h1"), age=600)
        default = self.default("codex", codex_auth("acct-h", "home@example.com", "h2"))
        code, payload, _ = self.run_cli("sync", "codex")
        self.assertEqual(code, 0)
        self.assertEqual(payload, {"provider": "codex", "email": "home@example.com", "profile": "home",
                                   "saved": ["home"]})
        self.assertEqual(home.read_bytes(), default.read_bytes())
        self.assertPrivate(home)
        self.assertIn(b"w1", work.read_bytes())
        self.assertEqual(self.run_cli("sync", "codex")[1]["saved"], [])  # Already the same.
        # A profile refreshed after the default one keeps its copy.
        home.write_bytes(codex_auth("acct-h", "home@example.com", "h3"))
        os.utime(default, (time.time() - 60, time.time() - 60))
        self.assertEqual(self.run_cli("sync", "codex")[1]["saved"], [])
        self.assertIn(b"h3", home.read_bytes())

    def test_sync_without_a_default_or_a_matching_profile_writes_nothing(self):
        self.assertEqual(self.run_cli("sync", "grok")[1]["saved"], [])
        self.default("grok", grok_auth(("u-1", "solo@example.com")))
        payload = self.run_cli("sync", "grok")[1]
        self.assertEqual((payload["email"], payload["profile"], payload["saved"]), ("solo@example.com", None, []))

    def test_a_token_written_during_the_switch_is_saved_not_overwritten(self):
        from firstchair import accounts

        work = self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w1"), age=600)
        home = self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"), age=600)
        default = self.default("codex", codex_auth("acct-w", "work@example.com", "w2"), age=300)
        rotated = codex_auth("acct-w", "work@example.com", "w3", refreshed="2026-12-02T00:00:00Z")
        original = accounts._save_back

        refreshed: list[bool] = []

        def codex_refreshes_meanwhile(*args, **kwargs):
            written = original(*args, **kwargs)
            if not refreshed and not default.exists():  # Taken aside; Codex writes a new one, once.
                refreshed.append(True)
                default.write_bytes(rotated)
            return written

        with patch.object(accounts, "_save_back", side_effect=codex_refreshes_meanwhile):
            code, _, _ = self.run_cli("use", "codex", "home")
        self.assertEqual(code, 0)
        self.assertEqual(default.read_bytes(), home.read_bytes())
        self.assertEqual(work.read_bytes(), rotated, "the token rotated mid-switch is in its profile")
        self.assertFalse((self.codex_home / ".firstchair-outgoing.json").exists())

    def test_freshness_comes_from_the_tokens_not_the_file_date(self):
        # The profile was copied back from a backup today, but its tokens are older.
        work = self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w-old",
                                                       refreshed="2026-11-01T00:00:00Z"))
        self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"))
        default = codex_auth("acct-w", "work@example.com", "w-live", refreshed="2026-12-05T00:00:00Z")
        self.default("codex", default, age=3600)
        self.assertEqual(self.run_cli("use", "codex", "home")[0], 0)
        self.assertEqual(work.read_bytes(), default)
        kept = list(work.parent.glob(".replaced-*.json"))
        self.assertEqual([path.read_bytes() for path in kept], [codex_auth(
            "acct-w", "work@example.com", "w-old", refreshed="2026-11-01T00:00:00Z")])
        self.assertPrivate(kept[0])

    def test_a_fresher_profile_is_kept_and_the_default_backed_up(self):
        fresher = codex_auth("acct-w", "work@example.com", "w-worker", refreshed="2026-12-06T00:00:00Z")
        work = self.profile("codex", "work", fresher, age=3600)
        self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"))
        older = codex_auth("acct-w", "work@example.com", "w-default", refreshed="2026-12-04T00:00:00Z")
        self.default("codex", older)
        for _ in range(3):  # The same copy is kept once.
            self.default("codex", older)
            self.run_cli("use", "codex", "home")
        self.assertEqual(work.read_bytes(), fresher)
        self.assertEqual([p.read_bytes() for p in work.parent.glob(".replaced-*.json")], [older])
        for n in range(7):  # Distinct copies: the newest five stay.
            self.default("codex", codex_auth("acct-w", "work@example.com", f"w-{n}",
                                             refreshed="2026-12-04T00:00:00Z"))
            self.run_cli("use", "codex", "home")
        kept = sorted(work.parent.glob(".replaced-*.json"))
        self.assertEqual(len(kept), 5)
        self.assertIn(b"w-6", kept[-1].read_bytes())

    def test_a_shared_workspace_alone_never_matches(self):
        # Bob's id token names no one; Alice is in the same ChatGPT workspace.
        bob = self.profile("codex", "bob", codex_auth("team", None, "bob"))
        self.profile("codex", "other", codex_auth("acct-o", "other@example.com", "o"))
        self.default("codex", codex_auth("team", "alice@example.com", "alice"))
        code, _, err = self.run_cli("use", "codex", "other")
        self.assertEqual(code, 2)
        self.assertIn("alice@example.com, which no profile holds", err)
        self.assertIn(b"bob", bob.read_bytes())

    def test_one_email_in_two_workspaces_is_two_logins(self):
        county = self.profile("codex", "hello-county", codex_auth("ws-county", "hello@example.com", "c1",
                                                                  user="user-hello"), age=600)
        personal = self.profile("codex", "hello-personal", codex_auth("ws-personal", "hello@example.com", "p1",
                                                                      user="user-hello"), age=600)
        live = codex_auth("ws-personal", "hello@example.com", "p2", user="user-hello",
                          refreshed="2026-12-05T00:00:00Z")
        default = self.default("codex", live)
        code, payload, _ = self.run_cli("use", "codex", "hello-county")
        self.assertEqual((code, payload["previous"]["profile"]), (0, "hello-personal"))
        self.assertEqual(personal.read_bytes(), live)
        self.assertIn(b"c1", county.read_bytes())
        self.assertEqual(default.read_bytes(), county.read_bytes())
        # The personal login written back by a session left open is a revert, email or not.
        self.sessions, self.started = [4242], {4242: "1"}
        self.run_cli("use", "codex", "hello-personal")
        self.run_cli("use", "codex", "hello-county")
        default.write_bytes(live)
        payload = self.run_cli("current", "codex")[1]
        self.assertEqual((payload["profile"], payload["reverted"]), ("hello-personal", True))

    def test_a_grok_file_naming_two_accounts_matches_neither(self):
        a = self.profile("grok", "a", grok_auth(("u-1", "a@example.com"), refresh="a"))
        b = self.profile("grok", "b", grok_auth(("u-2", "b@example.com"), refresh="b"))
        self.default("grok", grok_auth(("u-1", "a@example.com"), ("u-2", "b@example.com"), refresh="both"))
        code, _, err = self.run_cli("use", "grok", "b")
        self.assertEqual(code, 2)
        self.assertIn("no profile holds", err)
        self.assertNotIn(b"both", a.read_bytes() + b.read_bytes())
        code, payload, _ = self.run_cli("use", "grok", "b", "--save-current", "pair")
        self.assertEqual((code, payload["previous"]["profile"]), (0, "pair"))

    def test_a_switch_cut_short_leaves_nothing_behind_to_lose(self):
        work = self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w1"), age=600)
        self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"))
        self.codex_home.mkdir(parents=True)
        leftover = codex_auth("acct-w", "work@example.com", "w-left", refreshed="2026-12-03T00:00:00Z")
        (self.codex_home / ".firstchair-outgoing.json").write_bytes(leftover)
        self.assertEqual(self.run_cli("use", "codex", "home")[0], 0)
        self.assertEqual(work.read_bytes(), leftover)
        # A refused switch puts the default back where it was.
        default = self.default("codex", codex_auth("acct-x", "stranger@example.com", "x"))
        before = default.read_bytes()
        self.assertEqual(self.run_cli("use", "codex", "home")[0], 2)
        self.assertEqual(default.read_bytes(), before)
        self.assertFalse((self.codex_home / ".firstchair-outgoing.json").exists())

    def test_a_symlinked_default_is_refused_and_stray_entries_are_ignored(self):
        self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"))
        (self.root / "codex/Notes.txt").write_text("not a profile")
        (self.root / "codex/stray-file").write_text("not a folder")
        target = self.codex_home.parent / "real-auth.json"
        self.codex_home.mkdir(parents=True)
        target.write_bytes(codex_auth("acct-h", "home@example.com", "h"))
        (self.codex_home / "auth.json").symlink_to(target)
        code, _, err = self.run_cli("use", "codex", "home")
        self.assertEqual(code, 2)
        self.assertIn("symbolic link", err)
        self.assertTrue((self.codex_home / "auth.json").is_symlink())
        self.assertEqual([p["profile"] for p in self.run_cli("list")[1]["profiles"] if p["provider"] == "codex"],
                         ["home"])

    def test_an_unreadable_default_is_refused_where_it_is(self):
        self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"))
        default = self.default("codex", b"x" * (2 << 20))  # Over the size limit.
        for _ in range(2):
            code, _, err = self.run_cli("use", "codex", "home")
            self.assertEqual(code, 2)
            self.assertIn("too large", err)
        self.assertTrue(default.exists())
        self.assertFalse((self.codex_home / ".firstchair-outgoing.json").exists())

    def test_an_interrupted_switch_is_put_back_by_sync_and_current(self):
        self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w1"))
        self.codex_home.mkdir(parents=True)
        stranded = codex_auth("acct-w", "work@example.com", "w2", refreshed="2026-12-03T00:00:00Z")
        aside = self.codex_home / ".firstchair-outgoing.json"
        aside.write_bytes(stranded)
        payload = self.run_cli("current", "codex")[1]
        self.assertEqual(payload["email"], "work@example.com")
        self.assertEqual((self.codex_home / "auth.json").read_bytes(), stranded)
        self.assertFalse(aside.exists())
        # With a newer default already back in place, sync saves the stranded copy instead.
        aside.write_bytes(codex_auth("acct-w", "work@example.com", "w-old", refreshed="2026-11-01T00:00:00Z"))
        self.run_cli("sync", "codex")
        self.assertFalse(aside.exists())
        kept = [p.read_bytes() for p in (self.root / "codex/work").glob(".replaced-*.json")]
        self.assertTrue(any(b"w-old" in data for data in kept))

    def test_without_hard_links_an_unsaved_login_is_never_dropped(self):
        from firstchair import accounts

        self.profile("codex", "home", codex_auth("acct-h", "home@example.com", "h"))
        default = self.default("codex", codex_auth("acct-x", "stranger@example.com", "only-copy"))
        real_link = os.link

        def no_links(source, target, *a, **k):
            if not default.exists():  # A session writes the default during the refused switch.
                default.write_bytes(codex_auth("acct-y", "late@example.com", "late"))
            raise PermissionError("no hard links on this filesystem")

        with patch.object(accounts.os, "link", side_effect=no_links):
            code, _, _ = self.run_cli("use", "codex", "home")
        self.assertEqual(code, 2)
        self.assertIs(os.link, real_link)
        everything = b"".join(p.read_bytes() for p in self.state.rglob("*") if p.is_file()) + default.read_bytes()
        self.assertIn(b"only-copy", everything)

    def test_old_switch_records_and_mixed_claims_still_match(self):
        from firstchair.accounts import identify, stale_running

        self.started = {4242: "boot-1:100"}
        self.assertEqual(stale_running({"stale": [{"pid": 4242, "started": "100"}]}), 1)
        sub_only = identify("codex", codex_auth("ws", "me@example.com", "a"))
        both = json.loads(codex_auth("ws", "me@example.com", "b", user="user-1"))
        both_identity = identify("codex", json.dumps(both).encode())
        self.assertTrue(sub_only.matches(both_identity), "no shared claim: email and workspace decide")
        other = identify("codex", codex_auth("ws", "me@example.com", "c", user="user-2"))
        self.assertFalse(both_identity.matches(other), "the same claim naming another user")
        # One user signed in with Google on one copy and a password on the other.
        google, password = (json.loads(codex_auth("ws", "me@example.com", n, user="user-1")) for n in "gp")
        for data, sub in ((google, "google-oauth2|1"), (password, "auth0|1")):
            head, body, sig = data["tokens"]["id_token"].split(".")
            claims = json.loads(base64.urlsafe_b64decode(body + "=="))
            claims["sub"] = sub
            data["tokens"]["id_token"] = ".".join(
                (head, base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode(), sig))
        self.assertTrue(identify("codex", json.dumps(google).encode()).matches(
            identify("codex", json.dumps(password).encode())))

    def test_default_home_inside_profiles_is_refused(self):
        work = self.profile("codex", "work", codex_auth("acct-w", "work@example.com", "w"))
        with patch.dict(os.environ, {"CODEX_HOME": str(work.parent)}):
            code, _, err = self.run_cli("use", "codex", "work")
        self.assertEqual(code, 2)
        self.assertIn("unset it", err)


def copilot_config(*logins: str, last: str | None = None, extra: dict | None = None) -> bytes:
    """A Copilot config.json, with the comment header Copilot writes."""
    users = [{"host": "https://github.com", "login": login, "kind": "githubDotCom"} for login in logins]
    chosen = next((u for u in users if u["login"] == last), users[0] if users else None)
    body = {"firstLaunchAt": "2026-11-08T00:00:00Z", "loggedInUsers": users, **(extra or {})}
    if chosen:
        body["lastLoggedInUser"] = chosen
    return b"// User settings belong in settings.json.\n// This file is managed automatically.\n" + json.dumps(body).encode()


@unittest.skipUnless(hasattr(os, "getuid"), "POSIX account permissions")
class CopilotUseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.state = base / "state"
        self.state.mkdir(mode=0o700)
        self.home = base / "home/.copilot"
        environment = patch.dict(os.environ, {
            "HOME": str(base / "home"), "XDG_STATE_HOME": str(self.state), "COPILOT_HOME": str(self.home),
        })
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("running_sessions", "calling_sessions"):
            patcher = patch(f"firstchair.accounts.{name}", return_value=[])
            patcher.start()
            self.addCleanup(patcher.stop)

    def profile(self, name: str, data: bytes) -> Path:
        path = profile_home("copilot", name, create=True) / "config.json"
        path.write_bytes(data)
        return path

    def run_cli(self, *argv: str) -> tuple[int, dict, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["auth", *argv])
        return code, json.loads(out.getvalue()) if out.getvalue() else {}, err.getvalue()

    def test_use_points_the_default_at_the_profile_user_and_keeps_the_rest(self):
        self.profile("work", copilot_config("work-user"))
        self.profile("home", copilot_config("home-user"))
        self.home.mkdir(parents=True)
        default = self.home / "config.json"
        default.write_bytes(copilot_config("home-user", extra={"banner": "never"}))
        code, payload, _ = self.run_cli("use", "copilot", "work")
        self.assertEqual(code, 0)
        self.assertEqual(payload["previous"]["profile"], "home")
        self.assertFalse(payload["already"])
        text = default.read_bytes()
        self.assertTrue(text.startswith(b"// User settings"))
        from firstchair.accounts import split_jsonc

        config = split_jsonc(text)[1]
        self.assertEqual(config["lastLoggedInUser"]["login"], "work-user")
        self.assertEqual(sorted(u["login"] for u in config["loggedInUsers"]), ["home-user", "work-user"])
        self.assertEqual(config["banner"], "never")
        self.assertEqual(default.stat().st_mode & 0o777, 0o600)
        record = json.loads((self.state / "firstchair/accounts/copilot/.last-use.json").read_text())
        self.assertEqual((record["source"], record["profile"]), ("user", "work"))
        from firstchair.accounts import use_signin

        use_signin("copilot", "home", None, source="auto", reason="work: active over 5h line")
        record = json.loads((self.state / "firstchair/accounts/copilot/.last-use.json").read_text())
        self.assertEqual((record["source"], record["reason"]), ("auto", "work: active over 5h line"))
        self.run_cli("use", "copilot", "work")
        code, current, _ = self.run_cli("current", "copilot")
        self.assertEqual((code, current["profile"], current["email"]), (0, "work", "work-user"))
        code, again, _ = self.run_cli("use", "copilot", "work")
        self.assertTrue(again["already"])

    def test_an_unknown_default_needs_save_current(self):
        self.profile("work", copilot_config("work-user"))
        self.home.mkdir(parents=True)
        (self.home / "config.json").write_bytes(copilot_config("stranger"))
        code, _, err = self.run_cli("use", "copilot", "work")
        self.assertEqual(code, 2)
        self.assertIn("--save-current", err)
        code, payload, _ = self.run_cli("use", "copilot", "work", "--save-current", "stranger")
        self.assertEqual((code, payload["previous"]["profile"]), (0, "stranger"))
        code, listed, _ = self.run_cli("list")
        self.assertIn({"provider": "copilot", "profile": "stranger"}, listed["profiles"])

    def test_a_profile_without_a_user_is_refused_and_nothing_is_written(self):
        self.profile("empty", b"// nothing\n{}")
        code, _, err = self.run_cli("use", "copilot", "empty")
        self.assertEqual(code, 2)
        self.assertIn("no signed-in copilot user", err)
        self.assertFalse((self.home / "config.json").exists())

    def test_a_plain_text_token_moves_with_its_user(self):
        self.profile("work", copilot_config("work-user", extra={"copilotTokens": {"https://github.com:work-user": "T"}}))
        self.run_cli("use", "copilot", "work")
        from firstchair.accounts import split_jsonc

        config = split_jsonc((self.home / "config.json").read_bytes())[1]
        self.assertEqual(config["copilotTokens"], {"https://github.com:work-user": "T"})

    def test_sessions_on_copilot_are_found_through_node(self):
        from firstchair.accounts import _is_provider_command

        loader = "/x/lib/node_modules/@github/copilot/npm-loader.js"
        self.assertTrue(_is_provider_command("copilot", ["node", loader], "/usr/bin/node"))
        self.assertFalse(_is_provider_command("copilot", ["node", "/x/other.js"], "/usr/bin/node"))



if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(hasattr(os, "getuid"), "POSIX process ownership")
class SessionScanTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.proc = Path(folder.name) / "proc"
        self.home = Path(folder.name) / "home/.codex"
        self.home.mkdir(parents=True)

    def process(self, pid: int, argv: list[str], env: dict[str, str], *, exe: str = "", ppid: int = 1):
        entry = self.proc / str(pid)
        entry.mkdir(parents=True)
        (entry / "cmdline").write_bytes(b"\0".join(arg.encode() for arg in argv) + b"\0")
        (entry / "environ").write_bytes(b"".join(f"{k}={v}".encode() + b"\0" for k, v in env.items()))
        (entry / "status").write_text(f"Name:\tx\nPPid:\t{ppid}\n")
        if exe:
            (entry / "exe").symlink_to(exe)

    def scan(self, provider: str = "codex", home: Path | None = None) -> list[int] | None:
        return running_sessions(provider, home=home or self.home, proc_root=self.proc, platform="linux")

    def test_finds_codex_and_grok_sessions_on_the_default_home(self):
        self.process(100, ["codex"], {"HOME": "/home/someone"}, exe="/opt/codex/vendor/codex")
        self.process(101, ["/usr/bin/node", "--no-warnings", "/usr/lib/node_modules/@openai/codex/bin/codex"], {})
        self.process(102, ["codex", "app-server"], {"CODEX_HOME": str(self.home)})
        self.process(103, ["codex"], {"CODEX_HOME": "/elsewhere/profile"})  # A named profile.
        self.process(104, ["python3", "-m", "firstchair", "auth", "use", "codex", "work"], {})
        self.process(105, ["/usr/bin/node", "/srv/app/server.js"], {})
        (self.proc / "self").mkdir()
        self.assertEqual(self.scan(), [100, 101, 102])
        grok_home = self.home.parent / ".grok"
        self.process(200, ["/home/someone/.grok/bin/grok"], {})
        self.process(201, ["grok"], {"GROK_HOME": str(grok_home)})
        self.process(202, ["grok"], {"GROK_HOME": "/elsewhere"})
        self.assertEqual(self.scan("grok", grok_home), [200, 201])

    def test_grok_build_as_it_really_runs(self):
        # ~/.grok/bin/grok and ~/.grok/bin/agent link to ~/.grok/downloads/grok-<os>-<arch>.
        grok_home = self.home.parent / ".grok"
        real = "/home/someone/.grok/downloads/grok-linux-x86_64"
        self.process(300, ["grok-linux-x86_64"], {}, exe=real)
        self.process(301, ["/home/someone/.grok/bin/agent", "--print"], {})
        self.process(302, ["agent"], {}, exe="/usr/bin/some-other-agent")  # Not Grok.
        self.process(303, ["grok-linux-x86_64"], {"GROK_HOME": "/elsewhere"}, exe=real)
        self.assertEqual(self.scan("grok", grok_home), [300, 301])

    def test_skips_our_own_process_and_its_parents(self):
        me, parent = os.getpid(), os.getpid() + 100000
        self.process(me, ["python3", "firstchair"], {}, ppid=parent)
        self.process(parent, ["codex"], {}, ppid=1)  # A Codex session ran this command.
        self.process(parent + 1, ["codex"], {})
        self.assertEqual(self.scan(), [parent + 1])
        # The calling session doesn't block, but it is reported: it keeps its old account too.
        with patch.object(sys, "platform", "linux"):
            self.assertEqual(calling_sessions("codex", home=self.home, proc_root=self.proc), [parent])

    def test_start_time_tells_a_reused_pid_apart(self):
        self.process(4242, ["codex"], {})
        fields = ["S", *map(str, range(4, 22)), "8675309", "0"]  # starttime is field 22
        (self.proc / "4242/stat").write_text(f"4242 (co de) {' '.join(fields)}\n")
        self.assertEqual(process_started(4242, proc_root=self.proc, platform="linux"), "8675309")
        self.assertIsNone(process_started(4343, proc_root=self.proc, platform="linux"))
        mac = process_started(4242, proc_root=self.proc, platform="darwin",
                              run_ps=lambda pid: "Mon Dec  7 09:00:00 2026\n")
        self.assertEqual(mac, "Mon Dec  7 09:00:00 2026")
        self.assertIsNone(process_started(4242, platform="darwin", run_ps=lambda pid: ""))
        self.assertIsNone(process_started(4242, proc_root=self.proc, platform="win32"))

    def test_start_time_carries_the_boot_id(self):
        self.process(4242, ["codex"], {})
        fields = ["S", *map(str, range(4, 22)), "8675309", "0"]
        (self.proc / "4242/stat").write_text(f"4242 (codex) {' '.join(fields)}\n")
        (self.proc / "sys/kernel/random").mkdir(parents=True)
        (self.proc / "sys/kernel/random/boot_id").write_text("boot-1\n")
        self.assertEqual(process_started(4242, proc_root=self.proc, platform="linux"), "boot-1:8675309")

    def test_macos_skips_and_finds_the_calling_session(self):
        from firstchair.accounts import _ps_ancestors, _scan_ps

        me = os.getpid()
        parents = {me: 900, 900: 800, 800: 1}
        self.assertEqual(_ps_ancestors(lambda pid: parents.get(pid, 0)), {me, 900, 800})
        output = "  800 /opt/homebrew/bin/codex TERM=x\n  700 /opt/homebrew/bin/codex TERM=x\n"
        family = {me, 900, 800}
        self.assertEqual(_scan_ps("codex", self.home, output, ancestors=family), [700])
        self.assertEqual(_scan_ps("codex", self.home, output, ancestors=family, callers=True), [800])

    def test_macos_reads_ps_and_unknown_platforms_report_none(self):
        output = (
            f"  300 /opt/homebrew/bin/codex CODEX_HOME={self.home} TERM=xterm\n"
            "  301 /opt/homebrew/bin/codex CODEX_HOME=/elsewhere TERM=xterm\n"
            "  302 /usr/local/bin/node /usr/local/bin/codex PATH=/usr/bin\n"
            "  303 /bin/zsh -l\n"
        )
        found = running_sessions("codex", home=self.home, proc_root=self.proc, platform="darwin",
                                 run_ps=lambda: output)
        self.assertEqual(found, [300, 302])

        def broken() -> str:
            raise OSError("no ps")

        self.assertIsNone(running_sessions("codex", home=self.home, proc_root=self.proc,
                                           platform="darwin", run_ps=broken))
        self.assertIsNone(running_sessions("codex", home=self.home, proc_root=self.proc, platform="win32"))
