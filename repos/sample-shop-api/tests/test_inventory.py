import pytest

from shop.inventory import Inventory
from shop.models import InvalidQuantityError, OutOfStockError


def test_unknown_sku_has_zero_stock():
    assert Inventory().get_stock("X") == 0


def test_add_stock_accumulates():
    inv = Inventory({"A": 2})
    inv.add_stock("A", 3)
    assert inv.get_stock("A") == 5


def test_add_stock_rejects_non_positive():
    with pytest.raises(InvalidQuantityError):
        Inventory().add_stock("A", 0)


def test_remove_stock_reduces_units():
    inv = Inventory({"A": 5})
    inv.remove_stock("A", 2)
    assert inv.get_stock("A") == 3


def test_remove_stock_out_of_stock():
    with pytest.raises(OutOfStockError):
        Inventory({"A": 1}).remove_stock("A", 2)


def test_is_available():
    inv = Inventory({"A": 3})
    assert inv.is_available("A", 3) and not inv.is_available("A", 4)


def test_low_stock_sorted():
    inv = Inventory({"B": 1, "A": 5, "C": 50})
    assert inv.low_stock() == ["A", "B"]


def test_total_units():
    assert Inventory({"A": 2, "B": 3}).total_units() == 5
