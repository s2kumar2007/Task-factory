import pytest

from text_utils.stats import reading_time_minutes, word_counts


def test_word_counts_basic():
    assert word_counts("Hello hello world!") == {"hello": 2, "world": 1}


def test_word_counts_empty():
    assert word_counts("") == {}


def test_word_counts_punctuation():
    assert word_counts("a, b. a!") == {"a": 2, "b": 1}


def test_reading_time_empty():
    assert reading_time_minutes("") == 0


def test_reading_time_short_text():
    assert reading_time_minutes("hello world") == 1


def test_reading_time_exact_multiple():
    text = " ".join(["word"] * 400)
    assert reading_time_minutes(text, wpm=200) == 2


def test_reading_time_invalid_wpm():
    with pytest.raises(ValueError):
        reading_time_minutes("hi", wpm=0)
