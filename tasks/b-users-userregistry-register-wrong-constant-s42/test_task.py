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


from shop.models import UserError
from shop.users import UserRegistry


def test_ids_count_up_and_emails_are_lowercased():
    reg = UserRegistry()
    first = must_run(reg.register, "Ann@Shop.com", "Ann")
    second = must_run(reg.register, "bob@shop.com", "Bob")
    assert (first.user_id, first.email, second.user_id) == (1, "ann@shop.com", 2)


def test_duplicate_email_rejected_in_any_casing():
    reg = UserRegistry()
    must_run(reg.register, "a@shop.com", "Ann")
    expect_error(UserError, reg.register, "A@SHOP.com", "Other")
    expect_error(UserError, reg.register, "a@shop.com", "Other")
    assert must_run(reg.register, "b@shop.com", "Bob").user_id == 2


def test_invalid_email_rejected_without_using_an_id():
    reg = UserRegistry()
    expect_error(UserError, reg.register, "nope", "Bad")
    assert must_run(reg.register, "a@shop.com", "Ann").user_id == 1
