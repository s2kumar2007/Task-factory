"""Shopping cart."""
from typing import Dict, List, Tuple

from shop.models import InvalidQuantityError, Product, ShopError


class Cart:
    """A mapping of SKU to quantity."""

    def __init__(self) -> None:
        self._items: Dict[str, int] = {}

    def add(self, sku: str, quantity: int = 1) -> None:
        """Add units of a SKU. Quantity must be positive."""
        if quantity <= 0:
            raise InvalidQuantityError("quantity must be positive")
        self._items[sku] = self._items.get(sku, 0) + quantity

    def remove(self, sku: str) -> None:
        """Remove a SKU entirely. Raises ShopError if it is not in the cart."""
        if sku not in self._items:
            raise ShopError(f"{sku} is not in the cart")
        del self._items[sku]

    def update_quantity(self, sku: str, quantity: int) -> None:
        """Set the quantity of a SKU already in the cart. Zero removes it."""
        if quantity < 0:
            raise InvalidQuantityError("quantity cannot be negative")
        if sku not in self._items:
            raise ShopError(f"{sku} is not in the cart")
        if quantity == 0:
            del self._items[sku]
        else:
            self._items[sku] = quantity

    def items(self) -> Dict[str, int]:
        """A copy of the SKU -> quantity mapping."""
        return dict(self._items)

    def total_quantity(self) -> int:
        return sum(self._items.values())

    def is_empty(self) -> bool:
        return not self._items

    def clear(self) -> None:
        self._items.clear()

    def merge(self, other: "Cart") -> None:
        """Add all items of another cart into this one."""
        for sku, quantity in other.items().items():
            self.add(sku, quantity)

    def line_prices(self, catalog: Dict[str, Product]) -> List[Tuple[int, int]]:
        """(unit price, quantity) per line, ordered by SKU."""
        lines = []
        for sku, quantity in sorted(self._items.items()):
            product = catalog.get(sku)
            if product is None:
                raise ShopError(f"unknown product: {sku}")
            lines.append((product.price_cents, quantity))
        return lines
