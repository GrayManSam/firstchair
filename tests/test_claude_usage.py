"""Claude Code's usage reader: parse /usage and drive a synthetic Claude Code TUI. No prompt is sent."""

import os
import stat
import sys
import tempfile
import textwrap
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from firstchair import quota

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 30, 15, 0, tzinfo=NY).timestamp()

SCREEN = (
    "Settin s Status Config  Usage\n"
    "Current session██████ 12% usedResets 8:50pm (America/New_York)"
    "Current week (all models)█ 2% usedResets Dec 5, 7pm (America/New_York)"
    "Current week (Opus)████████ 97% usedResets Dec 5, 7pm (America/New_York)"
    "What's contributing to your usage?"
)

FAKE_CLAUDE = textwrap.dedent("""\
    #!{python}
    # A stand-in for Claude Code's TUI: a trust prompt answered with Down then Enter, a banner,
    # and a /usage screen. It records its arguments so the test can check the probe's flags.
    import os, sys, time, tty
    with open(os.environ["FAKE_ARGS"], "w") as f:
        f.write("\\n".join(sys.argv[1:]))
    tty.setraw(0)
    out = sys.stdout.buffer
    if not os.path.exists(os.path.join(os.environ["FAKE_STATE"], "trusted")):
        out.write("Quick safety check \\u276f No, exit   Yes, I trust this folder".encode()); out.flush()
        keys = b""
        while not keys.endswith(b"\\r"):
            keys += os.read(0, 1)
        if b"\\x1b[B" not in keys:
            out.write(b"\\r\\nClaude Code didn't start because this folder isn't trusted."); out.flush()
            sys.exit(1)
        open(os.path.join(os.environ["FAKE_STATE"], "trusted"), "w").close()
    out.write("\\x1b[2;1HClaude Code v9.9.9\\x1b[5;1H\\u276f\\x1b[7;1H\\u25d0 medium \\u00b7 /effort".encode()); out.flush()
    typed = b""
    while not typed.endswith(b"\\r"):
        typed += os.read(0, 1)
    if typed.strip() == b"/usage":
        out.write("Current session\\u2588\\u2588 {session}% usedResets 8:50pm (America/New_York)".encode())
        out.flush(); time.sleep(0.2)
        out.write("Current week (all models)\\u2588 {week}% usedResets Dec 5, 7pm (America/New_York)".encode())
        out.flush()
    time.sleep(60)
""")


class ParseClaudeUsageTest(unittest.TestCase):
    def test_session_and_all_models_week_with_their_resets(self):
        windows = quota.parse_claude_usage(SCREEN, NOW).windows
        self.assertEqual([(w.minutes, w.used_percent) for w in windows], [(300, 12), (7 * 1440, 2)])
        self.assertEqual(windows[0].resets_at, int(datetime(2026, 11, 30, 20, 50, tzinfo=NY).timestamp()))
        self.assertEqual(windows[1].resets_at, int(datetime(2026, 12, 5, 19, 0, tzinfo=NY).timestamp()))

    def test_a_per_model_week_is_left_out(self):
        self.assertNotIn(97, [w.used_percent for w in quota.parse_claude_usage(SCREEN, NOW).windows])

    def test_a_clock_time_already_past_today_means_tomorrow(self):
        late = datetime(2026, 11, 30, 21, 0, tzinfo=NY).timestamp()
        (window,) = quota.parse_claude_usage("Current session █ 1% used Resets 8:50pm (America/New_York)", late).windows
        self.assertEqual(window.resets_at, int(datetime(2026, 12, 1, 20, 50, tzinfo=NY).timestamp()))

    def test_a_later_redraw_replaces_an_earlier_frame(self):
        screen = "Current session █ 3% used" + " … " + "Current session █ 4% used Resets 9pm (America/New_York)"
        (window,) = quota.parse_claude_usage(screen, NOW).windows
        self.assertEqual(window.used_percent, 4)

    def test_anything_else_is_refused(self):
        for screen in ("", "Claude Code didn't start because this folder isn't trusted.", "Current session █ 140% used"):
            with self.assertRaises(ValueError):
                quota.parse_claude_usage(screen, NOW)

    def test_an_unknown_time_zone_keeps_the_percent_and_drops_the_reset(self):
        (window,) = quota.parse_claude_usage("Current session █ 9% used Resets 9pm (Nowhere/Land)", NOW).windows
        self.assertEqual((window.used_percent, window.resets_at), (9, None))


@unittest.skipUnless(os.name == "posix", "pseudo-terminals are POSIX")
class ReadClaudeTuiQuotaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        state = self.base / "state"
        state.mkdir(mode=0o700)
        patch = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(state)})
        patch.start()
        self.addCleanup(patch.stop)
        (self.base / "fake").mkdir()
        self.args = self.base / "args.txt"
        self.env = {
            "PATH": os.environ.get("PATH", ""), "HOME": str(self.base),
            "FAKE_ARGS": str(self.args), "FAKE_STATE": str(self.base / "fake"),
        }
        self.claude = self.base / "claude"
        self.claude.write_text(FAKE_CLAUDE.format(python=sys.executable, session="15", week="2"), encoding="utf-8")
        self.claude.chmod(self.claude.stat().st_mode | stat.S_IXUSR)

    def test_trusts_its_own_folder_once_reads_usage_and_switches_off_settings_and_mcp(self):
        started = time.monotonic()
        reading = quota.read_claude_tui_quota(str(self.claude), self.env, timeout=20)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual([(w.minutes, w.used_percent) for w in reading.windows], [(300, 15), (7 * 1440, 2)])
        args = self.args.read_text().split("\n")
        self.assertEqual(args[:2], ["--setting-sources", ""])
        self.assertIn("--strict-mcp-config", args)
        self.assertEqual(args[args.index("--mcp-config") + 1], '{"mcpServers":{}}')
        # Trusted now: the second read sees no prompt and still works.
        self.assertEqual(len(quota.read_claude_tui_quota(str(self.claude), self.env, timeout=20).windows), 2)

    def test_runs_in_one_fixed_private_folder_that_must_stay_empty(self):
        folder = Path(quota.claude_probe_folder())
        self.assertEqual(folder.name, quota.CLAUDE_PROBE_FOLDER)
        self.assertEqual(folder.stat().st_mode & 0o077, 0)
        self.assertEqual(quota.claude_probe_folder(), str(folder))
        (folder / "planted").write_text("x")
        with self.assertRaisesRegex(ValueError, "must stay empty"):
            quota.claude_probe_folder()

    def test_read_quota_uses_the_screen_reader_and_never_the_prompt_probe(self):
        expected = quota.Quota((quota.Window(1, 300, None),), None, NOW)
        with mock.patch("firstchair.live.find_executable", return_value="/fake/claude"), \
                mock.patch("firstchair.live.provider_version", return_value="2.1.332"), \
                mock.patch.object(quota, "read_claude_tui_quota", return_value=expected) as screen, \
                mock.patch.object(quota, "read_claude_quota") as prompt:
            self.assertEqual(quota.read_quota("claude", None), expected)
        screen.assert_called_once()
        prompt.assert_not_called()

    def test_claude_is_free_to_read_but_kept_as_long_as_a_slow_reader(self):
        self.assertNotIn("claude", quota.PROBE_COSTS_USAGE)
        self.assertIn("claude", quota.SLOW_READERS)


if __name__ == "__main__":
    unittest.main()
