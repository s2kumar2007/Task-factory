# Validate inputs of calculate_tax

`calculate_tax(amount_cents: int, rate_percent: int = TAX_RATE_PERCENT) -> int` in `shop/pricing.py` must reject nonsense input.

- If `amount_cents` is negative, raise `ValueError`.
- If `rate_percent` is below 0 or above 100, raise `ValueError`.
- Valid input keeps working exactly as before: `calculate_tax(1000)` is `80`, `calculate_tax(1000, 0)` is `0` and `calculate_tax(1000, 100)` is `1000`. An amount of `0` is valid.
