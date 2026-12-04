import unittest

from store import Store


class Smoke(unittest.TestCase):
    def test_set_get_delete(self):
        store = Store(lambda: 0)
        store.set("a", 1)
        self.assertEqual(store.get("a"), 1)
        self.assertTrue(store.delete("a"))
        self.assertIsNone(store.get("a"))
