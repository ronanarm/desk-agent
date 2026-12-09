import unittest

from shop.cart import Cart


class CartTest(unittest.TestCase):
    def test_total_uses_quantity(self):
        c = Cart()
        c.add("pen", 2.0, 3)
        self.assertEqual(c.total(), 6.0)

    def test_adding_same_sku_accumulates(self):
        c = Cart()
        c.add("pen", 2.0)
        c.add("pen", 2.0, 2)
        self.assertEqual(c.items["pen"], (2.0, 3))

    def test_remove_missing_is_ignored(self):
        c = Cart()
        c.remove("nope")
        self.assertEqual(c.total(), 0)
