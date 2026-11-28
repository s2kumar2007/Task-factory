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
from shop.models import InvalidCouponError


def test_no_coupon_leaves_amount_unchanged():
    assert must_run(pricing.apply_coupon, 1000, None) == 1000


def test_percent_coupons():
    assert must_run(pricing.apply_coupon, 1000, "SAVE10") == 900
    assert must_run(pricing.apply_coupon, 1000, "SAVE20") == 800


def test_flat_coupon_never_goes_negative():
    assert must_run(pricing.apply_coupon, 1000, "FLAT5") == 500
    assert must_run(pricing.apply_coupon, 500, "FLAT5") == 0
    assert must_run(pricing.apply_coupon, 300, "FLAT5") == 0
    assert must_run(pricing.apply_coupon, 501, "FLAT5") == 1


def test_unknown_coupon_rejected():
    expect_error(InvalidCouponError, pricing.apply_coupon, 1000, "NOPE")
