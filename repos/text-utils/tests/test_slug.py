import pytest

from text_utils.slug import is_valid_slug, slugify


def test_slugify_basic():
    assert slugify("Hello World") == "hello-world"


def test_slugify_punctuation_and_spaces():
    assert slugify("  Hello,   World! 123 ") == "hello-world-123"


def test_slugify_custom_separator():
    assert slugify("Hello World", separator="_") == "hello_world"


def test_slugify_empty_and_symbols():
    assert slugify("") == ""
    assert slugify("!!!") == ""


def test_slugify_empty_separator_raises():
    with pytest.raises(ValueError):
        slugify("abc", separator="")


def test_is_valid_slug_true():
    assert is_valid_slug("hello-world") is True


def test_is_valid_slug_false():
    assert is_valid_slug("Hello World") is False
    assert is_valid_slug("") is False


def test_is_valid_slug_custom_separator():
    assert is_valid_slug("hello_world", separator="_") is True
