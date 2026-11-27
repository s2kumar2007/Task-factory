import pytest

from shop.cart import Cart
from shop.inventory import Inventory
from shop.models import OrderError, OutOfStockError, Product
from shop.orders import OrderService
from shop.users import UserRegistry


@pytest.fixture
def service():
    catalog = {"A": Product("A", "Alpha", 1000), "B": Product("B", "Beta", 250)}
    users = UserRegistry()
    users.register("a@shop.com", "Ann")
    return OrderService(catalog, Inventory({"A": 10, "B": 30}), users)


def make_cart(**items):
    cart = Cart()
    for sku, qty in items.items():
        cart.add(sku, qty)
    return cart


def test_quote_empty_cart(service):
    with pytest.raises(OrderError):
        service.quote(1, Cart())


def test_quote_applies_tax_and_shipping(service):
    # 1000 + 8% tax (80) + 499 shipping
    assert service.quote(1, make_cart(A=1)) == 1579


def test_quote_free_shipping_and_coupon(service):
    # 5000 -> SAVE10 -> 4500 (+360 tax) + 499 shipping
    assert service.quote(1, make_cart(A=5), "SAVE10") == 5359


def test_place_order_updates_stock_cart_and_user(service):
    cart = make_cart(A=2)
    order = service.place_order(1, cart)
    assert order.order_id == 1000 and order.status == "placed"
    assert service.inventory.get_stock("A") == 8
    assert cart.is_empty() and service.users.get(1).order_count == 1


def test_place_order_out_of_stock_keeps_state(service):
    with pytest.raises(OutOfStockError):
        service.place_order(1, make_cart(A=11))
    assert service.inventory.get_stock("A") == 10


def test_cancel_restocks_and_blocks_second_cancel(service):
    order = service.place_order(1, make_cart(A=3))
    service.cancel_order(order.order_id)
    assert service.inventory.get_stock("A") == 10 and order.status == "cancelled"
    with pytest.raises(OrderError):
        service.cancel_order(order.order_id)


def test_ship_order_and_no_cancel_after_ship(service):
    order = service.place_order(1, make_cart(B=1))
    assert service.ship_order(order.order_id).status == "shipped"
    with pytest.raises(OrderError):
        service.cancel_order(order.order_id)


def test_orders_for_user_and_unknown_order(service):
    service.place_order(1, make_cart(B=1))
    assert len(service.orders_for_user(1)) == 1 and service.orders_for_user(2) == []
    with pytest.raises(OrderError):
        service.get_order(1)
