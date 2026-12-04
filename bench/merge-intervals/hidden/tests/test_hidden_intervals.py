import copy, unittest
from intervals import merge_intervals

class Hidden(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(merge_intervals([]), [])
    def test_touching(self):
        self.assertEqual(merge_intervals([[1, 2], [2, 3]]), [[1, 3]])
    def test_unsorted(self):
        self.assertEqual(merge_intervals([[8, 10], [1, 3], [2, 6]]), [[1, 6], [8, 10]])
    def test_nested(self):
        self.assertEqual(merge_intervals([[1, 10], [2, 3], [4, 5]]), [[1, 10]])
    def test_no_mutation(self):
        data = [[5, 6], [1, 2], [1, 4]]
        before = copy.deepcopy(data)
        merge_intervals(data)
        self.assertEqual(data, before)
    def test_single_points(self):
        self.assertEqual(merge_intervals([[3, 3], [1, 1], [1, 2]]), [[1, 2], [3, 3]])
