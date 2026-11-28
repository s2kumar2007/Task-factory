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


from shop import pricing


def test_below_first_tier_has_no_discount():
    assert must_run(pricing.bulk_discount_percent, 1) == 0
    assert must_run(pricing.bulk_discount_percent, 9) == 0


def test_first_tier_boundaries():
    assert must_run(pricing.bulk_discount_percent, 10) == 5
    assert must_run(pricing.bulk_discount_percent, 24) == 5


def test_second_tier_boundaries():
    assert must_run(pricing.bulk_discount_percent, 25) == 10
    assert must_run(pricing.bulk_discount_percent, 100) == 10
