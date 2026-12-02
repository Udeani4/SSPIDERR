"""Fallback identification from a file's tags and name, when Shazam fails (Spotify faked)."""
import pytest

from app.extensions import db
from app.models import UploadJob
from app.services import catalog, file_hints, uploads
from tests.conftest import make_user
from tests.test_uploads import FakeShazam, storage


@pytest.fixture(autouse=True)
def fake_shazam(monkeypatch):
    """Shazam recognises files whose name starts with 'hit' and nothing else (never the real service)."""
    import shazamio
    monkeypatch.setattr(shazamio, "Shazam", FakeShazam)


def _synchsafe(n):
    return bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])


def tagged_mp3(title=None, artist=None):
    """A tiny real MP3: an ID3v2.4 tag (UTF-8 TIT2/TPE1 frames) followed by MPEG frame headers."""
    frames = b""
    for frame_id, text in (("TIT2", title), ("TPE1", artist)):
        if text:
            data = b"\x03" + text.encode("utf-8")
            frames += frame_id.encode() + _synchsafe(len(data)) + b"\x00\x00" + data
    return b"ID3\x04\x00\x00" + _synchsafe(len(frames)) + frames + (b"\xff\xfb\x90\x00" + b"\x00" * 413) * 3


SPOTIFY = {
    ("last last", "burna boy"): {"name": "Last Last", "artist": "Burna Boy", "uri": "spotify:track:lastlast"},
    ("calm down", "rema"): {"name": "Calm Down (with Selena Gomez)", "artist": "Rema ft. Selena Gomez",
                            "uri": "spotify:track:calmdown"},
    ("in da club", "50 cent"): {"name": "In Da Club", "artist": "50 Cent", "uri": "spotify:track:club"},
}


@pytest.fixture
def fake_search(monkeypatch):
    """Spotify search that, like the real one, returns *something* for any query."""
    calls = []

    def search(title, artist=None):
        calls.append((title, artist))
        return SPOTIFY.get((title.lower(), (artist or "").lower()),
                           {"name": "Some Other Song", "artist": "Someone Else", "uri": "spotify:track:wrong"})
    monkeypatch.setattr(catalog, "search_track", search)
    return calls


# --------------------------------------------------------------------- reading guesses
@pytest.mark.parametrize("name, expected", [
    ("01. Burna Boy - Last Last (Official Video) [320kbps].mp3", ("Last Last", "Burna Boy")),
    ("burna_boy-last_last.mp3", ("last last", "burna boy")),
    ("Rema_-_Calm_Down_NaijaLoaded.com.mp3", ("Calm Down", "Rema")),
    ("50 Cent - In Da Club.mp3", ("In Da Club", "50 Cent")),          # not mistaken for a track number
    ("Asake - Lonely At The Top [Lyrics Video].m4a", ("Lonely At The Top", "Asake")),
    ("Jay-Z - Empire State Of Mind.mp3", ("Empire State Of Mind", "Jay-Z")),
])
def test_filename_guesses_artist_and_title(name, expected):
    assert file_hints.from_filename(name)[0] == expected


@pytest.mark.parametrize("name", ["track07.mp3", "noise.mp3", "AUD-20240101-WA0003.mp3", "song-1.mp3"])
def test_filename_without_artist_gives_no_guess(name):
    assert file_hints.from_filename(name) == []


def test_reads_and_cleans_real_tags(tmp_path):
    (tmp_path / "a.mp3").write_bytes(tagged_mp3("Last Last (Official Video) - NaijaLoaded.com", "Burna Boy"))
    (tmp_path / "b.mp3").write_bytes(tagged_mp3("Asake - Lonely At The Top"))       # artist inside the title
    (tmp_path / "c.mp3").write_bytes(b"ID3fake-mp3")                                 # broken file
    assert file_hints.from_tags(tmp_path / "a.mp3") == [("Last Last", "Burna Boy")]
    assert file_hints.from_tags(tmp_path / "b.mp3")[0] == ("Lonely At The Top", "Asake")
    assert file_hints.from_tags(tmp_path / "c.mp3") == []


# --------------------------------------------------------------------- Spotify confirmation
def test_same_song_needs_matching_title_and_artist():
    found = {"name": "Calm Down (with Selena Gomez)", "artist": "Rema ft. Selena Gomez"}
    assert file_hints.same_song("Calm Down", "Rema", found)
    assert file_hints.same_song("calm down", "rema & selena gomez", found)
    assert not file_hints.same_song("Calm Down", "Wizkid", found)                  # wrong artist
    assert not file_hints.same_song("Essence", "Rema", found)                      # wrong title
    assert not file_hints.same_song("Calm Down", "Rema", None)


def test_identify_prefers_tags_and_uses_spotify_spelling(tmp_path, fake_search):
    path = tmp_path / "x.mp3"
    path.write_bytes(tagged_mp3("Calm Down", "Rema"))
    result = file_hints.identify(path, "Burna Boy - Last Last.mp3")
    assert result == {"title": "Calm Down (with Selena Gomez)", "artist": "Rema ft. Selena Gomez",
                      "uri": "spotify:track:calmdown", "source": "tags"}


def test_identify_falls_back_to_filename(tmp_path, fake_search):
    path = tmp_path / "x.mp3"
    path.write_bytes(b"ID3fake-mp3")
    result = file_hints.identify(path, "01 - Burna_Boy - Last Last [320kbps].mp3")
    assert result["source"] == "filename" and result["uri"] == "spotify:track:lastlast"


def test_identify_rejects_a_spotify_result_that_does_not_match(tmp_path, fake_search):
    path = tmp_path / "x.mp3"
    path.write_bytes(b"ID3fake-mp3")
    assert file_hints.identify(path, "Unknown Artist - Mystery Song.mp3") is None   # Spotify's guess is ignored
    calls_before = len(fake_search)
    assert file_hints.identify(path, "track07.mp3") is None
    assert len(fake_search) == calls_before                                         # nothing to search for


def test_identify_survives_spotify_errors(tmp_path, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("Spotify is down")
    monkeypatch.setattr(catalog, "search_track", broken)
    path = tmp_path / "x.mp3"
    path.write_bytes(b"ID3fake-mp3")
    assert file_hints.identify(path, "Burna Boy - Last Last.mp3") is None


# --------------------------------------------------------------------- whole upload job
def test_job_uses_tags_and_filename_when_shazam_fails(app, fake_sp, fake_search):
    fake_sp._tracks["p1"] = []
    user = make_user()
    uploads.save_upload(user.id, storage("hit-a.mp3"))                                 # Shazam knows it
    uploads.save_upload(user.id, storage("voice note.mp3", tagged_mp3("Calm Down", "Rema")))
    uploads.save_upload(user.id, storage("50 Cent - In Da Club.mp3"))
    uploads.save_upload(user.id, storage("track07.mp3"))                               # nothing to go on
    job, _ = uploads.create_job(user, "p1")

    uploads.process_job(app, job.id)

    db.session.expire_all()
    job = db.session.get(UploadJob, job.id)
    by_file = {i.filename: i for i in job.items}
    assert by_file["hit-a.mp3"].match_source == "shazam"
    assert by_file["voice_note.mp3"].match_source == "tags" and by_file["voice_note.mp3"].added
    assert by_file["50_Cent_-_In_Da_Club.mp3"].match_source == "filename"
    assert by_file["50_Cent_-_In_Da_Club.mp3"].title == "In Da Club"
    assert by_file["track07.mp3"].recognized is False and by_file["track07.mp3"].match_source is None

    added = [uri for _pid, batch in fake_sp.added for uri in batch]
    assert "spotify:track:calmdown" in added and "spotify:track:club" in added
    status = uploads.job_status(job)
    assert status["counts"]["recognized"] == 3 and status["counts"]["not_recognized"] == 1
    assert {i["filename"]: i["match_source"] for i in status["items"]}["voice_note.mp3"] == "tags"
