"""Loose comparison of song, album and artist names coming from different services.

"Calm Down (with Selena Gomez)" and "calm down", or "Beyoncé" and "Beyonce",
should count as the same name; "Calm Down" and "Essence" should not.
"""
import re
import unicodedata
from difflib import SequenceMatcher

FEAT = re.compile(r"\s*[(\[]?\s*\b(?:feat\.?|ft\.?|featuring)\s.*$", re.I)


def norm(text):
    """Lower-case, no accents, no brackets/feat/punctuation."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"[(\[{].*?[)\]}]", " ", text)
    text = FEAT.sub("", text)
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def close(a, b, ratio=0.85):
    """Same name, allowing small spelling differences or one name containing the other."""
    a, b = norm(a), norm(b)
    if not a or not b:
        return False
    if a == b or SequenceMatcher(None, a, b).ratio() >= ratio:
        return True
    shorter, longer = sorted((a, b), key=len)
    return len(shorter) >= 4 and f" {shorter} " in f" {longer} "


def same(a, b, ratio=0.9):
    """Strict version of close() for identifying a person or a page: no "contains" rule,
    so "Wizkid Tribute Band" is not "Wizkid"."""
    a, b = norm(a), norm(b)
    return bool(a and b) and (a == b or SequenceMatcher(None, a, b).ratio() >= ratio)


def mentions(text, name):
    """Does `text` mention `name` as whole words (accents and punctuation ignored)?"""
    name = norm(name)
    return bool(name) and f" {name} " in f" {norm(text)} "
