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


def test_zero_quantity_is_not_available():
    inv = Inventory({"A": 3})
    assert inv.is_available("A", 0) is False
    assert inv.is_available("UNKNOWN", 0) is False


def test_negative_quantity_is_not_available():
    inv = Inventory({"A": 3})
    assert inv.is_available("A", -1) is False


def test_positive_quantities_unchanged():
    inv = Inventory({"A": 3})
    assert inv.is_available("A", 1) is True
    assert inv.is_available("A", 3) is True
    assert inv.is_available("A", 4) is False
