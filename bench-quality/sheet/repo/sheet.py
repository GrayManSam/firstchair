from errors import CellError


class Sheet:
    """A small spreadsheet. See SPEC.md."""

    def set(self, cell: str, raw) -> None:
        raise NotImplementedError

    def get(self, cell: str):
        raise NotImplementedError

    def formula(self, cell: str):
        raise NotImplementedError

    def insert_row(self, row: int) -> None:
        raise NotImplementedError

    def delete_row(self, row: int) -> None:
        raise NotImplementedError
