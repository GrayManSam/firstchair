"""Stacked write layers. The first is committed data, each other one an open transaction."""


class TransactionError(Exception):
    pass


DELETED = object()


class Layers:
    def __init__(self):
        self.stack = [{}]

    def write(self, key, entry):
        self.stack[-1][key] = entry

    def lookup(self, key):
        for layer in reversed(self.stack):
            if key in layer:
                entry = layer[key]
                return None if entry is DELETED else entry
        return None

    def names(self):
        return {key for layer in self.stack for key, entry in layer.items() if entry is not DELETED}

    def begin(self):
        self.stack.append({})

    def commit(self):
        if len(self.stack) == 1:
            raise TransactionError("no open transaction")
        top = self.stack.pop()
        for key, entry in top.items():
            if entry is DELETED:
                self.stack[-1].pop(key, None)
            else:
                self.stack[-1][key] = entry

    def rollback(self):
        if not self.stack:
            raise TransactionError("no open transaction")
        self.stack.pop()
