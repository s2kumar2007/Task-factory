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
from shop.models import Product
from shop.orders import OrderService
from shop.users import UserRegistry


def make_service():
    users = UserRegistry()
    users.register("a@shop.com", "Ann")
    users.register("b@shop.com", "Bob")
    return OrderService({"A": Product("A", "Alpha", 1000)}, Inventory({"A": 20}), users)


def place(service, user_id, qty):
    cart = Cart()
    cart.add("A", qty)
    return service.place_order(user_id, cart)


def test_new_users_start_with_zero_spend():
    user = make_service().users.get(1)
    require(user, "total_spent_cents")
    assert user.total_spent_cents == 0


def test_placing_orders_accumulates_spend_per_user():
    service = make_service()
    first, second = place(service, 1, 1), place(service, 1, 2)
    user = service.users.get(1)
    require(user, "total_spent_cents")
    assert user.total_spent_cents == first.total_cents + second.total_cents
    assert service.users.get(2).total_spent_cents == 0


def test_cancelling_refunds_spend_but_keeps_order_count():
    service = make_service()
    keep, gone = place(service, 1, 1), place(service, 1, 2)
    service.cancel_order(gone.order_id)
    user = service.users.get(1)
    require(user, "total_spent_cents")
    assert user.total_spent_cents == keep.total_cents
    assert user.order_count == 2


def test_record_order_total_is_optional():
    users = UserRegistry()
    user = users.register("a@shop.com", "Ann")
    users.record_order(user.user_id)
    require(user, "total_spent_cents")
    assert user.total_spent_cents == 0
    users.record_order(user.user_id, 750)
    users.record_refund(user.user_id, 250)
    assert (user.total_spent_cents, user.order_count) == (500, 2)
