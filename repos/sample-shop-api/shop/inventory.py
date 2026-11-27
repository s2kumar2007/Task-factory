"""Stock management."""
from typing import Dict, List, Optional

from shop.models import InvalidQuantityError, OutOfStockError


class Inventory:
    """Tracks the number of units in stock per SKU."""

    def __init__(self, initial: Optional[Dict[str, int]] = None) -> None:
        self._stock: Dict[str, int] = dict(initial or {})

    def add_stock(self, sku: str, quantity: int) -> None:
        """Add units of a SKU. Quantity must be positive."""
        if quantity <= 0:
            raise InvalidQuantityError("quantity must be positive")
        self._stock[sku] = self._stock.get(sku, 0) + quantity

    def get_stock(self, sku: str) -> int:
        """Return units in stock (0 for unknown SKUs)."""
        return self._stock.get(sku, 0)

    def is_available(self, sku: str, quantity: int) -> bool:
        """True if at least `quantity` units are in stock."""
        return self.get_stock(sku) >= quantity

    def remove_stock(self, sku: str, quantity: int) -> None:
        """Remove units. Raises OutOfStockError if there are not enough."""
        if quantity <= 0:
            raise InvalidQuantityError("quantity must be positive")
        if not self.is_available(sku, quantity):
            raise OutOfStockError(f"insufficient stock for {sku}")
        self._stock[sku] -= quantity

    def low_stock(self, threshold: int = 5) -> List[str]:
        """SKUs with stock at or below the threshold, sorted by SKU."""
        return sorted(sku for sku, qty in self._stock.items() if qty <= threshold)

    def total_units(self) -> int:
        """Total number of units across all SKUs."""
        return sum(self._stock.values())
