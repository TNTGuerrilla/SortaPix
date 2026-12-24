"""The rule shared by words read from photos and words typed in a search."""
import time

import pytest

from utils.text_words import words


@pytest.mark.parametrize("text, expected", [
    ('"SALE," sale (sale)', ["sale"]),
    ("__init__ --dash-- mon-fri", ["dash", "init", "mon-fri"]),
    ("12.50 #100 a of", ["100", "12.50"]),
    ("\u00c9lodie\u2019s \u00abStra\u00dfe\u00bb", ["stra\u00dfe", "\u00e9lodie's"]),
    ("--- ... _", []),
    ("", []),
])
def test_words(text, expected):
    assert words(text) == expected


@pytest.mark.parametrize("text", ["_" * 60_000 + "x" + "_" * 60_000, "x" + "_" * 60_000 + "x", "_x" * 60_000],
                         ids=["ends", "middle", "mixed"])
def test_a_very_long_search_does_not_hold_up_the_server(text):
    started = time.perf_counter()
    words(text)
    assert time.perf_counter() - started < 1
