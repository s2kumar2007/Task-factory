"""Canned, realistic LLM answers for the offline mock provider.

Track A: one feature/edge-case "spec" per (module, category) slot. The spec edits the real repo files
and the unified diff is computed from them, so the patches always match the repo's current content.
Track B and the simulated benchmark models are added in later phases.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Tuple

from src.sandbox import make_diff


def replace_once(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, f"anchor must appear exactly once: {old!r}"
    return text.replace(old, new)


@dataclass(frozen=True)
class ASpec:
    slot: str                                   # "<module>:<category>"
    files: Tuple[str, ...]                      # files the solution edits
    edit: Callable[[Dict[str, str]], Dict[str, str]]
    new_names: Tuple[str, ...]                  # names the solution introduces (must be in the prompt)
    prompt: str
    tests: str


# ------------------------------------------------------------------------------ pricing
def _format_cents(f):
    p = "shop/pricing.py"
    return {p: f[p].rstrip("\n") + '''


def format_cents(amount_cents: int) -> str:
    """Format cents as a dollar string, e.g. 1234 -> '$12.34' and -50 -> '-$0.50'."""
    sign = "-" if amount_cents < 0 else ""
    dollars, cents = divmod(abs(amount_cents), 100)
    return f"{sign}${dollars}.{cents:02d}"
'''}


def _coupon_case(f):
    p = "shop/pricing.py"
    return {p: replace_once(
        f[p], "    coupon = COUPONS.get(code)\n",
        "    normalized = code.strip().upper()\n    if not normalized:\n        return amount_cents\n    coupon = COUPONS.get(normalized)\n")}


def _tax_validation(f):
    p = "shop/pricing.py"
    return {p: replace_once(
        f[p], '    """Tax in cents, rounded half up."""\n',
        '    """Tax in cents, rounded half up."""\n'
        '    if amount_cents < 0:\n        raise ValueError("amount_cents must not be negative")\n'
        '    if rate_percent < 0 or rate_percent > 100:\n        raise ValueError("rate_percent must be between 0 and 100")\n')}


def _express_shipping(f):
    p = "shop/pricing.py"
    text = replace_once(f[p], "FLAT_SHIPPING_CENTS = 499\n", "FLAT_SHIPPING_CENTS = 499\nEXPRESS_SURCHARGE_CENTS = 1000\n")
    old = text[text.index("def shipping_cents"):text.index("def loyalty_discount_percent")]
    new = '''def shipping_cents(amount_cents: int, express: bool = False) -> int:
    """Flat shipping, free for empty orders and orders at or above the threshold.

    Express delivery adds a surcharge to any non-empty order, even one with free standard shipping.
    """
    if amount_cents == 0:
        return 0
    standard = 0 if amount_cents >= FREE_SHIPPING_THRESHOLD_CENTS else FLAT_SHIPPING_CENTS
    return standard + (EXPRESS_SURCHARGE_CENTS if express else 0)


'''
    return {p: text.replace(old, new)}


# ------------------------------------------------------------------------------ inventory
def _restock_low(f):
    p = "shop/inventory.py"
    return {p: f[p].rstrip("\n") + '''

    def restock_low(self, threshold: int = 5, amount: int = 10) -> List[str]:
        """Add `amount` units to every SKU at or below `threshold`; return those SKUs, sorted."""
        restocked = self.low_stock(threshold)
        for sku in restocked:
            self.add_stock(sku, amount)
        return restocked
'''}


def _inventory_validation(f):
    p = "shop/inventory.py"
    return {p: replace_once(
        f[p], "        self._stock: Dict[str, int] = dict(initial or {})\n",
        "        for sku, quantity in (initial or {}).items():\n"
        "            if quantity < 0:\n"
        '                raise InvalidQuantityError(f"initial stock for {sku} cannot be negative")\n'
        "        self._stock: Dict[str, int] = dict(initial or {})\n")}


def _is_available_edge(f):
    p = "shop/inventory.py"
    return {p: replace_once(
        f[p], '        """True if at least `quantity` units are in stock."""\n',
        '        """True if at least `quantity` units are in stock. Non-positive quantities are never available."""\n'
        "        if quantity <= 0:\n            return False\n")}


# ------------------------------------------------------------------------------ cart
def _cart_subtotal(f):
    p = "shop/cart.py"
    text = replace_once(f[p], "from shop.models import", "from shop import pricing\nfrom shop.models import")
    return {p: text.rstrip("\n") + '''

    def subtotal_cents(self, catalog: Dict[str, Product]) -> int:
        """Subtotal of the cart in cents, before any discount, tax or shipping."""
        return pricing.subtotal(self.line_prices(catalog))
'''}


def _cart_validation(f):
    p = "shop/cart.py"
    return {p: replace_once(
        f[p], '        """Add units of a SKU. Quantity must be positive."""\n        if quantity <= 0:\n',
        '        """Add units of a SKU. Quantity must be a positive integer."""\n'
        '        if not sku or not sku.strip():\n            raise ShopError("sku must not be blank")\n'
        "        if not isinstance(quantity, int) or isinstance(quantity, bool):\n"
        '            raise InvalidQuantityError("quantity must be an integer")\n'
        "        if quantity <= 0:\n")}


def _cart_remove_missing_ok(f):
    p = "shop/cart.py"
    return {p: replace_once(
        f[p],
        '    def remove(self, sku: str) -> None:\n        """Remove a SKU entirely. Raises ShopError if it is not in the cart."""\n'
        '        if sku not in self._items:\n            raise ShopError(f"{sku} is not in the cart")\n',
        '    def remove(self, sku: str, missing_ok: bool = False) -> None:\n'
        '        """Remove a SKU entirely. Raises ShopError if it is not in the cart, unless missing_ok is True."""\n'
        '        if sku not in self._items:\n            if missing_ok:\n                return\n'
        '            raise ShopError(f"{sku} is not in the cart")\n')}


# ------------------------------------------------------------------------------ users
def _next_tier(f):
    p = "shop/users.py"
    text = replace_once(f[p], "from typing import Dict\n", "from typing import Dict, Optional\n")
    return {p: replace_once(text, "class UserRegistry:\n", '''def orders_until_next_tier(order_count: int) -> Optional[int]:
    """Orders still needed to reach the next loyalty tier, or None for gold members."""
    if order_count >= 20:
        return None
    if order_count >= 5:
        return 20 - order_count
    return 5 - order_count


class UserRegistry:
''')}


def _email_validation(f):
    p = "shop/users.py"
    return {p: replace_once(
        f[p], '    """Very small email check: something@domain.tld."""\n',
        '    """Small email check: one @, no spaces, a dotted domain without empty labels."""\n'
        '    if not email or " " in email or email.count("@") != 1:\n        return False\n')
        .replace('    if not local or "." not in domain:\n        return False\n',
                 '    if not local or "." not in domain:\n        return False\n'
                 '    if any(not label for label in domain.split(".")):\n        return False\n')}


# ------------------------------------------------------------------------------ orders
def _refund(f):
    p = "shop/orders.py"
    text = replace_once(f[p], "    def ship_order(self, order_id: int) -> Order:\n", '''    def refund_cents(self, order_id: int) -> int:
        """Amount to refund for a cancelled order (its full total)."""
        order = self.get_order(order_id)
        if order.status != "cancelled":
            raise OrderError("only cancelled orders can be refunded")
        return order.total_cents

    def ship_order(self, order_id: int) -> Order:
''')
    return {p: text}


def _spend_tracking(f):
    models = replace_once(f["shop/models.py"], "    name: str\n    order_count: int = 0\n",
                          "    name: str\n    order_count: int = 0\n    total_spent_cents: int = 0\n")
    users = replace_once(
        f["shop/users.py"],
        "    def record_order(self, user_id: int) -> None:\n        self.get(user_id).order_count += 1\n",
        "    def record_order(self, user_id: int, total_cents: int = 0) -> None:\n"
        "        user = self.get(user_id)\n        user.order_count += 1\n        user.total_spent_cents += total_cents\n\n"
        "    def record_refund(self, user_id: int, total_cents: int) -> None:\n"
        "        self.get(user_id).total_spent_cents -= total_cents\n")
    orders = replace_once(f["shop/orders.py"], "self.users.record_order(user_id)", "self.users.record_order(user_id, total)")
    orders = replace_once(orders, '        order.status = "cancelled"\n',
                          '        order.status = "cancelled"\n        self.users.record_refund(order.user_id, order.total_cents)\n')
    return {"shop/models.py": models, "shop/users.py": users, "shop/orders.py": orders}


A_SPECS: List[ASpec] = [
    ASpec("pricing:new-helper", ("shop/pricing.py",), _format_cents, ("format_cents",),
"""# Add a money formatter to the pricing module

Add a function `format_cents(amount_cents: int) -> str` to `shop/pricing.py`.

- It returns the amount as dollars with exactly two decimals and a leading `$`: `format_cents(1234)` returns `"$12.34"` and `format_cents(5)` returns `"$0.05"`.
- `format_cents(0)` returns `"$0.00"`; amounts of 100000 cents or more are not grouped: `format_cents(100000)` returns `"$1000.00"`.
- Negative amounts keep the minus sign in front of the dollar sign: `format_cents(-50)` returns `"-$0.50"`.
- No input validation is required.
""",
"""from shop import pricing


def test_formats_typical_amounts():
    fmt = require(pricing, "format_cents")
    assert fmt(1234) == "$12.34"
    assert fmt(5) == "$0.05"
    assert fmt(100) == "$1.00"


def test_zero_and_large_amounts():
    fmt = require(pricing, "format_cents")
    assert fmt(0) == "$0.00"
    assert fmt(100000) == "$1000.00"
    assert fmt(99) == "$0.99"


def test_negative_amounts_keep_sign_first():
    fmt = require(pricing, "format_cents")
    assert fmt(-50) == "-$0.50"
    assert fmt(-1234) == "-$12.34"
"""),
    ASpec("pricing:edge-case", ("shop/pricing.py",), _coupon_case, (),
"""# Make coupon codes forgiving

`apply_coupon(amount_cents: int, code: Optional[str]) -> int` in `shop/pricing.py` currently only accepts codes typed exactly as stored.

- Coupon codes must be matched case-insensitively and ignoring leading/trailing whitespace: `apply_coupon(1000, "save10")` and `apply_coupon(1000, "  SAVE10 ")` both return `900`.
- A code that is empty or only whitespace is treated like `None`: the amount is returned unchanged.
- Unknown codes (after normalising) still raise `InvalidCouponError`; `None` still returns the amount unchanged.
""",
"""from shop import pricing
from shop.models import InvalidCouponError


def test_lowercase_and_padded_codes_are_accepted():
    assert must_run(pricing.apply_coupon, 1000, "save10") == 900
    assert must_run(pricing.apply_coupon, 1000, "  SAVE20 ") == 800
    assert must_run(pricing.apply_coupon, 1000, "flat5") == 500


def test_blank_code_means_no_coupon():
    assert must_run(pricing.apply_coupon, 1000, "") == 1000
    assert must_run(pricing.apply_coupon, 1000, "   ") == 1000


def test_unknown_code_still_rejected_and_none_unchanged():
    assert pricing.apply_coupon(1000, None) == 1000
    with pytest.raises(InvalidCouponError):
        pricing.apply_coupon(1000, "nope")
    assert pricing.apply_coupon(1000, "SAVE10") == 900
"""),
    ASpec("pricing:validation", ("shop/pricing.py",), _tax_validation, (),
"""# Validate inputs of calculate_tax

`calculate_tax(amount_cents: int, rate_percent: int = TAX_RATE_PERCENT) -> int` in `shop/pricing.py` must reject nonsense input.

- If `amount_cents` is negative, raise `ValueError`.
- If `rate_percent` is below 0 or above 100, raise `ValueError`.
- Valid input keeps working exactly as before: `calculate_tax(1000)` is `80`, `calculate_tax(1000, 0)` is `0` and `calculate_tax(1000, 100)` is `1000`. An amount of `0` is valid.
""",
"""import pytest

from shop import pricing


def test_negative_amount_raises():
    with pytest.raises(ValueError):
        pricing.calculate_tax(-1)


def test_rate_out_of_range_raises():
    with pytest.raises(ValueError):
        pricing.calculate_tax(1000, -1)
    with pytest.raises(ValueError):
        pricing.calculate_tax(1000, 101)


def test_boundaries_are_valid():
    assert must_run(pricing.calculate_tax, 0) == 0
    assert must_run(pricing.calculate_tax, 1000, 0) == 0
    assert must_run(pricing.calculate_tax, 1000, 100) == 1000
    assert pricing.calculate_tax(1000) == 80
"""),
    ASpec("pricing:behavior-change", ("shop/pricing.py",), _express_shipping, ("express", "EXPRESS_SURCHARGE_CENTS"),
"""# Support express shipping

Change `shipping_cents(amount_cents: int) -> int` in `shop/pricing.py` to `shipping_cents(amount_cents: int, express: bool = False) -> int`, and add a module constant `EXPRESS_SURCHARGE_CENTS = 1000`.

- With `express=False` (the default) nothing changes: 0 for an empty order, free at or above `FREE_SHIPPING_THRESHOLD_CENTS`, otherwise `FLAT_SHIPPING_CENTS`.
- With `express=True`, add `EXPRESS_SURCHARGE_CENTS` to the standard shipping price, also when standard shipping is free: `shipping_cents(1000, express=True)` is `1499` and `shipping_cents(6000, express=True)` is `1000`.
- An empty order (`amount_cents == 0`) never pays shipping, even with `express=True`.
""",
"""from shop import pricing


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
"""),
    ASpec("inventory:new-helper", ("shop/inventory.py",), _restock_low, ("restock_low",),
"""# Bulk restocking of low-stock items

Add a method `Inventory.restock_low(self, threshold: int = 5, amount: int = 10) -> List[str]` to `shop/inventory.py`.

- Every SKU whose stock is at or below `threshold` receives `amount` extra units.
- It returns the restocked SKUs, sorted alphabetically (the same SKUs `low_stock(threshold)` reports before restocking).
- SKUs above the threshold are untouched. If nothing is low, it returns an empty list.
- `amount` must be positive; a non-positive `amount` raises `InvalidQuantityError` when at least one SKU needs restocking.
""",
"""import pytest

from shop.inventory import Inventory
from shop.models import InvalidQuantityError


def test_restocks_only_low_items_and_returns_sorted_skus():
    inv = Inventory({"B": 1, "A": 5, "C": 6, "D": 0})
    restock = require(inv, "restock_low")
    assert restock() == ["A", "B", "D"]
    assert [inv.get_stock(s) for s in "ABCD"] == [15, 11, 6, 10]


def test_custom_threshold_and_amount():
    inv = Inventory({"A": 2, "B": 3})
    assert require(inv, "restock_low")(threshold=2, amount=4) == ["A"]
    assert inv.get_stock("A") == 6 and inv.get_stock("B") == 3


def test_nothing_low_and_bad_amount():
    inv = Inventory({"A": 50})
    assert require(inv, "restock_low")() == []
    low = Inventory({"A": 1})
    with pytest.raises(InvalidQuantityError):
        low.restock_low(amount=0)
"""),
    ASpec("inventory:validation", ("shop/inventory.py",), _inventory_validation, (),
"""# Reject negative initial stock

`Inventory(initial)` in `shop/inventory.py` currently accepts any mapping of SKU to units.

- If any initial quantity is negative, the constructor must raise `InvalidQuantityError` (message should mention the SKU).
- Zero is allowed. `Inventory()` and `Inventory({})` still work and start empty.
- Valid inventories behave exactly as before.
""",
"""import pytest

from shop.inventory import Inventory
from shop.models import InvalidQuantityError


def test_negative_initial_stock_is_rejected():
    with pytest.raises(InvalidQuantityError):
        Inventory({"A": 1, "B": -1})
    with pytest.raises(InvalidQuantityError, match="A"):
        Inventory({"A": -5})


def test_zero_and_empty_initial_stock_are_fine():
    assert must_run(Inventory, {"A": 0}).get_stock("A") == 0
    assert must_run(Inventory).total_units() == 0
    assert Inventory({}).low_stock() == []
    assert Inventory({"A": 3}).get_stock("A") == 3
"""),
    ASpec("inventory:edge-case", ("shop/inventory.py",), _is_available_edge, (),
"""# Zero and negative quantities are never available

`Inventory.is_available(sku, quantity)` in `shop/inventory.py` returns `True` for a quantity of 0 or less, which lets callers "reserve" nothing.

- `is_available` must return `False` when `quantity <= 0`, whatever the stock level (including unknown SKUs).
- For positive quantities nothing changes: it is `True` when the stock is at least `quantity`.
""",
"""from shop.inventory import Inventory


def test_zero_quantity_is_not_available():
    inv = Inventory({"A": 3})
    assert inv.is_available("A", 0) is False
    assert inv.is_available("UNKNOWN", 0) is False


def test_negative_quantity_is_not_available():
    inv = Inventory({"A": 3})
    assert inv.is_available("A", -1) is False


def test_positive_quantities_unchanged():
    inv = Inventory({"A": 3})
    assert inv.is_available("A", 1) is True
    assert inv.is_available("A", 3) is True
    assert inv.is_available("A", 4) is False
"""),
    ASpec("cart:new-helper", ("shop/cart.py",), _cart_subtotal, ("subtotal_cents",),
"""# Cart subtotal

Add a method `Cart.subtotal_cents(self, catalog: Dict[str, Product]) -> int` to `shop/cart.py`.

- It returns the sum of `price_cents * quantity` over all cart lines, using prices from `catalog`. No discounts, tax or shipping.
- An empty cart returns `0`.
- If a SKU in the cart is missing from `catalog`, it raises `ShopError` (the existing `line_prices` behaviour).
""",
"""import pytest

from shop.cart import Cart
from shop.models import Product, ShopError

CATALOG = {"A": Product("A", "Alpha", 100), "B": Product("B", "Beta", 250)}


def test_subtotal_sums_lines():
    cart = Cart()
    cart.add("A", 2)
    cart.add("B")
    assert require(cart, "subtotal_cents")(CATALOG) == 450


def test_empty_cart_is_zero_and_quantities_matter():
    cart = Cart()
    assert require(cart, "subtotal_cents")(CATALOG) == 0
    cart.add("B", 4)
    assert cart.subtotal_cents(CATALOG) == 1000


def test_unknown_sku_raises():
    cart = Cart()
    cart.add("Z")
    with pytest.raises(ShopError):
        require(cart, "subtotal_cents")(CATALOG)
"""),
    ASpec("cart:validation", ("shop/cart.py",), _cart_validation, (),
"""# Stricter input validation in Cart.add

`Cart.add(sku: str, quantity: int = 1)` in `shop/cart.py` must validate its arguments.

- A blank SKU (empty or only whitespace) raises `ShopError`.
- A quantity that is not an `int` (for example `1.5`, `"2"` or `True`) raises `InvalidQuantityError`. Existing rule stays: a quantity of 0 or less raises `InvalidQuantityError`.
- Valid calls behave as before, e.g. adding `"A"` twice accumulates the quantity.
""",
"""import pytest

from shop.cart import Cart
from shop.models import InvalidQuantityError, ShopError


def test_blank_sku_rejected():
    cart = Cart()
    with pytest.raises(ShopError):
        cart.add("")
    with pytest.raises(ShopError):
        cart.add("   ")


def test_non_integer_quantity_rejected():
    cart = Cart()
    for bad in (1.5, "2", True):
        with pytest.raises(InvalidQuantityError):
            cart.add("A", bad)
    assert cart.is_empty()


def test_valid_adds_still_work():
    cart = Cart()
    must_run(cart.add, "A", 2)
    must_run(cart.add, "A")
    assert cart.items() == {"A": 3}
    with pytest.raises(InvalidQuantityError):
        cart.add("A", 0)
"""),
    ASpec("cart:behavior-change", ("shop/cart.py",), _cart_remove_missing_ok, ("missing_ok",),
"""# Optional silent removal

Change `Cart.remove(self, sku: str)` in `shop/cart.py` to `Cart.remove(self, sku: str, missing_ok: bool = False) -> None`.

- By default nothing changes: removing a SKU that is not in the cart raises `ShopError`.
- With `missing_ok=True`, removing a SKU that is not in the cart does nothing and does not raise.
- Removing a SKU that is in the cart always removes it entirely, whatever `missing_ok` is.
""",
"""import pytest

from shop.cart import Cart
from shop.models import ShopError


def test_missing_ok_ignores_unknown_sku():
    cart = Cart()
    cart.add("A", 2)
    must_run(cart.remove, "Z", missing_ok=True)
    assert cart.items() == {"A": 2}


def test_default_still_raises_for_unknown_sku():
    cart = Cart()
    with pytest.raises(ShopError):
        cart.remove("Z")
    assert require(cart, "remove") is not None


def test_existing_sku_is_removed_either_way():
    cart = Cart()
    cart.add("A", 2)
    cart.add("B")
    must_run(cart.remove, "A", missing_ok=True)
    cart.remove("B")
    assert cart.is_empty()
"""),
    ASpec("users:new-helper", ("shop/users.py",), _next_tier, ("orders_until_next_tier",),
"""# How far is the next loyalty tier?

Add a function `orders_until_next_tier(order_count: int) -> Optional[int]` to `shop/users.py`.

- Tiers follow `loyalty_tier`: bronze below 5 orders, silver from 5, gold from 20.
- It returns how many more orders are needed to reach the next tier: `orders_until_next_tier(0)` is `5`, `orders_until_next_tier(4)` is `1`, `orders_until_next_tier(5)` is `15`, `orders_until_next_tier(19)` is `1`.
- Gold members (20 orders or more) have no next tier: it returns `None`.
""",
"""from shop import users


def test_bronze_counts_to_silver():
    fn = require(users, "orders_until_next_tier")
    assert fn(0) == 5
    assert fn(4) == 1


def test_silver_counts_to_gold():
    fn = require(users, "orders_until_next_tier")
    assert fn(5) == 15
    assert fn(19) == 1


def test_gold_has_no_next_tier():
    fn = require(users, "orders_until_next_tier")
    assert fn(20) is None
    assert fn(100) is None
"""),
    ASpec("users:validation", ("shop/users.py",), _email_validation, (),
"""# Tighten email validation

`validate_email(email: str) -> bool` in `shop/users.py` accepts too much. It must return `False` for:

- addresses containing a space (`"a b@shop.com"`),
- addresses with more than one `@` (`"a@@shop.com"`, `"a@b@shop.com"`),
- domains with an empty label: `"a@.com"`, `"a@shop..com"`, `"a@shop.com."`.

Everything accepted before and not listed above stays valid, e.g. `"first.last@shop.example.com"` and `"a@b.co"`; `"nope"` and `"a@b"` stay invalid.
""",
"""from shop.users import validate_email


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
"""),
    ASpec("orders:new-helper", ("shop/orders.py",), _refund, ("refund_cents",),
"""# Refund amount for cancelled orders

Add a method `OrderService.refund_cents(self, order_id: int) -> int` to `shop/orders.py`.

- For an order with status `"cancelled"`, return its full `total_cents`.
- For any other status (`"placed"` or `"shipped"`), raise `OrderError`.
- An unknown order id raises `OrderError` (the existing `get_order` behaviour).
""",
"""import pytest

from shop.cart import Cart
from shop.inventory import Inventory
from shop.models import OrderError, Product
from shop.orders import OrderService
from shop.users import UserRegistry


def make_service():
    users = UserRegistry()
    users.register("a@shop.com", "Ann")
    return OrderService({"A": Product("A", "Alpha", 1000)}, Inventory({"A": 10}), users)


def place(service, qty=1):
    cart = Cart()
    cart.add("A", qty)
    return service.place_order(1, cart)


def test_cancelled_order_refunds_full_total():
    service = make_service()
    order = place(service, 2)
    service.cancel_order(order.order_id)
    assert require(service, "refund_cents")(order.order_id) == order.total_cents


def test_placed_and_shipped_orders_cannot_be_refunded():
    service = make_service()
    placed = place(service)
    shipped = place(service)
    service.ship_order(shipped.order_id)
    refund = require(service, "refund_cents")
    with pytest.raises(OrderError):
        refund(placed.order_id)
    with pytest.raises(OrderError):
        refund(shipped.order_id)


def test_unknown_order_raises():
    with pytest.raises(OrderError):
        require(make_service(), "refund_cents")(424242)
"""),
    ASpec("orders:cross-module-feature", ("shop/models.py", "shop/users.py", "shop/orders.py"), _spend_tracking,
          ("total_spent_cents", "record_refund"),
"""# Track lifetime spend per user

Users should accumulate how much they have spent. Changes span `shop/models.py`, `shop/users.py` and `shop/orders.py`.

- `User` gets a new integer field `total_spent_cents`, default `0`.
- `UserRegistry.record_order(user_id, total_cents=0)` keeps incrementing `order_count` by one and now also adds `total_cents` to `total_spent_cents`. Calling it without `total_cents` keeps working and adds nothing.
- Add `UserRegistry.record_refund(user_id, total_cents)`, which subtracts `total_cents` from `total_spent_cents` and leaves `order_count` unchanged. Unknown users raise `UserError`, as with `record_order`.
- `OrderService.place_order` passes the order total to `record_order`; `OrderService.cancel_order` calls `record_refund` with the order total.
""",
"""from shop.cart import Cart
from shop.inventory import Inventory
from shop.models import Product
from shop.orders import OrderService
from shop.users import UserRegistry


def make_service():
    users = UserRegistry()
    users.register("a@shop.com", "Ann")
    users.register("b@shop.com", "Bob")
    return OrderService({"A": Product("A", "Alpha", 1000)}, Inventory({"A": 20}), users)


def place(service, user_id, qty):
    cart = Cart()
    cart.add("A", qty)
    return service.place_order(user_id, cart)


def test_new_users_start_with_zero_spend():
    user = make_service().users.get(1)
    require(user, "total_spent_cents")
    assert user.total_spent_cents == 0


def test_placing_orders_accumulates_spend_per_user():
    service = make_service()
    first, second = place(service, 1, 1), place(service, 1, 2)
    user = service.users.get(1)
    require(user, "total_spent_cents")
    assert user.total_spent_cents == first.total_cents + second.total_cents
    assert service.users.get(2).total_spent_cents == 0


def test_cancelling_refunds_spend_but_keeps_order_count():
    service = make_service()
    keep, gone = place(service, 1, 1), place(service, 1, 2)
    service.cancel_order(gone.order_id)
    user = service.users.get(1)
    require(user, "total_spent_cents")
    assert user.total_spent_cents == keep.total_cents
    assert user.order_count == 2


def test_record_order_total_is_optional():
    users = UserRegistry()
    user = users.register("a@shop.com", "Ann")
    users.record_order(user.user_id)
    require(user, "total_spent_cents")
    assert user.total_spent_cents == 0
    users.record_order(user.user_id, 750)
    users.record_refund(user.user_id, 250)
    assert (user.total_spent_cents, user.order_count) == (500, 2)
"""),
]
SPEC_BY_SLOT = {s.slot: s for s in A_SPECS}


def supported_slots(track: str) -> List[str]:
    return [s.slot for s in A_SPECS] if track == "A" else []


def _clean_a(ctx: dict) -> dict:
    """Return the canned Track A bundle for ctx['slot'], diffed against the real repo files."""
    spec = SPEC_BY_SLOT[ctx["slot"]]
    repo = Path(ctx["repo"])
    before = {p: (repo / p).read_text(encoding="utf-8") for p in spec.files}
    after = spec.edit(before)
    patch = "".join(make_diff(p, before[p], after[p]) for p in spec.files)
    return {"prompt_md": spec.prompt, "solution_patch": patch, "test_code": spec.tests}


# ------------------------------------------------------------------------------ Track B probes
@dataclass(frozen=True)
class BProbe:
    title: str
    observed: str
    expected: str
    tests: str


ORDER_FIXTURE = '''from shop.cart import Cart
from shop.inventory import Inventory
from shop.models import InvalidCouponError, OrderError, OutOfStockError, Product
from shop.orders import OrderService
from shop.users import UserRegistry


def make_service(prior_orders=0):
    users = UserRegistry()
    user = users.register("a@shop.com", "Ann")
    user.order_count = prior_orders
    catalog = {"A": Product("A", "Alpha", 1000), "B": Product("B", "Beta", 250)}
    return OrderService(catalog, Inventory({"A": 10, "B": 40}), users)


def cart_of(**items):
    cart = Cart()
    for sku, qty in items.items():
        cart.add(sku, qty)
    return cart
'''

B_PROBES: Dict[str, BProbe] = {
    "pricing:bulk_discount_percent": BProbe(
        "Bulk discount tiers are wrong",
        "Large orders sometimes get the wrong bulk discount: customers at the edge of a tier report paying more (or less) than the price list says.",
        "Orders of 10 to 24 items get 5% off, orders of 25 or more get 10% off, smaller orders get nothing.",
        '''from shop import pricing


def test_below_first_tier_has_no_discount():
    assert must_run(pricing.bulk_discount_percent, 1) == 0
    assert must_run(pricing.bulk_discount_percent, 9) == 0


def test_first_tier_boundaries():
    assert must_run(pricing.bulk_discount_percent, 10) == 5
    assert must_run(pricing.bulk_discount_percent, 24) == 5


def test_second_tier_boundaries():
    assert must_run(pricing.bulk_discount_percent, 25) == 10
    assert must_run(pricing.bulk_discount_percent, 100) == 10
'''),
    "pricing:apply_percent_discount": BProbe(
        "Percentage discounts give the wrong price",
        "Discounted prices are off for some percentages, and out-of-range percentages are not always refused.",
        "The discount is the percentage of the amount rounded down, subtracted from the amount. 0% and 100% are valid; anything outside 0-100 is rejected as an invalid coupon.",
        '''from shop import pricing
from shop.models import InvalidCouponError


def test_typical_discounts():
    assert must_run(pricing.apply_percent_discount, 1000, 50) == 500
    assert must_run(pricing.apply_percent_discount, 1000, 33) == 670
    assert must_run(pricing.apply_percent_discount, 999, 10) == 900
    assert must_run(pricing.apply_percent_discount, 1, 50) == 1


def test_boundary_percentages_are_valid():
    assert must_run(pricing.apply_percent_discount, 1000, 0) == 1000
    assert must_run(pricing.apply_percent_discount, 1000, 100) == 0


def test_out_of_range_percentages_rejected():
    expect_error(InvalidCouponError, pricing.apply_percent_discount, 1000, 101)
    expect_error(InvalidCouponError, pricing.apply_percent_discount, 1000, -1)
'''),
    "pricing:apply_coupon": BProbe(
        "Coupons misbehave at checkout",
        "Checkout totals are wrong for some coupon codes, and orders placed without any coupon sometimes fail.",
        "No coupon leaves the amount unchanged; SAVE10 and SAVE20 take 10% and 20% off; FLAT5 takes 5.00 off but never goes below zero; unknown codes are rejected as invalid coupons.",
        '''from shop import pricing
from shop.models import InvalidCouponError


def test_no_coupon_leaves_amount_unchanged():
    assert must_run(pricing.apply_coupon, 1000, None) == 1000


def test_percent_coupons():
    assert must_run(pricing.apply_coupon, 1000, "SAVE10") == 900
    assert must_run(pricing.apply_coupon, 1000, "SAVE20") == 800


def test_flat_coupon_never_goes_negative():
    assert must_run(pricing.apply_coupon, 1000, "FLAT5") == 500
    assert must_run(pricing.apply_coupon, 500, "FLAT5") == 0
    assert must_run(pricing.apply_coupon, 300, "FLAT5") == 0
    assert must_run(pricing.apply_coupon, 501, "FLAT5") == 1


def test_unknown_coupon_rejected():
    expect_error(InvalidCouponError, pricing.apply_coupon, 1000, "NOPE")
'''),
    "pricing:calculate_tax": BProbe(
        "Tax amounts are off by a cent",
        "Invoices show tax that is slightly wrong; the difference appears on certain totals and when a custom rate is used.",
        "Tax is amount x rate / 100 rounded half up to a whole cent; the default rate is 8%.",
        '''from shop import pricing


def test_default_rate():
    assert must_run(pricing.calculate_tax, 1000) == 80
    assert must_run(pricing.calculate_tax, 0) == 0


def test_rounding_half_up():
    assert must_run(pricing.calculate_tax, 1006) == 80
    assert must_run(pricing.calculate_tax, 1007) == 81
    assert must_run(pricing.calculate_tax, 1, 50) == 1
    assert must_run(pricing.calculate_tax, 1, 49) == 0


def test_custom_rate():
    assert must_run(pricing.calculate_tax, 1000, 10) == 100
    assert must_run(pricing.calculate_tax, 1005, 10) == 101
    assert must_run(pricing.calculate_tax, 1000, 0) == 0
'''),
    "pricing:shipping_cents": BProbe(
        "Shipping charges are wrong around the free-shipping limit",
        "Some orders are charged shipping when they should ship free, and empty orders sometimes show a shipping fee.",
        "Empty orders pay nothing; orders under 50.00 pay a flat 4.99; orders of 50.00 or more ship free.",
        '''from shop import pricing


def test_empty_order_ships_free():
    assert must_run(pricing.shipping_cents, 0) == 0


def test_small_orders_pay_flat_rate():
    assert must_run(pricing.shipping_cents, 1) == 499
    assert must_run(pricing.shipping_cents, 4999) == 499


def test_large_orders_ship_free():
    assert must_run(pricing.shipping_cents, 5000) == 0
    assert must_run(pricing.shipping_cents, 5001) == 0
    assert must_run(pricing.shipping_cents, 100000) == 0
'''),
    "pricing:loyalty_discount_percent": BProbe(
        "Loyalty members get the wrong discount",
        "Members report that their tier discount on the order total does not match the loyalty programme.",
        "Bronze gets 0%, silver 3%, gold 5%; unknown tiers get nothing.",
        '''from shop import pricing


def test_tier_discounts():
    assert must_run(pricing.loyalty_discount_percent, "bronze") == 0
    assert must_run(pricing.loyalty_discount_percent, "silver") == 3
    assert must_run(pricing.loyalty_discount_percent, "gold") == 5


def test_unknown_tier_gets_nothing():
    assert must_run(pricing.loyalty_discount_percent, "platinum") == 0
    assert must_run(pricing.loyalty_discount_percent, "") == 0
'''),
    "pricing:subtotal": BProbe(
        "Order subtotal does not add up",
        "The subtotal shown before discounts differs from the sum of the line prices.",
        "The subtotal is the sum of unit price times quantity over all lines; no lines means 0.",
        '''from shop import pricing


def test_sum_of_lines():
    assert must_run(pricing.subtotal, [(100, 2), (250, 1)]) == 450
    assert must_run(pricing.subtotal, [(5, 3)]) == 15


def test_empty_and_zero_quantity():
    assert must_run(pricing.subtotal, []) == 0
    assert must_run(pricing.subtotal, [(5, 0), (7, 1)]) == 7
'''),
    "inventory:Inventory.add_stock": BProbe(
        "Receiving stock produces wrong counts",
        "After receiving a delivery for a brand-new product the stock count is wrong, and zero-unit deliveries are accepted.",
        "Adding stock increases the count by exactly that many units (starting from 0 for new SKUs); quantities of 0 or less are rejected.",
        '''from shop.inventory import Inventory
from shop.models import InvalidQuantityError


def test_new_sku_starts_from_zero():
    inv = Inventory()
    must_run(inv.add_stock, "N", 3)
    assert inv.get_stock("N") == 3


def test_stock_accumulates():
    inv = Inventory({"A": 2})
    must_run(inv.add_stock, "A", 5)
    assert inv.get_stock("A") == 7


def test_non_positive_quantities_rejected():
    inv = Inventory()
    expect_error(InvalidQuantityError, inv.add_stock, "A", 0)
    expect_error(InvalidQuantityError, inv.add_stock, "A", -2)
    must_run(inv.add_stock, "A", 1)
    assert inv.get_stock("A") == 1
'''),
    "inventory:Inventory.is_available": BProbe(
        "Availability check disagrees with the stock level",
        "Products with exactly the requested number of units are sometimes shown as unavailable (or unavailable ones as available).",
        "A product is available when the stock is at least the requested quantity; unknown products are not available.",
        '''from shop.inventory import Inventory


def test_exact_stock_is_available():
    inv = Inventory({"A": 3})
    assert must_run(inv.is_available, "A", 3) is True
    assert must_run(inv.is_available, "A", 1) is True


def test_more_than_stock_is_not_available():
    inv = Inventory({"A": 3})
    assert must_run(inv.is_available, "A", 4) is False
    assert must_run(inv.is_available, "MISSING", 1) is False
'''),
    "inventory:Inventory.remove_stock": BProbe(
        "Removing stock behaves incorrectly at the edges",
        "Selling the last units of a product fails, and invalid removal amounts are not always refused.",
        "Removing up to the available units works (leaving the rest), removing more raises an out-of-stock error and leaves stock untouched, and quantities of 0 or less are rejected.",
        '''from shop.inventory import Inventory
from shop.models import InvalidQuantityError, OutOfStockError


def test_removing_all_units_is_allowed():
    inv = Inventory({"A": 3})
    must_run(inv.remove_stock, "A", 3)
    assert inv.get_stock("A") == 0


def test_partial_removal_leaves_the_rest():
    inv = Inventory({"A": 5})
    must_run(inv.remove_stock, "A", 2)
    assert inv.get_stock("A") == 3


def test_too_many_units_rejected_without_change():
    inv = Inventory({"A": 3})
    expect_error(OutOfStockError, inv.remove_stock, "A", 4)
    assert inv.get_stock("A") == 3


def test_non_positive_quantities_rejected():
    inv = Inventory({"A": 3})
    expect_error(InvalidQuantityError, inv.remove_stock, "A", 0)
    expect_error(InvalidQuantityError, inv.remove_stock, "A", -1)
'''),
    "inventory:Inventory.low_stock": BProbe(
        "Low-stock report lists the wrong products",
        "The low-stock report misses products that are exactly at the warning level or includes healthy ones.",
        "Products with stock at or below the threshold (default 5) are listed alphabetically; products above it are not.",
        '''from shop.inventory import Inventory


def test_default_threshold_includes_boundary():
    inv = Inventory({"B": 5, "A": 6, "C": 4, "D": 0})
    assert must_run(inv.low_stock) == ["B", "C", "D"]


def test_custom_threshold():
    inv = Inventory({"A": 1, "B": 2, "C": 3})
    assert must_run(inv.low_stock, 2) == ["A", "B"]
    assert must_run(inv.low_stock, 0) == []


def test_sorted_output():
    inv = Inventory({"Z": 1, "M": 1, "A": 1})
    assert must_run(inv.low_stock) == ["A", "M", "Z"]
'''),
    "cart:Cart.add": BProbe(
        "Adding items to the cart gives wrong quantities",
        "Quantities in the cart are sometimes off, and adding zero or negative quantities is accepted.",
        "Adding an item puts exactly that quantity in the cart (default 1) and adds to existing quantities; quantities of 0 or less are rejected.",
        '''from shop.cart import Cart
from shop.models import InvalidQuantityError


def test_new_item_has_exact_quantity_and_default_is_one():
    cart = Cart()
    must_run(cart.add, "A", 3)
    must_run(cart.add, "B")
    assert cart.items() == {"A": 3, "B": 1}


def test_quantities_accumulate():
    cart = Cart()
    must_run(cart.add, "A", 2)
    must_run(cart.add, "A", 4)
    assert cart.items() == {"A": 6}


def test_non_positive_quantities_rejected():
    cart = Cart()
    expect_error(InvalidQuantityError, cart.add, "A", 0)
    expect_error(InvalidQuantityError, cart.add, "A", -1)
    assert cart.is_empty()
'''),
    "cart:Cart.update_quantity": BProbe(
        "Changing a quantity in the cart misbehaves",
        "Setting a new quantity sometimes removes the item, keeps the old amount or accepts invalid values.",
        "Setting a quantity replaces the old one; 0 removes the item; negative quantities and items not in the cart are rejected.",
        '''from shop.cart import Cart
from shop.models import InvalidQuantityError, ShopError


def make():
    cart = Cart()
    cart.add("A", 2)
    return cart


def test_positive_quantity_replaces_old_one():
    cart = make()
    must_run(cart.update_quantity, "A", 7)
    assert cart.items() == {"A": 7}
    must_run(cart.update_quantity, "A", 1)
    assert cart.items() == {"A": 1}


def test_zero_removes_item():
    cart = make()
    must_run(cart.update_quantity, "A", 0)
    assert cart.items() == {}


def test_invalid_updates_rejected():
    cart = make()
    expect_error(InvalidQuantityError, cart.update_quantity, "A", -1)
    expect_error(ShopError, cart.update_quantity, "Z", 1)
    expect_error(ShopError, cart.update_quantity, "Z", 0)
    assert cart.items() == {"A": 2}
'''),
    "cart:Cart.line_prices": BProbe(
        "Cart pricing breaks for unknown products",
        "Pricing a cart that contains a product missing from the catalogue crashes with a confusing error instead of a clear shop error.",
        "Known products produce (unit price, quantity) lines ordered by SKU; unknown products raise a shop error.",
        '''from shop.cart import Cart
from shop.models import Product, ShopError

CATALOG = {"A": Product("A", "Alpha", 100), "B": Product("B", "Beta", 200)}


def test_lines_are_ordered_by_sku():
    cart = Cart()
    cart.add("B", 1)
    cart.add("A", 2)
    assert must_run(cart.line_prices, CATALOG) == [(100, 2), (200, 1)]


def test_unknown_product_raises_shop_error():
    cart = Cart()
    cart.add("A")
    cart.add("Z")
    expect_error(ShopError, cart.line_prices, CATALOG)
'''),
    "users:validate_email": BProbe(
        "Email validation accepts or rejects the wrong addresses",
        "Sign-ups with malformed addresses go through, while some normal addresses are refused.",
        "An address needs text before one @ and a domain containing a dot; empty strings and addresses missing either part are invalid.",
        '''from shop.users import validate_email


def test_valid_addresses():
    assert must_run(validate_email, "a@b.co") is True
    assert must_run(validate_email, "first.last@shop.example.com") is True


def test_missing_parts_are_invalid():
    assert must_run(validate_email, "") is False
    assert must_run(validate_email, "plain") is False
    assert must_run(validate_email, "@shop.com") is False
    assert must_run(validate_email, "a@shop") is False
    assert must_run(validate_email, "a@") is False
'''),
    "users:loyalty_tier": BProbe(
        "Customers land in the wrong loyalty tier",
        "Customers with exactly 5 or 20 orders are shown the wrong tier compared with the loyalty programme rules.",
        "Fewer than 5 orders is bronze, 5 to 19 is silver, 20 or more is gold.",
        '''from shop.users import loyalty_tier


def test_bronze_range():
    assert must_run(loyalty_tier, 0) == "bronze"
    assert must_run(loyalty_tier, 4) == "bronze"


def test_silver_range():
    assert must_run(loyalty_tier, 5) == "silver"
    assert must_run(loyalty_tier, 19) == "silver"


def test_gold_range():
    assert must_run(loyalty_tier, 20) == "gold"
    assert must_run(loyalty_tier, 21) == "gold"
'''),
    "users:UserRegistry.register": BProbe(
        "Registration creates wrong or duplicate accounts",
        "New accounts get unexpected ids or addresses, and the same email can sometimes register twice.",
        "Emails are stored lower-case, ids count up from 1, an already registered email (any casing) or an invalid email is rejected.",
        '''from shop.models import UserError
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
'''),
    "orders:OrderService.quote": BProbe(
        "Order totals are wrong in some situations",
        "The total at checkout differs from the expected price for some combinations of order size, loyalty tier and coupon.",
        "Total = subtotal, minus bulk discount, minus loyalty discount, minus coupon, plus 8% tax, plus shipping (free from 50.00). Empty carts and unknown coupons are rejected.",
        ORDER_FIXTURE + '''

def test_single_item_pays_tax_and_shipping():
    assert must_run(make_service().quote, 1, cart_of(A=1)) == 1579


def test_coupon_and_free_shipping():
    assert must_run(make_service().quote, 1, cart_of(A=5), "SAVE10") == 5359


def test_bulk_discount_tiers():
    assert must_run(make_service().quote, 1, cart_of(B=10)) == 3064
    assert must_run(make_service().quote, 1, cart_of(B=25)) == 6075
    assert must_run(make_service().quote, 1, cart_of(B=9)) == 2250 + 180 + 499


def test_loyalty_discounts():
    assert must_run(make_service(5).quote, 1, cart_of(A=1)) == 1547
    assert must_run(make_service(20).quote, 1, cart_of(A=1)) == 1525


def test_invalid_inputs_rejected():
    expect_error(OrderError, make_service().quote, 1, Cart())
    expect_error(InvalidCouponError, make_service().quote, 1, cart_of(A=1), "NOPE")
'''),
    "orders:OrderService.place_order": BProbe(
        "Placing an order leaves the shop in an inconsistent state",
        "After checkout the stock levels, the cart or the customer's order count are sometimes wrong, and over-selling is not always prevented.",
        "A successful order removes the ordered units from stock, empties the cart, counts towards the customer's orders and gets ids from 1000 upwards; if any item is out of stock nothing changes.",
        ORDER_FIXTURE + '''

def test_successful_order_updates_everything():
    service = make_service()
    cart = cart_of(A=2, B=3)
    order = must_run(service.place_order, 1, cart)
    assert order.order_id == 1000 and order.status == "placed" and order.items == {"A": 2, "B": 3}
    assert service.inventory.get_stock("A") == 8 and service.inventory.get_stock("B") == 37
    assert cart.is_empty() and service.users.get(1).order_count == 1


def test_ids_increase():
    service = make_service()
    first = must_run(service.place_order, 1, cart_of(B=1))
    second = must_run(service.place_order, 1, cart_of(B=1))
    assert (first.order_id, second.order_id) == (1000, 1001)


def test_ordering_exactly_the_stock_is_allowed():
    service = make_service()
    must_run(service.place_order, 1, cart_of(A=10))
    assert service.inventory.get_stock("A") == 0


def test_out_of_stock_changes_nothing():
    service = make_service()
    cart = cart_of(A=11, B=1)
    expect_error(OutOfStockError, service.place_order, 1, cart)
    assert service.inventory.get_stock("B") == 40 and not cart.is_empty()
    assert service.users.get(1).order_count == 0
'''),
    "orders:OrderService.cancel_order": BProbe(
        "Cancelling an order does not restore everything",
        "Cancelled orders do not always return their items to stock, and orders that already shipped can still be cancelled.",
        "Cancelling a placed order returns all its items to stock and marks it cancelled; cancelling twice or cancelling a shipped order is rejected.",
        ORDER_FIXTURE + '''

def test_cancel_restocks_and_marks_cancelled():
    service = make_service()
    order = service.place_order(1, cart_of(A=3, B=4))
    result = must_run(service.cancel_order, order.order_id)
    assert result.status == "cancelled"
    assert service.inventory.get_stock("A") == 10 and service.inventory.get_stock("B") == 40


def test_cannot_cancel_twice():
    service = make_service()
    order = service.place_order(1, cart_of(A=1))
    must_run(service.cancel_order, order.order_id)
    expect_error(OrderError, service.cancel_order, order.order_id)
    assert service.inventory.get_stock("A") == 10


def test_cannot_cancel_shipped_order():
    service = make_service()
    order = service.place_order(1, cart_of(A=1))
    service.ship_order(order.order_id)
    expect_error(OrderError, service.cancel_order, order.order_id)
    assert service.inventory.get_stock("A") == 9
'''),
}


def supported_slots(track: str) -> List[str]:   # noqa: F811  (extends the Track A version above)
    return [s.slot for s in A_SPECS] if track == "A" else list(B_PROBES)


def _clean_b(ctx: dict) -> dict:
    probe = B_PROBES[ctx["function_key"]]
    prompt = (
        f"# Bug report: {probe.title}\n\n## What happens\n{probe.observed}\n\n## What I expect\n{probe.expected}\n\n"
        "## Notes\nThis started recently and the shop's existing test suite did not flag it. "
        "Please find the cause and fix it so that the behaviour described above is correct."
    )
    return {"prompt_md": prompt, "test_code": probe.tests}


# ------------------------------------------------------------------------------ simulated mistakes (exercise the healer)
def fault_for(ctx: dict) -> "tuple[str | None, bool]":
    """Deterministic (fault kind, persistent?) for a slot. ~1 in 5 first attempts is flawed; a few can never be repaired."""
    if ctx.get("model") == "mock-clean":      # fault-free variant, used by unit tests
        return None, False
    h = int(hashlib.sha1(f"faults-v1:{ctx['seed']}:{ctx['slot']}".encode()).hexdigest()[:8], 16)
    if h % FAULT_PERSISTENT_MOD == 3:
        return "test_always_passes", True
    if h % 5 == 0:
        kinds = ["test_always_passes", "import_error", "bad_patch", "interface"] if ctx["track"] == "A" else ["test_always_passes", "import_error"]
        return kinds[(h // 5) % len(kinds)], False
    return None, False


FAULT_PERSISTENT_MOD = 17


def _corrupt(bundle: dict, kind: str, slot: str = "") -> dict:
    bad = dict(bundle)
    if kind == "test_always_passes":
        bad["test_code"] = "def test_placeholder():\n    assert True\n"
    elif kind == "import_error":
        bad["test_code"] = "from shop.pricing import nonexistent_helper\n\n\n" + bundle["test_code"]
    elif kind == "interface" and slot in SPEC_BY_SLOT:
        for name in SPEC_BY_SLOT[slot].new_names:
            bad["prompt_md"] = bad["prompt_md"].replace(name, "the new helper")
    elif kind == "bad_patch" and "solution_patch" in bad:
        lines = bad["solution_patch"].splitlines()
        i = next((n for n, l in enumerate(lines) if l.startswith(" ") and l.strip()), len(lines) - 1)
        lines[i] = " # context line that does not exist in the file"
        bad["solution_patch"] = "\n".join(lines) + "\n"
    return bad


def _generate(ctx: dict) -> dict:
    clean = _clean_a(ctx) if ctx["track"] == "A" else _clean_b(ctx)
    kind, _ = fault_for(ctx)
    return _corrupt(clean, kind, ctx["slot"]) if kind else clean


def mock_generate_a(ctx: dict) -> dict:
    return _generate({**ctx, "track": "A"})


def mock_generate_b(ctx: dict) -> dict:
    return _generate({**ctx, "track": "B"})


def mock_repair(ctx: dict) -> dict:
    """The 'LLM' fixes its earlier mistake, except for persistent faults (it keeps repeating them)."""
    kind, persistent = fault_for(ctx)
    clean = _clean_a(ctx) if ctx["track"] == "A" else _clean_b(ctx)
    return _corrupt(clean, kind, ctx["slot"]) if persistent else clean


# ------------------------------------------------------------------------------ simulated benchmark models
SOLVE_RATES = {   # probability that a simulated model solves a task, by difficulty
    "mock-strong": {"easy": 0.95, "medium": 0.85, "hard": 0.60},
    "mock-medium": {"easy": 0.85, "medium": 0.60, "hard": 0.35},
    "mock-weak": {"easy": 0.70, "medium": 0.40, "hard": 0.15},
}


def _unit(*parts: object) -> float:
    return int(hashlib.sha1(":".join(map(str, parts)).encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def _semantic_break(patch: str) -> str:
    """Change one added code line so the patch still applies but behaves differently."""
    import re

    lines = patch.splitlines()
    swaps = [(">=", ">"), ("<=", "<"), ("==", "!="), (" > ", " >= "), (" < ", " <= "), (" + ", " - ")]
    for i, line in enumerate(lines):
        body = line[1:].strip()
        if not line.startswith("+") or line.startswith("+++") or body.startswith(("#", '"""', "def ", "class ", "return f")):
            continue
        for old, new in swaps:
            if old in line:
                lines[i] = line.replace(old, new, 1)
                return "\n".join(lines) + "\n"
        if re.search(r"\b\d+\b", line):
            lines[i] = re.sub(r"\b(\d+)\b", lambda m: str(int(m.group(1)) + 1), line, count=1)
            return "\n".join(lines) + "\n"
    return ""


def mock_solve(ctx: dict) -> dict:
    """Simulated model: it 'solves' a task with a probability that depends on model and difficulty.
    (It reads the reference patch from the task folder, so the numbers demonstrate the harness, not real model skill.)"""
    model = ctx["model"]
    rates = SOLVE_RATES.get(model, SOLVE_RATES["mock-medium"])
    patch = (Path(ctx["task_dir"]) / "solution.patch").read_text(encoding="utf-8")
    if _unit("solve", ctx["seed"], model, ctx["task_id"]) < rates[ctx["difficulty"]]:
        return {"patch": patch}
    roll = _unit("mistake", ctx["seed"], model, ctx["task_id"])
    weak = model == "mock-weak"
    if weak and roll < 0.3:
        return {"patch": ""}
    if weak and roll < 0.6:
        lines = patch.splitlines()
        i = next((n for n, l in enumerate(lines) if l.startswith(" ") and l.strip()), len(lines) - 1)
        lines[i] = " # hallucinated context line"
        return {"patch": "\n".join(lines) + "\n"}
    broken = _semantic_break(patch)
    if broken:
        return {"patch": broken}
    lines = patch.splitlines()
    i = next((n for n, l in enumerate(lines) if l.startswith(" ") and l.strip()), len(lines) - 1)
    lines[i] = " # hallucinated context line"
    return {"patch": "\n".join(lines) + "\n"}
