"""GitHub Copilot CLI and Antigravity CLI: reply parsers, usage screens and worker commands.

Every fixture is synthetic: no real reply, account name or session.
"""

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from firstchair import accounts, agy_json, live, quota
from firstchair import delegation as delegate
from firstchair.agy_json import agy_cached_tokens, parse_agy_json, parse_agy_result
from firstchair.copilot_jsonl import parse_copilot_jsonl, parse_usage_file
from firstchair.provider import ProviderError

COPILOT = "1.0.117"
AGY = "1.5.20"
NOW = 1_800_000_000.0


def jsonl(*events: dict) -> bytes:
    return "\n".join(json.dumps(event) for event in events).encode()


def message(content: str, *, tools: list | None = None, model: str | None = "model-a") -> dict:
    data: dict = {"content": content, "toolRequests": tools or []}
    if model is not None:
        data["model"] = model
    return {"type": "assistant.message", "data": data}


DONE = {"type": "result", "exitCode": 0}


class CopilotReplyTests(unittest.TestCase):
    def test_the_last_message_without_tool_requests_is_the_reply(self):
        output = jsonl(
            {"type": "session.start"},
            message("looking", tools=[{"name": "view"}]),
            message("first answer"),
            message("still looking", tools=[{"name": "grep"}]),
            message("final answer", model="model-b"),
            DONE,
        )
        reply = parse_copilot_jsonl(output, version=COPILOT, returncode=0)
        self.assertEqual(reply.text, "final answer")
        self.assertEqual(reply.model, "model-b")
        self.assertEqual(reply.usage.provenance, "unknown")

    def test_failures_are_refused(self):
        cases = {
            "nonzero exit": (jsonl(message("x"), DONE), 1, "provider_exit"),
            "error event": (jsonl(message("x"), {"type": "error"}, DONE), 0, "provider_turn_failed"),
            "failed result": (jsonl(message("x"), {"type": "result", "exitCode": 2}), 0, "provider_turn_failed"),
            "no result": (jsonl(message("x")), 0, "malformed_response"),
            "result not last": (jsonl(DONE, message("x")), 0, "malformed_response"),
            "two results": (jsonl(message("x"), DONE, DONE), 0, "malformed_response"),
            "only tool calls": (jsonl(message("x", tools=[{}]), DONE), 0, "malformed_response"),
            "blank reply": (jsonl(message("  "), DONE), 0, "malformed_response"),
            "not json": (b"{nope\n", 0, "malformed_response"),
            "no type": (b'{"data": 1}\n', 0, "malformed_response"),
            "bad tool list": (jsonl({"type": "assistant.message", "data": {"content": "x", "toolRequests": 1}}, DONE),
                              0, "malformed_response"),
        }
        for label, (output, code, error) in cases.items():
            with self.subTest(label), self.assertRaisesRegex(ProviderError, error):
                parse_copilot_jsonl(output, version=COPILOT, returncode=code)

    def test_an_account_out_of_credits_is_rate_limited(self):
        # The observed 1.0.117 quota path, with synthetic text.
        out_of_credits = jsonl(
            {"type": "session.start", "data": {}},
            {"type": "model.call_failure", "data": {"statusCode": 402}},
            {"type": "session.error", "data": {"errorType": "quota", "statusCode": 402, "message": "synthetic"}},
            {"type": "result", "exitCode": 1},
        )
        rate_limited = jsonl({"type": "session.error", "data": {"errorType": "other", "statusCode": 429}},
                             {"type": "result", "exitCode": 1})
        for label, output in (("quota", out_of_credits), ("429", rate_limited)):
            for code in (1, 0):
                with self.subTest(label, code=code), self.assertRaisesRegex(ProviderError, "rate_limited"):
                    parse_copilot_jsonl(output, version=COPILOT, returncode=code)

    def test_quota_words_in_a_reply_or_another_error_are_not_out_of_credits(self):
        quoted = jsonl(message("errorType quota statusCode 402"), {"type": "error", "data": {"statusCode": 500}},
                       {"type": "result", "exitCode": 1})
        with self.assertRaisesRegex(ProviderError, "provider_exit"):
            parse_copilot_jsonl(quoted, version=COPILOT, returncode=1)

    def test_a_copilot_worker_out_of_credits_rests_the_account(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            runtime = Path(folder)
            (runtime / "stdout.log").write_bytes(jsonl(
                {"type": "session.error", "data": {"errorType": "quota", "statusCode": 402}},
                {"type": "result", "exitCode": 1},
            ))
            self.assertEqual(delegate.worker_failure("copilot", 1, runtime), "rate_limited")
            (runtime / "stdout.log").write_bytes(jsonl({"type": "result", "exitCode": 1}))
            self.assertEqual(delegate.worker_failure("copilot", 1, runtime), "provider_exit")

    def test_an_unsupported_version_is_refused(self):
        with self.assertRaises(ProviderError):
            parse_copilot_jsonl(jsonl(message("x"), DONE), version="9.0.0", returncode=0)

    def test_an_odd_model_name_is_dropped_not_fatal(self):
        for model in ("", "m" * 200, None):
            with self.subTest(model=model):
                reply = parse_copilot_jsonl(jsonl(message("x", model=model), DONE), version=COPILOT, returncode=0)
                self.assertIsNone(reply.model)

    def test_usage_comes_from_the_usage_file(self):
        report = {"modelMetrics": {
            "model-a": {"usage": {"inputTokens": 100, "outputTokens": 10, "cacheReadTokens": 60}},
            "model-b": {"usage": {"inputTokens": 50, "outputTokens": 5}},
        }}
        raw = json.dumps(report).encode()
        reply = parse_copilot_jsonl(jsonl(message("x"), DONE), version=COPILOT, returncode=0, usage_file=raw)
        self.assertEqual((reply.usage.provenance, reply.usage.input_tokens, reply.usage.output_tokens),
                         ("measured", 150, 15))
        self.assertEqual(parse_usage_file(raw)[1], 60)

    def test_a_bad_usage_file_is_unknown_usage(self):
        for raw in (None, b"", b"{", b"[]", b'{"modelMetrics": {}}',
                    b'{"modelMetrics": {"m": {"usage": {"inputTokens": -1}}}}',
                    b'{"modelMetrics": {"m": {"usage": {"inputTokens": true}}}}',
                    b'{"modelMetrics": {"m": 3}}',
                    b'{"modelMetrics": {"m": {"usage": {"inputTokens": 0, "outputTokens": 0}}}}'):
            with self.subTest(raw=raw):
                usage, cached = parse_usage_file(raw)
                self.assertEqual(usage.provenance, "unknown")
                self.assertIsNone(cached)


class AgyReplyTests(unittest.TestCase):
    def test_a_successful_run(self):
        output = json.dumps({
            "status": "SUCCESS", "response": "the answer",
            "usage": {"input_tokens": 200, "output_tokens": 20, "cache_read_tokens": 150},
        }).encode()
        reply = parse_agy_json(output, version=AGY, returncode=0)
        self.assertEqual(reply.text, "the answer")
        self.assertEqual((reply.usage.provenance, reply.usage.input_tokens, reply.usage.output_tokens),
                         ("measured", 200, 20))
        self.assertIsNone(reply.model)
        self.assertEqual(agy_cached_tokens(parse_agy_result(output)), 150)

    def test_missing_usage_is_unknown(self):
        reply = parse_agy_json(b'{"status": "SUCCESS", "response": "x"}', version=AGY, returncode=0)
        self.assertEqual(reply.usage.provenance, "unknown")
        self.assertIsNone(agy_cached_tokens({"usage": {"cache_read_tokens": -5}}))

    def test_failures_are_refused(self):
        cases = {
            "nonzero exit": (b'{"status": "SUCCESS", "response": "x"}', 1, "provider_exit"),
            "failed status": (b'{"status": "ERROR", "response": "x"}', 0, "provider_turn_failed"),
            "no status": (b'{"response": "x"}', 0, "malformed_response"),
            "blank reply": (b'{"status": "SUCCESS", "response": " "}', 0, "malformed_response"),
            "not an object": (b"[]", 0, "malformed_response"),
            "not json": (b"{", 0, "malformed_response"),
            "bad usage": (b'{"status": "SUCCESS", "response": "x", "usage": []}', 0, "malformed_response"),
            "bad count": (b'{"status": "SUCCESS", "response": "x", "usage": {"input_tokens": "1"}}',
                          0, "malformed_response"),
        }
        for label, (output, code, error) in cases.items():
            with self.subTest(label), self.assertRaisesRegex(ProviderError, error):
                parse_agy_json(output, version=AGY, returncode=code)

    def test_an_unsupported_version_is_refused(self):
        with self.assertRaises(ProviderError):
            parse_agy_json(b'{"status": "SUCCESS", "response": "x"}', version="2.0.0", returncode=0)


CONVERSATION = "0f0f0f0f-1111-4222-8333-444455556666"


class AgyConversationTests(unittest.TestCase):
    def _output(self, conversation: object) -> bytes:
        return json.dumps({"conversation_id": conversation, "status": "SUCCESS", "response": "x"}).encode()

    def test_only_a_well_formed_id_is_read(self):
        self.assertEqual(agy_json.agy_conversation_id(self._output(CONVERSATION)), CONVERSATION)
        for bad in ("", "all", "--yes", CONVERSATION + " x", CONVERSATION.upper(), 7, None):
            with self.subTest(bad=bad):
                self.assertIsNone(agy_json.agy_conversation_id(self._output(bad)))
        self.assertIsNone(agy_json.agy_conversation_id(b"not json"))

    def test_clean_names_exactly_one_conversation(self):
        self.assertEqual(agy_json.clean_command("agy", CONVERSATION),
                         ["agy", "conversations", "clean", "--yes", CONVERSATION])
        for bad in ("", "--older-than=0s", "x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                agy_json.clean_command("agy", bad)

    def test_forget_runs_clean_once_and_never_without_an_id(self):
        with mock.patch.object(agy_json.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.assertTrue(agy_json.forget_agy_conversation("/bin/agy", {"PATH": "/bin"}, self._output(CONVERSATION)))
            self.assertFalse(agy_json.forget_agy_conversation("/bin/agy", {}, self._output("bad")))
            self.assertFalse(agy_json.forget_agy_conversation("/bin/agy", {}, b""))
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["/bin/agy", "conversations", "clean", "--yes", CONVERSATION])

    def test_a_failed_clean_is_not_an_error(self):
        with mock.patch.object(agy_json.subprocess, "run", side_effect=OSError):
            self.assertFalse(agy_json.forget_agy_conversation("agy", {}, self._output(CONVERSATION)))


COPILOT_SCREEN = """\
 Active account (credentials & quota) synthetic-user (GitHub)

   Current session · all accounts used
   AI Credits 0 (8s)

   Active account/provider usage
   Session■■■■■■■■■■ 12% used • resets in 3 hours
   Weekly■■■■■■■■■■ 40.5% used • resets in 2 days
   Plan■■■■■■■■■■■■■■■■■■■■ 0% used • resets in 30 days█ 12 / 1,500 AIC█
"""

AGY_SCREEN = """\
 Models & Quota
 GEMINI MODELS  Models within this group: Model One, Model Two
 Weekly Limit Remaining [██████████] 97.00%
 OTHER MODELS  Models within this group: Model Three
 Weekly Limit Remaining [███       ] 25.00%
 auto · Model Two · high
"""


class UsageScreenTests(unittest.TestCase):
    def test_copilot_reads_session_weekly_and_plan(self):
        reading = quota.parse_copilot_usage(COPILOT_SCREEN, NOW)
        self.assertEqual(
            [(window.used_percent, window.minutes, window.resets_at) for window in reading.windows],
            [
                (12, None, int(NOW + 3 * 3600)),
                (40, 7 * 1440, int(NOW + 2 * 86400)),
                (0, 30 * 1440, int(NOW + 30 * 86400)),
            ],
        )

    def test_copilot_refuses_a_screen_without_rows(self):
        for screen in ("", "Plan unknown", "Plan 140% used"):
            with self.subTest(screen=screen), self.assertRaises(ValueError):
                quota.parse_copilot_usage(screen, NOW)

    def test_copilot_ready_accepts_either_help_hint(self):
        self.assertTrue(quota._copilot_ready("❯\n · / commands · ? help · tab next tab"))
        self.assertTrue(quota._copilot_ready("❯\n Interactive · /help show help"))
        self.assertFalse(quota._copilot_ready("● Loading: 17 skills"))

    def test_copilot_probe_sessions_are_removed_and_conversations_kept(self):
        import tempfile

        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        probe = str(home / "state" / quota.COPILOT_PROBE_FOLDER)
        sessions = home / "session-state"

        def session(name: str, cwd: str, *types: str, log: bool = True) -> Path:
            folder = sessions / name
            folder.mkdir(parents=True)
            (folder / "workspace.yaml").write_text(f"id: {name}\ncwd: {cwd}\n")
            if log:
                (folder / "events.jsonl").write_text("".join(json.dumps({"type": t}) + "\n" for t in types))
            return folder

        empty = session("a", probe, "session.start", "session.shutdown")
        no_log = session("b", probe, log=False)
        talked = session("c", probe, "session.start", "user.message")
        elsewhere = session("d", str(home / "project"), "session.start")
        nested = session("e", probe + "/inner", "session.start")
        quota._forget_copilot_probe_sessions({"COPILOT_HOME": str(home)}, probe)
        self.assertFalse(empty.exists())
        self.assertFalse(no_log.exists())
        for kept in (talked, elsewhere, nested):
            self.assertTrue(kept.exists())
        quota._forget_copilot_probe_sessions({"COPILOT_HOME": str(home)}, str(home / "project"))
        self.assertTrue(elsewhere.exists())

    def test_a_worker_session_for_its_own_folder_is_removed_with_its_conversation(self):
        import tempfile

        from firstchair.copilot_jsonl import forget_sessions

        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        worktree = str(home / "worktrees" / "repo" / "job")
        sessions = home / "session-state"
        for name, cwd in (("mine", worktree), ("theirs", str(home / "project"))):
            folder = sessions / name
            folder.mkdir(parents=True)
            (folder / "workspace.yaml").write_text(f"cwd: {cwd}\n")
            (folder / "events.jsonl").write_text('{"type": "user.message"}\n')
        self.assertEqual(forget_sessions({"COPILOT_HOME": str(home)}, worktree, empty_only=True), 0)
        self.assertEqual(forget_sessions({"COPILOT_HOME": str(home)}, worktree, empty_only=False), 1)
        self.assertFalse((sessions / "mine").exists())
        self.assertTrue((sessions / "theirs").exists())

    def test_agy_reads_all_pools_and_both_5h_and_7d_windows(self):
        reading = quota.parse_agy_usage(AGY_SCREEN, NOW)
        self.assertEqual(
            [(w.used_percent, w.minutes, w.resets_at, w.pool) for w in reading.windows],
            [(3, 7 * 1440, None, "gemini"), (75, 7 * 1440, None, "other")],
        )

    def test_agy_reads_gemini_and_claude_pools_with_five_hour_and_refresh_timers(self):
        screen = """\
        Models & Quota
        GEMINI MODELS
          Models within this group: Model A, Model B
          Weekly Limit Remaining
            [████████] 84.11%
            Refreshes in 6d 20h 9m
          Five Hour Limit Remaining
            [████░░░░] 39.14%
            Refreshes in 1h 9m

        CLAUDE AND GPT MODELS
          Models within this group: Model C, Model D
          Weekly Limit Remaining
            [██████████] 100.00%
            Quota available
          Five Hour Limit Remaining
            [██████████] 100.00%
            Quota available

        Within each group, models share a weekly limit and a 5-hour limit.
        esc Close
        """
        reading = quota.parse_agy_usage(screen, NOW)
        self.assertEqual(
            [(w.used_percent, w.minutes, w.resets_at, w.pool) for w in reading.windows],
            [
                (61, 300, int(NOW + 3600 + 9 * 60), "gemini"),
                (16, 7 * 1440, int(NOW + 6 * 86400 + 20 * 3600 + 9 * 60), "gemini"),
                (0, 300, None, "claude"),
                (0, 7 * 1440, None, "claude"),
            ],
        )
        # Round-trips cleanly through ledger record serialization.
        rebuilt = quota.read_record(reading.as_record())
        self.assertEqual(rebuilt, reading)

    def test_agy_refuses_a_screen_without_groups(self):
        for screen in ("", "Weekly Limit Remaining 50%",
                       "X MODELS  Models within this group: a\nWeekly Limit Remaining 150%"):
            with self.subTest(screen=screen), self.assertRaises(ValueError):
                quota.parse_agy_usage(screen, NOW)

    def test_grok_upgrade_screen_reports_no_usage_panel_problem(self):
        with self.assertRaises(quota.QuotaProblem) as ctx:
            quota.parse_grok_usage("Unlock all features with SuperGrok. Upgrade to SuperGrok", NOW)
        self.assertEqual(ctx.exception.code, "no_usage_panel")
        for parser in (quota.parse_claude_usage, quota.parse_copilot_usage, quota.parse_agy_usage):
            with self.subTest(parser=parser.__name__), self.assertRaises(ValueError) as err:
                parser("Upgrade to SuperGrok", NOW)
            self.assertNotIsInstance(err.exception, quota.QuotaProblem)

    def test_codex_rpc_auth_expired_records_problem(self):
        from firstchair import live as mod_live

        quota.PROBLEMS.clear()
        with mock.patch.object(mod_live, "live_environment", return_value={}), \
                mock.patch.object(mod_live, "find_executable", return_value="/bin/codex"), \
                mock.patch.object(mod_live, "provider_version", return_value="0.100.0"), \
                mock.patch("firstchair.quota.check_version", return_value="0.100.0"), \
                mock.patch("firstchair.quota.read_codex_quota",
                           side_effect=quota.QuotaProblem("auth_expired", "sign-in expired")):
            self.assertIsNone(quota.read_quota("codex", "expired-test"))
        self.assertEqual(quota.PROBLEMS.get(("codex", "expired-test")), "auth_expired")
        quota.PROBLEMS.pop(("codex", "expired-test"), None)


class WorkerCommandTests(unittest.TestCase):
    def _job(self, provider: str, mode: str, **extra) -> delegate.Job:
        return delegate.Job(
            provider=provider, mode=mode, name="n", repo=Path("/r"), worktree=Path("/w"),
            log_dir=Path("/l"), timeout=1, **extra,
        )

    @staticmethod
    def _denied(argv: list[str]) -> set[str]:
        return {argv[index + 1] for index, flag in enumerate(argv) if flag == "--deny-tool"}

    def test_copilot_read_worker_loses_writes_shell_urls_and_memory(self):
        argv, use_stdin = delegate.build_command(self._job("copilot", "read"), Path("/rt/prompt.md"), Path("/o"))
        self.assertFalse(use_stdin)
        self.assertEqual(self._denied(argv), {"shell", "url", "memory", "write"})
        self.assertNotIn("--allow-tool", argv)
        self.assertIn("/rt/prompt.md", argv[argv.index("-p") + 1])
        self.assertEqual(argv[argv.index("--add-dir") + 1], "/rt")
        self.assertEqual(argv[argv.index("--usage-output-file") + 1], "/rt/usage.json")
        for flag in ("--no-ask-user", "--disable-builtin-mcps", "--disallow-temp-dir", "--no-auto-update"):
            self.assertIn(flag, argv)

    def test_copilot_write_worker_may_write_and_nothing_else(self):
        job = self._job("copilot", "write", model="m", effort="high")
        argv, _ = delegate.build_command(job, Path("/rt/prompt.md"), Path("/o"))
        self.assertEqual(self._denied(argv), {"shell", "url", "memory"})
        self.assertEqual(argv[argv.index("--allow-tool") + 1], "write")
        self.assertEqual(argv[argv.index("--model") + 1], "m")
        self.assertEqual(argv[argv.index("--reasoning-effort") + 1], "high")

    def test_agy_expects_a_requested_model_and_guesses_nothing_else(self):
        self.assertEqual(delegate.expected_model(self._job("agy", "read", model="gemini-fixture"), {}),
                         ("gemini-fixture", "requested"))
        self.assertIsNone(delegate.expected_model(self._job("agy", "read"), {}))
        self.assertIsNone(delegate.expected_model(self._job("agy", "read", model="bad name!"), {}))
        self.assertIsNone(delegate.expected_model(self._job("copilot", "read", model="m"), {}))

    def test_agy_workers_carry_explicit_deny_rules(self):
        for mode in ("read", "write"):
            with self.subTest(mode=mode):
                argv, use_stdin = delegate.build_command(self._job("agy", mode), Path("/rt/prompt.md"), Path("/o"))
                self.assertTrue(use_stdin)
                self.assertNotIn("-p", argv)
                self.assertNotIn("--print", argv)
                rules = json.loads(argv[argv.index("--settings") + 1])["permissions"]
                self.assertEqual(rules["allow"], [])
                for rule in ("command(*)", "read_url(*)", "execute_url(*)", "mcp(*)"):
                    self.assertIn(rule, rules["deny"])
                self.assertEqual("write_file(/)" in rules["deny"], mode == "read")

    def test_live_read_only_commands_deny_every_write(self):
        argv, use_stdin = live.build_command("copilot", Path("/w"), Path("/rt/prompt.md"))
        self.assertFalse(use_stdin)
        self.assertEqual(self._denied(list(argv)), {"shell", "url", "memory", "write"})
        argv, use_stdin = live.build_command("agy", Path("/w"), Path("/rt/prompt.md"))
        self.assertTrue(use_stdin)
        rules = json.loads(argv[argv.index("--settings") + 1])["permissions"]
        self.assertEqual(rules["allow"], [])
        self.assertEqual(set(rules["deny"]), set(delegate.AGY_DENY["read"]))


class AccountTests(unittest.TestCase):
    def test_an_agy_profile_is_a_private_home_with_its_own_xdg_folders(self):
        home = Path("/state/firstchair/profiles/agy/work")
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "k", "XDG_CONFIG_HOME": "/home/x/.config"}), \
                mock.patch.object(accounts, "profile_home", return_value=home):
            env = accounts.account_environment("agy", "work")
        self.assertEqual(env["HOME"], str(home))
        self.assertEqual(env["XDG_CONFIG_HOME"], str(home / ".config"))
        self.assertEqual(env["XDG_STATE_HOME"], str(home / ".local/state"))
        self.assertNotIn("GEMINI_API_KEY", env)
        self.assertEqual(accounts.LOGIN["agy"], ("agy",))

    def test_copilot_profiles_drop_github_tokens(self):
        with mock.patch.dict("os.environ", {"GH_TOKEN": "t", "GITHUB_TOKEN": "t", "COPILOT_GITHUB_TOKEN": "t"}), \
                mock.patch.object(accounts, "profile_home", return_value=Path("/home/x/copilot/work")):
            env = accounts.account_environment("copilot", "work")
        self.assertEqual(env["COPILOT_HOME"], "/home/x/copilot/work")
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "COPILOT_GITHUB_TOKEN"):
            self.assertNotIn(key, env)

    def test_agy_login_drops_google_credential_files(self):
        with mock.patch.dict("os.environ", {
            "GOOGLE_APPLICATION_CREDENTIALS": "/tmp/key.json",
            "GEMINI_API_KEY": "k",
            "SOME_PASSWORD": "secret-value",
        }), mock.patch.object(accounts, "profile_home", return_value=Path("/state/agy/work")):
            env = accounts.account_environment("agy", "work")
        self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", env)
        self.assertNotIn("GEMINI_API_KEY", env)
        self.assertNotIn("SOME_PASSWORD", env)
        self.assertEqual(env["HOME"], "/state/agy/work")


class TeamTests(unittest.TestCase):
    """Any seat may lead, and the person picks which 1 to 5 providers the lead may use."""

    def setUp(self):
        self.enterContext(mock.patch.object(delegate.shutil, "which", side_effect=lambda name: f"/fake/{name}"))
        self.enterContext(mock.patch.dict("os.environ", {}, clear=False))
        os.environ.pop(delegate.TEAM_VARIABLE, None)

    def test_every_provider_can_lead(self):
        for lead in delegate.PROVIDERS:
            with self.subTest(lead=lead):
                self.assertIn(lead, delegate.LEAD_NAMES)
                self.assertEqual(delegate.resolve_route("self", lead, "read")[0], lead)

    def test_parse_team(self):
        self.assertIsNone(delegate.parse_team("claude", None))
        self.assertIsNone(delegate.parse_team("claude", "all"))
        self.assertEqual(delegate.parse_team("agy", "grok, Codex"), {"agy", "grok", "codex"})
        self.assertEqual(delegate.parse_team("claude", "claude"), {"claude"})
        for bad in ("", ",", "gemini", "claude,nope"):
            with self.subTest(bad=bad), self.assertRaises(delegate.DelegateError):
                delegate.parse_team("claude", bad)

    def test_the_environment_sets_a_default_team(self):
        with mock.patch.dict("os.environ", {delegate.TEAM_VARIABLE: "copilot"}):
            self.assertEqual(delegate.parse_team("grok", None), {"grok", "copilot"})
            self.assertEqual(delegate.parse_team("grok", "all"), None)

    def test_auto_stays_inside_the_team(self):
        team = frozenset({"claude", "agy"})
        self.assertEqual(delegate.select_route("auto", "claude", "read", team=team)[0], "agy")
        self.assertEqual(delegate.select_route("auto", "claude", "write", team=team)[0], "agy")

    def test_a_named_seat_outside_the_team_is_refused(self):
        with self.assertRaisesRegex(delegate.DelegateError, "not in this run's providers"):
            delegate.resolve_route("codex", "claude", "read", team=frozenset({"claude", "grok"}))

    def test_a_solo_lead_gets_workers_of_its_own_provider(self):
        for lead in ("claude", "codex", "copilot", "agy", "grok"):
            with self.subTest(lead=lead):
                provider, reason = delegate.select_route("auto", lead, "read", team=frozenset({lead}))
                self.assertEqual((provider, reason["rule"]), (lead, "self"))
        with self.assertRaisesRegex(delegate.DelegateError, "no eligible write worker"):
            delegate.select_route("auto", "grok", "write", team=frozenset({"grok"}))

    def _preset(self, conductor):
        import tempfile

        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        score = folder / "score.json"
        score.write_text(json.dumps({"preset": "build-review", "name": "s", "task": "t"}))
        return conductor.read_score(score).parts

    def test_a_solo_score_reviews_its_own_work(self):
        from firstchair import conductor

        parts = self._preset(conductor)
        planned = conductor.plan_score("agy", parts, team=frozenset({"agy"}))
        self.assertEqual({row["provider"] for row in planned["parts"]}, {"agy"})
        self.assertEqual(planned["providers"], ["agy"])

    def test_a_two_provider_score_keeps_review_on_the_other_one(self):
        from firstchair import conductor

        parts = self._preset(conductor)
        planned = conductor.plan_score("claude", parts, team=frozenset({"claude", "copilot"}))
        providers = [row["provider"] for row in planned["parts"]]
        self.assertEqual(len(set(providers)), 2)
        self.assertTrue(set(providers) <= {"claude", "copilot"})


class SingleProviderAndAgyRotationTests(unittest.TestCase):
    def test_single_provider_review_falls_back_to_sole_team_provider(self):
        with mock.patch.object(delegate.shutil, "which", return_value="/usr/local/bin/agy"):
            provider, reason = delegate.select_route(
                "auto", "agy", "read", kind="review", avoid=frozenset({"agy"}), team=frozenset({"agy"}),
            )
            self.assertEqual(provider, "agy")
            self.assertEqual(reason, {"rule": "self", "kind": "review"})

            # Multi-provider team still avoids the built provider when another is available.
            provider2, _ = delegate.select_route(
                "auto", "agy", "read", kind="review", avoid=frozenset({"agy"}), team=frozenset({"agy", "codex"}),
            )
            self.assertEqual(provider2, "codex")

    def test_read_quota_skips_inactive_agy_profile_instead_of_misattributing(self):
        from firstchair import accounts as fc_accounts
        from firstchair import quota as fc_quota

        with mock.patch("firstchair.live.live_environment", return_value={}), \
             mock.patch("firstchair.live.find_executable", return_value="/usr/bin/agy"), \
             mock.patch("firstchair.live.provider_version", return_value="1.5.29"), \
             mock.patch.object(fc_quota, "check_version"), \
             mock.patch.object(fc_accounts, "current_signin", return_value={"profile": "scharles"}), \
             mock.patch.object(fc_quota, "read_agy_tui_quota") as probe:
            self.assertIsNone(fc_quota.read_quota("agy", "sparco"))
            probe.assert_not_called()

    def test_activate_agy_profile_switches_only_when_different(self):
        from firstchair import accounts as fc_accounts

        with mock.patch.object(fc_accounts, "current_signin", return_value={"profile": "scharles"}), \
             mock.patch.object(fc_accounts, "use_signin") as use_mock:
            delegate._activate_agy_profile("scharles")
            use_mock.assert_not_called()

            delegate._activate_agy_profile("sparco")
            use_mock.assert_called_once_with(
                "agy", "sparco", None, strict=False, source="auto", reason="worker account rotation",
            )


if __name__ == "__main__":
    unittest.main()
