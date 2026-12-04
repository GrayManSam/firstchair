import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from cronlib import next_run

UTC = ZoneInfo("UTC")


class Smoke(unittest.TestCase):
    def test_every_quarter_hour(self):
        after = datetime(2026, 1, 1, 10, 7, tzinfo=UTC)
        self.assertEqual(next_run("*/15 * * * *", after), datetime(2026, 1, 1, 10, 15, tzinfo=UTC))

    def test_bad_expression(self):
        with self.assertRaises(ValueError):
            next_run("* * *", datetime(2026, 1, 1, tzinfo=UTC))
