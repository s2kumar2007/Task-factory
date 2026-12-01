# How far is the next loyalty tier?

Add a function `orders_until_next_tier(order_count: int) -> Optional[int]` to `shop/users.py`.

- Tiers follow `loyalty_tier`: bronze below 5 orders, silver from 5, gold from 20.
- It returns how many more orders are needed to reach the next tier: `orders_until_next_tier(0)` is `5`, `orders_until_next_tier(4)` is `1`, `orders_until_next_tier(5)` is `15`, `orders_until_next_tier(19)` is `1`.
- Gold members (20 orders or more) have no next tier: it returns `None`.
