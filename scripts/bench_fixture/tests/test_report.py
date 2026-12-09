import csv
import io
import unittest

from shop.cart import Cart
from shop.report import orders_csv


class ReportTest(unittest.TestCase):
    def test_csv_has_header_and_one_row_per_order(self):
        a, b = Cart(), Cart()
        a.add("pen", 2.0, 2)
        b.add("lamp", 40.0)
        out = orders_csv([("A-1", a, None), ("A-2", b, "SAVE10")])
        rows = list(csv.DictReader(io.StringIO(out)))
        self.assertEqual(list(rows[0]), ["order", "subtotal", "discount", "shipping", "total"])
        self.assertEqual([r["order"] for r in rows], ["A-1", "A-2"])
        self.assertEqual(rows[1]["discount"], "4.00")
        self.assertEqual(rows[1]["total"], "41.00")

    def test_bad_coupon_row_is_skipped_not_fatal(self):
        c = Cart()
        c.add("pen", 2.0)
        rows = list(csv.DictReader(io.StringIO(orders_csv([("A-1", c, "BOGUS")]))))
        self.assertEqual(rows, [])
