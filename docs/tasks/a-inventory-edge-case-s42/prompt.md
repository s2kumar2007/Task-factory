# Zero and negative quantities are never available

`Inventory.is_available(sku, quantity)` in `shop/inventory.py` returns `True` for a quantity of 0 or less, which lets callers "reserve" nothing.

- `is_available` must return `False` when `quantity <= 0`, whatever the stock level (including unknown SKUs).
- For positive quantities nothing changes: it is `True` when the stock is at least `quantity`.
