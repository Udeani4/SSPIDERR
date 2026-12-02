"""Free fallbacks for songs Shazam can't recognise: the file's own tags, then its filename.

Shazam listens to the audio. When it fails, the file often still says what it is:

1. Built-in tags (ID3 for MP3, and the equivalents for M4A/FLAC/OGG/WAV), read
   with tinytag. Nothing is sent anywhere.
2. The filename, e.g. "01. Burna Boy - Last Last (Official Video) [320kbps].mp3".

Every guess is checked against Spotify, and only accepted when the song Spotify
finds really has the same title and artist (Spotify search always returns
*something*, so "found a result" alone proves nothing).
"""
import logging
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

from tinytag import TinyTag

from . import catalog

log = logging.getLogger(__name__)

SOURCE_LABELS = {
    "shazam": "Shazam",
    "tags": "the file's tags",
    "filename": "the filename",
}

_JUNK_WORDS = (r"official|video|audio|lyrics?|visuali[sz]er|\d+\s*kbps|mp3|m4a|\bhd\b|\bhq\b|download|"
               r"explicit|clean|music\s+video|www\.|\.com|\.net|\.ng")
_JUNK_BRACKETS = re.compile(r"[(\[{][^)\]}]*(?:" + _JUNK_WORDS + r")[^)\]}]*[)\]}]", re.I)
_DOMAIN = re.compile(r"\b(?:www\.)?[\w-]+\.(?:com|net|org|ng|co|info|me|io|tv|cc|biz|xyz)(?:\.[a-z]{2})?\b", re.I)
_TRAILING_JUNK = re.compile(r"\b(?:official\s+(?:music\s+)?(?:video|audio)|lyrics?\s+video|\d+\s*kbps)\b.*$", re.I)
# "01 - ", "01. ", "1) ", "07 " - but never "50 Cent" or "21 Savage" (only zero-padded numbers before a space).
_TRACK_NUMBER = re.compile(r"^\s*\d{1,3}\s*[-._)]\s+|^\s*\d{1,3}[._)]\s*|^\s*0\d\s+")
_FEAT = re.compile(r"\s*[(\[]?\s*\b(?:feat\.?|ft\.?|featuring)\s.*$", re.I)
_SPACED_DASH = re.compile(r"\s+[-–—]\s+")


# --------------------------------------------------------------------------
# Cleaning
# --------------------------------------------------------------------------
def clean(text):
    """Strip download-site junk: '(Official Video)', '[320kbps]', 'NaijaLoaded.com', '_'..."""
    if not text:
        return ""
    text = text.replace("_", " ")
    text = _JUNK_BRACKETS.sub(" ", text)
    text = _DOMAIN.sub(" ", text)
    text = _TRAILING_JUNK.sub(" ", text)
    text = re.sub(r"[(\[{]\s*[)\]}]", " ", text)               # brackets emptied by the steps above
    text = re.sub(r"\s+", " ", text)
    return text.strip(" -–—_.|:")


def _search_title(title):
    """Title without '(feat. X)', which trips up Spotify's field search."""
    return clean(_FEAT.sub("", title or "")) or clean(title)


def _norm(text):
    """Lower-case, no accents, no brackets/feat/punctuation: for comparing names."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"[(\[{].*?[)\]}]", " ", text)
    text = _FEAT.sub("", text)
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def _close(a, b, ratio=0.85):
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    if a == b or SequenceMatcher(None, a, b).ratio() >= ratio:
        return True
    shorter, longer = sorted((a, b), key=len)
    return len(shorter) >= 4 and f" {shorter} " in f" {longer} "


def _artist_names(text):
    """'Burna Boy ft. Ed Sheeran, Wizkid' -> ['Burna Boy', 'Ed Sheeran', 'Wizkid']."""
    parts = re.split(r"\s*(?:,|&|\bx\b|\band\b|\bft\.?|\bfeat\.?|\bfeaturing\b|/|;)\s*", text or "", flags=re.I)
    return [p.strip() for p in parts if p and p.strip()]


def same_song(guess_title, guess_artist, found):
    """Does Spotify's result really match the guess (title AND main artist)?"""
    if not found or not found.get("name") or not found.get("artist"):
        return False
    if not _close(guess_title, found["name"]):
        return False
    wanted = _artist_names(guess_artist)[:1]
    have = _artist_names(found["artist"])
    return any(_close(w, h) for w in wanted for h in have)


# --------------------------------------------------------------------------
# Guesses
# --------------------------------------------------------------------------
def _split(text):
    """'Artist - Title' -> both orders, since files use either."""
    parts = _SPACED_DASH.split(text, maxsplit=1)
    if len(parts) != 2 and text.count("-") == 1:
        parts = text.split("-")
    if len(parts) != 2:
        return []
    left, right = clean(parts[0]), clean(parts[1])
    if not left or not right:
        return []
    return [(right, left), (left, right)]                    # (title, artist): "Artist - Title" first


def from_tags(path):
    """[(title, artist)] from the file's built-in tags. Never raises."""
    try:
        tag = TinyTag.get(str(path), duration=False, image=False)
    except Exception as exc:                                   # unreadable / unsupported / no tags
        log.debug("No readable tags in %s: %s", Path(path).name, exc)
        return []
    title = clean(tag.title)
    artist = clean(tag.artist or tag.albumartist)
    if title and artist:
        return [(title, artist)]
    if title:                                                  # some sites put "Artist - Title" in the title
        return _split(title)
    return []


def from_filename(filename):
    """[(title, artist)] guesses from a name like '01 Burna_Boy - Last Last [320kbps].mp3'."""
    stem = Path(filename).stem
    stem = re.sub(r"-\d+$", "", stem)                          # 'song-1' copies made by save_upload
    stem = _TRACK_NUMBER.sub("", stem.replace("_", " "))
    return _split(clean(stem))


def identify(path, filename):
    """First guess (tags, then filename) that Spotify confirms.

    Returns {"title", "artist", "uri", "source"} using Spotify's spelling, or None.
    """
    seen = set()
    for source, guesses in (("tags", from_tags(path)), ("filename", from_filename(filename))):
        for title, artist in guesses:
            key = (_norm(title), _norm(artist))
            if key in seen:
                continue
            seen.add(key)
            main_artist = (_artist_names(artist) or [None])[0]
            if not main_artist:
                continue
            try:
                found = catalog.search_track(_search_title(title), main_artist)
            except Exception as exc:                           # Spotify down: treat as not found
                log.warning("Spotify search failed while checking %s: %s", filename, exc)
                continue
            if same_song(title, artist, found):
                return {"title": found["name"], "artist": found["artist"], "uri": found.get("uri"),
                        "source": source}
    return None
