import unittest
from duration import parse_duration

class Hidden(unittest.TestCase):
    def test_units(self):
        self.assertEqual(parse_duration("1w"), 604800)
        self.assertEqual(parse_duration("2d4h"), 2 * 86400 + 4 * 3600)
        self.assertEqual(parse_duration("1m500ms"), 60.5)
        self.assertEqual(parse_duration("250ms"), 0.25)
    def test_fraction_and_type(self):
        self.assertEqual(parse_duration("1.5h"), 5400)
        self.assertIsInstance(parse_duration("1.5h"), int)
        self.assertIsInstance(parse_duration("1h"), int)
    def test_sign_and_space(self):
        self.assertEqual(parse_duration("  -2m "), -120)
    def test_invalid(self):
        for bad in ["", "   ", "10", "h", "1x", "1m1h", "1h1h", "1 h", "1h 30m", "--1h", "1.h", "ms"]:
            with self.assertRaises(ValueError, msg=bad):
                parse_duration(bad)
    def test_m_vs_ms(self):
        self.assertEqual(parse_duration("1m1ms"), 60.001)
