class Snapshot:
    def __init__(self, store):
        self._store = store
        self._data = {key: store.layers.lookup(key) for key in store.keys()}

    def get(self, key, default=None):
        entry = self._data.get(key)
        if entry is None or entry.expired(self._store.clock()):
            return default
        return entry.value

    def keys(self, prefix=""):
        return sorted(key for key in self._data if key.startswith(prefix))
