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


from shop.inventory import Inventory
from shop.models import InvalidQuantityError


def test_new_sku_starts_from_zero():
    inv = Inventory()
    must_run(inv.add_stock, "N", 3)
    assert inv.get_stock("N") == 3


def test_stock_accumulates():
    inv = Inventory({"A": 2})
    must_run(inv.add_stock, "A", 5)
    assert inv.get_stock("A") == 7


def test_non_positive_quantities_rejected():
    inv = Inventory()
    expect_error(InvalidQuantityError, inv.add_stock, "A", 0)
    expect_error(InvalidQuantityError, inv.add_stock, "A", -2)
    must_run(inv.add_stock, "A", 1)
    assert inv.get_stock("A") == 1
