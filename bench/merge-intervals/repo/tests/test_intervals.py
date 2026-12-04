import unittest
from intervals import merge_intervals

class Visible(unittest.TestCase):
    def test_simple(self):
        self.assertEqual(merge_intervals([[1, 3], [2, 6], [8, 10]]), [[1, 6], [8, 10]])
