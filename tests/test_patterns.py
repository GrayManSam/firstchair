import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from firstchair.cli import main
from firstchair.patterns import (
    INVALID_VERDICT,
    PatternSession,
    parse_verdict,
    resolve_team,
)
from firstchair.provider import ProviderError
from firstchair.state_listing import list_runs
from firstchair.usage import Reply, Usage

try:
    import textual  # noqa: F401
except ImportError:
    if os.environ.get("FIRSTCHAIR_REQUIRE_TUI") == "1":
        raise
    textual = None

TASK = "Plan the sorting of sample cards."

# A fake CLI for Codex, Claude Code and Grok Build. The reply names the kind of
# stage it was asked for (read from the prompt) and the provider that answered.
FAKE_PROVIDER = r"""
import json
import os
from pathlib import Path
import sys

provider = Path(sys.argv[0]).name
args = sys.argv[1:]
fixture = Path(os.environ["FIRSTCHAIR_TEST_FIXTURE"])

def emit(event):
    print(json.dumps(event))

call = {"provider": provider, "args": args}
if "--version" not in args:
    call["stdin"] = sys.stdin.read()
    if "--prompt-file" in args:
        call["prompt_file"] = Path(args[args.index("--prompt-file") + 1]).read_text(encoding="utf-8")
prompt = call.get("stdin", "") + call.get("prompt_file", "")
markers = (
    ("read-only judge", "judge"), ("A judge scored", "repair"), ("independent critic", "critic"),
    ("Revise your draft", "revise"), ("drafting an answer", "draft"),
    ("Answer the task below directly", "answer"), ("Reviewer's feedback", "result"),
    ("independent reviewer", "review"), ("lead engineer in a multi-model review", "plan"),
)
kind = next((name for marker, name in markers if marker in prompt), "unknown")
call["kind"] = kind
with (fixture / "calls.jsonl").open("a", encoding="utf-8") as log:
    print(json.dumps(call), file=log)

if "--version" in args:
    print({
        "codex": "codex-cli 0.171.0",
        "claude": "2.1.329 (Claude Code)",
        "grok": "grok 1.0.77 (000000000000) [stable]",
    }[provider])
    sys.exit(0)

text = f"{kind} by {provider}"
if kind == "judge":
    score = os.environ.get("FIRSTCHAIR_TEST_SCORE", "4")
    judged = sum(
        1 for line in (fixture / "calls.jsonl").read_text(encoding="utf-8").splitlines()
        if json.loads(line).get("kind") == "judge"
    )
    if score == "invalid" or (score == "invalid_once" and judged == 1):
        text = "Looks fine to me, score 4."
    else:
        number = 4 if score == "invalid_once" else int(score)
        text = json.dumps({"score": number, "reason": f"reason from {provider}"})

if os.environ.get("FIRSTCHAIR_TEST_SLEEP") == kind:
    # A stage that hangs, for interrupt tests. The test reads this pid.
    (fixture / f"pid-{provider}").write_text(str(os.getpid()), encoding="utf-8")
    import time
    time.sleep(60)

failing = os.environ.get("FIRSTCHAIR_TEST_FAIL", "")
if failing == f"{provider}:{kind}":
    if provider == "claude":
        emit({"type": "result", "subtype": "error_during_execution",
              "is_error": True, "api_error_status": 429, "result": "Fixture error"})
        sys.exit(1)
    sys.exit(3)

if provider == "codex":
    emit({"type": "thread.started", "thread_id": "fixture-thread"})
    emit({"type": "turn.started"})
    emit({"type": "item.completed",
          "item": {"id": "fixture-item", "type": "agent_message", "text": text}})
    emit({"type": "turn.completed", "usage": {"input_tokens": 11, "output_tokens": 3}})
elif provider == "claude":
    emit({"type": "result", "subtype": "success", "is_error": False, "result": text,
          "usage": {"input_tokens": 11, "output_tokens": 3}})
else:
    emit({"type": "text", "data": text})
    emit({"type": "usage", "usage": {"input_tokens": 11, "output_tokens": 3}})
    emit({"type": "end", "stopReason": "end_turn"})
"""


class PatternCLITests(unittest.TestCase):
    session = "fixture-session"

    def setUp(self):
        self.fixture = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.fixture / "runs"
        for provider in ("codex", "claude", "grok"):
            script = self.fixture / provider
            script.write_text(f"#!{sys.executable}\n{FAKE_PROVIDER}", encoding="utf-8")
            script.chmod(0o700)
        # Only the fake CLIs are on PATH, so no real provider is ever found.
        self.enterContext(patch.dict(os.environ, {
            "PATH": str(self.fixture),
            "HOME": str(self.fixture / "home"),
            "CODEX_HOME": str(self.fixture / "codex-home"),
            "CLAUDE_CONFIG_DIR": str(self.fixture / "claude-home"),
            "GROK_HOME": str(self.fixture / "grok-home"),
            "FIRSTCHAIR_TEST_FIXTURE": str(self.fixture),
        }))

    def cli(self, *args, expected=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(["--state-dir", str(self.state), "--session", self.session, *args])
        self.assertEqual(code, expected, stderr.getvalue() or stdout.getvalue())
        return stdout.getvalue(), stderr.getvalue()

    def run_task(self, *options, expected=0):
        stdout, stderr = self.cli("run", *options, TASK, expected=expected)
        return json.loads(stdout), stderr

    def model_calls(self, since=0):
        path = self.fixture / "calls.jsonl"
        if not path.exists():
            return []
        calls = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [call for call in calls[since:] if "--version" not in call["args"]]

    def all_calls(self):
        path = self.fixture / "calls.jsonl"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def saved(self, record):
        path = self.state / f"{record['run_id']}.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved, record)
        return saved

    # -- stage order ------------------------------------------------------------

    def test_single_answers_in_one_stage(self):
        record, _ = self.run_task("--pattern", "single", "--provider", "codex")
        self.saved(record)
        self.assertEqual((record["schema_version"], record["pattern"]), (2, "single"))
        self.assertEqual((record["status"], record["stage"]), ("completed", "answer"))
        self.assertEqual(list(record["stages"]), ["answer"])
        self.assertEqual(record["result"], "answer by codex")
        self.assertEqual([(c["provider"], c["kind"]) for c in self.model_calls()], [("codex", "answer")])
        stage = record["stages"]["answer"]
        self.assertEqual(stage["usage"], {"provenance": "measured", "input_tokens": 11, "output_tokens": 3})
        self.assertIn("model", stage)
        self.assertIsInstance(stage["seconds"], float)
        self.assertIn("started_at", stage)

    def test_cascade_accepts_a_draft_scored_at_the_threshold(self):
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_SCORE": "3"}):
            record, _ = self.run_task(
                "--pattern", "cascade", "--provider", "grok", "--judge", "claude", "--escalate", "codex",
            )
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["result"], "draft by grok")
        self.assertEqual([(c["provider"], c["kind"]) for c in self.model_calls()],
                         [("grok", "draft"), ("claude", "judge")])
        self.assertEqual(list(record["stages"]), ["draft", "judge"])
        self.assertEqual(record["cascade"], {
            "accept_score": 3, "score": 3, "reason": "reason from claude", "decision": "accept",
        })
        self.assertEqual(record["stages"]["judge"]["score"], 3)
        self.assertEqual(record["stage"], "escalate")

    def test_cascade_escalates_a_draft_scored_below_the_threshold(self):
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_SCORE": "2"}):
            record, _ = self.run_task(
                "--pattern", "cascade", "--provider", "grok", "--judge", "claude", "--escalate", "codex",
            )
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["result"], "repair by codex")
        calls = self.model_calls()
        self.assertEqual([(c["provider"], c["kind"]) for c in calls],
                         [("grok", "draft"), ("claude", "judge"), ("codex", "repair")])
        self.assertIn("reason from claude", calls[2]["stdin"])
        self.assertIn("draft by grok", calls[2]["stdin"])
        self.assertEqual(record["cascade"]["decision"], "escalate")
        self.assertEqual(list(record["stages"]), ["draft", "judge", "escalate"])

    def test_accept_score_moves_the_threshold(self):
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_SCORE": "3"}):
            record, _ = self.run_task(
                "--pattern", "cascade", "--provider", "grok", "--judge", "claude", "--accept-score", "4",
            )
        # The escalation seat defaults to the judge.
        self.assertEqual(record["result"], "repair by claude")
        self.assertEqual(record["cascade"]["accept_score"], 4)

    def test_invalid_judge_json_twice_fails_the_run_and_never_accepts(self):
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_SCORE": "invalid"}):
            record, _ = self.run_task(
                "--pattern", "cascade", "--provider", "grok", "--judge", "claude", expected=1,
            )
        self.saved(record)
        self.assertEqual((record["status"], record["stage"], record["error"]),
                         ("failed", "judge", INVALID_VERDICT))
        self.assertNotIn("result", record)
        self.assertEqual([c["kind"] for c in self.model_calls()], ["draft", "judge", "judge"])
        self.assertEqual(record["stages"]["judge"]["verdict_error"], "invalid_json")
        self.assertEqual(record["cascade"]["decision"], "failed")
        # Not a usage failure, so it cannot be resumed into an accept.
        _, stderr = self.cli("resume", record["run_id"], expected=1)
        self.assertIn("only an interrupted run or a usage failure", stderr)

    def test_one_invalid_judge_reply_is_retried_once(self):
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_SCORE": "invalid_once"}):
            record, _ = self.run_task("--pattern", "cascade", "--provider", "grok", "--judge", "claude")
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["cascade"]["score"], 4)
        self.assertIs(record["stages"]["judge"]["retried"], True)
        self.assertIn("score 4", record["stages"]["judge"]["rejected_text"])
        retry = self.model_calls()[2]
        self.assertIn("not a JSON object", retry["stdin"])

    def test_critique_drafts_runs_critics_and_revises_with_every_critique(self):
        record, stderr = self.run_task(
            "--pattern", "critique", "--provider", "codex", "--critic", "claude", "--critic", "grok",
        )
        self.assertEqual(stderr.count("warning"), 0)
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["result"], "revise by codex")
        kinds = [(c["provider"], c["kind"]) for c in self.model_calls()]
        self.assertEqual(kinds[0], ("codex", "draft"))
        self.assertCountEqual(kinds[1:3], [("claude", "critic"), ("grok", "critic")])
        self.assertEqual(kinds[3], ("codex", "revise"))
        revise_prompt = self.model_calls()[3]["stdin"]
        self.assertIn("critic by claude", revise_prompt)
        self.assertIn("critic by grok", revise_prompt)
        self.assertEqual(set(record["stages"]), {"draft", "critic-1", "critic-2", "revise"})
        self.assertEqual(record["stages"]["critic-1"]["provider"], "claude")
        self.assertEqual(record["stages"]["critic-2"]["provider"], "grok")
        roles = {(item["provider"], tuple(item["roles"])) for item in record["roster"]}
        self.assertEqual(roles, {("codex", ("lead",)), ("claude", ("critic-1",)), ("grok", ("critic-2",))})
        stdout, _ = self.cli("status", record["run_id"])
        self.assertEqual(json.loads(stdout), record)

    def test_ctrl_c_during_parallel_critics_stops_their_clis(self):
        import signal
        import threading
        import time

        if threading.current_thread() is not threading.main_thread():
            self.skipTest("a signal reaches only the main thread")
        pids = [self.fixture / "pid-claude", self.fixture / "pid-grok"]

        def interrupt():
            deadline = time.monotonic() + 30
            while not all(path.exists() for path in pids) and time.monotonic() < deadline:
                time.sleep(0.05)
            time.sleep(0.2)
            os.kill(os.getpid(), signal.SIGINT)

        threading.Thread(target=interrupt, daemon=True).start()
        clock = time.monotonic()
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_SLEEP": "critic"}):
            record, _ = self.run_task(
                "--pattern", "critique", "--provider", "codex", "--critic", "claude", "--critic", "grok",
                expected=1,
            )
        # The critics sleep for 60 seconds; Ctrl-C must not wait for them.
        self.assertLess(time.monotonic() - clock, 30)
        self.assertEqual(record["status"], "interrupted")
        self.assertNotIn("critic-1", record["stages"])
        for path in pids:
            with self.assertRaises(ProcessLookupError):
                os.kill(int(path.read_text(encoding="utf-8")), 0)

    def test_critics_are_capped_at_three(self):
        _, stderr = self.cli(
            "run", "--pattern", "critique", "--provider", "codex", "--critic", "claude",
            "--critic", "grok", "--critic", "codex", "--critic", "claude:other", TASK, expected=1,
        )
        self.assertIn("at most 3 critics", stderr)
        self.assertFalse(self.state.exists())

    def test_a_critic_from_the_drafters_provider_warns_but_runs(self):
        record, stderr = self.run_task(
            "--pattern", "critique", "--provider", "codex", "--critic", "codex", "--critic", "claude",
        )
        self.assertEqual(record["status"], "completed")
        self.assertIn("warning: critic-1 (codex) is the same provider as the drafter", stderr)
        self.assertEqual(len(record["warnings"]), 1)

    def test_pattern_options_are_checked(self):
        cases = (
            (("--pattern", "single", "--provider", "codex", "--judge", "claude"), "--judge"),
            (("--pattern", "review", "--provider", "codex", "--critic", "claude"), "--critic"),
            (("--pattern", "single", "--provider", "codex", "--reviewer", "claude"), "--reviewer"),
            (("--pattern", "cascade", "--demo"), "live --provider"),
            (("--pattern", "cascade", "--provider", "synthetic"), "live --provider"),
            (("--effort-preset", "max", "--demo"), "--demo"),
            (("--pattern", "cascade", "--provider", "codex", "--accept-score", "6"), "1 through 5"),
            ((), "one of --demo, --provider or --effort-preset"),
        )
        for options, message in cases:
            with self.subTest(options=options):
                _, stderr = self.cli("run", *options, TASK, expected=1)
                self.assertIn(message, stderr)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.model_calls(), [])

    # -- presets and dry run ------------------------------------------------------

    def test_dry_run_shows_the_resolved_preset_plan_without_a_model_call(self):
        stdout, _ = self.cli("run", "--effort-preset", "max", "--dry-run", TASK)
        plan = json.loads(stdout)
        self.assertEqual((plan["status"], plan["pattern"], plan["selection"]), ("planned", "critique", "preset"))
        seats = {seat["role"]: seat for seat in plan["plan"]["seats"]}
        self.assertEqual({role: seat["provider"] for role, seat in seats.items()},
                         {"lead": "claude", "critic-1": "codex", "critic-2": "grok"})
        self.assertIn("preset max", seats["lead"]["why"])
        self.assertIn("another vendor", seats["critic-1"]["why"])
        self.assertEqual(plan["plan"]["stages"], ["draft", "critique", "revise"])
        self.assertEqual(plan["permissions"], "read-only")
        self.assertEqual(set(plan["roles"]), {"lead", "critic-1", "critic-2"})
        self.assertFalse(self.state.exists())
        self.assertEqual(self.model_calls(), [])

    def test_dry_run_of_an_explicit_cascade_names_each_seat_and_why(self):
        stdout, _ = self.cli(
            "run", "--pattern", "cascade", "--provider", "grok", "--reviewer", "claude", "--dry-run", TASK,
        )
        plan = json.loads(stdout)
        self.assertEqual(plan["selection"], "explicit")
        self.assertEqual(plan["plan"]["accept_score"], 3)
        self.assertEqual(
            [(seat["role"], seat["provider"], seat["why"]) for seat in plan["plan"]["seats"]],
            [("lead", "grok", "--provider"), ("judge", "claude", "default: the reviewer (--reviewer)"),
             ("escalate", "claude", "default: the judge")],
        )

    def test_explicit_flags_override_the_preset(self):
        stdout, _ = self.cli(
            "run", "--effort-preset", "high", "--provider", "codex", "--judge", "grok", "--dry-run", TASK,
        )
        seats = {seat["role"]: seat for seat in json.loads(stdout)["plan"]["seats"]}
        self.assertEqual((seats["lead"]["provider"], seats["lead"]["why"]), ("codex", "--provider"))
        self.assertEqual((seats["judge"]["provider"], seats["judge"]["why"]), ("grok", "--judge"))
        self.assertEqual(seats["escalate"]["provider"], "claude")
        stdout, _ = self.cli("run", "--effort-preset", "max", "--pattern", "single", "--dry-run", TASK)
        self.assertEqual(json.loads(stdout)["pattern"], "single")

    def test_preset_runs_the_standard_single_pattern(self):
        record, _ = self.run_task("--effort-preset", "standard")
        self.assertEqual((record["pattern"], record["result"]), ("single", "answer by claude"))

    # -- resume and records ------------------------------------------------------

    def test_resume_mid_cascade_runs_only_the_unfinished_stage(self):
        # One seat holds every role, so when it runs out at the repair nobody can take over.
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_SCORE": "2", "FIRSTCHAIR_TEST_FAIL": "claude:repair"}):
            failed, stderr = self.run_task("--pattern", "cascade", "--provider", "claude", expected=1)
        self.assertIn("warning: the judge (claude) is the same provider as the drafter", stderr)
        self.assertEqual((failed["status"], failed["stage"], failed["error"]), ("failed", "escalate", "rate_limited"))
        self.assertEqual(set(failed["stage_outputs"]), {"draft", "judge"})
        self.assertEqual(failed["cascade"]["decision"], "escalate")
        stdout, _ = self.cli("runs")
        summary = next(item for item in json.loads(stdout)["runs"] if item["run_id"] == failed["run_id"])
        self.assertEqual(summary, {
            "run_id": failed["run_id"], "status": "failed", "stage": "escalate",
            "session": self.session, "pattern": "cascade",
        })
        before = len(self.all_calls())
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_SCORE": "2"}):
            stdout, _ = self.cli("resume", failed["run_id"], "--retry-exhausted")
        record = json.loads(stdout)
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["result"], "repair by claude")
        self.assertEqual([(c["provider"], c["kind"]) for c in self.model_calls(before)], [("claude", "repair")])
        self.assertEqual(record["stages"]["draft"]["text"], "draft by claude")
        self.assertEqual(record["cascade"]["score"], 2)
        self.assertEqual(record["exhausted"], [])

    def test_escalation_falls_back_to_a_seat_other_than_the_drafter(self):
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_SCORE": "2", "FIRSTCHAIR_TEST_FAIL": "claude:repair"}):
            record, _ = self.run_task(
                "--pattern", "cascade", "--provider", "grok", "--judge", "codex", "--escalate", "claude",
            )
        self.assertEqual(record["result"], "repair by codex")
        self.assertEqual(record["exhausted"], [{
            "provider": "claude", "profile": None, "error": "rate_limited", "stage": "escalate",
        }])

    def test_a_critic_out_of_usage_hands_its_critique_to_another_vendor(self):
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_FAIL": "claude:critic"}):
            failed, _ = self.run_task(
                "--pattern", "critique", "--provider", "codex", "--critic", "grok", "--critic", "claude",
            )
        # Claude ran out of usage; Grok, from another vendor than the drafter, took its critique.
        self.assertEqual(failed["status"], "completed")
        self.assertEqual(failed["stages"]["critic-2"]["provider"], "grok")
        self.assertEqual(failed["exhausted"][0]["stage"], "critic-2")

    def test_text_format_shows_the_judge_and_decision(self):
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_SCORE": "2"}):
            stdout, _ = self.cli(
                "run", "--pattern", "cascade", "--provider", "grok", "--judge", "claude",
                "--format", "text", TASK,
            )
        self.assertIn("## Draft (grok)", stdout)
        self.assertIn("## Judge (claude)", stdout)
        self.assertIn("Judge score 2/5, accepted at 3 or more: escalate", stdout)
        self.assertIn("## Result\n\nrepair by claude", stdout)

    # -- backward compatibility ---------------------------------------------------

    def test_explicit_review_pattern_matches_the_default(self):
        default, _ = self.run_task("--provider", "codex", "--reviewer", "grok")
        explicit, _ = self.run_task("--pattern", "review", "--provider", "codex", "--reviewer", "grok")
        for record in (default, explicit):
            self.assertEqual(record["pattern"], "review")
            self.assertEqual(list(record["stages"]), ["plan", "review", "synthesize"])
            self.assertEqual([item["roles"] for item in record["roster"]], [["lead"], ["reviewer"]])
        kinds = [(c["provider"], c["kind"]) for c in self.model_calls()]
        self.assertEqual(kinds, [("codex", "plan"), ("grok", "review"), ("codex", "result")] * 2)
        stdout, _ = self.cli("run", "--pattern", "review", "--provider", "codex", "--dry-run", TASK)
        plan = json.loads(stdout)
        self.assertEqual(plan["stages"], {"plan": "lead", "review": "reviewer", "synthesize": "lead"})

    def test_an_old_version_1_record_still_lists_and_resumes(self):
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_FAIL": "claude:review"}):
            failed, _ = self.run_task("--provider", "codex", "--reviewer", "claude", "--fallback", "grok")
        self.assertEqual(failed["status"], "completed")
        # Rewrite a stopped run the way 0.1.0a8 saved it: version 1, no pattern, no timing.
        with patch.dict(os.environ, {"FIRSTCHAIR_TEST_FAIL": "claude:plan"}):
            stopped, _ = self.run_task("--provider", "claude", expected=1)
        path = self.state / f"{stopped['run_id']}.json"
        old = json.loads(path.read_text(encoding="utf-8"))
        old["schema_version"] = 1
        del old["pattern"]
        path.write_text(json.dumps(old), encoding="utf-8")
        listed = {item["run_id"]: item for item in list_runs(self.state)}
        self.assertNotIn("pattern", listed[stopped["run_id"]])
        self.assertEqual(listed[failed["run_id"]]["pattern"], "review")
        stdout, _ = self.cli("resume", stopped["run_id"], "--provider", "codex")
        record = json.loads(stdout)
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["schema_version"], 1)
        self.assertEqual([stage["provider"] for stage in record["stages"].values()], ["codex"] * 3)

    def test_a_demo_run_still_works_without_a_pattern(self):
        record, _ = self.run_task("--demo")
        self.assertEqual((record["pattern"], record["status"], record["stage"]), ("review", "completed", "synthesize"))


class ResolveTeamTests(unittest.TestCase):
    def team(self, preset, installed, **options):
        asked = []

        def verified():
            asked.append(True)
            return list(installed)

        team = resolve_team(pattern=options.pop("pattern", None), preset=preset,
                            lead=options.pop("lead", None), verified=verified, **options)
        return team, asked

    def roles(self, team):
        return {seat.role: seat.provider for seat in team.seats}

    def test_standard_is_single_with_the_first_verified_provider(self):
        team, _ = self.team("standard", ["grok", "codex"])
        self.assertEqual((team.pattern, self.roles(team)), ("single", {"lead": "codex"}))

    def test_high_is_cascade_with_an_efficient_drafter_and_another_vendor_judging(self):
        team, _ = self.team("high", ["claude", "codex", "grok"])
        self.assertEqual(team.pattern, "cascade")
        self.assertEqual(self.roles(team), {"lead": "grok", "judge": "claude", "escalate": "claude"})
        self.assertEqual(team.accept_score, 3)
        self.assertEqual(team.warnings, [])

    def test_max_takes_up_to_three_critics_from_other_vendors(self):
        team, _ = self.team("max", ["agy", "copilot", "grok", "codex", "claude"])
        self.assertEqual(self.roles(team), {
            "lead": "claude", "critic-1": "codex", "critic-2": "grok", "critic-3": "copilot",
        })
        team, _ = self.team("max", ["copilot", "codex"])
        self.assertEqual(self.roles(team), {"lead": "codex", "critic-1": "copilot"})

    def test_max_with_one_vendor_uses_it_and_warns(self):
        team, _ = self.team("max", ["codex"])
        self.assertEqual(self.roles(team), {"lead": "codex", "critic-1": "codex"})
        self.assertEqual(len(team.warnings), 1)
        team, _ = self.team("high", ["codex"])
        self.assertEqual(self.roles(team), {"lead": "codex", "judge": "codex", "escalate": "codex"})
        self.assertIn("same provider as the drafter", team.warnings[0])

    def test_no_verified_provider_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "firstchair doctor"):
            self.team("standard", [])

    def test_explicit_seats_skip_the_inventory(self):
        team, asked = self.team(None, ["claude"], pattern="cascade", lead=("codex", None),
                                judge=("grok", "work"))
        self.assertEqual(asked, [])
        self.assertEqual(team.get("judge").profile, "work")
        self.assertEqual(team.get("escalate").spec(), ("grok", "work"))

    def test_without_a_preset_the_pattern_defaults_to_review(self):
        team, _ = self.team(None, [], lead=("codex", None))
        self.assertEqual(team.pattern, "review")
        self.assertEqual(self.roles(team), {"lead": "codex", "reviewer": "codex"})


class VerdictTests(unittest.TestCase):
    def test_strict_verdicts(self):
        self.assertEqual(parse_verdict('{"score": 3, "reason": "ok"}'), {"score": 3, "reason": "ok"})
        self.assertEqual(parse_verdict('```json\n{"score": 5, "reason": " fine "}\n```'),
                         {"score": 5, "reason": "fine"})
        for text in (
            "", "score 4", '{"score": 4}', '{"score": 4, "reason": "x", "extra": 1}',
            '{"score": true, "reason": "x"}', '{"score": 0, "reason": "x"}', '{"score": 6, "reason": "x"}',
            '{"score": 4.0, "reason": "x"}', '{"score": 4, "reason": " "}',
            '{"score": 4, "score": 2, "reason": "x"}', '{"score": 4, "reason": "x"} trailing',
            'Here it is: {"score": 4, "reason": "x"}', '{"score": NaN, "reason": "x"}',
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_verdict(text)


class _Seat:
    def __init__(self, provider, profile=None, replies=()):
        self.provider = provider
        self.profile = profile
        self.version = "fixture"
        self.workspace = None
        self.replies = list(replies)

    def ask(self, prompt):
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Reply(reply, Usage("measured", 2, 1), model=f"{self.provider}-model")


class PatternSessionTests(unittest.TestCase):
    def test_three_parallel_critics_each_record_a_stage(self):
        lead = _Seat("codex", replies=["draft", "final"])
        critics = [_Seat(name, replies=[f"note from {name}"]) for name in ("claude", "grok", "copilot")]
        roles = {"lead": lead, **{f"critic-{n}": seat for n, seat in enumerate(critics, 1)}}
        session = PatternSession(lead, critics[0], tuple(critics[1:]), pattern="critique", roles=roles)
        value = TASK
        for name, step in session.steps():
            value = step(value)
        self.assertEqual(value, "final")
        self.assertEqual(session.attempted, 5)
        self.assertEqual([session.stages[f"critic-{n}"]["provider"] for n in (1, 2, 3)],
                         ["claude", "grok", "copilot"])
        self.assertEqual(session.stages["critic-3"]["model"], "copilot-model")
        self.assertEqual(session.details()["usage"], {
            "provenance": "measured", "input_tokens": 10, "output_tokens": 5,
        })


    def test_a_judge_retry_keeps_the_rejected_calls_tokens(self):
        lead = _Seat("codex", replies=["draft"])
        judge = _Seat("claude", replies=["not json", '{"score": 5, "reason": "fine"}'])
        roles = {"lead": lead, "judge": judge, "escalate": judge}
        session = PatternSession(lead, judge, (), pattern="cascade", roles=roles)
        value = TASK
        for _, step in session.steps():
            value = step(value)
        self.assertEqual(value, "draft")
        self.assertEqual(session.attempted, 3)
        self.assertEqual(session.stages["judge"]["calls"], 2)
        self.assertEqual(session.details()["usage"], {
            "provenance": "measured", "input_tokens": 6, "output_tokens": 3,
        })

    def test_a_judge_that_fails_twice_still_records_both_calls(self):
        lead = _Seat("codex", replies=["draft"])
        judge = _Seat("claude", replies=["not json", "still not json"])
        roles = {"lead": lead, "judge": judge, "escalate": judge}
        session = PatternSession(lead, judge, (), pattern="cascade", roles=roles)
        steps = dict(session.steps())
        draft = steps["draft"](TASK)
        with self.assertRaisesRegex(ProviderError, INVALID_VERDICT):
            steps["judge"](draft)
        self.assertEqual(session.stages["judge"]["rejected_text"], "not json")
        self.assertEqual(session.details()["usage"]["input_tokens"], 6)
        self.assertEqual(session.details()["usage"]["provenance"], "measured")

    def test_restored_critique_asks_only_the_unfinished_critic(self):
        lead = _Seat("codex", replies=["final"])
        done, pending = _Seat("claude"), _Seat("grok", replies=["late note"])
        roles = {"lead": lead, "critic-1": done, "critic-2": pending}
        session = PatternSession(lead, done, (pending,), pattern="critique", roles=roles)
        usage = {"provenance": "measured", "input_tokens": 2, "output_tokens": 1}
        session.restore({
            "task": TASK,
            "stage_outputs": {"draft": "the draft"},
            "stages": {
                "draft": {"provider": "codex", "profile": None, "text": "the draft", "usage": usage},
                "critic-1": {"provider": "claude", "profile": None, "text": "early note", "usage": usage},
            },
            "exhausted": [{"provider": "grok", "profile": None, "error": "rate_limited", "stage": "critic-2"}],
            "attempted": 3,
        })
        session.exhausted = []  # as --retry-exhausted does
        steps = dict(session.steps())
        critiques = steps["critique"]("the draft")
        self.assertIn("early note", critiques)
        self.assertIn("late note", critiques)
        self.assertEqual(done.replies, [])
        self.assertEqual(steps["revise"](critiques), "final")
        self.assertEqual(session.attempted, 5)


@unittest.skipIf(textual is None, "the console needs the tui extra")
class ConsoleRunLineTests(unittest.TestCase):
    def test_console_names_the_pattern_and_new_stage(self):
        from firstchair.console.engine import Run
        from firstchair.console.render import run_line
        from firstchair.console.theme import DARK, Palette

        palette = Palette.from_theme(DARK)
        line = run_line(Run("demo", "0123456789abcdef", "failed", "escalate", None, "cascade"), palette)
        self.assertIn("cascade · stage escalate", line.plain)
        line = run_line(Run("demo", "0123456789abcdef", "completed", "synthesize", None), palette)
        self.assertIn("demo · stage synthesize", line.plain)


if __name__ == "__main__":
    unittest.main()
