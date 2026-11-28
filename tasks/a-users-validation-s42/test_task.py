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


from shop.users import validate_email


def test_spaces_rejected():
    assert not validate_email("a b@shop.com")
    assert not validate_email("a@shop .com")


def test_multiple_at_signs_rejected():
    assert not validate_email("a@@shop.com")
    assert not validate_email("a@b@shop.com")


def test_empty_domain_labels_rejected():
    assert not validate_email("a@.com")
    assert not validate_email("a@shop..com")
    assert not validate_email("a@shop.com.")


def test_valid_addresses_still_pass():
    assert validate_email("first.last@shop.example.com")
    assert validate_email("a@b.co")
    assert not validate_email("nope") and not validate_email("a@b") and not validate_email("")
