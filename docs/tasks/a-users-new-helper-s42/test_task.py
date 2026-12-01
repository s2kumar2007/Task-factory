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


from shop import users


def test_bronze_counts_to_silver():
    fn = require(users, "orders_until_next_tier")
    assert fn(0) == 5
    assert fn(4) == 1


def test_silver_counts_to_gold():
    fn = require(users, "orders_until_next_tier")
    assert fn(5) == 15
    assert fn(19) == 1


def test_gold_has_no_next_tier():
    fn = require(users, "orders_until_next_tier")
    assert fn(20) is None
    assert fn(100) is None
