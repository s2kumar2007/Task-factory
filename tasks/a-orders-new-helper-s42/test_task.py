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


import pytest

from shop.cart import Cart
from shop.inventory import Inventory
from shop.models import OrderError, Product
from shop.orders import OrderService
from shop.users import UserRegistry


def make_service():
    users = UserRegistry()
    users.register("a@shop.com", "Ann")
    return OrderService({"A": Product("A", "Alpha", 1000)}, Inventory({"A": 10}), users)


def place(service, qty=1):
    cart = Cart()
    cart.add("A", qty)
    return service.place_order(1, cart)


def test_cancelled_order_refunds_full_total():
    service = make_service()
    order = place(service, 2)
    service.cancel_order(order.order_id)
    assert require(service, "refund_cents")(order.order_id) == order.total_cents


def test_placed_and_shipped_orders_cannot_be_refunded():
    service = make_service()
    placed = place(service)
    shipped = place(service)
    service.ship_order(shipped.order_id)
    refund = require(service, "refund_cents")
    with pytest.raises(OrderError):
        refund(placed.order_id)
    with pytest.raises(OrderError):
        refund(shipped.order_id)


def test_unknown_order_raises():
    with pytest.raises(OrderError):
        require(make_service(), "refund_cents")(424242)
