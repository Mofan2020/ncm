"""Metadata writing, Apple Music import and the one-click bridge path."""
from __future__ import annotations

import http.server
import pathlib
import struct
import threading
from types import SimpleNamespace

import pytest

from src.core import apple_music, tagwriter
from src.core.downloader import SongDownloader
from src.core.localmusic import read_metadata
from tests.audio_fixtures import build_flac, build_mp3

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64
META = {
    "title": "夜曲", "artist": "周杰伦", "album": "十一月的萧邦",
    "album_artist": "周杰伦", "track": 1, "track_total": 12,
    "disc": 1, "date": "2005-11-01", "genre": "流行",
    "lyrics": "[00:01.00]hello\n[00:02.00]world",
}


def _atom(atom_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload) + 8) + atom_type + payload


def build_m4a(path: pathlib.Path) -> bytes:
    ftyp = _atom(b"ftyp", b"M4A \x00\x00\x00\x00isomM4A ")
    audio = b"audio-data-12345"

    def make_moov(offset: int) -> bytes:
        stco = _atom(b"stco", b"\x00" * 4 + (1).to_bytes(4, "big") + offset.to_bytes(4, "big"))
        return _atom(b"moov", _atom(b"trak", _atom(b"mdia", _atom(b"minf", _atom(b"stbl", stco)))))

    placeholder = make_moov(0)
    mdat_start = len(ftyp) + len(placeholder) + 8
    moov = make_moov(mdat_start)
    assert len(moov) == len(placeholder)
    path.write_bytes(ftyp + moov + _atom(b"mdat", audio))
    return audio


# ------------------------------------------------------------------ tagwriter
def test_mp3_tags_cover_lyrics_and_audio_preserved(tmp_path):
    path = build_mp3(tmp_path / "song.mp3", with_tag=False)
    original = path.read_bytes()
    tagwriter.write_metadata(path, META, cover=(JPEG, "image/jpeg"))
    parsed = read_metadata(path, lyrics=True, cover=True)
    assert parsed["title"] == "夜曲"
    assert parsed["artist"] == "周杰伦"
    assert parsed["album"] == "十一月的萧邦"
    assert parsed["lyrics"].startswith("[00:01.00]hello")
    assert parsed["cover"] == JPEG
    assert parsed["cover_mime"] == "image/jpeg"
    # The MPEG frames follow the ID3v2 tag untouched.
    assert path.read_bytes().endswith(original)


def test_flac_tags_replace_comments_and_keep_audio(tmp_path):
    path = build_flac(tmp_path / "song.flac")
    tail = b"\xff\xf8audio-frame-data"
    with open(path, "ab") as handle:
        handle.write(tail)
    tagwriter.write_metadata(path, META, cover=(JPEG, "image/jpeg"))
    parsed = read_metadata(path, lyrics=True, cover=True)
    assert parsed["title"] == "夜曲"
    assert parsed["artist"] == "周杰伦"
    assert parsed["album"] == "十一月的萧邦"
    assert parsed["cover"] == JPEG
    assert path.read_bytes().startswith(b"fLaC")
    assert path.read_bytes().endswith(tail)
    # Writing again must replace the old blocks instead of stacking them.
    tagwriter.write_metadata(path, {"title": "第二版", "artist": "A", "album": "B"})
    again = read_metadata(path, lyrics=True, cover=True)
    assert again["title"] == "第二版"
    assert "cover" not in again


def test_m4a_tags_cover_and_stco_offsets(tmp_path):
    path = tmp_path / "song.m4a"
    audio = build_m4a(path)
    tagwriter.write_metadata(path, META, cover=(JPEG, "image/jpeg"))
    parsed = read_metadata(path, lyrics=True, cover=True)
    assert parsed["title"] == "夜曲"
    assert parsed["artist"] == "周杰伦"
    assert parsed["album"] == "十一月的萧邦"
    assert parsed["cover"] == JPEG
    data = path.read_bytes()
    audio_offset = data.find(audio)
    assert audio_offset > 0
    stco = data.find(b"stco")
    assert int.from_bytes(data[stco + 12:stco + 16], "big") == audio_offset
    assert data.endswith(audio)


def test_unsupported_and_invalid_files_raise(tmp_path):
    fake = tmp_path / "fake.mp3"
    fake.write_bytes(b"\x00" * 64)
    with pytest.raises(tagwriter.UnsupportedFormat):
        tagwriter.write_metadata(fake, META)
    aac = tmp_path / "song.aac"
    aac.write_bytes(b"fake")
    with pytest.raises(tagwriter.UnsupportedFormat):
        tagwriter.write_metadata(aac, META)
    no_ftyp = tmp_path / "no.m4a"
    no_ftyp.write_bytes(_atom(b"moov", b""))
    with pytest.raises(tagwriter.UnsupportedFormat):
        tagwriter.write_metadata(no_ftyp, META)


# ---------------------------------------------------------------- Apple Music
def test_available_requires_macos(monkeypatch):
    monkeypatch.setattr(apple_music.platform, "system", lambda: "Windows")
    assert apple_music.available() is False
    monkeypatch.setattr(apple_music.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(apple_music.shutil, "which", lambda name: "/usr/bin/osascript")
    assert apple_music.available() is True


def test_import_mp3_calls_osascript(tmp_path, monkeypatch):
    path = build_mp3(tmp_path / "song.mp3", with_tag=False)
    calls = []

    def fake_run(command, timeout):
        calls.append((command, timeout))
        return SimpleNamespace(returncode=0, stdout="1\n", stderr="")

    monkeypatch.setattr(apple_music, "available", lambda: True)
    monkeypatch.setattr(apple_music, "_run", fake_run)
    result = apple_music.AppleMusicImporter().import_file(path)
    assert result["success"] is True
    assert result["added"] == 1
    assert result["converted"] is False
    assert calls and calls[0][0][0].endswith("osascript")
    assert str(path) in calls[0][0]


def test_import_permission_error_is_classified(tmp_path, monkeypatch):
    path = build_mp3(tmp_path / "song.mp3", with_tag=False)
    monkeypatch.setattr(apple_music, "available", lambda: True)
    monkeypatch.setattr(apple_music, "_run", lambda command, timeout: SimpleNamespace(
        returncode=1, stdout="", stderr="execution error: Not authorized to send Apple events (-1743)"))
    result = apple_music.AppleMusicImporter().import_file(path)
    assert result["success"] is False
    assert result["error_key"] == "apple_music.error_permission"


def test_import_converts_flac_to_alac_and_removes_temp(tmp_path, monkeypatch):
    path = build_flac(tmp_path / "song.flac")
    tagwriter.write_metadata(path, META, cover=(JPEG, "image/jpeg"))
    calls = []

    def fake_run(command, timeout):
        calls.append(command)
        if command[0].endswith("afconvert"):
            output = pathlib.Path(command[-1])
            build_m4a(output)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="1\n", stderr="")

    monkeypatch.setattr(apple_music, "available", lambda: True)
    monkeypatch.setattr(apple_music, "_run", fake_run)
    monkeypatch.setattr(apple_music.shutil, "which", lambda name: f"/usr/bin/{name}")
    result = apple_music.AppleMusicImporter().import_file(path, META, cover=(JPEG, "image/jpeg"))
    assert result["success"] is True
    assert result["converted"] is True
    assert len(calls) == 2
    converted_path = pathlib.Path(calls[0][-1])
    assert not converted_path.exists()            # temp copy cleaned up
    assert str(converted_path) in calls[1]
    assert path.exists()                           # original FLAC untouched


# --------------------------------------------------- downloader metadata path
class _CoverServer:
    def __init__(self, body: bytes):
        payload = body

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib naming
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_port}/cover.jpg"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class _DownloadAPI:
    def __init__(self, audio_url: str):
        self.audio_url = audio_url

    def get_song_url_info(self, song_id, quality="standard"):
        return {"url": self.audio_url, "level": quality, "br": 320000, "size": 0,
                "type": "mp3", "code": 200, "requested_level": "jymaster"}

    def get_lyrics(self, song_id):
        return {"lyric": "[00:01.00]hello", "translation": "", "code": 200}


def test_downloader_embeds_album_cover_artist_metadata(tmp_path):
    audio_path = build_mp3(tmp_path / "source.mp3", with_tag=False)
    audio_bytes = audio_path.read_bytes()
    # Serve the same MP3 the downloader will fetch.
    class AudioHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", str(len(audio_bytes)))
            self.end_headers()
            self.wfile.write(audio_bytes)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), AudioHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with _CoverServer(JPEG) as covers:
            api = _DownloadAPI(f"http://127.0.0.1:{server.server_port}/song.mp3")
            song = {
                "id": 1363948882, "name": "夜曲", "ar": [{"name": "周杰伦"}],
                "al": {"name": "十一月的萧邦", "picUrl": covers.url, "publishTime": 1130774400000},
                "no": 1, "cd": 1,
            }
            downloader = SongDownloader(download_dir=str(tmp_path / "out"), quality="best",
                                        overwrite=True, max_concurrent=1, download_lyrics=True,
                                        embed_metadata=True)
            stats = downloader.batch_download([song], api)
    finally:
        server.shutdown()
        server.server_close()

    assert stats.success == 1
    task = downloader.get_tasks()[0]
    assert task.metadata_status == "saved"
    assert task.requested_quality == "best"
    out = pathlib.Path(task.filepath)
    parsed = read_metadata(out, lyrics=True, cover=True)
    assert parsed["title"] == "夜曲"
    assert parsed["artist"] == "周杰伦"
    assert parsed["album"] == "十一月的萧邦"
    assert parsed["cover"] == JPEG
    assert parsed["lyrics"].startswith("[00:01.00]")


# -------------------------------------------------------------- bridge method
def test_bridge_one_click_queues_downloads_imports_and_reports(bridge, tmp_path, monkeypatch):
    from src.core import apple_music as apple_module
    from src.gui import bridge as bridge_module

    bridge.settings.download.download_dir = str(tmp_path)
    monkeypatch.setattr(apple_module, "available", lambda: True)
    events = []
    monkeypatch.setattr(bridge, "_call_js", lambda fn, payload: events.append((fn, payload)))

    def fake_download(self, task, api):
        path = pathlib.Path(self.download_dir) / "A - One.mp3"
        build_mp3(path, title="One", artist="A", album="Album")
        task.filepath = str(path)
        task.level = "exhigh"
        task.lyrics_text = "[00:01.00]hello"
        task.metadata_status = "saved"
        return True

    seen = {}

    def fake_import(self, path, metadata=None, cover=None):
        seen["path"] = path
        seen["metadata"] = dict(metadata or {})
        return {"success": True, "added": 1, "converted": False}

    monkeypatch.setattr(bridge_module.SongDownloader, "download_single", fake_download)
    monkeypatch.setattr(apple_module.AppleMusicImporter, "import_file", fake_import)
    result = bridge.download_song_to_apple_music({"id": "1", "name": "One", "source": "online"})
    assert result["success"] is True and result["queued"] is True
    bridge._download_thread.join(timeout=5)
    assert not bridge._download_thread.is_alive()
    names = [name for name, _ in events]
    assert "onAppleMusicImportStatus" in names
    assert names[-1] == "onAppleMusicImportResult"
    final = events[-1][1]
    assert final["success"] is True
    assert final["quality"] == "best"
    assert final["level"] == "exhigh"
    assert final["metadata_status"] == "saved"
    assert seen["metadata"]["album"] == "Album"
    assert seen["metadata"]["artist"] == "A"


def test_bridge_one_click_rejects_unsupported_platform(bridge, monkeypatch):
    from src.core import apple_music as apple_module
    monkeypatch.setattr(apple_module, "available", lambda: False)
    result = bridge.download_song_to_apple_music({"id": 1, "name": "One"})
    assert result["success"] is False
    assert result["error_key"] == "apple_music.error_unsupported"


def test_best_quality_order_and_encode_type():
    from src.core.api import BEST_QUALITY_ORDER, quality_fallbacks
    from src.core.crypto import encode_type_for_level

    assert quality_fallbacks("best") == list(BEST_QUALITY_ORDER)
    assert BEST_QUALITY_ORDER[0] == "jymaster"
    assert encode_type_for_level("jymaster") == "flac"
