# Cart subtotal

Add a method `Cart.subtotal_cents(self, catalog: Dict[str, Product]) -> int` to `shop/cart.py`.

- It returns the sum of `price_cents * quantity` over all cart lines, using prices from `catalog`. No discounts, tax or shipping.
- An empty cart returns `0`.
- If a SKU in the cart is missing from `catalog`, it raises `ShopError` (the existing `line_prices` behaviour).
