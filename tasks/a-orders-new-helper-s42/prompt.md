# Refund amount for cancelled orders

Add a method `OrderService.refund_cents(self, order_id: int) -> int` to `shop/orders.py`.

- For an order with status `"cancelled"`, return its full `total_cents`.
- For any other status (`"placed"` or `"shipped"`), raise `OrderError`.
- An unknown order id raises `OrderError` (the existing `get_order` behaviour).
