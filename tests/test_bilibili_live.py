"""B站直播（只读）的解析与代理测试，全部离线。"""
from __future__ import annotations

import http.server
import threading
import urllib.error
import urllib.request

import pytest

from src.core import mediaserver as media_module
from src.core.bilibili import BiliClient
from src.core.mediaserver import get_media_server
from src.gui.bilibili_bridge import BilibiliBridge, track_payload


def test_search_live_returns_live_entries_and_asks_live_room_type():
    client = BiliClient()
    seen = []

    def fake_get(path, params=None):
        seen.append((path, dict(params or {})))
        return {"code": 0, "data": {"result": [{
            "roomid": 4110270,
            "title": "<em class=\"keyword\">原神</em>直播",
            "uname": "主播",
            "online": 666,
            "user_cover": "//i0.hdslb.com/bfs/live/cover.jpg",
        }]}}

    client._ensure_buvid = lambda: None
    client._ensure_mixin_key = lambda: "mixin"
    client._get = fake_get

    items = client.search_live("原神")

    assert len(items) == 1
    item = items[0]
    assert item["kind"] == "live"
    assert item["room_id"] == 4110270
    assert item["title"] == "原神直播"
    assert item["author"] == "主播"
    assert item["play_count"] == 666
    assert item["cover"].startswith("https://i0.hdslb.com/")
    assert item["bvid"] == ""
    assert seen[0][0] == "/x/web-interface/wbi/search/type"
    assert seen[0][1]["search_type"] == "live_room"


def test_search_live_empty_keyword_does_not_request():
    client = BiliClient()

    def fail(*args, **kwargs):
        raise AssertionError("no request expected")

    client._get = fail
    assert client.search_live("  ") == []


def test_live_room_reads_info_and_builds_hls_urls():
    client = BiliClient()
    replies = [
        {"code": 0, "data": {
            "room_id": 4110270, "title": "玩原神！！！", "live_status": 1,
            "online": 66666, "uid": 1,
        }},
        {"code": 0, "data": {"playurl_info": {"playurl": {"stream": [
            {"protocol_name": "http_stream", "format": [{
                "format_name": "flv", "codec": [{
                    "codec_name": "avc", "current_qn": 10000,
                    "base_url": "/live/stream.flv",
                    "url_info": [{"host": "https://cn-jssz.bilivideo.com",
                                  "extra": "?expires=1"}],
                }],
            }]},
            {"protocol_name": "http_hls", "format": [{
                "format_name": "ts", "codec": [{
                    "codec_name": "avc", "current_qn": 10000,
                    "base_url": "/live/stream.m3u8",
                    "url_info": [{"host": "https://d1--cn.bilivideo.com",
                                  "extra": "?expires=2"}],
                }],
            }]},
        ]}}}},
    ]

    def fake_get_live(path, params=None):
        assert path in ("/room/v1/Room/get_info",
                        "/xlive/web-room/v2/index/getRoomPlayInfo")
        return replies.pop(0)

    client._get_live = fake_get_live

    result = client.live_room(4110270)

    assert result["success"] is True
    assert result["room"]["title"] == "玩原神！！！"
    assert result["room"]["live_status"] == 1
    assert result["streams"][0]["protocol"] == "http_hls"
    assert result["streams"][0]["url"] == (
        "https://d1--cn.bilivideo.com/live/stream.m3u8?expires=2")


def test_live_room_offline_says_so_without_play_request():
    client = BiliClient()
    calls = []

    def fake_get_live(path, params=None):
        calls.append(path)
        return {"code": 0, "data": {
            "room_id": 4110270, "title": "休息中", "live_status": 0,
        }}

    client._get_live = fake_get_live
    result = client.live_room(4110270)

    assert result["success"] is False
    assert "没有开播" in result["error"]
    assert "live_status=0" in result["error"]
    assert result["detail"]["live_status"] == 0
    assert calls == ["/room/v1/Room/get_info"]


def test_live_room_surfaces_room_api_code_and_message():
    client = BiliClient()
    client._get_live = lambda path, params=None: {
        "code": -400, "message": "房间不存在或已被封禁",
    }

    result = client.live_room(123)

    assert result["success"] is False
    assert "读取直播间信息失败" in result["error"]
    assert "code=-400" in result["error"]
    assert "房间不存在或已被封禁" in result["error"]
    assert result["detail"]["code"] == -400


def test_live_room_surfaces_http_status_and_transport_message():
    class Response:
        status_code = 429

    client = BiliClient()
    client._get_response = lambda *args, **kwargs: Response()
    throttled = client.live_room(123)
    assert "HTTP 429" in throttled["error"]
    assert throttled["detail"]["stage"] == "http"

    def offline(*args, **kwargs):
        client.last_transport_error = "Connection reset by peer"
        return None

    client._get_response = offline
    failed = client.live_room(123)
    assert failed["success"] is False
    assert "Connection reset by peer" in failed["error"]


def test_live_room_surfaces_playurl_api_error():
    client = BiliClient()
    calls = []

    def fake_get_live(path, params=None):
        calls.append(path)
        if path == "/room/v1/Room/get_info":
            return {"code": 0, "data": {
                "room_id": 4110270, "title": "直播中", "live_status": 1,
                "online": 10,
            }}
        return {"code": -352, "message": "风控校验失败"}

    client._get_live = fake_get_live
    result = client.live_room(4110270)

    assert result["success"] is False
    assert "读取直播播放地址失败" in result["error"]
    assert "code=-352" in result["error"]
    assert "风控校验失败" in result["error"]
    assert result["room"]["title"] == "直播中"
    assert calls[-1] == "/xlive/web-room/v2/index/getRoomPlayInfo"


def test_live_room_without_streams_points_at_code_message_and_status():
    client = BiliClient()

    def fake_get_live(path, params=None):
        if path == "/room/v1/Room/get_info":
            return {"code": 0, "data": {
                "room_id": 4110270, "title": "直播中", "live_status": 1,
            }}
        return {"code": 0, "message": "OK",
                "data": {"playurl_info": {"playurl": {"stream": []}}}}

    client._get_live = fake_get_live
    result = client.live_room(4110270)

    assert result["success"] is False
    assert "没有找到可播放的直播流" in result["error"]
    assert "code=0" in result["error"]
    assert "message=OK" in result["error"]
    assert "live_status=1" in result["error"]


class FakeLiveMedia:
    def url_for_live(self, url: str) -> str:
        return "http://127.0.0.1:1/m/t/bl?u=" + url


def test_bridge_live_room_proxies_streams():
    client = BiliClient()
    client.live_room = lambda room_id: {"success": True, "room": {"room_id": room_id},
                                        "streams": [
        {"url": "https://d1.bilivideo.com/a.m3u8", "protocol": "http_hls"},
        {"url": "https://example.invalid/x", "protocol": "http_stream"},
    ]}
    bridge = BilibiliBridge(client=client, session=None, media=FakeLiveMedia())
    # BilibiliBridge.__init__ with client does not touch the real session.

    result = bridge.live_room(4110270)

    assert result["success"] is True
    assert len(result["streams"]) == 2
    assert result["streams"][0]["url"].startswith("http://127.0.0.1:1/m/t/bl?u=")
    assert result["stream"]["url"] == result["streams"][0]["url"]


def test_bridge_live_room_explains_whitelist_rejection():
    class StrictMedia:
        def url_for_live(self, url: str) -> None:
            return None

    client = BiliClient()
    client.live_room = lambda room_id: {
        "success": True, "room": {"room_id": room_id},
        "streams": [{"url": "https://blocked.example/a.m3u8",
                     "protocol": "http_hls"}],
    }
    bridge = BilibiliBridge(client=client, session=None, media=StrictMedia())

    result = bridge.live_room(4110270)

    assert result["success"] is False
    assert "白名单" in result["error"]
    assert "blocked.example" in result["error"]
    assert result["detail"]["blocked_hosts"] == ["blocked.example"]


def test_bridge_search_live_keeps_upstream_error_message():
    client = BiliClient()
    client.last_live_search_error = "直播搜索失败：code=-352，message=风控校验失败"
    client.search_live = lambda *args, **kwargs: []
    bridge = BilibiliBridge(client=client, session=None, media=FakeLiveMedia())

    result = bridge.search_live("原神")

    assert result["success"] is False
    assert "code=-352" in result["error"]
    assert "风控校验失败" in result["error"]


def test_track_payload_keeps_live_rooms_apart_from_videos():
    live = track_payload({
        "kind": "live", "room_id": 4110270, "title": "直播标题",
        "author": "主播", "cover": "https://i0.hdslb.com/c.jpg",
        "play_count": 12, "url": "https://live.bilibili.com/4110270",
    })
    assert live["kind"] == "live"
    assert live["bvid"] == ""
    assert live["room_id"] == 4110270
    assert live["id"] == "live:4110270"
    assert live["name"] == "直播标题"
    assert live["cover_url"].startswith("https://")

    video = track_payload({"bvid": "BV1", "title": "视频"})
    assert video["kind"] == "video"
    assert video["bvid"] == "BV1"


def test_live_url_proxy_whitelist_and_base():
    server = get_media_server()
    url = server.url_for_live("https://d1--cn-gotcha104.bilivideo.com/stream.m3u8")
    assert url is not None and "/bl?u=" in url
    assert server.url_for_live("https://example.invalid/x.m3u8") is None
    assert server.url_for_live("file:///etc/passwd") is None


class FakeHls(http.server.BaseHTTPRequestHandler):
    seen: list[dict[str, str]] = []
    playlist = (
        "#EXTM3U\n"
        "#EXT-X-VERSION:3\n"
        "#EXT-X-MAP:URI=\"init.mp4\"\n"
        "#EXTINF:2.0,\n"
        "seg-1.ts\n"
        "#EXTINF:2.0,\n"
        "https://cdn.example.invalid/seg-2.ts?token=x\n"
    )

    def log_message(self, fmt, *args):  # noqa: A002
        pass

    def do_GET(self):  # noqa: N802
        FakeHls.seen.append({k.lower(): v for k, v in self.headers.items()})
        if ".m3u8" in self.path:
            payload = FakeHls.playlist.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
        else:
            payload = b"segment-bytes"
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture()
def live_server(isolated_home, monkeypatch):
    FakeHls.seen = []
    upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeHls)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{upstream.server_address[1]}"
    monkeypatch.setattr(media_module, "_is_bili_live_url",
                        lambda url: True)
    server = get_media_server()
    server.start()
    try:
        yield server, base
    finally:
        server.stop()
        upstream.shutdown()
        upstream.server_close()


def fetch(url: str, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()


def test_live_hls_playlist_is_rewritten_to_loopback_urls(live_server):
    server, base = live_server
    target = f"{base}/live/stream.m3u8?expires=1"
    playlist_url = server.url_for_live(target)
    assert playlist_url is not None

    status, headers, body = fetch(playlist_url)

    assert status == 200
    assert headers.get("Content-Type", "").startswith("application/vnd.apple.mpegurl")
    text = body.decode("utf-8")
    assert "https://cdn.example.invalid" not in text
    assert "/bl?u=" in text
    assert "#EXT-X-MAP:URI=\"http://127.0.0.1" in text
    # The loopback URLs carry the original (relative) targets resolved.
    assert "seg-1.ts" in text and "init.mp4" in text

    segment_url = server.url_for_live(f"{base}/live/seg-1.ts")
    seg_status, _seg_headers, seg_body = fetch(segment_url)
    assert seg_status == 200
    assert seg_body == b"segment-bytes"
    assert FakeHls.seen[-1].get("referer") == "https://live.bilibili.com/"
