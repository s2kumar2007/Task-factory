import pytest

from text_utils.wrap import indent_lines, wrap_words


def test_wrap_words_basic():
    assert wrap_words("one two three four", width=9) == ["one two", "three", "four"]


def test_wrap_words_empty():
    assert wrap_words("   ") == []


def test_wrap_words_long_word():
    assert wrap_words("supercalifragilistic", width=5) == ["supercalifragilistic"]


def test_wrap_words_invalid_width():
    with pytest.raises(ValueError):
        wrap_words("abc", width=0)


def test_indent_lines_basic():
    assert indent_lines("a\nb", spaces=2) == "  a\n  b"


def test_indent_lines_preserves_blank():
    assert indent_lines("a\n\nb", spaces=2) == "  a\n\n  b"


def test_indent_lines_negative_spaces():
    with pytest.raises(ValueError):
        indent_lines("a", spaces=-1)
