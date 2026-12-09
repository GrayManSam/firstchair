import json
import tempfile
import time
import unittest
from pathlib import Path

from firstchair import consent
from firstchair.codex_jsonl import codex_failure
from firstchair.delegation import worker_failure
from firstchair.fallback import is_transient
from firstchair.grok_jsonl import grok_failure
from firstchair.provider import ProviderError
from firstchair.switcher import DEFAULTS, Candidate, assess, decide

# Claude Code 2.1.340's dialog, wrapped and padded the way a terminal screen shows it.
CLAUDE_SCREEN = """
  Using      samuel@example.invalid
  Started as hello@example.invalid
  Continuing this conversation in a new account shares its history, including
  the files that Claude read, with that account.
  > Continue this session as samuel@example.invalid
    Continue, and don’t ask again for hello@example.invalid
    Change login
"""


class DetectTests(unittest.TestCase):
    def test_claude_account_dialog(self) -> None:
        self.assertIsNotNone(consent.detect(CLAUDE_SCREEN))
        self.assertIsNotNone(consent.detect(CLAUDE_SCREEN.encode()))

    def test_wrapped_text_matches(self) -> None:
        self.assertIsNotNone(consent.detect("Please   Agree\n and   continue"))

    def test_ordinary_text_does_not_match(self) -> None:
        for text in ("", None, "Continue with the next file", "Rate limit reached", "ok, continuing"):
            self.assertIsNone(consent.detect(text))

    def test_transient_so_another_account_takes_over(self) -> None:
        self.assertTrue(is_transient(consent.CODE))


class ProviderFailureTests(unittest.TestCase):
    def test_codex(self) -> None:
        line = json.dumps({"type": "turn.failed", "error": {"message": "You must accept the terms to continue"}})
        self.assertEqual(codex_failure(line.encode()), consent.CODE)

    def test_grok(self) -> None:
        line = json.dumps({"type": "error", "message": "Session started with a different account"})
        self.assertEqual(grok_failure(line.encode()), consent.CODE)

    def test_claude(self) -> None:
        from firstchair.accounts import claude_failure
        from firstchair.claude_json import parse_claude_json

        out = json.dumps({"type": "result", "is_error": True, "result": "Continue this session as x?"})
        self.assertEqual(claude_failure(out), consent.CODE)
        with self.assertRaises(ProviderError) as caught:
            parse_claude_json(out.encode(), version="2.1.329", returncode=1)
        self.assertEqual(str(caught.exception), consent.CODE)

    def test_worker_reads_stderr_but_not_replies(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            runtime = Path(folder)
            # A model reply quoting the phrase is not a consent question.
            reply = json.dumps({"type": "item.completed", "item": {"text": "agree and continue"}})
            (runtime / "stdout.log").write_text(reply)
            (runtime / "stderr.log").write_text("")
            self.assertEqual(worker_failure("codex", 1, runtime), "provider_exit")
            (runtime / "stderr.log").write_text("Agree and continue to use this account? [y/N]")
            self.assertEqual(worker_failure("codex", 1, runtime), consent.CODE)
            self.assertEqual(worker_failure("agy", 1, runtime), consent.CODE)


class SwitcherTests(unittest.TestCase):
    def ready(self, name: str, used: int) -> Candidate:
        now = time.time()
        return assess(Candidate(name, windows=[[used, 300, None]], allowed=True, observed_at=now), 70, now)

    def test_never_switches_to_an_account_waiting_on_consent(self) -> None:
        now = time.time()
        waiting = Candidate("b", windows=[[0, 300, None]], allowed=True, observed_at=now, problem=consent.CODE)
        assess(waiting, 70, now)
        self.assertEqual(waiting.flag, "needs consent")
        decision = decide(self.ready("a", 95), [waiting], dict(DEFAULTS), running=False, now=now, last_switch=None)
        self.assertNotEqual(decision.kind, "switch")

    def test_active_waiting_on_consent_is_left_for_the_person(self) -> None:
        now = time.time()
        active = assess(Candidate("a", problem=consent.CODE), 70, now)
        decision = decide(active, [self.ready("b", 5)], dict(DEFAULTS), running=False, now=now, last_switch=None)
        self.assertEqual(decision.kind, "none")
        self.assertIn("consent", decision.reason)


class ProbeTests(unittest.TestCase):
    def test_quota_remembers_consent(self) -> None:
        from unittest import mock

        from firstchair import quota
        from firstchair.tty_probe import ConsentRequired

        with mock.patch.object(quota, "_read_quota", side_effect=ConsentRequired("x")):
            self.assertIsNone(quota.read_quota("grok", "work"))
        self.assertEqual(quota.last_problem("grok", "work"), consent.CODE)
        with mock.patch.object(quota, "_read_quota", return_value=object()):
            quota.read_quota("grok", "work")
        self.assertIsNone(quota.last_problem("grok", "work"))


if __name__ == "__main__":
    unittest.main()
