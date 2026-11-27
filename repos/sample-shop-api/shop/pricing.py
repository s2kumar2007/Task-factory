"""Pricing rules. All money values are integer cents."""
from typing import List, Optional, Tuple

from shop.models import InvalidCouponError

TAX_RATE_PERCENT = 8
FREE_SHIPPING_THRESHOLD_CENTS = 5000
FLAT_SHIPPING_CENTS = 499
COUPONS = {"SAVE10": ("percent", 10), "SAVE20": ("percent", 20), "FLAT5": ("flat", 500)}


def subtotal(lines: List[Tuple[int, int]]) -> int:
    """Sum of unit_price_cents * quantity over (price, quantity) lines."""
    total = 0
    for price, quantity in lines:
        total += price * quantity
    return total


def bulk_discount_percent(quantity: int) -> int:
    """Discount percent for the total number of items in an order."""
    if quantity >= 25:
        return 10
    if quantity >= 10:
        return 5
    return 0


def apply_percent_discount(amount_cents: int, percent: int) -> int:
    """Reduce an amount by a whole percent (0-100), rounding the discount down."""
    if percent < 0 or percent > 100:
        raise InvalidCouponError("percent must be between 0 and 100")
    return amount_cents - amount_cents * percent // 100


def apply_coupon(amount_cents: int, code: Optional[str]) -> int:
    """Apply a coupon code. None means no coupon. Unknown codes are rejected."""
    if code is None:
        return amount_cents
    coupon = COUPONS.get(code)
    if coupon is None:
        raise InvalidCouponError(f"unknown coupon: {code}")
    kind, value = coupon
    if kind == "percent":
        return apply_percent_discount(amount_cents, value)
    return max(amount_cents - value, 0)


def calculate_tax(amount_cents: int, rate_percent: int = TAX_RATE_PERCENT) -> int:
    """Tax in cents, rounded half up."""
    return (amount_cents * rate_percent + 50) // 100


def shipping_cents(amount_cents: int) -> int:
    """Flat shipping, free for empty orders and orders at or above the threshold."""
    if amount_cents == 0:
        return 0
    if amount_cents >= FREE_SHIPPING_THRESHOLD_CENTS:
        return 0
    return FLAT_SHIPPING_CENTS


def loyalty_discount_percent(tier: str) -> int:
    """Discount percent for a loyalty tier."""
    return {"bronze": 0, "silver": 3, "gold": 5}.get(tier, 0)
