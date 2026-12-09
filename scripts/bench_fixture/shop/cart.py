class Cart:
    def __init__(self):
        self.items = {}  # sku -> (unit price, quantity)

    def add(self, sku, price, qty=1):
        self.items[sku] = (price, qty)

    def remove(self, sku):
        del self.items[sku]

    def total(self):
        return sum(price for price, qty in self.items.values())
