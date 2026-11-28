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


def test_default_threshold_includes_boundary():
    inv = Inventory({"B": 5, "A": 6, "C": 4, "D": 0})
    assert must_run(inv.low_stock) == ["B", "C", "D"]


def test_custom_threshold():
    inv = Inventory({"A": 1, "B": 2, "C": 3})
    assert must_run(inv.low_stock, 2) == ["A", "B"]
    assert must_run(inv.low_stock, 0) == []


def test_sorted_output():
    inv = Inventory({"Z": 1, "M": 1, "A": 1})
    assert must_run(inv.low_stock) == ["A", "M", "Z"]
