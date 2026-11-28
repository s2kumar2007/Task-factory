"""Line wrapping and indentation helpers."""
from __future__ import annotations

from typing import List


def wrap_words(text: str, width: int = 40) -> List[str]:
    """Greedy word-wrap `text` into lines of at most `width` characters."""
    if width <= 0:
        raise ValueError("width must be positive")
    words = text.split()
    if not words:
        return []
    lines: List[str] = []
    current = words[0]
    for word in words[1:]:
        if len(current) + 1 + len(word) <= width:
            current = f"{current} {word}"
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def indent_lines(text: str, spaces: int = 4) -> str:
    """Indent every non-empty line in `text` by `spaces` spaces."""
    if spaces < 0:
        raise ValueError("spaces must be non-negative")
    pad = " " * spaces
    return "\n".join(f"{pad}{line}" if line else "" for line in text.splitlines())
