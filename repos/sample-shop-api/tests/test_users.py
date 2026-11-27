import pytest

from shop.models import UserError
from shop.users import UserRegistry, loyalty_tier, validate_email


def test_validate_email():
    assert validate_email("a@b.co")
    assert not validate_email("nope") and not validate_email("a@b")


def test_loyalty_tiers():
    assert [loyalty_tier(n) for n in (0, 5, 20)] == ["bronze", "silver", "gold"]


def test_register_normalizes_and_numbers_users():
    reg = UserRegistry()
    assert reg.register("A@Shop.com", "Ann").email == "a@shop.com"
    assert reg.register("b@shop.com", "Bob").user_id == 2


def test_register_duplicate_and_invalid():
    reg = UserRegistry()
    reg.register("a@shop.com", "Ann")
    with pytest.raises(UserError):
        reg.register("A@shop.com", "Again")
    with pytest.raises(UserError):
        reg.register("bad", "Bad")


def test_unknown_user_and_record_order():
    reg = UserRegistry()
    with pytest.raises(UserError):
        reg.get(9)
    user = reg.register("a@shop.com", "Ann")
    reg.record_order(user.user_id)
    assert reg.get(user.user_id).order_count == 1
