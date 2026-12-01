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
from shop.models import Product, ShopError

CATALOG = {"A": Product("A", "Alpha", 100), "B": Product("B", "Beta", 200)}


def test_lines_are_ordered_by_sku():
    cart = Cart()
    cart.add("B", 1)
    cart.add("A", 2)
    assert must_run(cart.line_prices, CATALOG) == [(100, 2), (200, 1)]


def test_unknown_product_raises_shop_error():
    cart = Cart()
    cart.add("A")
    cart.add("Z")
    expect_error(ShopError, cart.line_prices, CATALOG)
