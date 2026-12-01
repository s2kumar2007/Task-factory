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


def test_lowercase_and_padded_codes_are_accepted():
    assert must_run(pricing.apply_coupon, 1000, "save10") == 900
    assert must_run(pricing.apply_coupon, 1000, "  SAVE20 ") == 800
    assert must_run(pricing.apply_coupon, 1000, "flat5") == 500


def test_blank_code_means_no_coupon():
    assert must_run(pricing.apply_coupon, 1000, "") == 1000
    assert must_run(pricing.apply_coupon, 1000, "   ") == 1000


def test_unknown_code_still_rejected_and_none_unchanged():
    assert pricing.apply_coupon(1000, None) == 1000
    with pytest.raises(InvalidCouponError):
        pricing.apply_coupon(1000, "nope")
    assert pricing.apply_coupon(1000, "SAVE10") == 900
