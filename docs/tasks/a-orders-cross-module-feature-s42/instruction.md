# Track lifetime spend per user

Users should accumulate how much they have spent. Changes span `shop/models.py`, `shop/users.py` and `shop/orders.py`.

- `User` gets a new integer field `total_spent_cents`, default `0`.
- `UserRegistry.record_order(user_id, total_cents=0)` keeps incrementing `order_count` by one and now also adds `total_cents` to `total_spent_cents`. Calling it without `total_cents` keeps working and adds nothing.
- Add `UserRegistry.record_refund(user_id, total_cents)`, which subtracts `total_cents` from `total_spent_cents` and leaves `order_count` unchanged. Unknown users raise `UserError`, as with `record_order`.
- `OrderService.place_order` passes the order total to `record_order`; `OrderService.cancel_order` calls `record_refund` with the order total.
