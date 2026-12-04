import unittest

from errors import CellError
from sheet import Sheet


class Smoke(unittest.TestCase):
    def test_sum_and_recalc(self):
        sheet = Sheet()
        sheet.set("A1", 2)
        sheet.set("A2", "=SUM(A1, 3) * 2")
        self.assertEqual(sheet.get("A2"), 10)
        sheet.set("A1", 4)
        self.assertEqual(sheet.get("A2"), 14)

    def test_division_by_zero(self):
        sheet = Sheet()
        sheet.set("B1", "=1/0")
        self.assertEqual(sheet.get("B1"), CellError("#DIV/0!"))
