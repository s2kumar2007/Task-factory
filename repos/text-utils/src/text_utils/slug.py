"""Slugification and identifier normalization helpers."""
from __future__ import annotations

import re


def slugify(text: str, separator: str = "-") -> str:
    """Convert `text` into a lowercase ASCII slug joined by `separator`."""
    if not separator:
        raise ValueError("separator must not be empty")
    cleaned = re.sub(r"[^a-zA-Z0-9]+", " ", text).strip().lower()
    if not cleaned:
        return ""
    return separator.join(cleaned.split())


def is_valid_slug(text: str, separator: str = "-") -> bool:
    """Return True if `text` is already a normalized non-empty slug."""
    if not text or not separator:
        return False
    return text == slugify(text, separator=separator)
