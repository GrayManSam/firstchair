"""The auto-switch engine: scoring, decisions, the poll loop and its files. Synthetic accounts only."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from firstchair import activity, switcher
from firstchair.quota import Quota, Window

NOW = 1_800_000_000.0
HOUR = 3600


def windows(five: int, week: int, *, five_left: float = 4 * HOUR, week_left: float = 100 * HOUR) -> list:
    return [[five, 300, int(NOW + five_left)], [week, 10080, int(NOW + week_left)]]


def candidate(name: str, five: int, week: int, **extra) -> switcher.Candidate:
    c = switcher.Candidate(name, windows(five, week, **extra), observed_at=NOW)
    return switcher.assess(c, 70, NOW)


SETTINGS = switcher.parse_settings({})


class ScoreTests(unittest.TestCase):
    def test_score_is_the_tightest_window_quota_per_hour_left(self):
        # 7d: 100% left over 100h = 0.01/h; 5h: 50% over 4h = 0.125/h. Tightest is 7d -> 10.0.
        self.assertAlmostEqual(switcher.score(windows(50, 0), 1, NOW), 10.0)
        self.assertAlmostEqual(switcher.score(windows(50, 0), 3, NOW), 30.0)
        self.assertIsNone(switcher.score([], 1, NOW))

    def test_a_window_soon_to_reset_counts_at_least_a_quarter_hour(self):
        self.assertAlmostEqual(switcher.score([[0, 300, int(NOW + 60)]], 1, NOW), 4000.0)

    def test_flags_say_why_an_account_cannot_take_over(self):
        self.assertIsNone(candidate("a", 10, 10).flag)
        self.assertEqual(candidate("b", 80, 10).flag, "over 5h line")
        self.assertEqual(candidate("c", 10, 95).flag, "over 7d line")
        refused = switcher.Candidate("d", windows(0, 0), allowed=False, observed_at=NOW)
        self.assertEqual(switcher.assess(refused, 70, NOW).flag, "refused")
        resting = switcher.Candidate("e", windows(0, 0), observed_at=NOW, resting_until=NOW + 60)
        self.assertEqual(switcher.assess(resting, 70, NOW).flag, "resting")
        self.assertEqual(switcher.assess(switcher.Candidate("f"), 70, NOW).flag, "no reading")
        expired = switcher.Candidate("g", problem="auth_expired")
        self.assertEqual(switcher.assess(expired, 70, NOW).flag, "sign-in expired")
        no_panel = switcher.Candidate("h", problem="no_usage_panel")
        self.assertEqual(switcher.assess(no_panel, 70, NOW).flag, "no usage panel")

    def test_an_old_reading_is_not_trusted(self):
        def old():
            return switcher.Candidate("a", windows(0, 0), observed_at=NOW - 4 * 86400)

        self.assertIsNone(switcher.assess(old(), 70, NOW).flag)  # No limit given: kept.
        stale = switcher.assess(old(), 70, NOW, stale_after=240)
        self.assertEqual(stale.flag, "stale reading")
        result = switcher.decide(candidate("x", 90, 10), [stale], SETTINGS, running=0, now=NOW, last_switch=None)
        self.assertEqual(result.kind, "none")

    def test_window_labels(self):
        self.assertEqual([switcher.window_label(m) for m in (300, 10080, 1440, 45, None)],
                         ["5h", "7d", "1d", "45m", "window"])
        self.assertEqual(switcher.window_label(300, "gemini"), "gemini 5h")
        self.assertEqual(switcher.window_label(10080, "claude"), "claude 7d")

    def test_multi_pool_windows_score_and_flag_the_pool_that_crossed(self):
        c = switcher.Candidate(
            "a",
            [[80, 300, int(NOW + 3600), "gemini"], [10, 10080, int(NOW + 100 * HOUR), "claude"]],
            observed_at=NOW,
        )
        switcher.assess(c, 70, NOW)
        self.assertEqual(c.flag, "over gemini 5h line")
        self.assertIn("gemini 5h 80%", switcher.usage_text(c))
        self.assertIn("claude 7d 10%", switcher.usage_text(c))


class DecideTests(unittest.TestCase):
    def decide(self, active, others, *, running=0, last=None, settings=SETTINGS):
        return switcher.decide(active, others, settings, running=running, now=NOW, last_switch=last)

    def test_over_the_line_moves_to_the_best_ready_account(self):
        result = self.decide(candidate("a", 90, 10), [candidate("b", 0, 50), candidate("c", 0, 10)])
        self.assertEqual((result.kind, result.target), ("switch", "c"))
        self.assertIn("over 5h line", result.reason)

    def test_over_the_line_with_nobody_ready_stays(self):
        result = self.decide(candidate("a", 90, 10), [candidate("b", 95, 10)])
        self.assertEqual(result.kind, "none")
        self.assertIn("no other account is ready", result.reason)

    def test_a_threshold_move_happens_even_with_sessions_open(self):
        result = self.decide(candidate("a", 90, 10), [candidate("b", 0, 0)], running=2)
        self.assertEqual(result.kind, "switch")

    def test_balance_needs_the_margin(self):
        close = self.decide(candidate("a", 0, 10), [candidate("b", 0, 0)])  # 9.0 vs 10.0
        self.assertEqual(close.kind, "none")
        self.assertIn("need +25%", close.reason)
        far = self.decide(candidate("a", 0, 60), [candidate("b", 0, 0)])  # 4.0 vs 10.0
        self.assertEqual((far.kind, far.target), ("switch", "b"))

    def test_balance_waits_for_dwell_and_for_open_sessions(self):
        active, other = candidate("a", 0, 60), candidate("b", 0, 0)
        dwell = self.decide(active, [other], last={"at": NOW - 60, "from": "x", "to": "a"})
        self.assertEqual(dwell.kind, "hold")
        self.assertIn("dwell", dwell.reason)
        busy = switcher.decide(active, [other], SETTINGS, running=1, now=NOW, last_switch=None, hot=True)
        self.assertEqual(busy.kind, "hold")
        self.assertIn("1 session", busy.reason)
        # Codex sessions keep their account, so they never hold a move back.
        cold = self.decide(active, [other], running=1)
        self.assertEqual(cold.kind, "switch")

    def test_the_log_says_what_open_sessions_do(self):
        self.assertIn("next request", switcher.session_note("grok", [1]))
        self.assertIn("codex resume --last", switcher.session_note("codex", [1, 2]))
        self.assertIn("2 open", switcher.session_note("codex", [1, 2]))
        self.assertEqual(switcher.session_note("codex", []), "")

    def test_a_threshold_move_holds_for_the_dwell_unless_the_account_is_out(self):
        last = {"at": NOW - 60, "from": "x", "to": "a"}
        held = self.decide(candidate("a", 80, 10), [candidate("b", 0, 0)], last=last)
        self.assertEqual(held.kind, "hold")
        self.assertIn("holding", held.reason)
        out = self.decide(candidate("a", 100, 10), [candidate("b", 0, 0)], last=last)
        self.assertEqual(out.kind, "switch")

    def test_threshold_strategy_never_balances(self):
        settings = switcher.parse_settings({"strategy": "threshold"})
        result = self.decide(candidate("a", 0, 60), [candidate("b", 0, 0)], settings=settings)
        self.assertEqual(result.kind, "none")

    def test_an_undone_switch_waits_instead_of_looping(self):
        last = {"at": NOW - 30, "from": "a", "to": "b"}
        result = self.decide(candidate("a", 90, 10), [candidate("b", 0, 0)], last=last)
        self.assertEqual(result.kind, "hold")
        self.assertIn("undone", result.reason)

    def test_an_unknown_default_or_reading_never_switches(self):
        self.assertEqual(self.decide(None, [candidate("b", 0, 0)]).kind, "none")
        unread = switcher.assess(switcher.Candidate("a"), 70, NOW)
        self.assertEqual(self.decide(unread, [candidate("b", 0, 0)]).kind, "none")

    def test_reverted_active_with_stale_sessions_holds_instead_of_looping(self):
        held = switcher.decide(
            candidate("a", 90, 10), [candidate("b", 0, 0)], SETTINGS,
            running=1, now=NOW, last_switch=None, reverted=True, stale_running=1,
        )
        self.assertEqual(held.kind, "hold")
        self.assertIn("undone", held.reason)
        moves = switcher.decide(
            candidate("a", 90, 10), [candidate("b", 0, 0)], SETTINGS,
            running=0, now=NOW, last_switch=None, reverted=True, stale_running=0,
        )
        self.assertEqual((moves.kind, moves.target), ("switch", "b"))
        unknown = switcher.decide(
            candidate("a", 90, 10), [candidate("b", 0, 0)], SETTINGS,
            running=None, now=NOW, last_switch=None, reverted=True, stale_running=None,
        )
        self.assertEqual((unknown.kind, unknown.target), ("switch", "b"))


class FakeEngine(switcher.Engine):
    """The engine with every outside call replaced by a dictionary."""

    def __init__(self, directory, accounts, active, **kwargs):
        super().__init__(directory, clock=lambda: self.now, **kwargs)
        self.now = NOW
        self.accounts = accounts  # provider -> {profile: windows}
        self.active = active  # provider -> profile
        self.running = 0
        self.ledger = {}
        self.reads = []
        self.uses = []
        self.reasons = []
        self.synced = []
        self.activity_reader = _NoActivity()

    def _profiles(self, provider):
        return sorted(self.accounts.get(provider, {}))

    def _signed_in(self, provider, profile):
        return profile not in getattr(self, "unsigned", set())

    def _current(self, provider):
        return {"profile": self.active.get(provider), "email": None, "running": self.running}

    def _sync(self, provider):
        self.synced.append(provider)

    def _use(self, provider, profile, reason=""):
        self.reasons.append(reason)
        self.uses.append((provider, profile))
        self.active[provider] = profile
        return {"runningPids": []}

    def _read(self, provider, profile):
        self.reads.append((provider, profile))
        name = self.active.get(provider) if profile is None else profile
        data = self.accounts[provider][name]
        return Quota(tuple(Window(u, m, r) for u, m, r in data), True, self.now)

    def _ledger(self):
        return self.ledger

    def _store(self, readings):
        for key, quota in readings.items():
            self.ledger.setdefault(key, {})["quota"] = quota.as_record()


class _NoActivity:
    def summary(self, timeline, now):
        return {}


class EngineTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def engine(self, active="a", **accounts):
        data = accounts or {"a": windows(90, 10), "b": windows(0, 0)}
        return FakeEngine(self.dir, {"codex": data}, {"codex": active})

    def test_a_damaged_saved_state_does_not_stop_switching(self):
        for damage in (
            {"timeline": {"codex": "text"}},
            {"timeline": {"codex": [None, [1], ["x", "a"], [1.0, 5]]}},
            {"last_switch": {"codex": {"at": "soon", "from": "a"}}},
            {"last_switch": {"codex": {"at": float("nan"), "from": "a"}}},
            {"last_switch": {"codex": {"from": "a", "to": 3}}},
        ):
            with self.subTest(damage=damage):
                (self.dir / "state.json").write_text(json.dumps(damage, allow_nan=True))
                engine = self.engine()
                engine.poll(switcher.parse_settings({"providers": ["codex"], "live": True}))
                state = switcher.read_state(self.dir)
                self.assertNotIn("error", state["providers"]["codex"])
                self.assertEqual(engine.uses, [("codex", "b")])

    def test_dry_run_logs_what_it_would_do_and_changes_nothing(self):
        engine = self.engine()
        engine.poll(switcher.parse_settings({"providers": ["codex"]}))
        self.assertEqual(engine.uses, [])
        events = switcher.read_events(self.dir)
        self.assertEqual([e["kind"] for e in events], ["tick", "would"])
        self.assertIn("would switch a → b", events[-1]["text"])
        state = switcher.read_state(self.dir)
        self.assertEqual(state["providers"]["codex"]["active"], "a")
        self.assertEqual([a["profile"] for a in state["providers"]["codex"]["accounts"]], ["a", "b"])

    def test_live_switches_through_auth_use_and_records_it(self):
        engine = self.engine()
        engine.poll(switcher.parse_settings({"providers": ["codex"], "live": True}))
        self.assertEqual(engine.uses, [("codex", "b")])
        self.assertIn("over 5h line", engine.reasons[0])
        self.assertEqual(engine.synced, ["codex"])
        events = switcher.read_events(self.dir)
        self.assertEqual(events[-1]["kind"], "switch")
        self.assertEqual((events[-1]["previous"], events[-1]["target"]), ("a", "b"))
        state = switcher.read_state(self.dir)
        self.assertEqual(state["providers"]["codex"]["active"], "b")
        self.assertEqual(state["last_switch"]["codex"]["to"], "b")
        self.assertEqual([p for _, p in state["timeline"]["codex"]], ["a", "b"])

    def test_the_active_account_is_read_through_the_default_home(self):
        engine = self.engine()
        engine.poll(switcher.parse_settings({"providers": ["codex"]}))
        self.assertIn(("codex", None), engine.reads)
        self.assertIn(("codex", "b"), engine.reads)
        self.assertNotIn(("codex", "a"), engine.reads)

    def test_fresh_readings_are_not_read_again_and_slow_providers_wait_longer(self):
        engine = FakeEngine(self.dir, {"grok": {"a": windows(0, 0), "b": windows(0, 0)}}, {"grok": "a"})
        settings = switcher.parse_settings({"providers": ["grok"]})
        engine.poll(settings)
        self.assertEqual(len(engine.reads), 2)
        engine.now += 61
        engine.poll(settings)
        self.assertEqual(engine.reads[2:], [("grok", None)])  # Only the active one, every poll.
        engine.now += 300
        engine.poll(settings)
        self.assertIn(("grok", "b"), engine.reads[3:])

    def test_transient_codex_failure_retries_while_auth_expired_backs_off(self):
        engine = FakeEngine(self.dir, {"codex": {"a": windows(0, 0), "b": windows(0, 0)}}, {"codex": "a"})
        calls = []
        problems = {}
        engine._read = lambda provider, profile: calls.append(profile)
        engine._problem = lambda provider, profile: problems.get(profile)
        settings = switcher.parse_settings({"providers": ["codex"]})
        engine.poll(settings)
        engine.now += 61
        engine.poll(settings)
        self.assertEqual(calls.count(None), 2)
        problems[None] = "auth_expired"
        engine.now += 61
        engine.poll(settings)
        self.assertEqual(calls.count(None), 3)
        engine.now += 61
        engine.poll(settings)
        self.assertEqual(calls.count(None), 3)  # Persistent auth_expired backs off to 300s.

    def test_a_failing_reader_is_not_retried_every_poll(self):
        engine = FakeEngine(self.dir, {"grok": {"a": windows(0, 0), "b": windows(0, 0)}}, {"grok": "a"})
        calls = []
        engine._read = lambda provider, profile: calls.append(profile)  # Always fails (returns None).
        settings = switcher.parse_settings({"providers": ["grok"]})
        engine.poll(settings)
        engine.now += 61
        engine.poll(settings)
        self.assertEqual(calls.count("b"), 1)
        self.assertEqual(calls.count(None), 1)  # Failing active slow reader also backs off.
        engine.now += 300
        engine.poll(settings)
        self.assertEqual(calls.count(None), 2)

    def test_unchanged_polls_do_not_spam_events_log(self):
        engine = FakeEngine(self.dir, {"codex": {"a": windows(10, 10), "b": windows(20, 20)}}, {"codex": "a"})
        settings = switcher.parse_settings({"providers": ["codex"]})
        engine.poll(settings)
        first_count = len(switcher.read_events(self.dir))
        engine.now += 60
        engine.poll(settings)
        self.assertEqual(len(switcher.read_events(self.dir)), first_count)
        # Moving past the threshold produces a fresh log entry.
        engine.accounts["codex"]["a"] = windows(90, 10)
        engine.now += 60
        engine.poll(settings)
        self.assertGreater(len(switcher.read_events(self.dir)), first_count)

    def test_an_error_in_one_provider_does_not_stop_the_others(self):
        engine = FakeEngine(self.dir, {"codex": {"a": windows(0, 0)}}, {"codex": "a"})

        def broken(provider):
            if provider == "grok":
                raise RuntimeError("boom")
            return ["a"] if provider == "codex" else []

        engine._profiles = broken
        engine.poll(switcher.parse_settings({}))
        state = switcher.read_state(self.dir)
        self.assertIn("boom", state["providers"]["grok"]["error"])
        self.assertEqual(state["providers"]["codex"]["active"], "a")

    def test_weights_change_scores_and_zero_never_takes_over(self):
        engine = self.engine()
        engine.poll(switcher.parse_settings({"providers": ["codex"], "weights": {"codex:b": 0}}))
        self.assertEqual(switcher.read_events(self.dir)[-1]["kind"], "none")
        b = next(a for a in switcher.read_state(self.dir)["providers"]["codex"]["accounts"] if a["profile"] == "b")
        self.assertEqual((b["weight"], b["flag"]), (0, "weight 0"))

    def test_run_once_holds_the_lock_and_logs_the_start(self):
        engine = self.engine()
        lines = []
        switcher.save_settings({"providers": ["codex"]}, self.dir)
        self.assertEqual(switcher.run(once=True, emit=lines.append, directory=self.dir, engine=engine), 0)
        self.assertIn("DRY-RUN", switcher.read_events(self.dir)[0]["text"])
        self.assertIsNone(switcher.engine_pid(self.dir))

    def test_a_second_engine_is_refused_while_one_runs(self):
        with switcher.engine_lock(self.dir):
            self.assertEqual(switcher.engine_pid(self.dir), os.getpid())
            with self.assertRaises(ValueError), switcher.engine_lock(self.dir):
                pass
        self.assertIsNone(switcher.engine_pid(self.dir))

    def test_active_only_exhausted_switches_to_unread_linked_profile_but_not_unsigned(self):
        engine = FakeEngine(self.dir, {"agy": {"a": windows(95, 10), "b": [], "c": []}}, {"agy": "a"})
        engine.unsigned = {"b"}
        engine.poll(switcher.parse_settings({"providers": ["agy"], "live": True}))
        self.assertEqual(engine.uses, [("agy", "c")])
        state = switcher.read_state(self.dir)["providers"]["agy"]
        flags = {a["profile"]: a["flag"] for a in state["accounts"]}
        self.assertEqual(flags["b"], "not signed in")
        self.assertEqual(flags["c"], "unread")


class FileTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def test_settings_refuse_bad_values_and_keep_good_ones(self):
        self.assertEqual(switcher.save_settings({"threshold": 85}, self.dir)["threshold"], 85)
        with self.assertRaises(ValueError):
            switcher.save_settings({"threshold": 0}, self.dir)
        with self.assertRaises(ValueError):
            switcher.save_settings({"providers": ["claude"]}, self.dir)
        self.assertEqual(switcher.load_settings(self.dir)["threshold"], 85)
        (self.dir / "settings.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(switcher.load_settings(self.dir), switcher.DEFAULTS)

    def test_events_are_private_trimmed_and_read_from_the_end(self):
        for index in range(5):
            switcher.append_event(self.dir, {"at": NOW + index, "kind": "tick", "text": str(index)})
        self.assertEqual(self.dir.joinpath("events.jsonl").stat().st_mode & 0o777, 0o600)
        self.assertEqual([e["text"] for e in switcher.read_events(self.dir, limit=2)], ["3", "4"])
        original = switcher.MAX_EVENTS_BYTES, switcher.EVENTS_KEPT
        switcher.MAX_EVENTS_BYTES, switcher.EVENTS_KEPT = 200, 3
        try:
            switcher.append_event(self.dir, {"at": NOW + 9, "kind": "tick", "text": "x" * 50})
        finally:
            switcher.MAX_EVENTS_BYTES, switcher.EVENTS_KEPT = original
        self.assertEqual(len(switcher.read_events(self.dir)), 3)


class ActivityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)

    @staticmethod
    def iso(at: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(at)) + ".123456789Z"

    def codex_session(self, home: Path, at: float, lines: list[dict]) -> Path:
        day = time.localtime(at)
        folder = home / "sessions" / time.strftime("%Y/%m/%d", day)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "rollout-x.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(json.dumps(line) + "\n")
        return path

    def test_codex_calls_are_steps_between_running_totals(self):
        now = time.time()
        home = self.base / "codex"

        def total(at, sent, recv):
            return {"timestamp": self.iso(at), "type": "event_msg", "payload": {
                "type": "token_count", "info": {"total_token_usage": {"input_tokens": sent, "output_tokens": recv}}}}

        self.codex_session(home, now, [
            {"timestamp": self.iso(now - 60), "type": "event_msg", "payload": {"type": "task_started"}},
            {"timestamp": self.iso(now - 59), "type": "turn_context", "payload": {"model": "m-1"}},
            total(now - 50, 1000, 10), total(now - 50, 1000, 10), total(now - 40, 2500, 30),
        ])
        reader = activity.ActivityReader()
        rows = reader.records("codex", {None: home, "work": self.base / "unused"}, now - 3600)
        calls = [r for _, r in rows if r.kind == "call"]
        self.assertEqual([(c.sent, c.recv) for c in calls], [(1000, 10), (1500, 20)])
        timeline = {"codex": [[now - 3000, "work"]]}
        summary = reader.summary(timeline, now, homes={"codex": {None: home}})["codex"]
        self.assertEqual(summary["hour"]["work"], [2500, 30, 1])
        self.assertEqual(summary["last"][0]["calls"], 2)
        self.assertEqual(summary["last"][0]["model"], "m-1")
        # Appended lines are read without reading the file again from the start.
        self.codex_session(home, now, [total(now - 10, 3000, 40)])
        summary = reader.summary(timeline, now, homes={"codex": {None: home}})["codex"]
        self.assertEqual(summary["hour"]["work"], [3000, 40, 1])

    def test_a_named_profile_home_owns_its_sessions_and_partial_lines_wait(self):
        now = time.time()
        home = self.base / "profile"
        folder = home / "sessions" / "proj"
        folder.mkdir(parents=True)
        path = folder / "prompt_history.jsonl"
        path.write_text(json.dumps({"timestamp": self.iso(now - 5), "prompt": "secret", "is_bash": False})
                        + "\n" + '{"timestamp": "', encoding="utf-8")
        summary = activity.ActivityReader().summary({}, now, homes={"grok": {"main": home}})["grok"]
        self.assertEqual(summary["hour"], {"main": [0, 0, 1]})
        self.assertNotIn("secret", json.dumps(summary))

    def test_copilot_prompts_and_output_tokens(self):
        now = time.time()
        home = self.base / "copilot"
        folder = home / "session-state" / "s1"
        folder.mkdir(parents=True)
        lines = [
            {"type": "session.model_change", "timestamp": self.iso(now - 30), "data": {"newModel": "m-2"}},
            {"type": "user.message", "timestamp": self.iso(now - 20), "data": {"content": "x"}},
            {"type": "assistant.message", "timestamp": self.iso(now - 10), "data": {"outputTokens": 42}},
        ]
        (folder / "events.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
        summary = activity.ActivityReader().summary({}, now, homes={"copilot": {None: home}})["copilot"]
        self.assertEqual(summary["today"], {"default": [0, 42, 1]})
        self.assertEqual(summary["last"][0]["model"], "m-2")


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(hasattr(os, "getuid"), "POSIX account permissions")
class LastUseTests(unittest.TestCase):
    """Automatic switches go through auth use, so .last-use.json follows every one (Lockstep reads it)."""

    def test_an_auto_switch_sequence_rewrites_the_last_use_record_each_time(self):
        from unittest.mock import patch

        from firstchair.accounts import current_signin, profile_home
        from tests.test_auth_use import codex_auth

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        (base / "state").mkdir(mode=0o700)
        codex_home = base / "home/.codex"
        env = patch.dict(os.environ, {"HOME": str(base / "home"), "XDG_STATE_HOME": str(base / "state"),
                                      "CODEX_HOME": str(codex_home)})
        env.start()
        self.addCleanup(env.stop)
        for name in ("running_sessions", "calling_sessions"):
            patcher = patch(f"firstchair.accounts.{name}", return_value=[])
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, user in (("a", "u-a"), ("b", "u-b")):
            path = profile_home("codex", name, create=True) / "auth.json"
            path.write_bytes(codex_auth("ws", f"{name}@example.com", name, user=user))
        codex_home.mkdir(parents=True)
        (codex_home / "auth.json").write_bytes((profile_home("codex", "a") / "auth.json").read_bytes())

        engine = switcher.Engine(base / "switch-dir")
        (base / "switch-dir").mkdir()
        record = base / "state/firstchair/accounts/codex/.last-use.json"
        for target, previous in (("b", "a"), ("a", "b")):
            engine._use("codex", target, f"{previous}: active over 5h line")
            last = json.loads(record.read_text())
            self.assertEqual((last["profile"], last["previous"]["profile"]), (target, previous))
            self.assertEqual((last["source"], last["reason"]), ("auto", f"{previous}: active over 5h line"))
            current = current_signin("codex")
            self.assertEqual(current["profile"], target)
            self.assertFalse(current["reverted"])  # A→B→A done by the engine is not a write-back.
