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


def test_pop_context_empty_stack():
    from click import globals as g
    # Ensure stack is empty or not initialized
    if hasattr(g._local, "stack"):
        g._local.stack.clear()
    expect_error(RuntimeError, g.pop_context)

def test_pop_context_success():
    from click import globals as g
    class DummyCtx:
        pass
    ctx = DummyCtx()
    must_run(g.push_context, ctx)
    assert g.get_current_context() is ctx
    must_run(g.pop_context)
