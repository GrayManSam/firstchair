import copy
from dataclasses import dataclass

from index import Index
from layers import DELETED, Layers, TransactionError  # noqa: F401
from snapshot import Snapshot


@dataclass
class Entry:
    value: object
    expires: float | None = None

    def expired(self, now):
        return self.expires is not None and now > self.expires


class Store:
    def __init__(self, clock):
        self.clock = clock
        self.layers = Layers()
        self.indexes = {}

    def _live(self, key):
        entry = self.layers.lookup(key)
        return None if entry is None or entry.expired(self.clock()) else entry

    def set(self, key, value, ttl=None):
        if ttl is not None and ttl < 0:
            raise ValueError("ttl must be positive")
        expires = self.clock() + ttl if ttl else None
        self.layers.write(key, Entry(copy.copy(value), expires))
        for index in self.indexes.values():
            index.add(key, value)

    def get(self, key, default=None):
        entry = self._live(key)
        return entry.value if entry and entry.value else default

    def delete(self, key):
        entry = self.layers.lookup(key)
        if entry is None:
            return False
        self.layers.write(key, DELETED)
        for index in self.indexes.values():
            index.remove(key, entry.value)
        return True

    def keys(self, prefix=""):
        return sorted(key for key in self.layers.names() if key.startswith(prefix))

    def incr(self, key, by=1):
        value = self.get(key, 0)
        if not isinstance(value, int):
            raise TypeError("value is not an int")
        self.set(key, value + by)
        return value + by

    def begin(self):
        self.layers.begin()

    def commit(self):
        self.layers.commit()

    def rollback(self):
        self.layers.rollback()

    def add_index(self, name, fn):
        self.indexes[name] = Index(fn)

    def find(self, name, value):
        return self.indexes[name].find(value)

    def snapshot(self):
        return Snapshot(self)
