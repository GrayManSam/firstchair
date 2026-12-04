import unittest
from semver import compare

ORDER = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta",
         "1.0.0-beta.2", "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0"]

class Hidden(unittest.TestCase):
    def test_spec_order(self):
        for low, high in zip(ORDER, ORDER[1:]):
            self.assertEqual(compare(low, high), -1, (low, high))
            self.assertEqual(compare(high, low), 1, (high, low))
    def test_build_ignored(self):
        self.assertEqual(compare("1.0.0+build.1", "1.0.0+build.2"), 0)
        self.assertEqual(compare("1.0.0-rc.1+x", "1.0.0-rc.1"), 0)
    def test_numeric_vs_alpha_identifier(self):
        self.assertEqual(compare("1.0.0-1", "1.0.0-a"), -1)
    def test_invalid(self):
        for bad in ["1.0", "01.0.0", "1.0.0-", "1.0.0-01", "a.b.c", "1.0.0-alpha..1", ""]:
            with self.assertRaises(ValueError, msg=bad):
                compare(bad, "1.0.0")
    def test_numeric_core(self):
        self.assertEqual(compare("10.0.0", "9.99.99"), 1)
