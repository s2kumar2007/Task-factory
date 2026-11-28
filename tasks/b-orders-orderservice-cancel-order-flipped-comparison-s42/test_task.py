import pytest


def require(obj, name):
    """Assertion-style check that `obj` already defines `name`; returns it."""
    assert hasattr(obj, name), f"{getattr(obj, '__name__', type(obj).__name__)}.{name} is not implemented"
    return getattr(obj, name)


def must_run(fn, *args, **kwargs):
    """Call fn; an unexpected exception becomes a test failure instead of a harness error."""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        pytest.fail(f"{getattr(fn, '__name__', fn)} raised {type(exc).__name__}: {exc}")


def expect_error(exc_type, fn, *args, **kwargs):
    """Assert that fn raises exc_type; any other outcome is a test failure."""
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    except Exception as exc:
        pytest.fail(f"expected {exc_type.__name__}, got {type(exc).__name__}: {exc}")
    pytest.fail(f"DID NOT RAISE {exc_type.__name__}")


from shop.cart import Cart
from shop.inventory import Inventory
from shop.models import InvalidCouponError, OrderError, OutOfStockError, Product
from shop.orders import OrderService
from shop.users import UserRegistry


def make_service(prior_orders=0):
    users = UserRegistry()
    user = users.register("a@shop.com", "Ann")
    user.order_count = prior_orders
    catalog = {"A": Product("A", "Alpha", 1000), "B": Product("B", "Beta", 250)}
    return OrderService(catalog, Inventory({"A": 10, "B": 40}), users)


def cart_of(**items):
    cart = Cart()
    for sku, qty in items.items():
        cart.add(sku, qty)
    return cart


def test_cancel_restocks_and_marks_cancelled():
    service = make_service()
    order = service.place_order(1, cart_of(A=3, B=4))
    result = must_run(service.cancel_order, order.order_id)
    assert result.status == "cancelled"
    assert service.inventory.get_stock("A") == 10 and service.inventory.get_stock("B") == 40


def test_cannot_cancel_twice():
    service = make_service()
    order = service.place_order(1, cart_of(A=1))
    must_run(service.cancel_order, order.order_id)
    expect_error(OrderError, service.cancel_order, order.order_id)
    assert service.inventory.get_stock("A") == 10


def test_cannot_cancel_shipped_order():
    service = make_service()
    order = service.place_order(1, cart_of(A=1))
    service.ship_order(order.order_id)
    expect_error(OrderError, service.cancel_order, order.order_id)
    assert service.inventory.get_stock("A") == 9
