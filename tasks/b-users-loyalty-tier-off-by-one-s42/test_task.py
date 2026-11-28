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


from shop.users import loyalty_tier


def test_bronze_range():
    assert must_run(loyalty_tier, 0) == "bronze"
    assert must_run(loyalty_tier, 4) == "bronze"


def test_silver_range():
    assert must_run(loyalty_tier, 5) == "silver"
    assert must_run(loyalty_tier, 19) == "silver"


def test_gold_range():
    assert must_run(loyalty_tier, 20) == "gold"
    assert must_run(loyalty_tier, 21) == "gold"
