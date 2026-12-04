class Index:
    """Maps fn(value) to the keys that have it."""

    def __init__(self, fn):
        self.fn = fn
        self.groups = {}

    def add(self, key, value):
        self.groups.setdefault(self.fn(value), set()).add(key)

    def remove(self, key, value):
        self.groups.get(self.fn(value), set()).discard(key)

    def find(self, value):
        return sorted(self.groups.get(value, ()))
