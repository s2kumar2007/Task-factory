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


def test_wrap_text_helper():
    from click import _textwrap
    wrap_fn = require(_textwrap, "wrap_text")
    res = must_run(wrap_fn, "hello world test", width=10)
    assert isinstance(res, str)
    assert "\n" in res

    # Test exact default width of 70 to kill any mutant altering the default value 70 -> 71
    import inspect
    sig = inspect.signature(wrap_fn)
    assert sig.parameters["width"].default == 70
