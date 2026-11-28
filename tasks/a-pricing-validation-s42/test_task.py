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

from shop import pricing


def test_negative_amount_raises():
    with pytest.raises(ValueError):
        pricing.calculate_tax(-1)


def test_rate_out_of_range_raises():
    with pytest.raises(ValueError):
        pricing.calculate_tax(1000, -1)
    with pytest.raises(ValueError):
        pricing.calculate_tax(1000, 101)


def test_boundaries_are_valid():
    assert must_run(pricing.calculate_tax, 0) == 0
    assert must_run(pricing.calculate_tax, 1000, 0) == 0
    assert must_run(pricing.calculate_tax, 1000, 100) == 1000
    assert pricing.calculate_tax(1000) == 80
