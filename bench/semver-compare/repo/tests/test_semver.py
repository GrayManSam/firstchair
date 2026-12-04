import unittest
from semver import compare

class Visible(unittest.TestCase):
    def test_core(self):
        self.assertEqual(compare("1.2.3", "1.10.0"), -1)
        self.assertEqual(compare("2.0.0", "2.0.0"), 0)
