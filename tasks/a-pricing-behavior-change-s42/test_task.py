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


def test_express_adds_surcharge_to_standard_shipping():
    assert must_run(pricing.shipping_cents, 1000, express=True) == 1499
    assert must_run(pricing.shipping_cents, 4999, express=True) == 1499


def test_express_is_not_free_above_threshold():
    assert must_run(pricing.shipping_cents, 5000, express=True) == 1000
    assert must_run(pricing.shipping_cents, 6000, express=True) == 1000


def test_empty_order_never_pays_shipping_and_default_unchanged():
    assert must_run(pricing.shipping_cents, 0, express=True) == 0
    assert pricing.shipping_cents(1000) == 499
    assert pricing.shipping_cents(5000) == 0
    assert must_run(pricing.shipping_cents, 1000, express=False) == 499
    assert require(pricing, "EXPRESS_SURCHARGE_CENTS") == 1000
