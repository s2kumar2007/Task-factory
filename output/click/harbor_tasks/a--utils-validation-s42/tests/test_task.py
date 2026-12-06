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


def test_validate_sentinel_valid():
    from click import _utils
    validate_sentinel = require(_utils, "validate_sentinel")
    assert validate_sentinel(_utils.Sentinel.UNSET) == _utils.Sentinel.UNSET
    assert validate_sentinel(_utils.Sentinel.FLAG_NEEDS_VALUE) == _utils.Sentinel.FLAG_NEEDS_VALUE

def test_validate_sentinel_invalid():
    from click import _utils
    validate_sentinel = require(_utils, "validate_sentinel")
    expect_error(ValueError, validate_sentinel, "not a sentinel")

def test_sentinel_repr():
    from click import _utils
    assert repr(_utils.Sentinel.UNSET) == "Sentinel.UNSET"
