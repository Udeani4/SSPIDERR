"""Wikipedia and Deezer lookups that replaced Last.fm (which became paid in Dec 2026). HTTP is faked."""
from urllib.parse import unquote

import pytest

from app.services import catalog, home_feed, scrapers


def page(title, description, extract, kind="standard"):
    return {"type": kind, "title": title, "description": description, "extract": extract,
            "content_urls": {"desktop": {"page": f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}"}}}


@pytest.fixture
def wiki(monkeypatch):
    """Fake Wikipedia: search results per query word, summaries per page title."""
    state = {"search": [], "pages": {}, "calls": []}

    def get_json(url, params=None, headers=None, default=None, **_k):
        state["calls"].append((url, params, headers))
        if "api.php" in url:
            return {"query": {"search": [{"title": t} for t in state["search"]]}}
        title = unquote(url.rsplit("/", 1)[-1]).replace("_", " ")
        return state["pages"].get(title, default)
    monkeypatch.setattr(catalog.http, "get_json", get_json)
    return state


def test_artist_bio_skips_same_named_pages(app, wiki):
    wiki["search"] = ["Rema", "Rema (musician)"]
    wiki["pages"] = {
        "Rema": page("Rema", "River in Italy", "The Rema is a river in northern Italy."),
        "Rema (musician)": page("Rema (musician)", "Nigerian singer (born 2000)",
                                "Divine Ikubor, known professionally as Rema, is a Nigerian singer."),
    }
    about = catalog.wikipedia_about.uncached("artist", "Rema")
    assert about["summary"].startswith("Divine Ikubor") and about["source"] == "Wikipedia"
    assert about["url"].endswith("Rema_(musician)")
    assert wiki["calls"][0][2]["User-Agent"].startswith("SSPIDERR")          # Wikimedia wants a named client


def test_song_must_mention_the_artist(app, wiki):
    wiki["search"] = ["Essence (Wizkid song)"]
    wiki["pages"] = {"Essence (Wizkid song)": page("Essence (Wizkid song)", "2020 single by Wizkid",
                                                   '"Essence" is a song by Nigerian singer Wizkid.')}
    assert catalog.wikipedia_about.uncached("song", "Essence", "Wizkid")["url"].endswith("Wizkid_song)")
    assert catalog.wikipedia_about.uncached("song", "Essence", "Burna Boy") == {}   # someone else's "Essence"


def test_disambiguation_and_wrong_kind_are_ignored(app, wiki):
    wiki["search"] = ["Thriller", "Thriller (film)"]
    wiki["pages"] = {"Thriller": page("Thriller", "Topics referred to by the same term", "Thriller may refer to:",
                                      kind="disambiguation"),
                     "Thriller (film)": page("Thriller (film)", "1983 film", "Thriller is a film about...")}
    assert catalog.wikipedia_about.uncached("album", "Thriller", "Michael Jackson") == {}


def test_wikipedia_failure_raises_so_it_is_not_cached(app, monkeypatch):
    monkeypatch.setattr(catalog.http, "get_json", lambda *a, **k: k.get("default"))
    with pytest.raises(RuntimeError):
        catalog.wikipedia_about.uncached("artist", "Wizkid")


def test_artist_description_falls_back_politely(app, monkeypatch):
    monkeypatch.setattr(catalog, "wikipedia_about", lambda kind, name, artist=None: {})
    assert catalog.artist_description.uncached("Nobody")["description"] == catalog.NO_DESCRIPTION


# --------------------------------------------------------------------- Deezer
@pytest.fixture
def deezer(monkeypatch):
    responses = {}

    def get_json(url, params=None, headers=None, default=None, **_k):
        path = url.replace(catalog.DEEZER_API, "")
        return responses.get(path, default)
    monkeypatch.setattr(catalog.http, "get_json", get_json)
    return responses


def test_deezer_artist_needs_the_same_name(app, deezer):
    deezer["/search/artist"] = {"data": [{"id": 9, "name": "Wizkid Tribute Band", "nb_fan": 3},
                                         {"id": 1, "name": "WizKid", "nb_fan": 1005598, "link": "https://dz/1"}]}
    assert catalog.deezer_artist.uncached("Wizkid") == {"id": 1, "name": "WizKid", "fans": 1005598,
                                                        "url": "https://dz/1"}


def test_similar_artists_and_top_song_come_from_deezer(app, deezer):
    deezer["/search/artist"] = {"data": [{"id": 7, "name": "Asake"}]}
    deezer["/artist/7/related"] = {"data": [{"name": "Olamide"}, {"name": "Victony"}]}
    deezer["/artist/7/top"] = {"data": [{"title": "Lonely At The Top"}]}
    assert catalog.similar_artists.uncached("Asake", 8) == ["Olamide", "Victony"]
    assert catalog.artist_top_song.uncached("Asake") == "Lonely At The Top"


def test_deezer_error_payload_raises(app, deezer):
    deezer["/search/artist"] = {"error": {"type": "Exception", "message": "Quota limit exceeded"}}
    with pytest.raises(RuntimeError):
        catalog.deezer_artist.uncached("Wizkid")


# --------------------------------------------------------------------- home page top 10
def test_top_10_comes_from_billboard_global_200(app, monkeypatch):
    seen = {}

    def chart(endpoint, chart_date=None, limit=10):
        seen["endpoint"] = endpoint
        return [{"song": "Golden", "artist": "HUNTR/X, EJAE", "main_artist": "HUNTR/X"}], "songs"
    monkeypatch.setattr(scrapers, "billboard_chart", chart)
    monkeypatch.setattr(home_feed, "_global_track", lambda item: item)
    tracks = home_feed.global_top_tracks(10)
    assert seen["endpoint"] == "billboard-global-200"
    assert tracks == [{"name": "Golden", "artist": "HUNTR/X, EJAE", "main_artist": "HUNTR/X",
                       "source": "Billboard Global 200"}]


def test_top_10_falls_back_to_deezer(app, monkeypatch):
    def down(*_a, **_k):
        raise RuntimeError("Billboard blocked us")
    monkeypatch.setattr(scrapers, "billboard_chart", down)
    monkeypatch.setattr(catalog, "deezer_top_songs", lambda limit=10: [{"song_name": "Anoti", "artist_name": "Wizkid"}])
    monkeypatch.setattr(home_feed, "_global_track", lambda item: item)
    assert home_feed.global_top_tracks(10) == [{"name": "Anoti", "artist": "Wizkid", "source": "Deezer"}]
