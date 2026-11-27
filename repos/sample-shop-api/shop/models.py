"""Core data types and exceptions for the shop API."""
from dataclasses import dataclass
from typing import Dict


class ShopError(Exception):
    """Base class for all shop errors."""


class OutOfStockError(ShopError):
    """Raised when there is not enough stock for a request."""


class InvalidQuantityError(ShopError):
    """Raised when a quantity is zero or negative."""


class InvalidCouponError(ShopError):
    """Raised for unknown coupons or invalid discount percentages."""


class UserError(ShopError):
    """Raised for invalid or unknown users."""


class OrderError(ShopError):
    """Raised for invalid order operations."""


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    price_cents: int
    category: str = "general"


@dataclass
class User:
    user_id: int
    email: str
    name: str
    order_count: int = 0


@dataclass
class Order:
    order_id: int
    user_id: int
    items: Dict[str, int]
    total_cents: int
    status: str = "placed"
