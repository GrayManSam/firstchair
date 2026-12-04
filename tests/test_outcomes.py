"""The outcome ledger, automatic verdicts, stats, evidence routing, presets and the bench."""

import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from firstchair import bench, conductor, outcomes
from firstchair import delegation as delegate
from firstchair.claude_json import main_model, parse_claude_json
from firstchair.cli import main

# Each fake prints its reply from an environment variable, appends its
# worktree's name to edited.txt in write mode, and saves the prompt it got.
FAKE_CODEX = """\
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.170.0")
    sys.exit(0)
if args[:1] == ["app-server"]:
    # Answers the two requests Firstchair sends to find the default model.
    for line in sys.stdin:
        message = json.loads(line)
        if message.get("id") != 2:
            continue
        if message["method"] == "config/read":
            result = {"config": {"model": os.environ.get("FAKE_CODEX_CONFIG_MODEL")}}
        elif message["method"] == "model/list":
            result = {"data": [{"id": "codex-other-fixture", "isDefault": False},
                               {"id": os.environ.get("FAKE_CODEX_DEFAULT", "codex-default-fixture"), "isDefault": True}]}
        else:
            sys.exit(1)
        print(json.dumps({"id": 2, "result": result}), flush=True)
        sys.exit(0)
    sys.exit(0)
prompt = sys.stdin.read()
cwd = Path(args[args.index("--cd") + 1])
if os.environ.get("FAKE_PROMPTS"):
    Path(os.environ["FAKE_PROMPTS"], cwd.name + ".txt").write_text(prompt)
if args[args.index("--sandbox") + 1] == "workspace-write":
    target = cwd / os.environ.get("FAKE_EDIT", "edited.txt")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a") as stream:
        stream.write("line written by " + cwd.name + "\\n")
reply = Path(args[args.index("--output-last-message") + 1])
reply.write_text(os.environ.get("FAKE_CODEX_REPLY", "## Summary\\nfake codex reply\\n"))
print('{"type":"thread.started","thread_id":"fixture"}')
model = args[args.index("--model") + 1] if "--model" in args else None
if model is not None and model == os.environ.get("FAKE_REFUSE_MODEL"):
    print(json.dumps({"type": "turn.failed", "error": {"message": "You have hit your usage limit."}}))
    sys.exit(1)
for event in (
    {"type": "turn.started"},
    {"type": "item.completed", "item": {"id": "fake", "type": "agent_message", "text": "Fixture"}},
    {"type": "turn.completed", "usage": {"input_tokens": 40, "output_tokens": 10}},
):
    print(json.dumps(event))
"""

FAKE_GROK = """\
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args[-1:] == ["--version"]:
    print("grok 1.0.77")
    sys.exit(0)
prompt = Path(args[args.index("--prompt-file") + 1]).read_text()
cwd = Path(args[args.index("--cwd") + 1])
if os.environ.get("FAKE_PROMPTS"):
    Path(os.environ["FAKE_PROMPTS"], cwd.name + ".txt").write_text(prompt)
print(json.dumps({
    "text": os.environ.get("FAKE_GROK_REPLY", "## Summary\\nfake grok"), "stopReason": "end_turn",
    **json.loads(os.environ.get("FAKE_GROK_EXTRA", "{}")),
}))
"""

FAKE_CLAUDE = """\
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--version"]:
    print("2.1.329 (Claude Code)")
    sys.exit(0)
prompt = sys.stdin.read()
if os.environ.get("FAKE_PROMPTS"):
    Path(os.environ["FAKE_PROMPTS"], Path.cwd().name + ".txt").write_text(prompt)
print(json.dumps({
    "type": "result", "subtype": "success", "is_error": False,
    "result": os.environ.get("FAKE_CLAUDE_REPLY", "fake claude reply"),
    "usage": {"input_tokens": 3, "output_tokens": 5},
    "modelUsage": {
        "claude-haiku-fixture": {"inputTokens": 9, "outputTokens": 2},
        "claude-main-fixture": {"inputTokens": 3, "outputTokens": 5},
    },
}))
"""

SENTINEL = "TASK-SENTINEL-not-in-ledger"


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="firstchair-outcomes-test-"))
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)
        self.repo = self.temp / "repo"
        self.repo.mkdir()
        self.bin = self.temp / "bin"
        self.bin.mkdir()
        self.prompts = self.temp / "prompts"
        self.prompts.mkdir()
        for name, body in (("codex", FAKE_CODEX), ("grok", FAKE_GROK), ("claude", FAKE_CLAUDE)):
            path = self.bin / name
            path.write_text(f"#!{sys.executable}\n{body}")
            path.chmod(0o755)
        environment = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "FIRSTCHAIR_WORKTREE_ROOT": str(self.temp / "worktrees"),
            "FIRSTCHAIR_SESSION": "fixture-session",
            "XDG_STATE_HOME": str(self.temp / "state"),
            "FAKE_PROMPTS": str(self.prompts),
            # The host's global gitignore must not decide what counts as an edit.
            "GIT_CONFIG_GLOBAL": os.devnull,
            # The host's global gitignore must not decide what counts as an edit.
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        }
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        delegate._versions.clear()
        self.addCleanup(delegate._versions.clear)
        self._git("init", "-q", "-b", "main")
        (self.repo / "README.md").write_text("invented project\n")
        self._git("add", "README.md")
        self._git("commit", "-q", "-m", "init")

    def _git(self, *args, cwd=None):
        return subprocess.run(
            ("git", "-C", str(cwd or self.repo), *args), check=True, capture_output=True, text=True,
        ).stdout

    def _cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def _delegate(self, *argv):
        return self._cli("delegate", "--repo", str(self.repo), *argv)

    def _conduct(self, *argv):
        return self._cli("conduct", "--repo", str(self.repo), *argv)

    def _ledger_text(self):
        path = outcomes.ledger_file(self.repo / ".firstchair")
        return path.read_text() if path.exists() else ""

    def _runs(self):
        return outcomes.runs(outcomes.read(self.repo / ".firstchair"))

    def _run(self, name):
        found = [run for run in self._runs() if run["name"] == name]
        self.assertTrue(found, f"no run {name}")
        return found[-1]

    def _score(self, payload, name="score.json"):
        path = self.temp / name
        path.write_text(json.dumps(payload))
        return str(path)


class LedgerTests(Fixture):
    def test_each_run_appends_an_outcome_without_task_or_reply_text(self):
        code, out, error = self._delegate(
            "run", "codex", f"{SENTINEL} fix it", "--mode", "write", "--name", "first",
            "--kind", "fix", "--prompt-template", "concise-1",
        )
        self.assertEqual(code, 0, error)
        summary = json.loads(out)
        run = self._run("first")
        self.assertEqual(run["run_id"], summary["run_id"])
        self.assertEqual(
            (run["provider"], run["kind"], run["mode"], run["status"], run["prompt_template"]),
            ("codex", "fix", "write", "completed", "concise-1"),
        )
        self.assertEqual(run["cli_version"], "0.170.0")
        self.assertEqual(run["total_tokens"], 50)
        self.assertEqual((run["edited_files"], run["lines_added"]), (1, 1))
        self.assertEqual(summary["edits"], {"files": 1, "added": 1, "removed": 0})
        ledger = self._ledger_text()
        self.assertNotIn(SENTINEL, ledger)
        self.assertNotIn("fake codex reply", ledger)
        self.assertNotIn("edited.txt", ledger)
        self.assertEqual(
            oct((self.repo / ".firstchair" / "ledger" / "outcomes.jsonl").stat().st_mode & 0o777), "0o600",
        )

    def test_an_unknown_kind_or_template_is_refused_before_a_worker_starts(self):
        with self.assertRaisesRegex(delegate.DelegateError, "kind must be one of"):
            delegate._resolve(mock.Mock(
                repo=str(self.repo), provider="codex", model=None, effort=None, profile=None,
                kind="vibes", route=None, lead="claude", mode="read", name="bad",
            ))
        self.assertEqual(self._ledger_text(), "")

    def test_the_concise_template_keeps_every_rule(self):
        self.assertEqual(self._delegate(
            "run", "codex", f"{SENTINEL}", "--name", "short", "--prompt-template", "concise-1",
        )[0], 0)
        prompt = (self.prompts / "short.txt").read_text()
        for rule in ("No git commit", "no package installs", ".firstchair/", "## Verification", "headless"):
            self.assertIn(rule, prompt)
        self.assertLess(len(prompt), len(delegate.PREAMBLE) + len(SENTINEL) + 400)

    def test_the_lead_verdict_joins_the_latest_run_and_beats_automatic_ones(self):
        self.assertEqual(self._delegate("run", "codex", "x", "--name", "judged")[0], 0)
        run_id = self._run("judged")["run_id"]
        state = self.repo / ".firstchair"
        outcomes.append(state, {"event": "verdict", "run_id": run_id, "verdict": "rejected", "by": "grade"})
        self.assertEqual(self._run("judged")["verdict"], "rejected")
        code, out, error = self._delegate("verdict", "judged", "accepted", "--tests", "pass", "--findings", "0")
        self.assertEqual(code, 0, error)
        self.assertEqual(json.loads(out)["run_id"], run_id)
        # A weaker judge arriving later does not overturn the lead.
        outcomes.append(state, {"event": "verdict", "run_id": run_id, "verdict": "rejected", "by": "merge"})
        run = self._run("judged")
        self.assertEqual((run["verdict"], run["verdict_by"], run["tests"]), ("accepted", "lead", "pass"))
        self.assertEqual(self._delegate("verdict", "judged", "revised")[0], 0)
        self.assertEqual(self._run("judged")["verdict"], "revised")
        code, _, error = self._delegate("--session", "other-session", "verdict", "judged", "accepted")
        self.assertEqual(code, 2)
        self.assertIn("session", error)
        code, _, error = self._delegate("verdict", "never-ran", "accepted")
        self.assertEqual(code, 2)
        self.assertIn("no run named", error)

    def test_a_check_command_records_the_tests_on_the_worker_edits(self):
        passing = f"{sys.executable} -c \"import pathlib,sys; sys.exit(0 if pathlib.Path('edited.txt').exists() else 1)\""
        code, out, error = self._delegate("run", "codex", "x", "--mode", "write", "--name", "green", "--check", passing)
        self.assertEqual(code, 0, error)
        self.assertEqual(json.loads(out)["check"]["tests"], "pass")
        self.assertEqual(self._run("green")["tests"], "pass")
        failing = f"{sys.executable} -c \"import sys; sys.exit(3)\""
        self.assertEqual(self._delegate("run", "codex", "x", "--mode", "write", "--name", "red", "--check", failing)[0], 0)
        self.assertEqual(self._run("red")["tests"], "fail")
        # A read worker has no edits to test.
        self.assertEqual(self._delegate("run", "codex", "x", "--name", "look", "--check", failing)[0], 0)
        self.assertNotIn("tests", self._run("look"))

    def test_edits_outside_the_declared_paths_are_counted(self):
        code, out, error = self._delegate(
            "run", "codex", "x", "--mode", "write", "--name", "scoped", "--path", "src",
        )
        self.assertEqual(code, 0, error)
        summary = json.loads(out)
        self.assertEqual(summary["out_of_scope"], ["edited.txt"])
        self.assertEqual(self._run("scoped")["out_of_scope"], 1)
        with mock.patch.dict(os.environ, {"FAKE_EDIT": "src/inside.txt"}):
            self.assertEqual(self._delegate(
                "run", "codex", "x", "--mode", "write", "--name", "inside", "--path", "./src/",
            )[0], 0)
        self.assertEqual(self._run("inside")["out_of_scope"], 0)
        with self.assertRaises(delegate.DelegateError):
            delegate.check_paths(["../outside"])
        self.assertTrue(delegate.paths_overlap(("src",), ("src/a.py",)))
        self.assertFalse(delegate.paths_overlap(("src/a",), ("src/ab",)))

    def test_claude_and_grok_report_the_model_that_did_most_of_the_work(self):
        self.assertEqual(self._delegate("run", "claude", "x", "--name", "which")[0], 0)
        self.assertEqual(self._run("which")["model_used"], "claude-main-fixture")
        self.assertIsNone(self._run("which")["model_requested"])
        self.assertIsNone(main_model({"modelUsage": {"bad name!": {"outputTokens": 1}}}))
        self.assertIsNone(main_model({"modelUsage": {"m": {"outputTokens": "1"}}}))
        envelope = json.dumps({
            "type": "result", "subtype": "success", "is_error": False, "result": "ok",
            "modelUsage": "not an object",
        }).encode()
        self.assertIsNone(parse_claude_json(envelope, version="2.1.329", returncode=0).model)
        # Grok names its model in the same modelUsage map, shaped like 1.0.77's output.
        extra = {"usage": {"input_tokens": 10, "output_tokens": 5}, "modelUsage": {
            "grok-fixture-build": {"inputTokens": 10, "outputTokens": 5, "modelCalls": 1},
        }}
        with mock.patch.dict(os.environ, {"FAKE_GROK_EXTRA": json.dumps(extra)}):
            self.assertEqual(self._delegate("run", "grok", "x", "--name", "grok-model")[0], 0)
        self.assertEqual(self._run("grok-model")["model_used"], "grok-fixture-build")
        # Without measured usage the version gate is unproven, so no model is read.
        bad = {**extra, "usage": {"input_tokens": -1, "output_tokens": 5}}
        with mock.patch.dict(os.environ, {"FAKE_GROK_EXTRA": json.dumps(bad)}):
            self.assertEqual(self._delegate("run", "grok", "x", "--name", "grok-unproven")[0], 0)
        self.assertIsNone(self._run("grok-unproven")["model_used"])
        # Codex names no model. Its default is a best guess, kept out of model_used.
        self.assertEqual(self._delegate("run", "codex", "x", "--name", "nomodel")[0], 0)
        run = self._run("nomodel")
        self.assertIsNone(run["model_used"])
        self.assertEqual((run["model_expected"], run["model_source"]), ("codex-default-fixture", "codex_default"))
        self.assertEqual(outcomes.model_label(run), "default")
        with mock.patch.dict(os.environ, {"FAKE_CODEX_CONFIG_MODEL": "codex-config-fixture"}):
            self.assertEqual(self._delegate("run", "codex", "x", "--name", "configured")[0], 0)
        self.assertEqual(self._run("configured")["model_expected"], "codex-config-fixture")
        self.assertEqual(self._delegate("run", "codex", "x", "--name", "asked", "--model", "codex-asked")[0], 0)
        run = self._run("asked")
        self.assertEqual((run["model_used"], run["model_expected"], run["model_source"]),
                         (None, "codex-asked", "requested"))
        # Claude names its own model, so it gets no guess beside it.
        self.assertNotIn("model_expected", self._run("which"))


class MergeVerdictTests(Fixture):
    def _write_job(self, name):
        self.assertEqual(self._delegate("run", "codex", "x", "--mode", "write", "--name", name)[0], 0)
        return self.temp / "worktrees" / "repo" / name

    def test_work_merged_as_is_is_accepted(self):
        self._write_job("kept")
        self.assertEqual(self._delegate("collect", "kept")[0], 0)
        self._git("merge", "-q", "--no-edit", "delegate/kept")
        code, out, error = self._delegate("finish", "kept", "--delete-branch")
        self.assertEqual(code, 0, error)
        self.assertEqual(json.loads(out)["verdict"]["verdict"], "accepted")
        run = self._run("kept")
        self.assertEqual((run["verdict"], run["verdict_by"]), ("accepted", "merge"))

    def test_work_kept_in_part_is_revised(self):
        worktree = self._write_job("partly")
        (worktree / "edited.txt").write_text(
            "line written by partly\nsecond line from the worker\nthird line from the worker\n",
        )
        (self.repo / "edited.txt").write_text("line written by partly\nthe lead wrote this instead\n")
        self._git("add", "edited.txt")
        self._git("commit", "-q", "-m", "lead's version")
        code, out, error = self._delegate("finish", "partly", "--delete-branch", "--force")
        self.assertEqual(code, 0, error)
        verdict = json.loads(out)["verdict"]
        self.assertEqual(verdict["verdict"], "revised")
        self.assertAlmostEqual(verdict["kept"], 1 / 3, places=2)

    def test_dropped_work_is_rejected_and_work_not_yet_merged_is_left_unjudged(self):
        self._write_job("waiting")
        code, out, error = self._delegate("finish", "waiting", "--force")
        self.assertEqual(code, 0, error)
        self.assertIsNone(json.loads(out)["verdict"]["verdict"])
        self.assertNotIn("verdict", self._run("waiting"))
        self._git("branch", "-D", "delegate/waiting")
        self._write_job("dropped")
        code, out, error = self._delegate("finish", "dropped", "--delete-branch", "--force")
        self.assertEqual(code, 0, error)
        self.assertEqual(self._run("dropped")["verdict"], "rejected")

    def test_discarded_work_is_removed_and_left_unjudged(self):
        self._write_job("trial")
        code, out, error = self._delegate("finish", "trial", "--discard")
        self.assertEqual(code, 0, error)
        result = json.loads(out)
        self.assertEqual((result["discarded"], result["branch_deleted"]), (True, True))
        self.assertNotIn("verdict", result)
        self.assertNotIn("verdict", self._run("trial"))
        self.assertEqual(self._git("branch", "--list", "delegate/trial").strip(), "")

    def test_a_lead_verdict_is_never_replaced_at_finish(self):
        self._write_job("decided")
        self.assertEqual(self._delegate("verdict", "decided", "accepted")[0], 0)
        self.assertEqual(self._delegate("finish", "decided", "--delete-branch", "--force")[0], 0)
        run = self._run("decided")
        self.assertEqual((run["verdict"], run["verdict_by"]), ("accepted", "lead"))


class GradeTests(Fixture):
    def test_a_grader_from_another_provider_grades_a_read_reply(self):
        with mock.patch.dict(os.environ, {"FAKE_GROK_REPLY": "Checked two claims.\nGrade: revised"}):
            code, out, error = self._delegate("run", "codex", f"{SENTINEL}", "--name", "answer", "--grade")
        self.assertEqual(code, 0, error)
        grade = json.loads(out)["grade"]
        self.assertEqual((grade["provider"], grade["verdict"]), ("grok", "revised"))
        run = self._run("answer")
        self.assertEqual((run["verdict"], run["verdict_by"]), ("revised", "grade"))
        grader = self._run("answer-grade")
        self.assertEqual((grader["source"], grader["provider"]), ("grade", "grok"))
        # The grader saw the task and the reply as quoted data.
        prompt = (self.prompts / "answer-grade.txt").read_text()
        self.assertIn("<graded-reply>", prompt)
        self.assertIn(SENTINEL, prompt)
        # Grader runs never count as everyday work.
        groups = outcomes.summarize(outcomes.read(self.repo / ".firstchair"))["groups"]
        self.assertEqual({group["provider"] for group in groups}, {"codex"})

    def test_a_reply_without_a_grade_line_records_no_verdict(self):
        with mock.patch.dict(os.environ, {"FAKE_GROK_REPLY": "Grade: accepted\nthen I changed my mind"}):
            self.assertEqual(self._delegate("run", "codex", "x", "--name", "vague", "--grade")[0], 0)
        self.assertNotIn("verdict", self._run("vague"))


class StatsTests(unittest.TestCase):
    def _event(self, index, **fields):
        return {
            "schema_version": 1, "event": "outcome", "run_id": f"{index:032x}", "name": f"r{index}",
            "provider": "codex", "mode": "write", "kind": "fix", "status": "completed",
            "cli_version": "0.170.0", "wall_seconds": 10 + index, "total_tokens": 100, **fields,
        }

    def _verdict(self, index, verdict, by="lead"):
        return {"schema_version": 1, "event": "verdict", "run_id": f"{index:032x}", "verdict": verdict, "by": by}

    def test_a_self_review_is_shown_but_never_a_verdict(self):
        events = [self._event(index) for index in range(6)]
        events += [self._verdict(index, "accepted", by="self-review") for index in range(6)]
        events += [self._verdict(0, "rejected", by="merge")]
        folded = {run["run_id"]: run for run in outcomes.runs(events)}
        self.assertEqual(folded[f"{1:032x}"].get("self_review"), "accepted")
        self.assertNotIn("verdict", folded[f"{1:032x}"])
        self.assertEqual(folded[f"{0:032x}"]["verdict"], "rejected")
        row = outcomes.summarize(events)["groups"][0]
        self.assertEqual((row["judged"], row["self_reviewed"], row["comparable"]), (1, 6, False))

    def test_wilson_interval(self):
        self.assertIsNone(outcomes.wilson(0, 0))
        low, high = outcomes.wilson(8, 10)
        self.assertAlmostEqual(low, 0.4902, places=3)
        self.assertAlmostEqual(high, 0.9433, places=3)

    def test_groups_report_sample_sizes_and_too_few_runs(self):
        events = [self._event(index) for index in range(6)]
        events += [self._verdict(index, "accepted") for index in range(4)] + [self._verdict(4, "revised")]
        events.append(self._event(9, provider="grok", source="bench", tests="pass"))
        report = outcomes.summarize(events)
        (group,) = report["groups"]
        self.assertEqual((group["runs"], group["judged"], group["comparable"]), (6, 5, True))
        self.assertEqual(group["accepted"]["rate"], 0.8)
        self.assertEqual(group["judged_by"]["lead"], 5)
        self.assertEqual(group["median_wall_seconds"], 12.5)
        bench_group = outcomes.summarize(events, source="bench")["groups"][0]
        self.assertEqual((bench_group["provider"], bench_group["comparable"]), ("grok", False))
        self.assertEqual(outcomes.summarize(events, kind="docs")["groups"], [])

    def test_the_stats_command_reads_the_project_ledger(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            subprocess.run(("git", "init", "-q", str(repo)), check=True)
            outcomes.append(repo / ".firstchair", {k: v for k, v in self._event(1).items() if k != "schema_version"})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["stats", "--repo", str(repo), "--kind", "fix"]), 0)
            self.assertEqual(json.loads(out.getvalue())["groups"][0]["runs"], 1)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(main(["stats", "--repo", str(repo), "--since", "yesterday"]), 2)

    def test_a_torn_line_is_skipped(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            outcomes.append(state, {"event": "outcome", "run_id": "a" * 32, "name": "ok"})
            with outcomes.ledger_file(state).open("a") as stream:
                stream.write('{"event": "outcome", "run_id": "b')
            self.assertEqual([run["name"] for run in outcomes.runs(outcomes.read(state))], ["ok"])

    def test_review_and_grade_lines_are_read_only_at_the_end(self):
        self.assertEqual(outcomes.review_verdict("x\nFindings: 3\nVerdict: changes needed"), ("revised", 3))
        self.assertEqual(outcomes.review_verdict("**Verdict:** clean"), ("accepted", None))
        self.assertEqual(outcomes.review_verdict("no verdict here"), (None, None))
        self.assertEqual(outcomes.review_verdict("Verdict: clean\nactually, one more problem"), (None, None))
        self.assertEqual(outcomes.grade_verdict("Grade: rejected."), "rejected")


class RoutingTests(unittest.TestCase):
    def _judged(self, provider, accepted, total, start, **fields):
        events = []
        for offset in range(total):
            run_id = f"{start + offset:032x}"
            events.append({
                "schema_version": 1, "event": "outcome", "run_id": run_id, "name": f"n{start + offset}",
                "provider": provider, "mode": "read", "kind": "review", "cli_version": "1.0.77"
                if provider == "grok" else "0.170.0", **fields,
            })
            events.append({
                "schema_version": 1, "event": "verdict", "run_id": run_id, "by": "review",
                "verdict": "accepted" if offset < accepted else "rejected",
            })
        return events

    LINES = {"grok": "1.0", "codex": "0.170"}

    def test_static_order_until_a_candidate_has_enough_judged_runs(self):
        events = self._judged("codex", 4, 4, 0)
        provider, reason = outcomes.route(
            ["grok", "codex"], events, mode="read", kind="review", lines=self.LINES, name="p",
        )
        self.assertEqual((provider, reason["rule"]), ("grok", "static"))

    def test_the_best_measured_candidate_wins_and_some_parts_explore(self):
        events = self._judged("codex", 9, 10, 0) + self._judged("grok", 2, 10, 100)
        names = [f"part-{index}" for index in range(200)]
        picks = [
            outcomes.route(["grok", "codex"], events, mode="read", kind="review", lines=self.LINES, name=name)
            for name in names
        ]
        rules = [reason["rule"] for _, reason in picks]
        self.assertGreater(rules.count("evidence"), 150)
        self.assertGreater(rules.count("explore"), 5)
        self.assertTrue(all(provider == "codex" for provider, reason in picks if reason["rule"] == "evidence"))
        # The same name always routes the same way, so plan and run agree.
        self.assertEqual(picks[0], outcomes.route(
            ["grok", "codex"], events, mode="read", kind="review", lines=self.LINES, name=names[0],
        ))
        off = [
            outcomes.route(["grok", "codex"], events, mode="read", kind="review", lines=self.LINES,
                           name=name, explore=False)[0]
            for name in names
        ]
        self.assertEqual(set(off), {"codex"})

    def test_a_new_cli_line_or_model_starts_without_evidence(self):
        events = self._judged("codex", 10, 10, 0)
        provider, reason = outcomes.route(
            ["grok", "codex"], events, mode="read", kind="review",
            lines={"grok": "1.0", "codex": "0.171"}, name="p",
        )
        self.assertEqual(reason["rule"], "static")
        events = self._judged("codex", 10, 10, 0, model_used="old-model")
        events += self._judged("codex", 1, 1, 50, model_used="new-model")
        provider, reason = outcomes.route(
            ["grok", "codex"], events, mode="read", kind="review", lines=self.LINES, name="p",
        )
        self.assertEqual(reason["rule"], "static")
        # A run that asked for a model is not evidence for auto, which asks for none.
        events = self._judged("codex", 10, 10, 0, model_requested="chosen")
        self.assertEqual(outcomes.route(
            ["grok", "codex"], events, mode="read", kind="review", lines=self.LINES, name="p",
        )[1]["rule"], "static")


class ConductorMeasureTests(Fixture):
    def test_build_review_records_the_review_verdict_on_the_build(self):
        score = self._score({
            "preset": "build-review", "name": "parser", "task": f"{SENTINEL} fix the parser",
            "build": {"seat": "codex", "paths": ["."]},
        })
        reply = "The loop is off by one at edited.txt:1.\nFindings: 1\nVerdict: changes needed"
        with mock.patch.dict(os.environ, {"FAKE_GROK_REPLY": reply}):
            code, out, error = self._conduct("run", "--lead", "claude", "--name", "s1", "--score", score)
        self.assertEqual(code, 0, error)
        rows = {row["name"]: row for row in json.loads(out)["parts"]}
        self.assertEqual(rows["parser-review"]["provider"], "grok")
        self.assertEqual(rows["parser-review"]["review_verdict"], "revised")
        build = self._run("parser-build")
        self.assertEqual((build["verdict"], build["verdict_by"], build["findings"]), ("revised", "review", 1))
        self.assertEqual(build["kind"], "implement")
        self.assertEqual(build["score"], "s1")
        prompt = (self.prompts / "parser-review.txt").read_text()
        self.assertIn("<earlier-diff>", prompt)
        self.assertIn("+line written by parser-build", prompt)
        board = json.loads((self.repo / ".firstchair" / "conduct" / "s1" / "board.json").read_text())
        self.assertNotIn(SENTINEL, json.dumps(board))
        self.assertNotIn(SENTINEL, self._ledger_text())

    def test_a_clean_review_skips_the_fix_rounds(self):
        score = self._score({
            "preset": "build-review-fix", "name": "tidy", "task": "tidy up", "build": {"seat": "codex"},
        })
        with mock.patch.dict(os.environ, {"FAKE_GROK_REPLY": "Looks right.\nFindings: 0\nVerdict: clean"}):
            code, out, error = self._conduct("run", "--lead", "claude", "--name", "s2", "--score", score)
        self.assertEqual(code, 0, error)
        printed = json.loads(out)
        self.assertEqual(printed["status"], "completed")
        statuses = {row["name"]: row["status"] for row in printed["parts"]}
        self.assertEqual(statuses, {
            "tidy-build": "completed", "tidy-review": "completed",
            "tidy-fix": "skipped", "tidy-review-2": "skipped",
        })
        self.assertEqual(self._run("tidy-build")["verdict"], "accepted")

    def test_a_solo_lead_reviewing_its_own_work_files_a_self_review(self):
        score = self._score({"preset": "build-review-fix", "name": "solo", "task": "tidy up"})
        with mock.patch.dict(os.environ, {"FAKE_CODEX_REPLY": "Looks right.\nFindings: 0\nVerdict: clean"}):
            code, out, error = self._conduct(
                "run", "--lead", "codex", "--providers", "codex", "--name", "s-solo", "--score", score,
            )
        self.assertEqual(code, 0, error)
        printed = json.loads(out)
        rows = {row["name"]: row for row in printed["parts"]}
        self.assertEqual({row["provider"] for row in rows.values() if row["status"] != "skipped"}, {"codex"})
        # The clean review still skips the fix, but it is not the build's verdict.
        self.assertEqual(rows["solo-fix"]["status"], "skipped")
        self.assertTrue(rows["solo-review"]["self_review"])
        build = self._run("solo-build")
        self.assertEqual(build.get("self_review"), "accepted")
        self.assertNotIn("verdict", build)

    def test_a_fix_round_builds_on_the_edits_and_marks_the_build_reworked(self):
        score = self._score({
            "preset": "build-review-fix", "name": "fixme", "task": "do it", "build": {"seat": "codex"},
        })
        with mock.patch.dict(os.environ, {"FAKE_GROK_REPLY": "Findings: 2\nVerdict: changes needed"}):
            code, out, error = self._conduct("run", "--lead", "claude", "--name", "s3", "--score", score)
        self.assertEqual(code, 0, error)
        statuses = [row["status"] for row in json.loads(out)["parts"]]
        self.assertEqual(statuses, ["completed"] * 4)
        fixed = self.temp / "worktrees" / "repo" / "fixme-fix" / "edited.txt"
        self.assertEqual(
            fixed.read_text(), "line written by fixme-build\nline written by fixme-fix\n",
        )
        self.assertIn("Collect delegate fixme-build", self._git("log", "--format=%s", "delegate/fixme-fix"))
        build = self._run("fixme-build")
        self.assertTrue(build["reworked"])
        self.assertEqual(self._run("fixme-fix")["builds_on_run"], build["run_id"])
        self.assertEqual(self._run("fixme-fix")["verdict"], "revised")
        stats = outcomes.summarize(outcomes.read(self.repo / ".firstchair"), kind="implement")
        self.assertEqual(stats["groups"][0]["reworked"], 1)

    def test_two_writers_at_once_need_paths_that_do_not_overlap(self):
        def parts(first, second):
            return {"limit": 2, "parts": [
                {"name": "a", "seat": "codex", "mode": "write", "task": "x", **first},
                {"name": "b", "seat": "codex", "mode": "write", "task": "y", **second},
            ]}

        cases = [({}, {"paths": ["docs"]}, "without paths"),
                 ({"paths": ["src"]}, {"paths": ["src/a.py"]}, "overlap")]
        for first, second, message in cases:
            with self.subTest(message=message):
                score = self._score(parts(first, second), f"{message}.json")
                code, _, error = self._conduct("run", "--lead", "claude", "--name", "w", "--score", score)
                self.assertEqual(code, 2)
                self.assertIn(message, error)
                self.assertFalse((self.repo / ".firstchair" / "conduct" / "w").exists())
        with mock.patch.dict(os.environ, {"FAKE_EDIT": "src/a.py"}):
            score = self._score(parts({"paths": ["src"]}, {"paths": ["docs"]}), "apart.json")
            code, out, error = self._conduct("run", "--lead", "claude", "--name", "w", "--score", score)
        self.assertEqual(code, 0, error)
        rows = {row["name"]: row for row in json.loads(out)["parts"]}
        self.assertEqual((rows["a"]["out_of_scope"], rows["b"]["out_of_scope"]), (0, 1))

    def test_a_review_never_runs_on_the_provider_it_checks(self):
        score = self._score({"parts": [
            {"name": "make", "seat": "codex", "mode": "write", "task": "x"},
            {"name": "check", "seat": "codex", "mode": "read", "kind": "review", "after": "make",
             "context": "diff", "task": "y"},
        ]})
        code, _, error = self._conduct("plan", "--lead", "claude", "--score", score)
        self.assertEqual(code, 2)
        self.assertIn("same_family", error)
        allowed = self._score({"parts": [
            {"name": "make", "seat": "codex", "mode": "write", "task": "x"},
            {"name": "check", "seat": "codex", "mode": "read", "kind": "review", "after": "make",
             "context": "diff", "same_family": True, "task": "y"},
        ]}, "allowed.json")
        self.assertEqual(self._conduct("plan", "--lead", "claude", "--score", allowed)[0], 0)
        # An auto reviewer is steered away from the reviewed provider.
        steered = self._score({"parts": [
            {"name": "make", "seat": "grok", "mode": "read", "task": "x"},
            {"name": "check", "seat": "auto", "mode": "read", "kind": "review", "after": "make", "task": "y"},
        ]}, "steered.json")
        code, out, error = self._conduct("plan", "--lead", "claude", "--score", steered)
        self.assertEqual(code, 0, error)
        self.assertEqual(json.loads(out)["parts"][1]["provider"], "codex")

    def test_fanout_and_preset_validation(self):
        score = self._score({
            "preset": "fanout-read", "name": "survey", "task": "what is slow?",
            "seats": ["codex", "grok", "claude"], "kind": "research",
        })
        code, out, error = self._conduct("plan", "--lead", "claude", "--score", score)
        self.assertEqual(code, 0, error)
        planned = json.loads(out)["parts"]
        self.assertEqual([part["name"] for part in planned], ["survey-codex", "survey-grok", "survey-claude"])
        self.assertEqual({part["kind"] for part in planned}, {"research"})
        self.assertEqual(conductor.read_score(Path(score)).limit, 3)
        bad = {
            "unknown preset": {"preset": "swarm", "name": "x", "task": "t"},
            "repeated seat": {"preset": "fanout-read", "name": "x", "task": "t", "seats": ["codex", "codex"]},
            "too many rounds": {"preset": "build-review-fix", "name": "x", "task": "t", "rounds": 3},
            "rounds on build-review": {"preset": "build-review", "name": "x", "task": "t", "rounds": 1},
            "paths on review": {"preset": "build-review", "name": "x", "task": "t", "review": {"paths": ["a"]}},
            "context diff on a read part": {"parts": [
                {"name": "a", "seat": "codex", "mode": "read", "task": "x"},
                {"name": "b", "seat": "codex", "mode": "read", "after": "a", "context": "diff", "task": "y"},
            ]},
            "builds_on and base": {"parts": [
                {"name": "a", "seat": "codex", "mode": "write", "task": "x"},
                {"name": "b", "seat": "codex", "mode": "write", "builds_on": "a", "base": "main", "task": "y"},
            ]},
            "paths on a read part": {"parts": [
                {"name": "a", "seat": "codex", "mode": "read", "paths": ["x"], "task": "x"},
            ]},
        }
        for label, payload in bad.items():
            with self.subTest(label=label):
                path = self._score(payload, "bad.json")
                code, _, error = self._conduct("plan", "--lead", "claude", "--score", path)
                self.assertEqual(code, 2, label)
                self.assertIn("error", error)

    def test_auto_parts_route_from_the_ledger(self):
        state = self.repo / ".firstchair"
        for index in range(6):
            run_id = f"{index:032x}"
            outcomes.append(state, {
                "event": "outcome", "run_id": run_id, "name": f"old{index}", "provider": "codex",
                "mode": "read", "kind": "research", "cli_version": "0.170.0",
            })
            outcomes.append(state, {"event": "verdict", "run_id": run_id, "verdict": "accepted", "by": "lead"})
        score = self._score({"explore": False, "parts": [
            {"name": "look", "seat": "auto", "mode": "read", "kind": "research", "task": "x"},
        ]})
        code, out, error = self._conduct("plan", "--lead", "claude", "--score", score)
        self.assertEqual(code, 0, error)
        part = json.loads(out)["parts"][0]
        self.assertEqual((part["provider"], part["routing"]["rule"]), ("codex", "evidence"))
        code, out, error = self._conduct("run", "--lead", "claude", "--name", "routed", "--score", score)
        self.assertEqual(code, 0, error)
        self.assertEqual(self._run("look")["routing_rule"], "evidence")
        self.assertEqual(self._run("look")["provider"], "codex")


class BenchTests(Fixture):
    def _suite(self):
        suite = self.temp / "suite"
        task = suite / "edit"
        (task / "repo").mkdir(parents=True)
        (task / "repo" / "README.md").write_text("bench fixture\n")
        (task / "hidden").mkdir()
        (task / "hidden" / "check_it.py").write_text(
            "import pathlib, sys\nsys.exit(0 if pathlib.Path('edited.txt').exists() else 1)\n",
        )
        (task / "task.json").write_text(json.dumps({
            "task": "Write edited.txt", "kind": "implement",
            "check": f"{sys.executable} check_it.py",
        }))
        return suite

    def test_plan_counts_runs_and_run_needs_yes(self):
        suite = str(self._suite())
        code, out, error = self._cli(
            "bench", "--repo", str(self.repo), "plan", "--suite", suite,
            "--seat", "codex", "--seat", "claude:fixture-model", "--repeat", "2", "--judge", "grok",
        )
        self.assertEqual(code, 0, error)
        planned = json.loads(out)
        self.assertEqual((planned["worker_runs"], planned["judge_runs"]), (4, 4))
        code, out, error = self._cli(
            "bench", "--repo", str(self.repo), "run", "--suite", suite, "--seat", "codex", "--repeat", "1",
        )
        self.assertEqual(code, 2)
        self.assertIn("--yes", error)
        self.assertEqual(self._ledger_text(), "")
        with self.assertRaises(delegate.DelegateError):
            bench.parse_contestant("gemini")

    def test_run_grades_with_hidden_tests_and_judges_in_both_orders(self):
        suite = str(self._suite())
        with mock.patch.dict(os.environ, {"FAKE_GROK_REPLY": "A is tidier.\nWinner: A"}):
            code, out, error = self._cli(
                "bench", "--repo", str(self.repo), "run", "--suite", suite, "--seat", "codex",
                "--seat", "codex:other-model", "--repeat", "1", "--judge", "grok", "--yes",
            )
        self.assertEqual(code, 0, error)
        result = json.loads(out)
        self.assertEqual({row["seat"]: row["tests_passed"] for row in result["seats"]}, {
            "codex": 1, "codex:other-model": 1,
        })
        # The judge said A both times, so the pick flipped with the order: a tie.
        self.assertEqual([judgment["winner"] for judgment in result["judgments"]], ["tie"])
        runs = outcomes.summarize(outcomes.read(self.repo / ".firstchair"), source="bench")["groups"]
        self.assertEqual({(group["model"], group["tests_passed"]["rate"]) for group in runs}, {
            ("default", 1.0), ("other-model", 1.0),
        })
        self.assertEqual(outcomes.summarize(outcomes.read(self.repo / ".firstchair"))["groups"], [])
        self.assertFalse(list((self.temp / "worktrees").glob("*/bench-*")))


    def _two_task_suite(self, verify=None):
        suite = self._suite()
        second = suite / "edit2"
        shutil.copytree(suite / "edit", second)
        if verify is not None:
            for task in (suite / "edit", second):
                spec = json.loads((task / "task.json").read_text())
                (task / "task.json").write_text(json.dumps({**spec, "verify": verify}))
        return str(suite)

    def test_a_refused_seat_is_not_graded_and_gets_no_more_tasks(self):
        suite = self._two_task_suite()
        with mock.patch.dict(os.environ, {"FAKE_REFUSE_MODEL": "spent-model"}):
            code, out, error = self._cli(
                "bench", "--repo", str(self.repo), "run", "--suite", suite, "--seat", "codex",
                "--seat", "codex:spent-model", "--repeat", "1", "--yes",
            )
        self.assertEqual(code, 0, error)
        result = json.loads(out)
        spent = [run for run in result["runs"] if run["seat"] == "codex:spent-model"]
        self.assertEqual([run["status"] for run in spent], ["refused", "skipped"])
        self.assertNotIn("tests", spent[0])
        rows = {row["seat"]: row for row in result["seats"]}
        self.assertEqual((rows["codex:spent-model"]["refused"], rows["codex:spent-model"]["skipped"],
                          rows["codex:spent-model"]["tested"]), (1, 1, 0))
        self.assertEqual(rows["codex"]["tests_passed"], 2)
        # The refusal is filed with its code and kept out of the completion rate.
        refused = [run for run in self._runs() if run.get("failure") == "rate_limited"]
        self.assertEqual(len(refused), 1)
        groups = outcomes.summarize(outcomes.read(self.repo / ".firstchair"), source="bench")["groups"]
        spent_group = [group for group in groups if group["model"] == "spent-model"][0]
        self.assertEqual((spent_group["runs"], spent_group["refused"]), (0, 1))

    def test_a_resting_account_keeps_its_seat_out(self):
        from firstchair import rotation

        rotation.record(rotation.ledger_path(), "codex", rotation.Policy(), now=time.time(), error="rate_limited")
        suite = self._two_task_suite()
        code, out, error = self._cli(
            "bench", "--repo", str(self.repo), "plan", "--suite", suite, "--seat", "codex", "--repeat", "1",
        )
        self.assertEqual(code, 0, error)
        self.assertEqual(json.loads(out)["accounts"]["codex"]["status"], "cooling_down")
        code, out, error = self._cli(
            "bench", "--repo", str(self.repo), "run", "--suite", suite, "--seat", "codex", "--repeat", "1", "--yes",
        )
        self.assertEqual(code, 2)
        self.assertIn("codex cooling_down", error)
        self.assertEqual(self._runs(), [])

    def test_a_task_verify_runs_unless_turned_off(self):
        suite = self._two_task_suite(verify="test -f edited.txt")
        code, out, error = self._cli(
            "bench", "--repo", str(self.repo), "run", "--suite", suite, "--seat", "codex", "--repeat", "1", "--yes",
        )
        self.assertEqual(code, 0, error)
        runs = json.loads(out)["runs"]
        self.assertEqual([run["verify"] for run in runs], [{"rounds": 0, "passed": True}] * 2)
        code, out, error = self._cli(
            "bench", "--repo", str(self.repo), "run", "--suite", suite, "--seat", "codex", "--repeat", "1",
            "--yes", "--verify-rounds", "0",
        )
        self.assertEqual(code, 0, error)
        self.assertFalse(any("verify" in run for run in json.loads(out)["runs"]))
        code, _, error = self._cli(
            "bench", "--repo", str(self.repo), "plan", "--suite", suite, "--seat", "codex", "--verify-rounds", "9",
        )
        self.assertEqual(code, 2)


class ReviewFindingsRegressionTests(Fixture):
    def test_a_long_review_keeps_its_verdict(self):
        reply = ("x" * 80 + "\n") * 400 + "Findings: 0\nVerdict: clean"
        self.assertGreater(len(reply), delegate.REPLY_LIMIT)
        score = self._score({
            "preset": "build-review-fix", "name": "long", "task": "t", "build": {"seat": "codex"},
        })
        with mock.patch.dict(os.environ, {"FAKE_GROK_REPLY": reply}):
            code, out, error = self._conduct("run", "--lead", "claude", "--name", "s", "--score", score)
        self.assertEqual(code, 0, error)
        statuses = {row["name"]: row["status"] for row in json.loads(out)["parts"]}
        self.assertEqual(statuses["long-fix"], "skipped")
        self.assertEqual(self._run("long-build")["verdict"], "accepted")

    def test_what_the_check_leaves_behind_is_not_the_worker_edit(self):
        script = self.temp / "leave_behind.py"
        script.write_text(
            "import pathlib\n"
            "pathlib.Path('.coverage').write_text('x')\n"
            "pathlib.Path('cache').mkdir()\n"
            "pathlib.Path('cache/a').write_text('y')\n"
        )
        code, out, error = self._delegate(
            "run", "codex", "x", "--mode", "write", "--name", "cov", "--check", f"{sys.executable} {script}",
        )
        self.assertEqual(code, 0, error)
        summary = json.loads(out)
        self.assertEqual(summary["edits"]["files"], 1)
        worktree = self.temp / "worktrees" / "repo" / "cov"
        self.assertFalse((worktree / ".coverage").exists())
        self.assertFalse((worktree / "cache" / "a").exists())
        self.assertTrue((worktree / "edited.txt").exists())

    def test_moved_lines_are_not_kept_work(self):
        body = "".join(f"existing line number {index}\n" for index in range(10))
        (self.repo / "mod.txt").write_text(body)
        self._git("add", "mod.txt")
        self._git("commit", "-q", "-m", "module")
        with mock.patch.dict(os.environ, {"FAKE_EDIT": "other.txt"}):
            self.assertEqual(self._delegate("run", "codex", "x", "--mode", "write", "--name", "moved")[0], 0)
        worktree = self.temp / "worktrees" / "repo" / "moved"
        (worktree / "mod.txt").write_text("".join(reversed(body.splitlines(keepends=True))))
        code, out, error = self._delegate("finish", "moved", "--delete-branch", "--force")
        self.assertEqual(code, 0, error)
        self.assertEqual(json.loads(out)["verdict"]["verdict"], "rejected")

    def test_a_branch_git_will_not_delete_is_not_rejected(self):
        self.assertEqual(self._delegate("run", "codex", "x", "--mode", "write", "--name", "keepme")[0], 0)
        self.assertEqual(self._delegate("collect", "keepme")[0], 0)
        # Unmerged, so plain -d refuses, and nothing should be recorded.
        code, _, error = self._delegate("finish", "keepme", "--delete-branch")
        self.assertEqual(code, 2, error)
        self.assertNotIn("verdict", self._run("keepme"))
        self.assertTrue(self._git("branch", "--list", "delegate/keepme").strip())

    def test_resume_keeps_the_provider_a_finished_part_ran_on(self):
        parts = (
            conductor.Part("make", "auto", "write", "x"),
            conductor.Part("check", "auto", "read", "y", None, "make", kind="review"),
        )
        planned = conductor.plan_score("claude", parts, repo=self.repo, fixed={"make": "claude"})["parts"]
        self.assertEqual(planned[0]["provider"], "claude")
        self.assertNotEqual(planned[1]["provider"], "claude")

    def test_a_cancel_while_grading_leaves_the_job_finished(self):
        args = argparse.Namespace(
            repo=str(self.repo), provider="codex", lead="claude", task="x", prompt_file=None,
            mode="read", name="graded", timeout=None, profile=None, model=None, effort=None,
            dry_run=False, keep=False, with_changes=False, base=None, confine=False, hide=None,
            prepare=None, keep_logs=False, allow_grok_write=False, session=None,
            rotate_accounts=False, kind=None, paths=None, prompt_template=None, check=None,
            grade=True, route=None, no_explore=False, avoid=None, ledger_repo=None,
            source=None, score=None, after=None, context=None, builds_on=None, builds_on_run=None,
        )
        with mock.patch.object(delegate, "grade_reply", side_effect=delegate.Terminated):
            with self.assertRaises(delegate.Terminated):
                delegate.launch_job(args)
        record = delegate.read_status(self.repo / ".firstchair" / "delegations" / "graded")
        self.assertEqual(record["status"], "completed")

if __name__ == "__main__":
    unittest.main()


class TrialTests(Fixture):
    """Runs that check Firstchair itself are kept, but never counted as evidence."""

    def test_a_trial_run_is_filed_apart_from_work(self):
        self.assertEqual(self._delegate("run", "codex", "x", "--name", "probe", "--trial")[0], 0)
        with mock.patch.dict(os.environ, {outcomes.TRIAL_ENV: "1"}):
            self.assertEqual(self._delegate("run", "codex", "x", "--name", "probe-env")[0], 0)
        self.assertEqual(self._delegate("run", "codex", "x", "--name", "real")[0], 0)
        self.assertEqual([self._run(name)["source"] for name in ("probe", "probe-env", "real")],
                         ["trial", "trial", "work"])
        events = outcomes.read(self.repo / ".firstchair")
        self.assertEqual(sum(group["runs"] for group in outcomes.summarize(events)["groups"]), 1)
        self.assertEqual(sum(group["runs"] for group in outcomes.summarize(events, source="trial")["groups"]), 2)

    def test_conduct_trial_files_every_part_and_leaves_the_environment_as_it_was(self):
        score = self._score({"parts": [
            {"name": "a", "seat": "codex", "mode": "read", "task": "x"},
            {"name": "b", "seat": "codex", "mode": "read", "task": "y"},
        ]})
        code, _, error = self._conduct("run", "--lead", "claude", "--name", "t", "--score", score, "--trial")
        self.assertEqual(code, 0, error)
        self.assertEqual({self._run(name)["source"] for name in ("a", "b")}, {"trial"})
        # Not assertNotIn: its failure message prints the whole environment, secrets included.
        self.assertIsNone(os.environ.get(outcomes.TRIAL_ENV))

    def test_a_past_run_can_be_moved_to_trials_and_back_without_rewriting_the_ledger(self):
        for name in ("one", "two"):
            self.assertEqual(self._delegate("run", "codex", "x", "--name", name)[0], 0)
        before = self._ledger_text()
        code, out, error = self._delegate("source", "one", "trial")
        self.assertEqual(code, 0, error)
        self.assertEqual(json.loads(out)["runs"], [self._run("one")["run_id"]])
        self.assertTrue(self._ledger_text().startswith(before))  # Appended, nothing rewritten.
        self.assertEqual((self._run("one")["source"], self._run("two")["source"]), ("trial", "work"))
        two = self._run("two")["run_id"]
        self.assertEqual(self._delegate("source", "trial", "--run-id", two)[0], 0)
        self.assertEqual(self._run("two")["source"], "trial")
        self.assertEqual(self._delegate("source", "one", "work")[0], 0)
        self.assertEqual(self._run("one")["source"], "work")

    def test_moving_runs_is_refused_for_another_session_bench_runs_and_unknown_runs(self):
        self.assertEqual(self._delegate("run", "codex", "x", "--name", "mine")[0], 0)
        with mock.patch.dict(os.environ, {"FIRSTCHAIR_SESSION": "someone-else"}):
            code, _, error = self._delegate("source", "mine", "trial")
        self.assertEqual(code, 2)
        self.assertIn("fixture-session", error)
        for argv in (("source", "nobody", "trial"), ("source", "trial", "--run-id", "0" * 32),
                     ("source", "trial"), ("source", "mine", "trial", "--run-id", "0" * 32)):
            self.assertEqual(self._delegate(*argv)[0], 2, argv)
        self.assertEqual(self._run("mine")["source"], "work")
        # A bench run keeps its source even if a source event names it.
        events = [
            {"schema_version": 1, "event": "outcome", "run_id": "a" * 32, "provider": "codex", "source": "bench"},
            {"schema_version": 1, "event": "source", "run_id": "a" * 32, "source": "work"},
        ]
        self.assertEqual(outcomes.runs(events)[0]["source"], "bench")


class TrialRoutingTests(unittest.TestCase):
    def test_trial_verdicts_are_not_evidence(self):
        events = RoutingTests._judged(self, "grok", 6, 6, 0, mode="read")
        lines = {"grok": "1.0", "codex": "0.170"}
        self.assertEqual(outcomes.route(["codex", "grok"], events, mode="read", kind="review",
                                        lines=lines, name="p", explore=False)[1]["rule"], "evidence")
        moved = events + [{"schema_version": 1, "event": "source", "run_id": f"{index:032x}", "source": "trial"}
                          for index in range(6)]
        self.assertEqual(outcomes.route(["codex", "grok"], moved, mode="read", kind="review",
                                        lines=lines, name="p", explore=False)[1]["rule"], "static")
