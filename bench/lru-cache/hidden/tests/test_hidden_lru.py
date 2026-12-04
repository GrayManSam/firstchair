import unittest
from lru import LRUCache

class Hidden(unittest.TestCase):
    def test_get_refreshes(self):
        c = LRUCache(2); c.put("a", 1); c.put("b", 2); c.get("a"); c.put("c", 3)
        self.assertEqual(c.get("a"), 1); self.assertIsNone(c.get("b"))
    def test_put_update_refreshes_and_no_evict(self):
        c = LRUCache(2); c.put("a", 1); c.put("b", 2); c.put("a", 10)
        self.assertEqual(c.evictions, 0); self.assertEqual(len(c), 2)
        c.put("c", 3)
        self.assertNotIn("b", c); self.assertEqual(c.get("a"), 10)
    def test_contains_does_not_refresh(self):
        c = LRUCache(2); c.put("a", 1); c.put("b", 2)
        self.assertIn("a", c); c.put("c", 3)
        self.assertNotIn("a", c)
    def test_zero_capacity(self):
        c = LRUCache(0); c.put("a", 1)
        self.assertEqual(len(c), 0); self.assertIsNone(c.get("a"))
    def test_negative(self):
        with self.assertRaises(ValueError):
            LRUCache(-1)
    def test_default_and_falsy_values(self):
        c = LRUCache(1); c.put("z", 0)
        self.assertEqual(c.get("z", "d"), 0); self.assertEqual(c.get("q", "d"), "d")
    def test_eviction_count(self):
        c = LRUCache(1)
        for i in range(5): c.put(i, i)
        self.assertEqual(c.evictions, 4)
