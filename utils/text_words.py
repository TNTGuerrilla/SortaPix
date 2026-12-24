"""How words read from a photo are stored, and how a search is matched to them.

Both sides use the same rule, so "SALE," in a photo is found by typing sale.
"""
# Shorter ones are mostly noise.
MIN_LENGTH = 3


def _without_ends(word):
    """The word from its first to its last letter or digit. A loop rather than
    a regular expression, which gets very slow on a long run of symbols."""
    start, end = 0, len(word)
    while start < end and not word[start].isalnum():
        start += 1
    while end > start and not word[end - 1].isalnum():
        end -= 1
    return word[start:end]


def words(text):
    """The distinct words of a text: lower case, without punctuation around
    them, in alphabetical order."""
    cleaned = {_without_ends(word.replace("\u2019", "'").lower()) for word in text.split()}
    return sorted(word for word in cleaned if len(word) >= MIN_LENGTH)
