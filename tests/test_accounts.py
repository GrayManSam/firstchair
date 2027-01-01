import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from firstchair.accounts import account_environment, claude_failure, profile_home
from firstchair.cli import main


@unittest.skipUnless(hasattr(os, "getuid"), "POSIX account permissions")
class AccountTests(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.state = Path(state.name)
        environment = patch.dict(os.environ, {"XDG_STATE_HOME": state.name})
        environment.start()
        self.addCleanup(environment.stop)

    def test_each_account_has_its_own_private_provider_home(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "invented"}):
            for provider, variable in (("codex", "CODEX_HOME"),
                                       ("claude", "CLAUDE_CONFIG_DIR"), ("grok", "GROK_HOME")):
                work = account_environment(provider, "work", create=True)
                personal = account_environment(provider, "personal", create=True)
                self.assertNotEqual(work[variable], personal[variable])
                self.assertNotIn("OPENAI_API_KEY", work)
                self.assertEqual(Path(work[variable]).stat().st_mode & 0o777, 0o700)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["auth", "list"]), 0)
        self.assertEqual(len(json.loads(output.getvalue())["profiles"]), 6)

    def test_device_auth_uses_native_commands_for_codex_and_grok(self):
        for provider in ("codex", "grok"):
            with (
                patch("firstchair.accounts.shutil.which", return_value="/fake/" + provider),
                patch("firstchair.accounts.sys.stdin.isatty", return_value=True),
                patch("firstchair.accounts.subprocess.run") as run,
            ):
                run.return_value.returncode = 0
                self.assertEqual(main(["auth", "login", provider, "work", "--device-auth"]), 0)
                self.assertEqual(run.call_args.args[0], (provider, "login", "--device-auth"))

    def test_a_fresh_sign_in_ends_the_account_rest(self):
        from firstchair import rotation

        ledger = rotation.ledger_path()
        for key in ("codex:work", "codex:other"):
            rotation.record(ledger, key, rotation.Policy(), now=rotation.time.time(), error="authorization_failed")
        with (
            patch("firstchair.accounts.shutil.which", return_value="/fake/codex"),
            patch("firstchair.accounts.sys.stdin.isatty", return_value=True),
            patch("firstchair.accounts.subprocess.run") as run,
        ):
            run.return_value.returncode = 1
            self.assertEqual(main(["auth", "login", "codex", "work"]), 1)
            self.assertIsNotNone(rotation.read_ledger(ledger)["codex:work"]["cooldown_until"])
            run.return_value.returncode = 0
            self.assertEqual(main(["auth", "login", "codex", "work"]), 0)
        accounts = rotation.read_ledger(ledger)
        self.assertIsNone(accounts["codex:work"]["cooldown_until"])
        # Only the account that signed in is cleared.
        self.assertIsNotNone(accounts["codex:other"]["cooldown_until"])

    def test_claude_probe_returns_only_classification(self):
        payload = {"type": "result", "is_error": True, "api_error_status": 429,
                   "result": "invented private data"}
        result = subprocess.CompletedProcess([], 1, stdout=json.dumps(payload))
        output = io.StringIO()
        with (
            patch("firstchair.accounts.shutil.which", return_value="/fake/claude"),
            patch("firstchair.accounts.subprocess.run", return_value=result),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(main(["auth", "check", "claude", "--probe"]), 1)
        self.assertEqual(json.loads(output.getvalue()), {"provider": "claude", "status": "rate_limited"})

    def test_codex_probe_runs_a_real_turn_so_a_revoked_sign_in_fails(self):
        # Issue #41: `auth check codex P` said authenticated for revoked
        # profiles. --probe asks for a reply through the same path a run uses.
        from firstchair import live
        from firstchair.provider import ProviderError
        from firstchair.usage import Reply, Usage

        for name in ("revoked", "hello-county", "samuel-county"):
            profile_home("codex", name, create=True)

        def ask(seat, prompt):
            self.assertEqual(seat.provider, "codex")
            self.assertIn("FIRSTCHAIR_SMOKE_OK", prompt)
            if seat.profile == "revoked":
                raise ProviderError("provider_exit")
            return Reply("FIRSTCHAIR_SMOKE_OK\n", Usage("measured", 1, 1))

        for name, code, status in (
            ("revoked", 1, "provider_exit"), ("hello-county", 0, "ready"), ("samuel-county", 0, "ready"),
        ):
            output = io.StringIO()
            with (
                self.subTest(profile=name),
                patch("firstchair.accounts.shutil.which", return_value="/fake/codex"),
                patch.object(live.LiveProvider, "ask", ask),
                contextlib.redirect_stdout(output),
            ):
                self.assertEqual(main(["auth", "check", "codex", name, "--probe"]), code)
                self.assertEqual(json.loads(output.getvalue()), {"provider": "codex", "status": status})

    def test_a_probe_reply_other_than_the_fixed_one_is_not_ready(self):
        from firstchair import live
        from firstchair.usage import Reply, Usage

        output = io.StringIO()
        with (
            patch("firstchair.accounts.shutil.which", return_value="/fake/codex"),
            patch.object(live.LiveProvider, "ask", return_value=Reply("something else", Usage("measured", 1, 1))),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(main(["auth", "check", "codex", "--probe"]), 1)
        self.assertEqual(json.loads(output.getvalue()), {"provider": "codex", "status": "malformed_response"})

    def test_profiles_reject_traversal_symlinks_and_shared_permissions(self):
        with self.assertRaisesRegex(ValueError, "profile names"):
            profile_home("codex", "../elsewhere", create=True)
        home = profile_home("codex", "work", create=True)
        home.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "private"):
            profile_home("codex", "work")
        (home.parent / "personal").symlink_to(home, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlinks"):
            profile_home("codex", "personal")

    def test_storage_rejects_git_checkouts(self):
        (self.state / ".git").mkdir()
        (self.state / ".git/HEAD").write_text("ref: refs/heads/main\n")
        with self.assertRaisesRegex(ValueError, "outside Git"):
            profile_home("codex", "work", create=True)


class ClaudeFailureTests(unittest.TestCase):
    def test_structured_rate_limit_and_authorization(self):
        for status, reason in (
            (429, "rate_limited"), (401, "authorization_failed"), (529, "provider_unavailable"),
            (500, "provider_exit"), ("429", "provider_exit"),
        ):
            payload = {"type": "result", "is_error": True, "api_error_status": status}
            self.assertEqual(claude_failure(json.dumps(payload)), reason)
        self.assertEqual(claude_failure("429 in unstructured output"), "provider_exit")
