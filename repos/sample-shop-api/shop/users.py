"""User registration and loyalty tiers."""
from typing import Dict

from shop.models import User, UserError


def validate_email(email: str) -> bool:
    """Very small email check: something@domain.tld."""
    if not email or "@" not in email:
        return False
    local, _, domain = email.partition("@")
    if not local or "." not in domain:
        return False
    return True


def loyalty_tier(order_count: int) -> str:
    """bronze (<5 orders), silver (5-19), gold (20+)."""
    if order_count >= 20:
        return "gold"
    if order_count >= 5:
        return "silver"
    return "bronze"


class UserRegistry:
    def __init__(self) -> None:
        self._users: Dict[int, User] = {}
        self._next_id = 1

    def register(self, email: str, name: str) -> User:
        """Create a user. Emails are stored lower-case and must be unique."""
        if not validate_email(email):
            raise UserError(f"invalid email: {email}")
        normalized = email.lower()
        if any(user.email == normalized for user in self._users.values()):
            raise UserError(f"email already registered: {normalized}")
        user = User(self._next_id, normalized, name)
        self._users[user.user_id] = user
        self._next_id += 1
        return user

    def get(self, user_id: int) -> User:
        user = self._users.get(user_id)
        if user is None:
            raise UserError(f"unknown user: {user_id}")
        return user

    def record_order(self, user_id: int) -> None:
        self.get(user_id).order_count += 1

    def tier_for(self, user_id: int) -> str:
        return loyalty_tier(self.get(user_id).order_count)
