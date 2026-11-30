"""Avatar sprites are well formed, and the console's stage draws them."""

import os
import re
import unittest

from firstchair.avatars import AVATARS, avatar, text_color

try:
    import textual  # noqa: F401
except ImportError:
    if os.environ.get("FIRSTCHAIR_REQUIRE_TUI") == "1":
        raise
    textual = None

HEX = re.compile(r"#[0-9a-f]{6}")


class AvatarDataTest(unittest.TestCase):
    def test_every_sprite_is_rectangular_and_fully_colored(self) -> None:
        for name, av in AVATARS.items():
            with self.subTest(name=name):
                self.assertTrue(av.rows)
                for row in av.rows:
                    for ch in row:
                        self.assertTrue(ch == "." or ch in av.palette, f"{name}: no color for {ch!r}")
                for color in (*av.palette.values(), av.text_dark, av.text_light):
                    self.assertRegex(color, HEX)
                pixels = av.pixels()
                self.assertEqual({len(row) for row in pixels}, {av.width})
                self.assertTrue(any(c for c in pixels[-1]), f"{name}: the bottom row must stand on the floor")

    def test_lookup(self) -> None:
        self.assertIs(avatar("antigravity"), avatar("agy"))
        self.assertIsNone(avatar("unknown-cli"))
        self.assertIsNone(text_color("unknown-cli", dark=True))
        self.assertNotEqual(text_color("claude", dark=True), text_color("claude", dark=False))
        for name in ("firstchair", "claude", "codex", "grok", "copilot", "agy"):
            self.assertIn(name, AVATARS)


@unittest.skipIf(textual is None, "the console needs the tui extra")
class StageTest(unittest.TestCase):
    def setUp(self) -> None:
        from firstchair.console import engine, render
        from firstchair.console.theme import DARK, Palette

        self.engine, self.render = engine, render
        self.palette = Palette.from_theme(DARK)

    def test_stage_lists_the_conductor_and_each_seat(self) -> None:
        seats = (
            self.engine.Seat("codex", True, "0.172.0", "compatible"),
            self.engine.Seat("claude", False),
            self.engine.Seat("grok", True, "9.9.9", "unsupported"),
        )
        lines = self.render.stage(seats, True, self.palette).plain.split("\n")
        names, states = lines[-2], lines[-1]
        for word in ("firstchair", "codex", "claude", "grok"):
            self.assertIn(word, names)
        self.assertIn("conductor", states)
        self.assertIn("0.172.0 ✓", states)
        self.assertIn("missing", states)
        self.assertIn("✗ unsupported", states)
        self.assertEqual(len({len(line) for line in lines}), 1, "every stage row is the same width")

    def test_stage_needs_a_seat_with_an_avatar(self) -> None:
        self.assertIsNone(self.render.stage((self.engine.Seat("other", True),), False, self.palette))

    def test_monitor_falls_back_to_the_seats_line(self) -> None:
        seats = (self.engine.Seat("codex", True, "0.172.0", "compatible"),)
        snap = self.engine.Snapshot(seats=seats, seats_checked=True)
        with_stage = self.render.monitor(snap, "0", 120, self.palette, show_stage=True).plain
        self.assertIn("▀", with_stage)
        narrow = self.render.monitor(snap, "0", 30, self.palette, show_stage=True).plain
        short = self.render.monitor(snap, "0", 120, self.palette, show_stage=False).plain
        for text in (narrow, short):
            self.assertNotIn("▀", text)
            self.assertIn("seats    codex", text)


if __name__ == "__main__":
    unittest.main()
