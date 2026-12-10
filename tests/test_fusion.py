"""GitHub Copilot Fusion and Copilot's "Switch to Copilot Fusion mode?" rate-limit question.

Every fixture is synthetic: invented executables, model names and transcripts.
No provider is run and no prompt is sent.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from firstchair import consent, fusion, outcomes
from firstchair import delegation as delegate
from firstchair.cli import main
from firstchair.conductor import read_score
from firstchair.copilot_jsonl import parse_copilot_jsonl, usage_models
from firstchair.fallback import is_transient
from firstchair.provider import ProviderError
from firstchair.rotation import rests

COPILOT = "1.0.117"

# Copilot's rate-limit dialog as a terminal draws it (wording from `copilot help limits`).
SWITCH_SCREEN = """
  You've hit the rate limit for this model.
  Switch to Copilot   Fusion mode?
  > Yes
    Yes, and always switch when rate limited (saves a setting)
    No
"""

# Answers --version and `config fusionTier`, and runs one invented prompt-mode turn.
FAKE_COPILOT = """\
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--version"]:
    print("GitHub Copilot CLI " + os.environ.get("FAKE_COPILOT_VERSION", "1.0.117") + ".")
    sys.exit(0)
if args == ["config", "fusionTier"]:
    tier = os.environ.get("FAKE_FUSION_TIER")
    if not tier:
        sys.exit(1)
    print(tier)
    sys.exit(0)
if "FAKE_COPILOT_ARGV" in os.environ:
    Path(os.environ["FAKE_COPILOT_ARGV"]).write_text(json.dumps({
        "argv": args, "auto_tier": os.environ.get("COPILOT_AUTO_TIER"),
    }))
usage = os.environ.get("FAKE_COPILOT_USAGE")
if usage:
    Path(args[args.index("--usage-output-file") + 1]).write_text(usage)
if "FAKE_COPILOT_SWITCH" in os.environ:
    print(json.dumps({"type": "error", "data": {"message": os.environ["FAKE_COPILOT_SWITCH"]}}))
    sys.exit(1)
model = os.environ.get("FAKE_COPILOT_MODEL", "auto")
print(json.dumps({"type": "assistant.message", "data": {
    "content": "## Summary\\nInvented fusion reply", "toolRequests": [], "model": model}}))
print(json.dumps({"type": "result", "exitCode": 0}))
"""


def metrics(**outputs: int) -> str:
    return json.dumps({"modelMetrics": {
        name.replace("_", "-"): {"usage": {"inputTokens": 10 * count, "outputTokens": count}}
        for name, count in outputs.items()
    }})


class ResolveTests(unittest.TestCase):
    def test_shorthand_and_flag_name_the_same_thing(self):
        self.assertEqual(fusion.resolve("copilot", "fusion:high", None), ("fusion", "high"))
        self.assertEqual(fusion.resolve("copilot", "fusion", "max"), ("fusion", "max"))
        self.assertEqual(fusion.resolve("copilot", "FUSION:Standard", "standard"), ("fusion", "standard"))
        self.assertEqual(fusion.resolve("copilot", "fusion", None), ("fusion", None))

    def test_a_tier_alone_implies_fusion(self):
        self.assertEqual(fusion.resolve("copilot", None, "high"), ("fusion", "high"))

    def test_other_models_pass_through(self):
        self.assertEqual(fusion.resolve("copilot", "model-a", None), ("model-a", None))
        self.assertEqual(fusion.resolve("codex", "model-a", None), ("model-a", None))
        self.assertEqual(fusion.resolve("codex", None, None), (None, None))

    def test_unknown_or_conflicting_tiers_are_refused(self):
        for model, tier in (("fusion:ultra", None), ("fusion:", None), ("fusion", "fast"),
                            ("fusion:high", "max"), ("model-a", "high")):
            with self.subTest(model=model, tier=tier), self.assertRaises(fusion.FusionError):
                fusion.resolve("copilot", model, tier)

    def test_fusion_belongs_to_copilot_only(self):
        for provider in ("codex", "claude", "grok", "agy"):
            for model, tier in (("fusion", None), ("fusion:high", None), (None, "high")):
                with (self.subTest(provider=provider, model=model, tier=tier),
                      self.assertRaisesRegex(fusion.FusionError, "GitHub Copilot option")):
                    fusion.resolve(provider, model, tier)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.bin = Path(tempfile.mkdtemp(prefix="firstchair-fusion-")).resolve()
        self.addCleanup(shutil.rmtree, self.bin, ignore_errors=True)
        path = self.bin / "copilot"
        path.write_text(f"#!{sys.executable}\n{FAKE_COPILOT}")
        path.chmod(0o755)

    def env(self, **extra: str) -> dict[str, str]:
        return {"PATH": str(self.bin), **extra}

    def test_a_copilot_older_than_1_0_106_is_refused(self):
        with self.assertRaisesRegex(fusion.FusionError, "1.0.106 or later; this is 1.0.105"):
            fusion.preflight(self.env(FAKE_COPILOT_VERSION="1.0.105"), None)

    def test_an_unreadable_version_is_refused(self):
        with self.assertRaisesRegex(fusion.FusionError, "could not read"):
            fusion.preflight(self.env(FAKE_COPILOT_VERSION="nonsense"), None)
        with self.assertRaisesRegex(fusion.FusionError, "not on PATH"):
            fusion.preflight({"PATH": str(self.bin / "missing")}, None)

    def test_a_requested_tier_must_match_the_setting(self):
        self.assertEqual(fusion.preflight(self.env(FAKE_FUSION_TIER="high"), "high"), "high")
        with self.assertRaises(fusion.FusionError) as caught:
            fusion.preflight(self.env(FAKE_FUSION_TIER="standard"), "max")
        self.assertIn("copilot config fusionTier max", str(caught.exception))
        self.assertIn("'standard'", str(caught.exception))
        with self.assertRaisesRegex(fusion.FusionError, "is not set"):
            fusion.preflight(self.env(), "high")

    def test_plain_fusion_reports_the_configured_tier(self):
        self.assertEqual(fusion.preflight(self.env(FAKE_FUSION_TIER="max"), None), "max")
        self.assertIsNone(fusion.preflight(self.env(), None))
        self.assertIsNone(fusion.preflight(self.env(FAKE_FUSION_TIER="bogus"), None))


class RecordedModelTests(unittest.TestCase):
    def test_usage_models_most_output_first(self):
        self.assertEqual(usage_models(metrics(model_b=5, model_a=50).encode()), ["model-a", "model-b"])

    def test_malformed_usage_names_no_models(self):
        for raw in (None, b"", b"{", b"[]", b'{"modelMetrics": 1}',
                    b'{"modelMetrics": {"bad name!": {"usage": {"outputTokens": 1}}}}',
                    b'{"modelMetrics": {"m": {"usage": {"outputTokens": -1}}}}'):
            with self.subTest(raw=raw):
                self.assertEqual(usage_models(raw), [])

    def test_routed_models_are_recorded_and_router_names_are_not(self):
        self.assertEqual(fusion.recorded_models("high", "auto", ["model-a", "auto", "model-b"]),
                         ("model-a", ["model-a", "model-b"]))
        self.assertEqual(fusion.recorded_models("high", "model-c", []), ("model-c", ["model-c"]))

    def test_without_a_named_model_the_run_records_fusion_and_its_tier(self):
        self.assertEqual(fusion.recorded_models("high", "fusion", ["auto"]), ("fusion:high", []))
        self.assertEqual(fusion.recorded_models(None, None, []), ("fusion", []))


class WorkerCommandTests(unittest.TestCase):
    def test_fusion_is_passed_as_the_model_and_the_tier_is_not_an_argument(self):
        job = delegate.Job(provider="copilot", mode="read", name="n", repo=Path("/r"), worktree=Path("/w"),
                           log_dir=Path("/l"), timeout=1, model="fusion", fusion_tier="high")
        argv, _ = delegate.build_command(job, Path("/rt/prompt.md"), Path("/o"))
        self.assertEqual(argv[argv.index("--model") + 1], "fusion")
        self.assertNotIn("high", argv)
        self.assertFalse(any("tier" in arg for arg in argv))


class SwitchQuestionTests(unittest.TestCase):
    def test_the_dialog_is_a_rate_limit_not_a_consent_question(self):
        self.assertIsNotNone(consent.detect_switch(SWITCH_SCREEN))
        self.assertIsNotNone(consent.detect_switch("Switch to auto mode?"))
        self.assertIsNone(consent.detect(SWITCH_SCREEN))
        self.assertEqual(consent.code(SWITCH_SCREEN), "rate_limited")
        self.assertEqual(consent.code("Agree and continue"), consent.CODE)
        self.assertIsNone(consent.code("Switch to the next file"))

    def test_another_account_or_provider_takes_the_stage(self):
        self.assertTrue(is_transient(consent.RATE_LIMIT_CODE))
        self.assertTrue(rests(consent.RATE_LIMIT_CODE))

    def test_parser_reports_rate_limited(self):
        error = {"type": "error", "data": {"message": "Rate limited. Switch to Copilot Fusion mode?"}}
        session = {"type": "session.error", "data": {"message": "Switch to Copilot Fusion mode?"}}
        reply = {"type": "assistant.message", "data": {"content": "x", "toolRequests": []}}
        done = {"type": "result", "exitCode": 0}
        for events, code in (([error], 1), ([reply, error, done], 0), ([reply, session, done], 0)):
            output = "\n".join(json.dumps(event) for event in events).encode()
            with self.subTest(events=events), self.assertRaisesRegex(ProviderError, "^rate_limited$"):
                parse_copilot_jsonl(output, version=COPILOT, returncode=code)

    def test_a_reply_quoting_the_question_is_just_a_reply(self):
        quoted = {"type": "assistant.message", "data": {
            "content": 'Copilot may ask "Switch to Copilot Fusion mode?"', "toolRequests": []}}
        output = "\n".join(json.dumps(event) for event in (quoted, {"type": "result", "exitCode": 0})).encode()
        self.assertIn("Switch", parse_copilot_jsonl(output, version=COPILOT, returncode=0).text)
        with self.assertRaisesRegex(ProviderError, "^provider_exit$"):
            parse_copilot_jsonl(output, version=COPILOT, returncode=1)

    def test_worker_failure_and_timeout(self):
        with tempfile.TemporaryDirectory() as folder:
            runtime = Path(folder)
            (runtime / "stdout.log").write_text("")
            (runtime / "stderr.log").write_text(SWITCH_SCREEN)
            self.assertEqual(delegate.worker_failure("copilot", 1, runtime), "rate_limited")
            self.assertEqual(delegate.switch_on_timeout("copilot", runtime), "rate_limited")
            self.assertIsNone(delegate.switch_on_timeout("codex", runtime))
            (runtime / "stderr.log").write_text("")
            self.assertIsNone(delegate.switch_on_timeout("copilot", runtime))
            quoted = {"type": "assistant.message", "data": {"content": "Switch to auto mode?"}}
            (runtime / "stdout.log").write_text(json.dumps(quoted))
            self.assertIsNone(delegate.switch_on_timeout("copilot", runtime))
            self.assertEqual(delegate.worker_failure("copilot", 1, runtime), "provider_exit")

    @unittest.skipUnless(os.name == "posix", "pseudo-terminal probe")
    def test_the_usage_probe_never_answers_the_dialog(self):
        from firstchair.tty_probe import RateLimitSwitch, ask

        with tempfile.TemporaryDirectory() as folder:
            answered = Path(folder) / "answered"
            script = Path(folder) / "fake"
            script.write_text(
                f"#!{sys.executable}\nimport sys, select\n"
                f"sys.stdout.write({SWITCH_SCREEN!r}); sys.stdout.flush()\n"
                "if select.select([sys.stdin], [], [], 3)[0]:\n"
                f"    open({str(answered)!r}, 'w').write(sys.stdin.read(1))\n"
            )
            script.chmod(0o755)
            with self.assertRaises(RateLimitSwitch):
                ask([str(script)], {"PATH": os.environ["PATH"]}, "/usage",
                    ready=lambda screen: True, answered=lambda screen: True, timeout=5, quiet=0.2)
            self.assertFalse(answered.exists())


class FusionWorkerTests(unittest.TestCase):
    """A Copilot Fusion worker end to end, with an invented copilot executable."""

    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="firstchair-fusion-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)
        self.repo = self.temp / "repo"
        self.repo.mkdir()
        self._git("init", "-q", "-b", "main")
        (self.repo / "README.md").write_text("invented project\n")
        self._git("add", "README.md")
        self._git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                  "commit", "-q", "-m", "init")
        bin_dir = self.temp / "bin"
        bin_dir.mkdir()
        path = bin_dir / "copilot"
        path.write_text(f"#!{sys.executable}\n{FAKE_COPILOT}")
        path.chmod(0o755)
        self.argv_file = self.temp / "argv.json"
        environment = {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FIRSTCHAIR_WORKTREE_ROOT": str(self.temp / "worktrees"),
            "FIRSTCHAIR_SESSION": "fixture-session",
            "XDG_STATE_HOME": str(self.temp / "state"),
            "COPILOT_HOME": str(self.temp / "copilot-home"),
            "FAKE_COPILOT_ARGV": str(self.argv_file),
            "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        }
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("COPILOT_AUTO_TIER", None)

    def _git(self, *args):
        return subprocess.run(
            ("git", "-C", str(self.repo), *args), check=True, capture_output=True, text=True
        ).stdout

    def _main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["delegate", "--repo", str(self.repo), *argv])
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_shows_the_tier(self):
        os.environ["FAKE_FUSION_TIER"] = "high"
        code, out, error = self._main("run", "copilot", "--model", "fusion:high", "--dry-run")
        self.assertEqual(code, 0, error)
        planned = json.loads(out)
        self.assertEqual((planned["model"], planned["fusion_tier"]), ("fusion", "high"))

    def test_refusals_happen_before_a_worker_starts(self):
        os.environ["FAKE_FUSION_TIER"] = "standard"
        cases = (
            (("run", "copilot", "--fusion-tier", "max", "Review"), "copilot config fusionTier max"),
            (("run", "codex", "--model", "fusion:high", "Review"), "GitHub Copilot option"),
            (("run", "copilot", "--model", "fusion:ultra", "Review"), "unknown Copilot Fusion tier"),
            (("run", "auto", "--fusion-tier", "high", "Review"), "explicit worker"),
        )
        for argv, message in cases:
            with self.subTest(argv=argv):
                code, _, error = self._main(*argv)
                self.assertEqual(code, 2)
                self.assertIn(message, error)
        os.environ["FAKE_COPILOT_VERSION"] = "1.0.105"
        code, _, error = self._main("run", "copilot", "--model", "fusion", "Review")
        self.assertEqual(code, 2)
        self.assertIn("1.0.106 or later", error)
        self.assertFalse(self.argv_file.exists())

    def test_a_fusion_run_records_the_models_copilot_named(self):
        os.environ.update(FAKE_FUSION_TIER="high", FAKE_COPILOT_USAGE=metrics(model_a=40, model_b=4))
        code, out, error = self._main("run", "copilot", "--fusion-tier", "high", "--name", "fused", "Review")
        self.assertEqual(code, 0, error + out)
        summary = json.loads(out)
        self.assertEqual(summary["fusion"], {"tier": "high", "models": ["model-a", "model-b"]})
        launched = json.loads(self.argv_file.read_text())
        self.assertEqual(launched["argv"][launched["argv"].index("--model") + 1], "fusion")
        self.assertIsNone(launched["auto_tier"])
        event = outcomes.read(delegate.ledger_state(self.repo))[-1]
        self.assertEqual((event["model_requested"], event["model_used"]), ("fusion", "model-a"))
        self.assertEqual((event["fusion_tier"], event["models_used"]), ("high", ["model-a", "model-b"]))

    def test_without_named_models_the_run_records_fusion_and_its_tier(self):
        os.environ["FAKE_FUSION_TIER"] = "max"
        code, out, error = self._main("run", "copilot", "--model", "fusion", "--name", "plain", "Review")
        self.assertEqual(code, 0, error + out)
        event = outcomes.read(delegate.ledger_state(self.repo))[-1]
        self.assertEqual((event["model_used"], event["fusion_tier"], event["models_used"]),
                         ("fusion:max", "max", []))

    def test_the_switch_question_fails_the_worker_as_rate_limited(self):
        os.environ["FAKE_COPILOT_SWITCH"] = "You've hit the rate limit. Switch to Copilot Fusion mode?"
        code, out, error = self._main("run", "copilot", "--name", "limited", "Review")
        self.assertEqual(code, 1, error)
        summary = json.loads(out)
        self.assertEqual((summary["status"], summary["failure"]), ("failed", "rate_limited"))


class ScoreTests(unittest.TestCase):
    def score(self, *parts: dict) -> Path:
        folder = Path(tempfile.mkdtemp(prefix="firstchair-fusion-score-"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = folder / "score.json"
        path.write_text(json.dumps({"parts": list(parts)}), encoding="utf-8")
        return path

    def test_a_copilot_part_may_use_fusion(self):
        parts = read_score(self.score({"name": "p", "seat": "copilot", "mode": "read", "task": "t", "model": "fusion:high"})).parts
        self.assertEqual(parts[0].model, "fusion:high")

    def test_fusion_on_another_seat_or_an_unknown_tier_is_refused(self):
        for seat, model in (("codex", "fusion"), ("copilot", "fusion:ultra")):
            with self.subTest(seat=seat, model=model), self.assertRaisesRegex(delegate.DelegateError, "Fusion"):
                read_score(self.score({"name": "p", "seat": seat, "mode": "read", "task": "t", "model": model}))


if __name__ == "__main__":
    unittest.main()


class RotationTierTests(unittest.TestCase):
    def test_rotation_skips_an_account_set_to_another_fusion_tier(self):
        from unittest import mock

        from firstchair import delegation

        seats = [delegation.Account("copilot", None), delegation.Account("copilot", "work")]
        with (
            mock.patch.object(delegation, "list_profiles", return_value=[{"provider": "copilot", "profile": "work"}]),
            mock.patch.object(delegation.Rotation, "choose", return_value=(seats, [])),
        ):
            choice = delegation.choose_account("copilot", accept=lambda account: account.profile == "work")
            self.assertEqual(choice.account.profile, "work")
            # None accepted: the best account stays, so the Fusion check can say why.
            choice = delegation.choose_account("copilot", accept=lambda account: False)
            self.assertIsNone(choice.account.profile)
            self.assertIsNone(delegation.choose_account("copilot").account.profile)
