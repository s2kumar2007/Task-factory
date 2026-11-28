# Support express shipping

Change `shipping_cents(amount_cents: int) -> int` in `shop/pricing.py` to `shipping_cents(amount_cents: int, express: bool = False) -> int`, and add a module constant `EXPRESS_SURCHARGE_CENTS = 1000`.

- With `express=False` (the default) nothing changes: 0 for an empty order, free at or above `FREE_SHIPPING_THRESHOLD_CENTS`, otherwise `FLAT_SHIPPING_CENTS`.
- With `express=True`, add `EXPRESS_SURCHARGE_CENTS` to the standard shipping price, also when standard shipping is free: `shipping_cents(1000, express=True)` is `1499` and `shipping_cents(6000, express=True)` is `1000`.
- An empty order (`amount_cents == 0`) never pays shipping, even with `express=True`.
