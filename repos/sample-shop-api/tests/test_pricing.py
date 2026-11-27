import pytest

from shop import pricing
from shop.models import InvalidCouponError


def test_subtotal():
    assert pricing.subtotal([(100, 2), (250, 1)]) == 450


def test_bulk_discount_tiers():
    assert [pricing.bulk_discount_percent(q) for q in (1, 10, 25)] == [0, 5, 10]


def test_percent_discount_rounds_down():
    assert pricing.apply_percent_discount(999, 10) == 900


def test_percent_discount_bounds():
    with pytest.raises(InvalidCouponError):
        pricing.apply_percent_discount(100, 101)


def test_coupon_percent_and_flat():
    assert pricing.apply_coupon(1000, "SAVE20") == 800
    assert pricing.apply_coupon(1000, "FLAT5") == 500


def test_coupon_none_and_unknown():
    assert pricing.apply_coupon(1000, None) == 1000
    with pytest.raises(InvalidCouponError):
        pricing.apply_coupon(1000, "NOPE")


def test_tax_rounds_half_up():
    assert pricing.calculate_tax(1000) == 80
    assert pricing.calculate_tax(1006) == 80  # 80.48 -> 80
    assert pricing.calculate_tax(1007) == 81  # 80.56 -> 81


def test_shipping_rules():
    assert pricing.shipping_cents(0) == 0
    assert pricing.shipping_cents(4999) == 499
    assert pricing.shipping_cents(5000) == 0


def test_loyalty_discount():
    assert pricing.loyalty_discount_percent("gold") == 5
    assert pricing.loyalty_discount_percent("unknown") == 0
