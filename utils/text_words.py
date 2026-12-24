"""How words read from a photo are stored, and how a search is matched to them.

Both sides use the same rule, so "SALE," in a photo is found by typing sale.
"""
import re

# Shorter ones are mostly noise.
MIN_LENGTH = 3
_ENDS = re.compile(r"^[\W_]+|[\W_]+$")


def words(text):
    """The distinct words of a text: lower case, without punctuation around
    them, in alphabetical order."""
    cleaned = {_ENDS.sub("", word.replace("\u2019", "'").lower()) for word in text.split()}
    return sorted(word for word in cleaned if len(word) >= MIN_LENGTH)
