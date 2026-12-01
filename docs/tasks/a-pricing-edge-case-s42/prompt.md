# Make coupon codes forgiving

`apply_coupon(amount_cents: int, code: Optional[str]) -> int` in `shop/pricing.py` currently only accepts codes typed exactly as stored.

- Coupon codes must be matched case-insensitively and ignoring leading/trailing whitespace: `apply_coupon(1000, "save10")` and `apply_coupon(1000, "  SAVE10 ")` both return `900`.
- A code that is empty or only whitespace is treated like `None`: the amount is returned unchanged.
- Unknown codes (after normalising) still raise `InvalidCouponError`; `None` still returns the amount unchanged.
