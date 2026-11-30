"""Grok Build's usage reader: parse /usage and drive a synthetic Grok TUI in a pseudo-terminal."""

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

from firstchair import quota, tty_probe

NOW = datetime(2026, 11, 30, 15, 0).timestamp()

FAKE_GROK = textwrap.dedent("""\
    #!{python}
    # A stand-in for Grok Build's TUI: raw terminal, a cursor query it waits on, a status bar,
    # and an inline answer to /usage. It files an empty session for its working folder.
    import os, sys, termios, time, tty
    from urllib.parse import quote
    home = os.environ["GROK_HOME"]
    os.makedirs(os.path.join(home, "sessions", quote(os.getcwd(), safe="")), exist_ok=True)
    tty.setraw(0)
    out = sys.stdout.buffer
    out.write(b"\\x1b]0;grok\\x07\\x1b[6n"); out.flush()
    reply = b""
    while not reply.endswith(b"R"):
        reply += os.read(0, 1)
    out.write(b"\\x1b[1;1H\\x1b[2mStarting session...\\x1b[m"); out.flush()
    time.sleep(0.3)
    out.write(b"\\x1b[16;1H\\xe2\\x9d\\xaf\\x1b[17;1HGrok 4.7\\x1b[17;20Hminimal \\xc2\\xb7 /help\\x1b[17;40H1.3K / 256K"); out.flush()
    typed = b""
    while not typed.endswith(b"\\r"):
        typed += os.read(0, 1)
    if typed.strip() == b"/usage":
        out.write(b"\\r\\nWeekly limit: {pct}%\\r\\nNext reset: {reset}\\r\\n"); out.flush()
    time.sleep(60)
""")


def _fake_grok(directory: Path, pct: str = "42", reset: str = "December 3, 09:15") -> Path:
    path = directory / "grok"
    path.write_text(FAKE_GROK.format(python=sys.executable, pct=pct, reset=reset), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class ParseGrokUsageTest(unittest.TestCase):
    def test_inline_minimal_layout(self):
        quota_ = quota.parse_grok_usage("Weekly limit: 100%\nNext reset: November 30, 18:38\n", NOW)
        (window,) = quota_.windows
        self.assertEqual((window.used_percent, window.minutes), (100, 7 * 1440))
        self.assertEqual(window.resets_at, int(datetime(2026, 11, 30, 18, 38).timestamp()))
        self.assertIsNone(quota_.allowed)

    def test_panel_layout_with_plan_name_and_box_drawing(self):
        screen = (
            "│  Context usage  Usage limit  Session info │\n"
            "│  Weekly limit (SuperGrok)                 │\n"
            "│  ██████████████████████████████  37%      │\n"
            "│  Resets: December 2, 07:05                │\n"
        )
        (window,) = quota.parse_grok_usage(screen, NOW).windows
        self.assertEqual((window.used_percent, window.minutes), (37, 7 * 1440))
        self.assertEqual(window.resets_at, int(datetime(2026, 12, 2, 7, 5).timestamp()))

    def test_several_windows_each_keep_their_own_percent(self):
        screen = "5-hour limit: 12%\nNext reset: November 30, 19:00\nWeekly limit: 64%\nNext reset: December 4, 10:00\n"
        windows = quota.parse_grok_usage(screen, NOW).windows
        self.assertEqual([(w.used_percent, w.minutes) for w in windows], [(12, 300), (64, 7 * 1440)])

    def test_a_reset_in_january_seen_in_december_is_next_year(self):
        december = datetime(2026, 12, 30, 12, 0).timestamp()
        (window,) = quota.parse_grok_usage("Weekly limit: 5%\nNext reset: January 2, 08:00", december).windows
        self.assertEqual(window.resets_at, int(datetime(2027, 1, 2, 8, 0).timestamp()))

    def test_anything_else_is_refused(self):
        for screen in ("", "Session usage: no model calls yet in this session.", "Weekly limit: 140%"):
            with self.assertRaises(ValueError):
                quota.parse_grok_usage(screen, NOW)


class TtyProbeTest(unittest.TestCase):
    def test_screen_text_keeps_words_drawn_by_cursor_moves_apart(self):
        raw = b"\x1b[1;1HWeekly\x1b[1;8Hlimit:\x1b[2m 9%\x1b[m"
        self.assertEqual(" ".join(tty_probe.screen_text(raw).split()), "Weekly limit: 9%")

    def test_terminal_queries_get_answers_in_order(self):
        replies = tty_probe.answer_queries(b"x\x1b[6ny\x1b[>0qz\x1b]11;?\x07")
        self.assertEqual(replies, b"\x1b[1;1R\x1bP>|xterm(390)\x1b\\\x1b]11;rgb:1414/1414/1414\x1b\\")


@unittest.skipUnless(os.name == "posix", "pseudo-terminals are POSIX")
class ReadGrokQuotaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "grok-home"
        (self.home / "sessions").mkdir(parents=True)
        (self.home / "sessions" / "someone-elses-session").mkdir()
        self.env = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.base), "GROK_HOME": str(self.home)}

    def test_reads_usage_and_removes_only_its_own_session(self):
        grok = _fake_grok(self.base)
        started = time.monotonic()
        reading = quota.read_grok_quota(str(grok), self.env, timeout=20)
        self.assertLess(time.monotonic() - started, 15)
        (window,) = reading.windows
        self.assertEqual((window.used_percent, window.minutes), (42, 7 * 1440))
        self.assertEqual(datetime.fromtimestamp(window.resets_at).strftime("%m-%d %H:%M"), "12-03 09:15")
        self.assertEqual(sorted(p.name for p in (self.home / "sessions").iterdir()), ["someone-elses-session"])

    def test_cleanup_finds_the_session_under_the_folders_real_path(self):
        # macOS: /var/folders/... is a symlink into /private/var/folders/...
        real = self.base / "private-tmp" / "firstchair-tty-abc"
        real.mkdir(parents=True)
        link = self.base / "tmp-link"
        link.symlink_to(self.base / "private-tmp")
        from urllib.parse import quote

        # Grok files it under the fully resolved path (macOS temp folders are symlinks too).
        filed = self.home / "sessions" / quote(os.path.realpath(real), safe="")
        filed.mkdir()
        quota._forget_grok_session(self.env, str(link / "firstchair-tty-abc"))
        self.assertFalse(filed.exists())
        self.assertTrue((self.home / "sessions" / "someone-elses-session").exists())

    def test_cleanup_ignores_folders_that_are_not_the_readers(self):
        from urllib.parse import quote

        other = self.base / "my-project"
        filed = self.home / "sessions" / quote(str(other), safe="")
        filed.mkdir()
        quota._forget_grok_session(self.env, str(other))
        self.assertTrue(filed.exists())

    def test_a_cli_that_never_answers_fails_closed_within_the_timeout(self):
        silent = self.base / "grok"
        silent.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(60)\n", encoding="utf-8")
        silent.chmod(0o755)
        started = time.monotonic()
        with self.assertRaises(ValueError):
            quota.read_grok_quota(str(silent), self.env, timeout=3)
        self.assertLess(time.monotonic() - started, 8)

    def test_read_quota_uses_the_reader_for_grok(self):
        expected = quota.Quota((quota.Window(1, 10080, None),), None, NOW)
        with mock.patch("firstchair.live.find_executable", return_value="/fake/grok"), \
                mock.patch("firstchair.live.provider_version", return_value="1.0.77"), \
                mock.patch.object(quota, "read_grok_quota", return_value=expected) as reader:
            self.assertEqual(quota.read_quota("grok", None), expected)
        reader.assert_called_once()

    def test_grok_is_a_reader_kept_as_long_as_a_costly_one_but_free_to_refresh(self):
        self.assertIn("grok", quota.READERS)
        self.assertIn("grok", quota.SLOW_READERS)
        self.assertNotIn("grok", quota.PROBE_COSTS_USAGE)


if __name__ == "__main__":
    unittest.main()
