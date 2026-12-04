class CellError:
    """An error value such as #DIV/0!. Errors are returned as values, never raised to the caller."""

    def __init__(self, code: str):
        self.code = code

    def __eq__(self, other):
        return isinstance(other, CellError) and other.code == self.code

    def __hash__(self):
        return hash(self.code)

    def __repr__(self):
        return f"CellError({self.code!r})"
