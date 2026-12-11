"""The console engine reads Firstchair state; the console app shows it. Synthetic state only."""

import asyncio
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from firstchair import cli
from firstchair.console import control, engine

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import textual  # noqa: F401
except ImportError:
    if os.environ.get("FIRSTCHAIR_REQUIRE_TUI") == "1":
        raise  # CI installs the tui extra; a missing Textual must fail, not skip.
    textual = None


def _project(base: Path, name: str) -> Path:
    root = base / name
    (root / ".git").mkdir(parents=True)
    (root / ".firstchair").mkdir()
    return root


def _board(root: Path, name: str, status: str, parts: list[dict], **extra: object) -> Path:
    directory = root / ".firstchair" / "conduct" / name
    directory.mkdir(parents=True)
    (directory / "lock").touch()
    board = {"schema_version": 1, "name": name, "lead": "claude", "limit": 2,
             "status": status, "parts": parts, **extra}
    (directory / "board.json").write_text(json.dumps(board), encoding="utf-8")
    return directory


def _part(name: str, status: str, **extra: object) -> dict:
    return {"name": name, "seat": "codex", "provider": "codex", "mode": "read",
            "timeout_seconds": 300.0, "status": status, "exit_code": None, **extra}


class DiscoverProjectsTest(unittest.TestCase):
    def test_inside_a_checkout_watches_that_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(Path(tmp), "alpha")
            (root / "src" / "deep").mkdir(parents=True)
            found = engine.discover_projects(root / "src" / "deep")
            self.assertEqual(found, (("alpha", root.resolve()),))

    def test_a_linked_worktree_maps_to_its_main_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            main = _project(Path(tmp), "alpha")
            (main / ".git" / "worktrees" / "job").mkdir(parents=True)
            linked = Path(tmp) / "elsewhere" / "job"
            linked.mkdir(parents=True)
            (linked / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'job'}\n")
            self.assertEqual(engine.discover_projects(linked), (("alpha", main),))

    def test_a_folder_of_projects_watches_those_with_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            alpha = _project(base, "alpha")
            beta = _project(base, "beta")
            (base / "plain-repo" / ".git").mkdir(parents=True)  # No Firstchair state.
            (base / "not-a-repo" / ".firstchair").mkdir(parents=True)
            names = [name for name, _ in engine.discover_projects(base)]
            self.assertEqual(names, ["alpha", "beta"])
            self.assertEqual(engine.discover_projects(base)[0][1], alpha.resolve())
            del beta

    def test_extra_paths_are_added_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            alpha = _project(Path(tmp), "alpha")
            found = engine.discover_projects(alpha, (alpha, alpha / ".firstchair"))
            self.assertEqual(len(found), 1)


class ScoreBoardTest(unittest.TestCase):
    def test_board_rows_become_parts_with_usage_and_elapsed_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(Path(tmp), "alpha")
            started = (datetime.now(timezone.utc) - timedelta(seconds=65)).isoformat(timespec="seconds")
            _board(root, "night", "completed", [
                _part("first", "completed", usage={"provenance": "measured",
                                                   "input_tokens": 20336, "output_tokens": 7}),
                _part("second", "running", started_at=started, after="first"),
            ], session="s-abc")
            (score,) = engine.read_scores("alpha", root, time.time())
            self.assertEqual((score.name, score.status, score.session, score.done), ("night", "completed", "s-abc", 1))
            self.assertEqual(score.conductor, "")  # Only asked while running.
            first, second = score.parts
            self.assertEqual((first.input_tokens, first.output_tokens, first.usage_provenance), (20336, 7, "measured"))
            self.assertEqual(second.after, "first")
            self.assertGreaterEqual(second.elapsed_seconds, 64)

    def test_unreadable_or_mismatched_boards_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(Path(tmp), "alpha")
            broken = root / ".firstchair" / "conduct" / "broken"
            broken.mkdir(parents=True)
            (broken / "board.json").write_text("{not json", encoding="utf-8")
            directory = _board(root, "renamed", "completed", [])
            data = json.loads((directory / "board.json").read_text())
            data["name"] = "other"
            (directory / "board.json").write_text(json.dumps(data))
            self.assertEqual(engine.read_scores("alpha", root, time.time()), [])

    @unittest.skipIf(fcntl is None or not os.path.exists("/proc/locks"), "needs flock and /proc/locks")
    def test_conductor_is_live_while_its_lock_is_held_and_never_taken_by_the_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(Path(tmp), "alpha")
            directory = _board(root, "night", "running", [_part("first", "running")])
            self.assertEqual(engine.read_scores("alpha", root, time.time())[0].conductor, "gone")
            with open(directory / "lock", "a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(engine.read_scores("alpha", root, time.time())[0].conductor, "live")
                # A conductor starting now could still take the lock: reading took none.
                with open(directory / "lock", "a") as other:
                    with self.assertRaises(OSError):
                        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    @unittest.skipIf(fcntl is None, "needs flock")
    def test_without_proc_locks_the_lock_is_tried_briefly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(Path(tmp), "alpha")
            directory = _board(root, "night", "running", [_part("first", "running")])
            with mock.patch.object(engine, "_flocked", return_value=None):
                self.assertEqual(engine.conductor_state(directory), "gone")
                with open(directory / "lock", "a") as handle:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.assertEqual(engine.conductor_state(directory), "live")

    def test_work_lists_running_scores_and_jobs_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(Path(tmp), "alpha")
            _board(root, "a-done", "completed", [])
            _board(root, "b-live", "running", [])
            jobs = root / ".firstchair" / "delegations"
            for name, status, pid in (("a-old", "completed", 1), ("b-now", "running", os.getpid())):
                (jobs / name).mkdir(parents=True)
                (jobs / name / "summary.json").write_text(json.dumps({
                    "name": name, "session": None, "provider": "codex", "lead": "claude",
                    "mode": "read", "status": status, "pid": pid, "started_at": int(time.time()) - 5,
                }))
            view = engine.work((("alpha", root),))
            self.assertEqual([s.name for s in view.scores], ["b-live", "a-done"])
            self.assertEqual([j.name for j in view.jobs], ["b-now", "a-old"])
            self.assertGreaterEqual(view.jobs[0].elapsed_seconds, 5)
            self.assertEqual(view.errors, ())


class AccountsTest(unittest.TestCase):
    def test_windows_drop_resets_in_the_past_and_label_known_lengths(self):
        now = 1_000_000.0
        record = {"windows": [[40, 300, int(now) + 600], [90, 10080, int(now) - 1], [5, 60, None]],
                  "allowed": None, "observed_at": now}
        windows = engine._windows(record, now)
        self.assertEqual([(w.label, w.used_percent, w.resets_in_seconds) for w in windows],
                         [("5h", 40, 600), ("60m", 5, None)])

    def test_accounts_merge_the_ledger_with_cswap_readings_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir(mode=0o700)
            now = time.time()
            reading = {"windows": [[100, 300, int(now) + 900]], "allowed": None, "observed_at": now}
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(state)}), \
                    mock.patch.object(engine, "_cswap_readings", return_value={"claude:cswap-2": reading}):
                view = engine.accounts()
            (account,) = view.accounts
            self.assertEqual((account.key, account.status, account.used_percent), ("claude:cswap-2", "exhausted", 100))
            self.assertFalse((state / "firstchair" / "account-ledger.json").exists())

    def test_accounts_sort_cswap_numerically_track_active_and_drop_noise(self):
        from firstchair import accounts as mod_accounts
        from firstchair import cswap as mod_cswap
        from firstchair import switcher as mod_switcher

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            (state / "firstchair").mkdir(parents=True, mode=0o700)
            now = time.time()
            ledger = {
                "codex": {"events": [], "cooldown_until": None, "last_error": None,
                          "quota": {"windows": [[5, 300, int(now + 600)]], "allowed": None, "observed_at": now}},
                "codex:alpha": {"events": [], "cooldown_until": None, "last_error": None,
                                "quota": {"windows": [[10, 300, int(now + 600)]], "allowed": None, "observed_at": now}},
                "codex:beta": {"events": [], "cooldown_until": None, "last_error": None,
                               "quota": {"windows": [[20, 300, int(now + 600)]], "allowed": None, "observed_at": now}},
                "grok:ghost": {"events": [], "cooldown_until": None, "last_error": None, "quota": None},
            }
            (state / "firstchair" / "account-ledger.json").write_text(
                json.dumps({"schema_version": 1, "accounts": ledger}), encoding="utf-8",
            )
            fake_cswap = {
                "claude:cswap-10": {"windows": [[0, 300, int(now + 600)]], "allowed": None, "observed_at": now},
                "claude:cswap-2": {"windows": [[50, 300, int(now + 600)]], "allowed": None, "observed_at": now},
            }

            def fake_readings(_now):
                engine._CSWAP_META.active_key = "claude:cswap-2"
                engine._CSWAP_META.labels = {"claude:cswap-2": "two"}
                return fake_cswap

            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(state)}), \
                    mock.patch.object(mod_switcher, "engine_pid", return_value=None), \
                    mock.patch.object(mod_accounts, "list_profiles", return_value=[
                        {"provider": "codex", "profile": "alpha"},
                        {"provider": "codex", "profile": "beta"},
                    ]), \
                    mock.patch.object(mod_accounts, "active_profile_name",
                                      side_effect=lambda p: "beta" if p == "codex" else None), \
                    mock.patch.object(mod_cswap, "is_cswap_profile",
                                      side_effect=lambda p, pr: p == "claude" and str(pr).startswith("cswap-")), \
                    mock.patch.object(engine, "_cswap_readings", side_effect=fake_readings):
                view = engine.accounts()
            self.assertEqual([a.key for a in view.accounts],
                             ["codex:alpha", "codex:beta", "claude:cswap-2", "claude:cswap-10"])
            by_key = {a.key: a for a in view.accounts}
            self.assertTrue(by_key["codex:beta"].active)
            self.assertFalse(by_key["codex:alpha"].active)
            self.assertTrue(by_key["claude:cswap-2"].active)
            self.assertEqual(by_key["claude:cswap-2"].label, "two")
            self.assertTrue(by_key["codex:alpha"].switchable)
            self.assertTrue(by_key["claude:cswap-10"].switchable)

    def test_accounts_keeps_bare_key_with_cooldown_and_handles_active_errors(self):
        import subprocess
        from firstchair import accounts as mod_accounts
        from firstchair import switcher as mod_switcher
        from firstchair.provider import ProviderError

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            (state / "firstchair").mkdir(parents=True, mode=0o700)
            now = time.time()
            ledger = {
                "codex": {"events": [], "cooldown_until": int(now + 300), "last_error": "rate_limited",
                          "quota": {"windows": [[10, 300, int(now + 600)]], "allowed": True, "observed_at": now}},
                "codex:alpha": {"events": [], "cooldown_until": None, "last_error": None,
                                "quota": {"windows": [[20, 300, int(now + 600)]], "allowed": True, "observed_at": now}},
                "agy": {"events": [], "cooldown_until": None, "last_error": None,
                        "quota": {"windows": [[5, 300, int(now + 600)]], "allowed": True, "observed_at": now}},
                "agy:s1": {"events": [], "cooldown_until": None, "last_error": None,
                           "quota": {"windows": [[15, 300, int(now + 600)]], "allowed": True, "observed_at": now}},
            }
            (state / "firstchair" / "account-ledger.json").write_text(
                json.dumps({"schema_version": 1, "accounts": ledger}), encoding="utf-8",
            )

            def active_side(provider: str):
                if provider == "agy":
                    raise subprocess.TimeoutExpired(["secret-tool"], 15)
                if provider == "grok":
                    raise ProviderError("provider_unavailable")
                return "alpha"

            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(state)}), \
                    mock.patch.object(mod_switcher, "engine_pid", return_value=None), \
                    mock.patch.object(mod_accounts, "list_profiles", return_value=[
                        {"provider": "codex", "profile": "alpha"},
                        {"provider": "agy", "profile": "s1"},
                    ]), \
                    mock.patch.object(mod_accounts, "active_profile_name", side_effect=active_side), \
                    mock.patch.object(engine, "_cswap_readings", return_value={}):
                view = engine.accounts()
            by_key = {a.key: a for a in view.accounts}
            self.assertIn("codex", by_key)
            self.assertGreater(by_key["codex"].cooldown_seconds, 0)
            self.assertFalse(by_key["agy"].active)


class FormatTest(unittest.TestCase):
    def test_durations_and_tokens(self):
        self.assertEqual([engine.format_duration(s) for s in (None, 42, 185, 7980, 367200)],
                         ["", "42s", "3m 05s", "2h 13m", "4d 6h"])
        self.assertEqual([engine.format_tokens(n) for n in (None, 7, 1500, 20336, 2_500_000)],
                         ["?", "7", "1.5k", "20k", "2.5M"])


class EntryPointTest(unittest.TestCase):
    def test_bare_firstchair_without_a_terminal_still_prints_usage(self):
        stderr = io.StringIO()
        with mock.patch.object(sys.stdin, "isatty", return_value=False), \
                contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as exit_:
            cli.main([])
        self.assertEqual(exit_.exception.code, 2)
        self.assertIn("usage: firstchair", stderr.getvalue())

    def test_console_refuses_a_non_interactive_terminal(self):
        from firstchair import console

        stderr = io.StringIO()
        with mock.patch.object(sys.stdin, "isatty", return_value=False), contextlib.redirect_stderr(stderr):
            code = cli.main(["console"])
        self.assertEqual(code, 2)
        self.assertTrue(stderr.getvalue().startswith("fchair needs an interactive terminal")
                        or stderr.getvalue().startswith(console.INSTALL_HINT))


def _private_state(test: unittest.TestCase) -> Path:
    """Point XDG_STATE_HOME at a private temporary directory for one test."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    state = Path(tmp.name) / "state"
    state.mkdir(mode=0o700)
    patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(state)})
    patcher.start()
    test.addCleanup(patcher.stop)
    return state


def _git_project(base: Path, name: str) -> Path:
    import subprocess

    root = base / name
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "commit", "-q", "--allow-empty", "-m", "init"],
        check=True,
    )
    (root / ".firstchair").mkdir()
    return root


def _score_file(path: Path, *parts: dict, **extra: object) -> Path:
    path.write_text(json.dumps({"parts": list(parts), **extra}), encoding="utf-8")
    return path


class ChangesTest(unittest.TestCase):
    def _score(self, status, *part_statuses):
        return engine.Score("alpha", Path("/x"), "night", "claude", status, "", None, 1, tuple(
            engine.Part(f"p{i}", "codex", "codex", "read", st) for i, st in enumerate(part_statuses)
        ))

    def _job(self, status):
        return engine.Job("alpha", Path("/x"), "ask", "codex", "read", status, None, None)

    def test_first_snapshot_reports_nothing(self):
        new = engine.WorkView(scores=(self._score("running", "running"),), taken_at=2.0)
        self.assertEqual(engine.changes(engine.WorkView(), new), [])

    def test_finished_and_failed_parts_scores_and_workers_are_reported(self):
        old = engine.WorkView(scores=(self._score("running", "running", "running"),),
                              jobs=(self._job("running"),), taken_at=1.0)
        new = engine.WorkView(scores=(self._score("failed", "completed", "failed"),),
                              jobs=(self._job("completed"),), taken_at=2.0)
        events = engine.changes(old, new)
        self.assertIn(("information", "night: part p0 completed"), events)
        self.assertIn(("error", "night: part p1 failed"), events)
        self.assertIn(("error", "Score night failed · 1/2 parts"), events)
        self.assertIn(("information", "Worker ask completed"), events)

    def test_new_running_work_is_announced(self):
        old = engine.WorkView(taken_at=1.0)
        new = engine.WorkView(scores=(self._score("running", "running"),), jobs=(self._job("running"),), taken_at=2.0)
        self.assertEqual(engine.changes(old, new), [
            ("information", "Score night started in alpha"), ("information", "Worker ask started on codex"),
        ])


class TimingTest(unittest.TestCase):
    def test_a_finished_part_reports_its_run_time_and_the_score_its_end(self):
        row = _part("first", "completed", started_at="2026-11-30T10:00:00+00:00",
                    ended_at="2026-11-30T10:03:05+00:00")
        part = engine.read_part(row, time.time())
        self.assertEqual(part.elapsed_seconds, 185)
        score = engine.Score("a", Path("/x"), "n", "claude", "completed", "", None, 1, (part,))
        self.assertEqual(score.ended_at, datetime(2026, 11, 30, 10, 3, 5, tzinfo=timezone.utc).timestamp())

    def test_finished_jobs_carry_tokens_and_sort_newest_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _project(Path(tmp), "alpha")
            jobs = root / ".firstchair" / "delegations"
            for name, started in (("older", 1000), ("newer", 2000)):
                (jobs / name).mkdir(parents=True)
                (jobs / name / "summary.json").write_text(json.dumps({
                    "name": name, "provider": "codex", "mode": "read", "status": "completed",
                    "pid": 1, "started_at": started, "elapsed_seconds": 12.5,
                    "usage": {"input_tokens": 1500, "output_tokens": 40},
                }))
            view = engine.work((("alpha", root),))
            self.assertEqual([j.name for j in view.jobs], ["newer", "older"])
            self.assertEqual((view.jobs[0].input_tokens, view.jobs[0].output_tokens), (1500, 40))

    def test_relative_times(self):
        self.assertEqual(engine.format_ago(None), "")
        self.assertEqual(engine.format_ago(100.0, now=130.0), "just now")
        self.assertEqual(engine.format_ago(0.0, now=7980.0), "2h ago")


class CswapSlotsTest(unittest.TestCase):
    def test_a_slot_with_a_stale_reading_is_still_listed_and_cswap_is_read_once(self):
        _private_state(self)
        with mock.patch.object(engine, "_cswap_readings", return_value={"claude:cswap-4": None}) as readings:
            view = engine.accounts()
        readings.assert_called_once()
        (account,) = view.accounts
        self.assertEqual((account.key, account.windows, account.used_percent), ("claude:cswap-4", (), None))


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.state = _private_state(self)
        # Every provider is "installed": these tests never start one.
        from firstchair import delegation

        which = mock.patch.object(delegation.shutil, "which", side_effect=lambda name, *a, **k: f"/fake/{name}")
        which.start()
        self.addCleanup(which.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = _git_project(self.base, "alpha")

    def test_settings_round_trip_privately(self):
        control.save_setting("theme", "firstchair-light")
        self.assertEqual(control.load_settings()["theme"], "firstchair-light")
        path = self.state / "firstchair" / "console" / "settings.json"
        self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_switch_account_guards_engine_and_routes_providers(self):
        from firstchair import accounts as mod_accounts
        from firstchair import cswap as mod_cswap
        from firstchair import switcher as mod_switcher
        from firstchair.provider import ProviderError

        with mock.patch.object(mod_switcher, "engine_pid", return_value=4242), \
                mock.patch.object(mod_switcher, "load_settings", return_value={"providers": ["codex"]}):
            with self.assertRaisesRegex(control.ControlError, "auto-switch engine is running"):
                control.switch_account("codex", "beta")

        with mock.patch.object(mod_switcher, "engine_pid", return_value=None), \
                mock.patch.object(mod_accounts, "use_signin",
                                  return_value={"profile": "beta", "runningPids": [1234]}) as use_fn, \
                mock.patch.object(mod_cswap, "is_cswap_profile", return_value=True), \
                mock.patch.object(mod_cswap, "switch_profile", return_value={"profile": "cswap-10"}) as cswap_fn:
            switched = control.switch_account("codex", "beta")
            self.assertEqual(switched["profile"], "beta")
            self.assertIn("1 open session", str(switched["sessionNote"]))
            use_fn.assert_called_once_with(
                "codex", "beta", None, strict=False, source="user", reason="manual switch from console",
            )
            self.assertEqual(control.switch_account("claude", "cswap-10")["profile"], "cswap-10")
            cswap_fn.assert_called_once_with("cswap-10")

        with mock.patch.object(mod_switcher, "engine_pid", return_value=4242), \
                mock.patch.object(mod_cswap, "is_cswap_profile", return_value=True), \
                mock.patch.object(mod_cswap, "switch_profile", side_effect=ProviderError("provider_unavailable")):
            with self.assertRaisesRegex(control.ControlError, "provider_unavailable"):
                control.switch_account("claude", "cswap-10")

    def test_plan_checks_the_score_like_conduct_run(self):
        score = _score_file(self.base / "score.json",
                            {"name": "look", "seat": "codex", "mode": "read", "task": "Read the tests"},
                            {"name": "follow", "seat": "grok", "mode": "read", "task": "Check", "after": "look"})
        plan = control.plan_score(self.root, score, "claude", "night")
        self.assertEqual([p["name"] for p in plan.parts], ["look", "follow"])
        self.assertEqual((plan.limit, plan.lead), (1, "claude"))
        with self.assertRaisesRegex(control.ControlError, "runs at the same time"):
            control.plan_score(self.root, score, "claude", "night", limit=2)
        with self.assertRaisesRegex(control.ControlError, "could not read score"):
            control.plan_score(self.root, self.base / "missing.json", "claude", "night")
        _board(self.root, "night", "completed", [])
        with self.assertRaisesRegex(control.ControlError, "already exists"):
            control.plan_score(self.root, score, "claude", "night")

    def test_launch_starts_conduct_run_detached_and_remembers_the_score_for_resume(self):
        score = _score_file(self.base / "score.json",
                            {"name": "look", "seat": "codex", "mode": "read", "task": "Read the tests"})
        plan = control.plan_score(self.root, score, "claude", "night", rotate=True)
        with mock.patch.object(control, "_start", return_value=4242) as start:
            log = control.launch_score(plan)
        argv, cwd, log_arg = start.call_args.args
        self.assertEqual(argv[1:3], ["-m", "firstchair"])
        self.assertIn("run", argv)
        self.assertEqual(argv[argv.index("--session") + 1], control.SESSION)
        self.assertIn("--rotate-accounts", argv)
        self.assertEqual(argv[argv.index("--providers") + 1], "all")
        self.assertEqual((cwd, log_arg), (self.root, log))
        with self.assertRaisesRegex(control.ControlError, "not in this run's providers"):
            control.plan_score(self.root, score, "claude", "solo", team=("claude",))
        auto = _score_file(self.base / "auto.json",
                           {"name": "look", "seat": "auto", "mode": "read", "task": "Read the tests"})
        solo = control.plan_score(self.root, auto, "claude", "solo", team=("claude",))
        self.assertEqual({part["provider"] for part in solo.parts}, {"claude"})
        with mock.patch.object(control, "_start", return_value=1) as start:
            control.launch_score(solo)
        argv = start.call_args.args[0]
        self.assertEqual(argv[argv.index("--providers") + 1], "claude")
        board = _board(self.root, "night", "running", [], session=control.SESSION)
        del board
        (running,) = engine.read_scores("alpha", self.root, time.time())
        self.assertTrue(control.can_resume(running))
        with mock.patch.object(control, "_start", return_value=1) as start:
            control.resume_score(running)
        argv = start.call_args.args[0]
        self.assertIn("resume", argv)
        self.assertEqual(argv[argv.index("--session") + 1], control.SESSION)

    def test_resume_refuses_a_score_the_console_did_not_start(self):
        _board(self.root, "theirs", "running", [])
        (score,) = engine.read_scores("alpha", self.root, time.time())
        self.assertFalse(control.can_resume(score))
        with self.assertRaisesRegex(control.ControlError, "did not start"):
            control.resume_score(score)

    def test_dispatch_writes_a_private_task_file_and_reads_the_reply_back(self):
        with mock.patch.object(control, "_start", return_value=1) as start:
            name = control.dispatch_worker(self.root, "codex", "read", "  Explain the tests  ", "ask")
        argv = start.call_args.args[0]
        self.assertEqual(name, "ask")
        task_file = Path(argv[argv.index("--prompt-file") + 1])
        self.assertEqual(task_file.read_text(), "Explain the tests\n")
        self.assertEqual(task_file.stat().st_mode & 0o077, 0)
        output = Path(argv[argv.index("--output") + 1])
        output.write_text(json.dumps({"reply": "They cover the CLI.", "changes": {"status": ""}}))
        job = engine.Job("alpha", self.root, "ask", "codex", "read", "completed", control.SESSION, 3)
        self.assertEqual(control.worker_reply(job), "They cover the CLI.")

    def test_an_early_refusal_is_read_from_the_launch_log(self):
        with mock.patch.object(control, "_start", return_value=1) as start:
            control.dispatch_worker(self.root, "codex", "read", "x", "ask")
        log = start.call_args.args[2]
        log.write_text('warming up\n{"error": "git worktree add failed"}\n')
        self.assertEqual(control.early_failure(self.root, "ask"), "git worktree add failed")
        log.write_text('{"status": "completed"}\n')
        self.assertIsNone(control.early_failure(self.root, "ask"))

    def test_dispatch_refusals(self):
        with mock.patch.object(control, "_start") as start:
            for args, message in (
                (("grok", "write", "edit"), "Grok write"),
                (("codex", "read", "   "), "Type the task"),
                (("nobody", "read", "x"), "unknown worker"),
            ):
                with self.assertRaisesRegex(control.ControlError, message):
                    control.dispatch_worker(self.root, *args, name="job")
            with self.assertRaisesRegex(control.ControlError, "name must be"):
                control.dispatch_worker(self.root, "codex", "read", "x", "Bad Name")
        start.assert_not_called()


class MouseOptionTest(unittest.TestCase):
    @unittest.skipIf(textual is None, "the console needs the tui extra")
    def test_no_mouse_by_flag_or_environment(self):
        from firstchair import console

        for argv, env, expected in ((["--no-mouse"], {}, False), ([], {"FIRSTCHAIR_CONSOLE_MOUSE": "0"}, False),
                                    ([], {}, True)):
            with mock.patch("firstchair.console.app.FirstchairConsole.run") as run, \
                    mock.patch.object(sys.stdin, "isatty", return_value=True), \
                    mock.patch.object(sys.stdout, "isatty", return_value=True), \
                    mock.patch.dict(os.environ, env):
                if not env:
                    os.environ.pop("FIRSTCHAIR_CONSOLE_MOUSE", None)  # Restored by patch.dict.
                self.assertEqual(console.main(argv), 0)
            self.assertEqual(run.call_args.kwargs, {"mouse": expected})


@unittest.skipIf(textual is None, "the console needs the tui extra")
class ConsoleAppTest(unittest.TestCase):
    def setUp(self):
        self.state = _private_state(self)

    def _run(self, scenario, *, conductor=False):
        from firstchair.console.app import FirstchairConsole

        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            root = _project(Path(tmp), "alpha")
            board = _board(root, "night", "running", [_part("first", "completed"), _part("second", "running")],
                           session="s-abc")
            if conductor:  # Hold the score's lock as a live conductor does.
                handle = stack.enter_context(open(board / "lock", "a"))
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            empty = engine.AccountsView(taken_at=1.0)
            with mock.patch.object(engine, "accounts", return_value=empty), \
                    mock.patch.object(engine, "seats", return_value=engine.seats_offline()):
                app = FirstchairConsole(root)

                async def drive():
                    async with app.run_test(size=(100, 40)) as pilot:
                        for _ in range(50):
                            if app.snap.work.scores:
                                break
                            await pilot.pause(0.1)
                        await scenario(app, pilot)

                asyncio.run(drive())

    def test_dashboard_shows_the_running_score_and_the_scores_view_lists_its_parts(self):
        async def scenario(app, pilot):
            from firstchair.console.app import Monitor, Row, ScoresScreen

            monitor = app.screen.query_one(Monitor).render().plain
            self.assertIn("night", monitor)
            self.assertIn("1/2 parts", monitor)
            self.assertIn("● running", monitor)
            await pilot.press("s")
            await pilot.pause(0.2)
            self.assertIsInstance(app.screen, ScoresScreen)
            text = app.screen.query_one(Row).query_one("Static").render()
            self.assertIn("second", str(text))

        self._run(scenario)

    @unittest.skipIf(fcntl is None or not os.path.exists("/proc/locks"), "needs flock and /proc/locks")
    def test_cancel_asks_first_and_no_leaves_the_score_alone(self):
        async def scenario(app, pilot):
            from firstchair.console.app import ConfirmModal

            with mock.patch.object(control, "cancel_score") as cancel:
                await pilot.press("s")
                await pilot.pause(0.2)
                app.screen.query_one("#items").index = 0
                await pilot.press("c")
                await pilot.pause(0.2)
                self.assertIsInstance(app.screen, ConfirmModal)
                await pilot.press("n")
                await pilot.pause(0.2)
                cancel.assert_not_called()

        self._run(scenario, conductor=True)

    def test_cancel_without_a_live_conductor_points_to_resume(self):
        async def scenario(app, pilot):
            from firstchair.console.app import ConfirmModal

            with mock.patch.object(app, "notify") as notify:
                app.confirm_cancel(app.snap.work.scores[0])
            self.assertNotIsInstance(app.screen, ConfirmModal)
            self.assertIn("conduct resume", notify.call_args.args[0])

        self._run(scenario)

    def test_help_opens_and_closes(self):
        async def scenario(app, pilot):
            from firstchair.console.modals import TextModal

            await pilot.press("question_mark")
            await pilot.pause(0.2)
            self.assertIsInstance(app.screen, TextModal)
            await pilot.press("escape")
            await pilot.pause(0.2)
            self.assertNotIsInstance(app.screen, TextModal)

        self._run(scenario)

    def test_theme_choice_is_remembered(self):
        async def scenario(app, pilot):
            await pilot.press("ctrl+t")
            await pilot.pause(0.2)
            self.assertEqual(app.theme, "firstchair-light")
            self.assertEqual(control.load_settings()["theme"], "firstchair-light")

        self._run(scenario)

    def test_new_score_form_checks_the_plan_and_shows_it_before_starting(self):
        async def scenario(app, pilot):
            from textual.widgets import Input

            from firstchair.console.modals import ConfirmModal, ScoreForm

            plan = control.ScorePlan(app.projects[0][1], Path("/s.json"), "claude", "night2", 1, False, (
                {"name": "look", "seat": "codex", "provider": "codex", "mode": "read", "timeout_seconds": 1800.0},
            ))
            with mock.patch.object(control, "plan_score", return_value=plan) as planned, \
                    mock.patch.object(control, "launch_score") as launch:
                await pilot.press("n")
                await pilot.pause(0.2)
                self.assertIsInstance(app.screen, ScoreForm)
                app.screen.query_one("#score", Input).value = "s.json"
                name = app.screen.query_one("#name", Input)
                name.value = "night2"
                name.focus()
                await pilot.press("enter")
                for _ in range(20):
                    if isinstance(app.screen, ConfirmModal):
                        break
                    await pilot.pause(0.1)
                self.assertIsInstance(app.screen, ConfirmModal)
                self.assertEqual(planned.call_args.args[1:4], (Path("s.json"), "claude", "night2"))
                await pilot.press("n")
                await pilot.pause(0.2)
                launch.assert_not_called()

        self._run(scenario)


if __name__ == "__main__":
    unittest.main()


class SetupControlTest(unittest.TestCase):
    """The setup view's control layer: next steps, sign-in checks, tests and teams."""

    def test_next_step_walks_install_sign_in_test_ready(self):
        S = control.SetupStatus
        self.assertEqual(S("codex").next_step, "check")
        self.assertEqual(S("codex", False, contract="missing").next_step, "install")
        self.assertEqual(S("codex", True, "9.9.9", "unsupported_provider_version").next_step, "update")
        self.assertEqual(S("codex", True, "1.0.0", "verified").next_step, "check")
        self.assertEqual(S("codex", True, "1.0.0", "verified", False).next_step, "sign-in")
        self.assertEqual(S("codex", True, "1.0.0", "verified", True).next_step, "test")
        self.assertEqual(S("codex", True, "1.0.0", "verified", True, "ok").next_step, "ready")

    def test_check_reads_the_sign_in_without_a_prompt(self):
        from firstchair import live, quota

        ready = {"executable": "/fake/agy", "version": "1.5.20", "contract": "verified"}
        with mock.patch.object(live, "readiness", return_value=ready), \
                mock.patch.object(quota, "read_quota", return_value=object()) as read:
            status = control.check_setup("agy")
        read.assert_called_once_with("agy", None)
        self.assertEqual((status.signed_in, status.next_step), (True, "test"))
        with mock.patch.object(live, "readiness", return_value=ready), \
                mock.patch.object(quota, "read_quota", return_value=None):
            self.assertEqual(control.check_setup("agy").next_step, "sign-in")
        missing = {"executable": None, "version": None, "contract": "missing"}
        with mock.patch.object(live, "readiness", return_value=missing), \
                mock.patch.object(quota, "read_quota", side_effect=AssertionError("not asked")):
            status = control.check_setup("grok")
        self.assertEqual(status.next_step, "install")
        self.assertIn(control.INSTALL_HINTS["grok"], status.detail)

    def test_a_passed_test_survives_a_recheck_of_the_same_version(self):
        from firstchair import live, quota

        ready = {"executable": "/fake/codex", "version": "1.0.0", "contract": "verified"}
        before = control.SetupStatus("codex", True, "1.0.0", "verified", True, "ok")
        with mock.patch.object(live, "readiness", return_value=ready), \
                mock.patch.object(quota, "read_quota", return_value=object()):
            self.assertEqual(control.check_setup("codex", before).next_step, "ready")

    def test_the_test_prompt_must_come_back(self):
        from firstchair import live
        from firstchair.provider import ProviderError
        from firstchair.usage import Reply, Usage

        with mock.patch.object(live.LiveProvider, "ask", return_value=Reply("FIRSTCHAIR_SETUP_OK", Usage())):
            self.assertEqual(control.test_provider("claude")[0], "ok")
        with mock.patch.object(live.LiveProvider, "ask", return_value=Reply("hello", Usage())):
            self.assertEqual(control.test_provider("claude")[0], "unexpected_reply")
        with mock.patch.object(live.LiveProvider, "ask", side_effect=ProviderError("authorization_failed")):
            self.assertEqual(control.test_provider("claude")[0], "authorization_failed")

    def test_login_runs_the_providers_own_sign_in(self):
        self.assertEqual(control.login_argv("agy"), ["agy"])
        self.assertEqual(control.login_argv("codex"), ["codex", "login"])
        self.assertIn("terms", control.login_hint("agy").lower())
        self.assertEqual(control.login_hint("codex"), "")
        with self.assertRaises(control.ControlError):
            control.login_argv("gemini")

    def test_team_for_always_holds_the_lead(self):
        self.assertIsNone(control.team_for("claude", None))
        self.assertIsNone(control.team_for("claude", control.WORKER_PROVIDERS))
        self.assertEqual(control.team_for("agy", ()), ("agy",))
        self.assertEqual(control.team_for("claude", ("grok",)), ("claude", "grok"))


class SetupScreenTest(ConsoleAppTest):
    def test_setup_lists_every_provider_and_space_saves_the_team(self):
        statuses = {
            name: control.SetupStatus(name, True, "1.0.0", "verified", name != "agy", None)
            for name in control.WORKER_PROVIDERS
        }
        with mock.patch.object(control, "check_setup", side_effect=lambda name, previous=None: statuses[name]):
            async def scenario(app, pilot):
                from firstchair.console.app import SetupScreen

                await pilot.press("p")
                for _ in range(30):
                    await pilot.pause(0.1)
                    if all(s.contract for s in app.setup.values()):
                        break
                self.assertIsInstance(app.screen, SetupScreen)
                self.assertEqual(app.setup["agy"].next_step, "sign-in")
                self.assertEqual(app.setup["codex"].next_step, "test")
                for _ in range(30):
                    await pilot.pause(0.1)
                    if app.screen.highlighted() == "codex":
                        break
                self.assertEqual(app.screen.highlighted(), "codex")
                await pilot.press("space")  # The first row: codex leaves the team.
                for _ in range(20):
                    await pilot.pause(0.05)
                    if "codex" not in app.team:
                        break
                self.assertNotIn("codex", app.team)
                self.assertEqual(sorted(control.load_settings()["team"]),
                                 sorted(set(control.WORKER_PROVIDERS) - {"codex"}))

            self._run(scenario)


@unittest.skipIf(textual is None, "the console needs the tui extra")
class SwitchScreenTest(ConsoleAppTest):
    """The auto-switch screen draws the engine's files and changes its settings. Synthetic accounts."""

    def _engine_files(self):
        from firstchair import switcher

        directory = switcher.switch_dir()
        now = time.time()
        state = {
            "at": now, "providers": {"codex": {
                "active": "alpha", "running": 2, "decision": "no switch",
                "accounts": [
                    {"profile": "alpha", "windows": [[12, 300, int(now + 3600)], [40, 10080, int(now + 86400)]],
                     "score": 25.0, "weight": 1, "flag": None, "observed_at": now},
                    {"profile": "beta", "windows": [[90, 300, int(now + 600)]], "score": 1.2, "weight": 1,
                     "flag": "over 5h line", "observed_at": now},
                ]}},
            "activity": {"codex": {"hour": {"alpha": [1500, 30, 1]}, "today": {"alpha": [1500, 30, 1]},
                                   "last": [{"at": now - 60, "profile": "alpha", "model": "m-1", "calls": 2,
                                             "sent": 1500, "recv": 30}]}},
        }
        (directory / "state.json").write_text(json.dumps(state), encoding="utf-8")
        switcher.save_settings({"providers": ["codex"]}, directory)
        switcher.append_event(directory, {"at": now - 5, "kind": "start", "text": "engine started: DRY-RUN"})
        switcher.append_event(directory, {"at": now, "kind": "would", "provider": "codex",
                                          "text": "would switch alpha → beta (active over 5h line)"})
        return directory

    def test_the_switch_screen_shows_accounts_scores_activity_and_the_log(self):
        directory = self._engine_files()

        async def scenario(app, pilot):
            from textual.widgets import RichLog

            from firstchair.console.app import SwitchScreen

            await pilot.press("u")
            for _ in range(30):
                await pilot.pause(0.1)
                if isinstance(app.screen, SwitchScreen) and app.screen.view:
                    break
            self.assertIsInstance(app.screen, SwitchScreen)
            panel = str(app.screen.query_one("#switch-panel").render())
            for expected in ("alpha", "● active", "2 open sessions", "DRY-RUN", "threshold 70%",
                             "score", "over 5h line", "on this computer", "engine stopped"):
                self.assertIn(expected, panel)
            log = "\n".join(line.text for line in app.screen.query_one(RichLog).lines)
            self.assertIn("would switch alpha → beta", log)
            # b flips the strategy and saves it where the engine reads it.
            await pilot.press("b")
            for _ in range(20):
                await pilot.pause(0.1)
                if json.loads((directory / "settings.json").read_text()).get("strategy") == "threshold":
                    break
            self.assertEqual(json.loads((directory / "settings.json").read_text())["strategy"], "threshold")
            # l asks before going live; n leaves it in dry-run.
            await pilot.press("l")
            await pilot.pause(0.2)
            await pilot.press("n")
            await pilot.pause(0.2)
            self.assertNotEqual(json.loads((directory / "settings.json").read_text()).get("live"), True)

        self._run(scenario)


@unittest.skipIf(textual is None, "the console needs the tui extra")
class SwitchPanelDataTest(unittest.TestCase):
    def test_a_damaged_state_entry_reads_as_not_read_yet(self):
        from firstchair.console.render import switch_panel
        from firstchair.console.theme import DARK, Palette

        palette = Palette.from_theme(DARK)
        for junk in (None, [], "text", 5):
            view = {
                "state": {"providers": {"codex": junk}, "activity": {"codex": junk}, "at": 1.0},
                "settings": {"providers": ["codex"], "poll_seconds": 60},
                "pid": None,
                "events": [],
            }
            with self.subTest(junk=junk):
                self.assertIn("not read yet", switch_panel(view, 100, palette).plain)
        self.assertIn("codex", switch_panel(
            {"state": "damaged", "settings": {"providers": ["codex"]}}, 100, palette,
        ).plain)


@unittest.skipIf(textual is None, "the console needs the tui extra")
class AccountsScreenSwitchTest(ConsoleAppTest):
    def _accounts_view(self, *, engine_pid: int | None = None) -> engine.AccountsView:
        def acct(
            provider: str, profile: str, used: int, *, active: bool = False, label: str | None = None,
        ) -> engine.Account:
            return engine.Account(
                key=f"{provider}:{profile}",
                provider=provider,
                profile=profile,
                status="ready",
                used_percent=used,
                usage_source="provider",
                reading_age_seconds=5,
                windows=(engine.UsageWindow("5h", used, None),),
                tokens=0,
                calls=0,
                cooldown_seconds=0,
                last_error=None,
                active=active,
                switchable=True,
                label=label,
            )

        return engine.AccountsView(
            accounts=(
                acct("codex", "alpha", 10, active=True),
                acct("codex", "beta", 20),
                acct("claude", "cswap-2", 30, active=True, label="slot-two"),
                acct("claude", "cswap-10", 0),
            ),
            taken_at=1.0,
            engine_pid=engine_pid,
        )

    def _run_with_accounts(self, view: engine.AccountsView, scenario):
        from firstchair.console.app import FirstchairConsole

        with tempfile.TemporaryDirectory() as tmp:
            root = _project(Path(tmp), "alpha")
            with mock.patch.object(engine, "accounts", return_value=view), \
                    mock.patch.object(engine, "seats", return_value=engine.seats_offline()):
                app = FirstchairConsole(root)

                async def drive():
                    async with app.run_test(size=(100, 40)) as pilot:
                        for _ in range(50):
                            if app.snap.accounts.accounts:
                                break
                            await pilot.pause(0.1)
                        await scenario(app, pilot)

                asyncio.run(drive())

    def test_accounts_screen_groups_skips_headers_and_switches_when_stopped(self):
        view = self._accounts_view(engine_pid=None)

        async def scenario(app, pilot):
            from textual.widgets import ListView

            from firstchair.console.app import AccountsScreen, Row

            with mock.patch.object(control, "switch_account", return_value={"profile": "beta"}) as switch:
                await pilot.press("a")
                for _ in range(30):
                    await pilot.pause(0.1)
                    if isinstance(app.screen, AccountsScreen) and app.screen.query(Row):
                        break
                self.assertIsInstance(app.screen, AccountsScreen)
                rows = list(app.screen.query(Row))
                self.assertEqual(
                    [r.key for r in rows],
                    ["__group__:codex", "codex:alpha", "codex:beta",
                     "__group__:claude", "claude:cswap-2", "claude:cswap-10"],
                )
                self.assertTrue(rows[0].disabled)
                self.assertTrue(rows[3].disabled)
                # Cursor starts on first real account (skipping the codex header).
                self.assertEqual(app.screen.highlighted(), "codex:alpha")
                # Arrow down to codex:beta and press s to switch manually.
                await pilot.press("down")
                await pilot.pause(0.1)
                self.assertEqual(app.screen.highlighted(), "codex:beta")
                await pilot.press("s")
                await pilot.pause(0.2)
                switch.assert_called_once_with("codex", "beta")
                # Arrow down past codex:beta skips __group__:claude and lands on claude:cswap-2.
                await pilot.press("down")
                await pilot.pause(0.1)
                self.assertEqual(app.screen.highlighted(), "claude:cswap-2")
                # Selecting claude:cswap-10 (click / ListView.Selected) switches via cswap.
                app.screen.query_one("#items", ListView).post_message(ListView.Selected(app.screen.query_one("#items", ListView), rows[5], 5))
                await pilot.pause(0.2)
                self.assertEqual(switch.call_args_list[-1].args, ("claude", "cswap-10"))

        self._run_with_accounts(view, scenario)

    def test_accounts_screen_blocks_manual_switch_while_engine_runs(self):
        view = self._accounts_view(engine_pid=9999)

        async def scenario(app, pilot):
            from textual.widgets import ListView

            from firstchair.console.app import AccountsScreen, Row

            with mock.patch.object(control, "switch_account", return_value={"profile": "cswap-10"}) as switch:
                await pilot.press("a")
                for _ in range(30):
                    await pilot.pause(0.1)
                    if isinstance(app.screen, AccountsScreen) and app.screen.query(Row):
                        break
                rows = list(app.screen.query(Row))
                await pilot.press("down")
                await pilot.pause(0.1)
                await pilot.press("s")
                await pilot.pause(0.2)
                switch.assert_not_called()
                # Claude (managed by cswap) remains manually switchable even while non-Claude engine runs.
                app.screen.query_one("#items", ListView).post_message(
                    ListView.Selected(app.screen.query_one("#items", ListView), rows[5], 5)
                )
                await pilot.pause(0.2)
                switch.assert_called_once_with("claude", "cswap-10")

        self._run_with_accounts(view, scenario)

    def test_switch_screen_s_opens_accounts_when_stopped(self):
        view = self._accounts_view(engine_pid=None)

        async def scenario(app, pilot):
            from firstchair.console.app import AccountsScreen, SwitchScreen

            with mock.patch.object(control, "switch_view", return_value={"state": {}, "settings": {}, "pid": None, "events": []}):
                await pilot.press("u")
                for _ in range(20):
                    await pilot.pause(0.1)
                    if isinstance(app.screen, SwitchScreen) and app.screen.view:
                        break
                self.assertIsInstance(app.screen, SwitchScreen)
                await pilot.press("s")
                for _ in range(20):
                    await pilot.pause(0.1)
                    if isinstance(app.screen, AccountsScreen):
                        break
                self.assertIsInstance(app.screen, AccountsScreen)

        self._run_with_accounts(view, scenario)
