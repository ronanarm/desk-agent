import unittest

from shop.cart import Cart
from shop.discounts import price_cart

# Rules (in this order):
#  1. Bulk: 3 or more of one sku takes 5% off that line.
#  2. Coupons apply to the subtotal after bulk: SAVE10 = 10% off, HALF = 50% off but never more than 20.00 off.
#  3. Shipping is 5.00 flat, free when the discounted subtotal is 50.00 or more, and 0 for an empty cart.
# All money is rounded half-up to 2 decimals at each step shown by the Quote fields.


def cart(*lines):
    c = Cart()
    for sku, price, qty in lines:
        c.add(sku, price, qty)
    return c


class DiscountTest(unittest.TestCase):
    def test_plain(self):
        q = price_cart(cart(("pen", 2.0, 2)))
        self.assertEqual((q.subtotal, q.discount, q.shipping, q.total), (4.0, 0.0, 5.0, 9.0))

    def test_empty_cart_is_free(self):
        q = price_cart(cart())
        self.assertEqual((q.subtotal, q.shipping, q.total), (0.0, 0.0, 0.0))

    def test_bulk_line_discount(self):
        q = price_cart(cart(("pen", 10.0, 3)))
        self.assertEqual((q.subtotal, q.discount, q.total), (30.0, 1.5, 33.5))  # 28.50 + 5.00 shipping

    def test_bulk_only_applies_per_sku(self):
        q = price_cart(cart(("a", 10.0, 2), ("b", 10.0, 2)))
        self.assertEqual(q.discount, 0.0)

    def test_coupon_save10(self):
        q = price_cart(cart(("lamp", 40.0, 1)), "SAVE10")
        self.assertEqual((q.discount, q.shipping, q.total), (4.0, 5.0, 41.0))

    def test_coupon_half_is_capped(self):
        q = price_cart(cart(("desk", 200.0, 1)), "HALF")
        self.assertEqual((q.discount, q.total), (20.0, 180.0))  # capped; free shipping

    def test_free_shipping_threshold_uses_discounted_subtotal(self):
        self.assertEqual(price_cart(cart(("x", 55.0, 1))).shipping, 0.0)
        self.assertEqual(price_cart(cart(("x", 55.0, 1)), "SAVE10").shipping, 5.0)  # 49.50 after coupon

    def test_unknown_coupon_is_an_error(self):
        with self.assertRaises(ValueError):
            price_cart(cart(("x", 1.0, 1)), "BOGUS")

    def test_rounding_half_up(self):
        q = price_cart(cart(("x", 0.35, 3)))  # bulk 5% of 1.05 = 0.0525 -> 0.05
        self.assertEqual((q.subtotal, q.discount), (1.05, 0.05))
