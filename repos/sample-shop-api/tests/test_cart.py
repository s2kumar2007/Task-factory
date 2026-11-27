import pytest

from shop.cart import Cart
from shop.models import InvalidQuantityError, Product, ShopError


def test_add_and_total_quantity():
    cart = Cart()
    cart.add("A", 2)
    cart.add("A")
    assert cart.items() == {"A": 3} and cart.total_quantity() == 3


def test_add_rejects_zero():
    with pytest.raises(InvalidQuantityError):
        Cart().add("A", 0)


def test_remove_missing_raises():
    with pytest.raises(ShopError):
        Cart().remove("A")


def test_update_quantity_and_zero_removes():
    cart = Cart()
    cart.add("A", 2)
    cart.update_quantity("A", 5)
    assert cart.items() == {"A": 5}
    cart.update_quantity("A", 0)
    assert cart.is_empty()


def test_merge_carts():
    a, b = Cart(), Cart()
    a.add("X", 1)
    b.add("X", 2)
    b.add("Y", 1)
    a.merge(b)
    assert a.items() == {"X": 3, "Y": 1}


def test_line_prices_sorted_and_unknown():
    catalog = {"A": Product("A", "a", 100), "B": Product("B", "b", 200)}
    cart = Cart()
    cart.add("B", 1)
    cart.add("A", 2)
    assert cart.line_prices(catalog) == [(100, 2), (200, 1)]
    cart.add("Z")
    with pytest.raises(ShopError):
        cart.line_prices(catalog)
