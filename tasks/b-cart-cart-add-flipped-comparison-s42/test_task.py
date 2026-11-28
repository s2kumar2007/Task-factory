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
from shop.models import InvalidQuantityError


def test_new_item_has_exact_quantity_and_default_is_one():
    cart = Cart()
    must_run(cart.add, "A", 3)
    must_run(cart.add, "B")
    assert cart.items() == {"A": 3, "B": 1}


def test_quantities_accumulate():
    cart = Cart()
    must_run(cart.add, "A", 2)
    must_run(cart.add, "A", 4)
    assert cart.items() == {"A": 6}


def test_non_positive_quantities_rejected():
    cart = Cart()
    expect_error(InvalidQuantityError, cart.add, "A", 0)
    expect_error(InvalidQuantityError, cart.add, "A", -1)
    assert cart.is_empty()
