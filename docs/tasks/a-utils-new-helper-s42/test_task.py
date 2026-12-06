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


def test_to_bool_valid():
    from click.utils import to_bool
    assert to_bool(True) is True
    assert to_bool(False) is False
    assert to_bool("true") is True
    assert to_bool("YES") is True
    assert to_bool("1") is True
    assert to_bool(1) is True
    assert to_bool("false") is False
    assert to_bool("no") is False
    assert to_bool("0") is False
    assert to_bool(0) is False

def test_to_bool_invalid():
    from click.utils import to_bool
    expect_error(ValueError, to_bool, "maybe")
    expect_error(ValueError, to_bool, 2)
