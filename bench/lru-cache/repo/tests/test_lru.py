import unittest
from lru import LRUCache

class Visible(unittest.TestCase):
    def test_evicts_oldest(self):
        cache = LRUCache(2)
        cache.put("a", 1); cache.put("b", 2); cache.put("c", 3)
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.get("c"), 3)
