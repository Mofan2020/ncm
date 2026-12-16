"""Bangumi 资源流的代理测试。

资源站大多只把文件发给带着自己 Referer 的请求，网页里的 video 元素
没法设 Referer，所以走本地媒体代理转发。Range 也要转发。
"""
from __future__ import annotations

import http.server
import stat
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.core import ech  # noqa: E402
from src.core.mediaserver import get_media_server  # noqa: E402

BODY = bytes(range(256)) * 16  # 4096 deterministic bytes


class FakeSite(http.server.BaseHTTPRequestHandler):
    """Stands in for a resource site: records the headers it was asked with."""

    seen: list[dict[str, str]] = []
    body = BODY

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass

    def do_GET(self):  # noqa: N802 - stdlib signature
        FakeSite.seen.append({k.lower(): v for k, v in self.headers.items()})
        range_header = self.headers.get("Range")
        payload = self.body
        if range_header and range_header.startswith("bytes="):
            start, _, end = range_header[6:].partition("-")
            first = int(start or 0)
            last = int(end) if end else len(payload) - 1
            chunk = payload[first:last + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {first}-{last}/{len(payload)}")
        else:
            chunk = payload
            self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(chunk)))
        self.end_headers()
        self.wfile.write(chunk)


@pytest.fixture()
def site():
    FakeSite.seen = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeSite)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/ep1.mp4"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture()
def media(isolated_home, site):
    server = get_media_server()
    server.configure(api_provider=lambda: None)
    server.set_allowed_roots([isolated_home / "Music"])
    server.start()
    try:
        yield server, site
    finally:
        server.stop()


def fetch(url, headers=None, method="GET"):
    request = urllib.request.Request(url, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()


def media_url(server, target):
    from urllib.parse import quote

    return f"{server.base_url}/bgm-media?u={quote(target, safe='')}"


def test_the_stream_is_served(media):
    server, site = media
    status, headers, body = fetch(media_url(server, site))
    assert status == 200
    assert body == BODY
    assert headers.get("Content-Type") == "video/mp4"


def test_the_referer_points_at_the_site_itself(media):
    """资源站只把文件发给带着自己 Referer 的请求。"""
    server, site = media
    fetch(media_url(server, site))
    assert FakeSite.seen
    referer = FakeSite.seen[-1].get("referer", "")
    assert referer.startswith("http://127.0.0.1:")
    assert referer.endswith("/")


def test_the_range_is_forwarded(media):
    server, site = media
    status, headers, body = fetch(media_url(server, site),
                                   headers={"Range": "bytes=0-99"})
    assert status == 206
    assert len(body) == 100
    assert body == BODY[:100]
    assert headers.get("Content-Range") == f"bytes 0-99/{len(BODY)}"


def test_a_bad_url_is_refused(media):
    server, _site = media
    status, _headers, _body = fetch(media_url(server, "not-a-url"))
    assert status == 400


def test_an_unreachable_site_answers_502(media):
    server, _site = media
    from urllib.parse import quote

    dead = "http://127.0.0.1:1/nope.mp4"
    status, _headers, _body = fetch(f"{server.base_url}/bgm-media?u={quote(dead, safe='')}")
    assert status == 502


def test_a_head_request_has_headers_but_no_body(media):
    server, site = media
    status, headers, body = fetch(media_url(server, site), method="HEAD")
    assert status == 200
    assert body == b""
    assert headers.get("Content-Length") == str(len(BODY))


FAKE_MEDIA_CURL = """#!/bin/sh
if [ "$1" = "--help" ]; then
  echo "  --doh-url URL  Resolve host names over DoH"
  echo "  --connect-to HOST1:PORT1:HOST2:PORT2  Connect to another host"
  exit 0
fi
printf '%s\\n' "$@" > "__ARGS__"
hdr=""
prev=""
has_range=0
is_head=0
for arg in "$@"; do
  if [ "$prev" = "--dump-header" ]; then hdr="$arg"; fi
  if [ "$arg" = "Range: bytes=0-3" ]; then has_range=1; fi
  if [ "$arg" = "--head" ]; then is_head=1; fi
  prev="$arg"
done
if [ "$has_range" = "1" ]; then
  printf 'HTTP/1.1 206 Partial Content\\r\\nContent-Type: video/mp4\\r\\nContent-Length: 4\\r\\nContent-Range: bytes 0-3/10\\r\\nAccept-Ranges: bytes\\r\\n\\r\\n' > "$hdr"
  body="0123"
else
  printf 'HTTP/1.1 200 OK\\r\\nContent-Type: video/mp4\\r\\nContent-Length: 10\\r\\nAccept-Ranges: bytes\\r\\n\\r\\n' > "$hdr"
  body="0123456789"
fi
if [ "$is_head" = "0" ]; then printf '%s' "$body"; fi
"""


@pytest.fixture()
def fake_media_curl(tmp_path: Path, monkeypatch):
    marker = tmp_path / "args.txt"
    path = tmp_path / "curl"
    path.write_text(FAKE_MEDIA_CURL.replace("__ARGS__", str(marker)),
                    encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    ech._ECH_SUPPORT_CACHE.clear()
    ech._HELP_CACHE.clear()
    monkeypatch.setattr(ech, "ECH_CURL_CANDIDATES", ())
    monkeypatch.setattr(ech, "USER_ECH_CURL", "")
    monkeypatch.setattr(ech.shutil, "which", lambda name: None)
    yield str(path), marker
    ech._ECH_SUPPORT_CACHE.clear()
    ech._HELP_CACHE.clear()


def test_doh_enabled_streams_media_through_curl(media, fake_media_curl):
    server, site = media
    curl_path, marker = fake_media_curl
    server.set_bangumi_network(doh_enabled=True, doh_url="https://doh.test/q",
                               ech_curl=curl_path)
    try:
        status, headers, body = fetch(media_url(server, site))
        assert status == 200
        assert body == b"0123456789"
        assert headers.get("Content-Type") == "video/mp4"
        args = marker.read_text(encoding="utf-8").splitlines()
        assert "--doh-url" in args
        assert args[args.index("--doh-url") + 1] == "https://doh.test/q"
        assert "--ech" not in args
    finally:
        server.set_bangumi_network()


def test_doh_enabled_stream_keeps_range_and_content_range(media, fake_media_curl):
    server, site = media
    curl_path, marker = fake_media_curl
    server.set_bangumi_network(doh_enabled=True, doh_url="https://doh.test/q",
                               ech_curl=curl_path)
    try:
        status, headers, body = fetch(media_url(server, site),
                                      headers={"Range": "bytes=0-3"})
        assert status == 206
        assert body == b"0123"
        assert headers.get("Content-Range") == "bytes 0-3/10"
        args = marker.read_text(encoding="utf-8").splitlines()
        assert "Range: bytes=0-3" in args
    finally:
        server.set_bangumi_network()


def test_missing_curl_falls_back_to_the_requests_path(media, tmp_path: Path):
    server, site = media
    server.set_bangumi_network(doh_enabled=True, doh_url="https://doh.test/q",
                               ech_curl=str(tmp_path / "nope"))
    try:
        status, _headers, body = fetch(media_url(server, site))
        assert status == 200
        assert body == BODY
    finally:
        server.set_bangumi_network()
