"""Order placement, cancellation and shipping."""
from typing import Dict, List, Optional

from shop import pricing
from shop.cart import Cart
from shop.inventory import Inventory
from shop.models import Order, OrderError, OutOfStockError, Product
from shop.users import UserRegistry


class OrderService:
    def __init__(self, catalog: Dict[str, Product], inventory: Inventory, users: UserRegistry) -> None:
        self.catalog = catalog
        self.inventory = inventory
        self.users = users
        self._orders: Dict[int, Order] = {}
        self._next_id = 1000

    def quote(self, user_id: int, cart: Cart, coupon: Optional[str] = None) -> int:
        """Final total in cents (bulk, loyalty and coupon discounts, tax, shipping)."""
        if cart.is_empty():
            raise OrderError("cart is empty")
        tier = self.users.tier_for(user_id)
        amount = pricing.subtotal(cart.line_prices(self.catalog))
        amount = pricing.apply_percent_discount(amount, pricing.bulk_discount_percent(cart.total_quantity()))
        amount = pricing.apply_percent_discount(amount, pricing.loyalty_discount_percent(tier))
        amount = pricing.apply_coupon(amount, coupon)
        return amount + pricing.calculate_tax(amount) + pricing.shipping_cents(amount)

    def place_order(self, user_id: int, cart: Cart, coupon: Optional[str] = None) -> Order:
        """Charge the cart, remove stock and empty the cart."""
        total = self.quote(user_id, cart, coupon)
        for sku, quantity in cart.items().items():
            if not self.inventory.is_available(sku, quantity):
                raise OutOfStockError(f"insufficient stock for {sku}")
        for sku, quantity in cart.items().items():
            self.inventory.remove_stock(sku, quantity)
        order = Order(self._next_id, user_id, cart.items(), total)
        self._orders[order.order_id] = order
        self._next_id += 1
        self.users.record_order(user_id)
        cart.clear()
        return order

    def get_order(self, order_id: int) -> Order:
        order = self._orders.get(order_id)
        if order is None:
            raise OrderError(f"unknown order: {order_id}")
        return order

    def cancel_order(self, order_id: int) -> Order:
        """Cancel a placed order and return its items to stock."""
        order = self.get_order(order_id)
        if order.status != "placed":
            raise OrderError(f"cannot cancel a {order.status} order")
        for sku, quantity in order.items.items():
            self.inventory.add_stock(sku, quantity)
        order.status = "cancelled"
        return order

    def ship_order(self, order_id: int) -> Order:
        order = self.get_order(order_id)
        if order.status != "placed":
            raise OrderError(f"cannot ship a {order.status} order")
        order.status = "shipped"
        return order

    def orders_for_user(self, user_id: int) -> List[Order]:
        return [o for o in self._orders.values() if o.user_id == user_id]
