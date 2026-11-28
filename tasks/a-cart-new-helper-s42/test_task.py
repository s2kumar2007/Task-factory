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
from shop.models import Product, ShopError

CATALOG = {"A": Product("A", "Alpha", 100), "B": Product("B", "Beta", 250)}


def test_subtotal_sums_lines():
    cart = Cart()
    cart.add("A", 2)
    cart.add("B")
    assert require(cart, "subtotal_cents")(CATALOG) == 450


def test_empty_cart_is_zero_and_quantities_matter():
    cart = Cart()
    assert require(cart, "subtotal_cents")(CATALOG) == 0
    cart.add("B", 4)
    assert cart.subtotal_cents(CATALOG) == 1000


def test_unknown_sku_raises():
    cart = Cart()
    cart.add("Z")
    with pytest.raises(ShopError):
        require(cart, "subtotal_cents")(CATALOG)
