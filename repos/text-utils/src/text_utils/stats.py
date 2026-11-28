"""Simple text statistics helpers."""
from __future__ import annotations

from collections import Counter
from typing import Dict

from text_utils.slug import slugify


def word_counts(text: str) -> Dict[str, int]:
    """Count lowercase alphanumeric words in `text`."""
    normalized = slugify(text, separator=" ")
    if not normalized:
        return {}
    return dict(Counter(normalized.split()))


def reading_time_minutes(text: str, wpm: int = 200) -> int:
    """Estimated whole-minute reading time (at least 1 minute for non-empty text)."""
    if wpm <= 0:
        raise ValueError("wpm must be positive")
    words = text.split()
    if not words:
        return 0
    return max(1, (len(words) + wpm - 1) // wpm)
