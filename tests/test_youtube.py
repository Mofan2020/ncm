"""YouTube 只读客户端、本地收藏和界面桥的离线测试。

所有请求都打在假 session 上，不碰真实 YouTube：短时间一串真实请求会把
出口 IP 或用到的会话带进风控，测试不该有这种副作用。
"""
from __future__ import annotations

import json
from typing import Any

import pytest

from src.core import youtube as youtube_module
from src.core.youtube import (
    RATE_LIMIT_MAX,
    RATE_LIMIT_WINDOW,
    YouTubeClient,
    YouTubeRateLimiter,
    parse_duration,
)
from src.core.youtube_store import YouTubeStore
from src.gui.youtube_bridge import YouTubeBridge


@pytest.fixture(autouse=True)
def _reset_youtube_rate_limiter():
    """Every test starts with an empty shared window (no real requests)."""
    youtube_module._RATE_LIMITER.reset()
    yield
    youtube_module._RATE_LIMITER.reset()


class FakeResponse:
    def __init__(self, payload: Any, status: int = 200) -> None:
        self.payload = payload
        self.status_code = status

    def json(self) -> Any:
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class FakeSession:
    """A scripted transport. Each endpoint pops the next reply in order."""

    def __init__(self, replies: dict[str, list[Any]]) -> None:
        self.replies = {key: list(value) for key, value in replies.items()}
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def post(self, url: str, json: Any = None, headers: Any = None,
             timeout: Any = None) -> FakeResponse:
        endpoint = str(url).rsplit("/", 1)[-1].split("?")[0]
        self.calls.append({
            "url": url, "endpoint": endpoint, "json": json,
            "headers": dict(headers or {}), "timeout": timeout,
        })
        queue = self.replies.get(endpoint) or []
        if not queue:
            raise AssertionError(f"unexpected request to {endpoint}")
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, tuple):
            return FakeResponse(reply[0], reply[1])
        return FakeResponse(reply)


def _search_reply(token: str = "") -> dict[str, Any]:
    contents: list[Any] = [{
        "videoRenderer": {
            "videoId": "dQw4w9WgXcQ",
            "title": {"runs": [{"text": "Never Gonna Give You Up"}]},
            "lengthText": {"simpleText": "3:33"},
            "viewCountText": {"simpleText": "1,234,567 views"},
            "publishedTimeText": {"simpleText": "2 years ago"},
            "ownerText": {"runs": [{"text": "Rick Astley"}]},
            "thumbnail": {"thumbnails": [
                {"url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"}]},
            "detailedMetadataSnippets": [
                {"snippetText": {"runs": [{"text": "Official video"}]}},
            ],
        },
    }]
    if token:
        contents.append({"continuationItemRenderer": {
            "continuationEndpoint": {
                "continuationCommand": {"token": token},
            },
        }})
    return {"contents": {
        "twoColumnSearchResultsRenderer": {
            "primaryContents": {"sectionListRenderer": {"contents": contents}},
        },
    }}


def _player_reply(status: str = "OK", *, only_adaptive: bool = False) -> dict[str, Any]:
    formats = []
    if not only_adaptive:
        formats.append({
            "url": "https://rr1---sn.googlevideo.com/videoplayback?id=1",
            "mimeType": 'video/mp4; codecs="avc1.42001E, mp4a.40.2"',
            "width": 640, "height": 360, "qualityLabel": "360p",
            "bitrate": 500000,
        })
        formats.append({
            "url": "https://rr2---sn.googlevideo.com/videoplayback?id=2",
            "mimeType": 'video/mp4; codecs="avc1.42001E, mp4a.40.2"',
            "width": 1280, "height": 720, "qualityLabel": "720p",
            "bitrate": 1500000,
        })
    adaptive = [{
        "url": "https://rr3---sn.googlevideo.com/adaptive",
        "mimeType": 'video/mp4; codecs="avc1.640028"',
        "width": 1920, "height": 1080, "bitrate": 2000000,
    }]
    return {
        "playabilityStatus": {"status": status, "reason": "Sign in required"},
        "videoDetails": {
            "videoId": "dQw4w9WgXcQ",
            "title": "Never Gonna Give You Up",
            "author": "Rick Astley",
            "channelId": "UCuAXFkgsw1L7xaCfnd5JJOw",
            "lengthSeconds": "213",
            "viewCount": "1234567",
            "shortDescription": "Official video",
        },
        "streamingData": {
            "formats": formats,
            "adaptiveFormats": adaptive,
        },
    }


def _comments_initial_reply(token: str = "COMMENTS-TOKEN") -> dict[str, Any]:
    return {"engagementPanels": [{
        "engagementPanelSectionListRenderer": {
            "targetId": "engagement-panel-comments-section",
            "content": {"sectionListRenderer": {"contents": [{
                "itemSectionRenderer": {"contents": [{
                    "continuationItemRenderer": {
                        "continuationEndpoint": {
                            "continuationCommand": {"token": token},
                        },
                    },
                }]},
            }]}},
        },
    }]}


def _comments_page_reply(next_token: str = "") -> dict[str, Any]:
    threads = [{
        "commentThreadRenderer": {
            "commentViewModel": {"commentKey": "c1", "commentId": "c1"},
        },
    }]
    endpoint_items: list[Any] = []
    if next_token:
        endpoint_items.append({"continuationItemRenderer": {
            "continuationEndpoint": {"continuationCommand": {"token": next_token}},
        }})
    return {
        "frameworkUpdates": {"entityBatchUpdate": {"mutations": [{
            "payload": {"commentEntityPayload": {
                "key": "c1",
                "properties": {
                    "commentId": "c1",
                    "content": {"content": "Great song"},
                    "publishedTime": "1 day ago",
                },
                "author": {
                    "displayName": "Alice",
                    "avatarThumbnailUrl": "https://yt.example/avatar.jpg",
                    "isCreator": True,
                },
                "toolbar": {
                    "likeCountLiked": "0",
                    "likeCountNotliked": "42",
                    "replyCount": "3",
                },
            }},
        }]}},
        "onResponseReceivedEndpoints": [{
            "reloadContinuationItemsCommand": {
                "continuationItems": threads + endpoint_items,
            },
        }],
    }


# ------------------------------------------------------------------- search


def test_search_parses_videos_and_remembers_the_next_token():
    session = FakeSession({"search": [_search_reply("NEXT-1")]})
    client = YouTubeClient(session=session)

    result = client.search("rick", page=1)

    assert result["success"] is True
    assert result["has_more"] is True
    assert result["count"] == 1
    item = result["results"][0]
    assert item["id"] == "dQw4w9WgXcQ"
    assert item["title"] == "Never Gonna Give You Up"
    assert item["author"] == "Rick Astley"
    assert item["duration"] == 213
    assert item["duration_text"] == "3:33"
    assert item["views_text"] == "1,234,567 views"
    assert item["thumbnail"].endswith("hqdefault.jpg")
    call = session.calls[0]
    assert call["endpoint"] == "search"
    assert call["json"]["query"] == "rick"
    assert "continuation" not in call["json"]
    assert call["json"]["context"]["client"]["clientName"] == "WEB"
    assert "Cookie" not in call["headers"]
    assert "User-Agent" in call["headers"]


def test_search_page_two_sends_the_previous_token_and_stops_when_empty():
    session = FakeSession({
        "search": [
            _search_reply("NEXT-1"),
            _search_reply(""),
        ],
    })
    client = YouTubeClient(session=session)
    client.search("rick", page=1)

    second = client.search("rick", page=2)

    assert second["success"] is True
    assert session.calls[1]["json"]["continuation"] == "NEXT-1"
    assert "query" not in session.calls[1]["json"]
    assert second["has_more"] is False

    third = client.search("rick", page=3)
    assert third["success"] is True
    assert third["results"] == []
    assert third["has_more"] is False
    assert len(session.calls) == 2  # no request without a token


def test_search_never_sends_a_cookie_header():
    session = FakeSession({"search": [_search_reply("")]})
    client = YouTubeClient(session=session)
    client.search("cats")

    assert all("cookie" not in {k.lower() for k in call["headers"]}
               for call in session.calls)


def test_search_empty_keyword_makes_no_request():
    session = FakeSession({})
    client = YouTubeClient(session=session)

    result = client.search("   ")

    assert result["success"] is False
    assert session.calls == []


def test_rate_limiter_allows_four_requests_per_five_minutes_then_blocks():
    now = [0.0]
    limiter = YouTubeRateLimiter(clock=lambda: now[0])
    session = FakeSession({"search": [
        _search_reply("") for _ in range(5)
    ]})
    client = YouTubeClient(session=session, limiter=limiter)

    for _ in range(4):
        assert client.search("cats")["success"] is True
    assert len(session.calls) == 4

    blocked = client.search("cats")
    assert blocked["success"] is False
    assert blocked["error_key"] == "youtube.rate_limited"
    assert "每 5 分钟最多 4 次" in blocked["error"]
    assert len(session.calls) == 4  # the fifth attempt never hit the session

    # Still blocked just before the five-minute window releases the first call.
    now[0] = 299.9
    assert client.search("cats")["success"] is False
    assert len(session.calls) == 4

    # At exactly 300s the oldest slot expires; the fifth request is allowed.
    now[0] = 300.0
    assert client.search("cats")["success"] is True
    assert len(session.calls) == 5


def test_rate_limiter_counts_comments_first_step_as_a_request():
    now = [0.0]
    limiter = YouTubeRateLimiter(clock=lambda: now[0])
    session = FakeSession({"next": [
        _comments_initial_reply("TOKEN"),
        _comments_page_reply(""),
        _comments_initial_reply("TOKEN-2"),
        _comments_page_reply(""),
    ]})
    client = YouTubeClient(session=session, limiter=limiter)

    # Each comments() call costs two API requests (panel token + page).
    assert client.comments("dQw4w9WgXcQ")["success"] is True
    assert client.comments("dQw4w9WgXcQ")["success"] is True
    third = client.comments("dQw4w9WgXcQ")
    assert third["success"] is False
    assert third["error_key"] == "youtube.rate_limited"
    assert len(session.calls) == 4


def test_the_global_limiter_is_shared_between_clients():
    """Two YouTubeClient instances in one app must share the same 4/5min budget."""
    now = [0.0]
    limiter = YouTubeRateLimiter(max_calls=RATE_LIMIT_MAX,
                                 window=RATE_LIMIT_WINDOW,
                                 clock=lambda: now[0])
    first = YouTubeClient(session=FakeSession({"search": [
        _search_reply("") for _ in range(3)
    ]}), limiter=limiter)
    second = YouTubeClient(session=FakeSession({"search": [
        _search_reply("") for _ in range(2)
    ]}), limiter=limiter)
    for _ in range(3):
        assert first.search("cats")["success"] is True
    assert second.search("cats")["success"] is True
    blocked = second.search("cats")
    assert blocked["success"] is False
    assert blocked["error_key"] == "youtube.rate_limited"


def test_search_http_error_returns_a_message_without_raising():
    session = FakeSession({"search": [({"error": "blocked"}, 429)]})
    client = YouTubeClient(session=session)

    result = client.search("cats")

    assert result["success"] is False
    assert "429" in result["error"]


def test_parse_duration_formats():
    assert parse_duration("3:21") == 201
    assert parse_duration("1:02:03") == 3723
    assert parse_duration("") == 0
    assert parse_duration("LIVE") == 0
    assert parse_duration("1:xx") == 0


# -------------------------------------------------------------------- video


def test_video_uses_the_android_client_and_prefers_the_best_muxed_mp4():
    session = FakeSession({"player": [_player_reply()]})
    client = YouTubeClient(session=session)

    result = client.video("dQw4w9WgXcQ")

    assert result["success"] is True
    assert result["video"]["title"] == "Never Gonna Give You Up"
    assert result["video"]["duration"] == 213
    assert result["video"]["views"] == 1234567
    # The 720p muxed entry wins over 360p; the adaptive-only 1080p entry has
    # no audio and must not be chosen.
    assert result["stream"]["height"] == 720
    assert result["stream"]["quality_label"] == "720p"
    assert result["stream"]["url"].startswith("https://rr2---sn.googlevideo.com/")
    call = session.calls[0]
    assert call["endpoint"] == "player"
    assert call["json"]["context"]["client"]["clientName"] == "ANDROID"
    assert call["headers"]["X-YouTube-Client-Name"] == "3"
    assert "Cookie" not in call["headers"]


def test_video_rejects_an_invalid_id_without_a_request():
    session = FakeSession({})
    client = YouTubeClient(session=session)

    result = client.video("../etc/passwd")

    assert result["success"] is False
    assert session.calls == []


def test_video_reports_playability_failures():
    session = FakeSession({"player": [_player_reply("LOGIN_REQUIRED")]})
    client = YouTubeClient(session=session)

    result = client.video("dQw4w9WgXcQ")

    assert result["success"] is False
    assert result["error"] == "Sign in required"


def test_video_with_only_adaptive_streams_is_refused():
    session = FakeSession({"player": [_player_reply(only_adaptive=True)]})
    client = YouTubeClient(session=session)

    result = client.video("dQw4w9WgXcQ")

    assert result["success"] is False
    assert "带声音" in result["error"]


# ----------------------------------------------------------------- comments


def test_comments_read_the_panel_token_and_parse_payloads():
    session = FakeSession({"next": [
        _comments_initial_reply("COMMENTS-TOKEN"),
        _comments_page_reply("MORE-TOKEN"),
        _comments_page_reply(""),
    ]})
    client = YouTubeClient(session=session)

    first = client.comments("dQw4w9WgXcQ")

    assert first["success"] is True
    assert first["has_more"] is True
    assert first["continuation"] == "MORE-TOKEN"
    assert first["comments"] == [{
        "id": "c1",
        "text": "Great song",
        "author": "Alice",
        "avatar": "https://yt.example/avatar.jpg",
        "published": "1 day ago",
        "likes": "0",
        "replies": "3",
        "is_creator": True,
    }]
    assert session.calls[0]["endpoint"] == "next"
    assert session.calls[0]["json"]["videoId"] == "dQw4w9WgXcQ"
    assert session.calls[1]["json"]["continuation"] == "COMMENTS-TOKEN"
    assert "videoId" not in session.calls[1]["json"]

    more = client.comments("dQw4w9WgXcQ", continuation="MORE-TOKEN")
    assert more["success"] is True
    assert session.calls[2]["json"]["continuation"] == "MORE-TOKEN"
    assert more["has_more"] is False

    # A video without a comments panel makes exactly one request and stops.
    silent = FakeSession({"next": [{"engagementPanels": []}]})
    empty = YouTubeClient(session=silent).comments("dQw4w9WgXcQ")
    assert empty["success"] is True
    assert empty["comments"] == []
    assert len(silent.calls) == 1


def test_comments_like_count_prefers_liked_count_when_present():
    reply = _comments_page_reply("")
    reply["frameworkUpdates"]["entityBatchUpdate"]["mutations"][0][
        "payload"]["commentEntityPayload"]["toolbar"] = {
        "likeCountLiked": "9", "likeCountNotliked": "8", "replyCount": "0",
    }
    session = FakeSession({"next": [_comments_page_reply(""), reply]})
    # First next returns token; second returns modified payload.
    session.replies["next"][0] = _comments_initial_reply("T")
    client = YouTubeClient(session=session)

    result = client.comments("dQw4w9WgXcQ")

    assert result["comments"][0]["likes"] == "9"


# ---------------------------------------------------------- local favorites


def test_store_saves_favorites_to_disk_and_round_trips(tmp_path):
    path = tmp_path / "youtube.json"
    store = YouTubeStore(path)
    assert store.set_favorite("abc123", True, {
        "title": "Video", "author": "Uploader", "duration": 10,
    }) is True
    assert store.is_favorite("abc123") is True
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert [row["id"] for row in saved["favorites"]] == ["abc123"]
    assert "Cookie" not in path.read_text(encoding="utf-8")

    reloaded = YouTubeStore(path)
    assert reloaded.favorites()[0]["title"] == "Video"

    assert reloaded.set_favorite("abc123", False) is True
    assert reloaded.favorites() == []
    assert json.loads(path.read_text(encoding="utf-8"))["favorites"] == []


def test_bridge_favorites_export_and_import_round_trip(tmp_path):
    first = YouTubeBridge(client=YouTubeClient(session=FakeSession({})),
                          store=YouTubeStore(tmp_path / "a.json"))
    saved = first.set_favorite("dQw4w9WgXcQ", True, {
        "title": "Never Gonna Give You Up", "author": "Rick Astley",
        "duration": 213, "thumbnail": "https://i.ytimg.com/x.jpg",
    })
    assert saved["success"] is True
    assert saved["favorite"] is True
    exported = first.export_json()
    assert exported["success"] is True
    assert exported["data"]["favorites"][0]["title"] == "Never Gonna Give You Up"

    second = YouTubeBridge(client=YouTubeClient(session=FakeSession({})),
                           store=YouTubeStore(tmp_path / "b.json"))
    assert second.favorites()["items"] == []
    imported = second.import_json(exported["data"])
    assert imported["success"] is True
    assert imported["added"] == 1
    assert second.favorites()["items"][0]["id"] == "dQw4w9WgXcQ"

    # Importing the same export again does not duplicate the video.
    again = second.import_json(exported["data"])
    assert again["added"] == 0
    assert again["count"] == 1

    assert second.import_json(["wrong"])["success"] is False
    assert second.import_json({})["success"] is False


# ------------------------------------------------------------------- bridge


class ProxyMedia:
    def url_for_youtube(self, url: str) -> str:
        return "http://127.0.0.1:9999/m/token/yt?u=" + str(url)


def test_bridge_marks_favorites_and_proxies_the_stream(tmp_path):
    session = FakeSession({
        "search": [_search_reply("")],
        "player": [_player_reply()],
    })
    store = YouTubeStore(tmp_path / "youtube.json")
    store.set_favorite("dQw4w9WgXcQ", True, {"title": "Saved"})
    bridge = YouTubeBridge(client=YouTubeClient(session=session),
                           store=store, media=ProxyMedia())

    found = bridge.search("rick")
    assert found["results"][0]["favorite"] is True

    detail = bridge.video("dQw4w9WgXcQ")
    assert detail["success"] is True
    assert detail["video"]["favorite"] is True
    assert detail["stream"]["available"] is True
    assert detail["stream"]["url"].startswith("http://127.0.0.1:9999/m/token/yt?u=")


def test_bridge_without_media_marks_the_stream_unavailable(tmp_path):
    session = FakeSession({"player": [_player_reply()]})
    bridge = YouTubeBridge(client=YouTubeClient(session=session),
                           store=YouTubeStore(tmp_path / "youtube.json"))

    detail = bridge.video("dQw4w9WgXcQ")

    assert detail["success"] is True
    assert detail["stream"]["available"] is False
    assert detail["stream"]["url"] == ""


def test_bridge_set_favorite_requires_an_id(tmp_path):
    bridge = YouTubeBridge(client=YouTubeClient(session=FakeSession({})),
                           store=YouTubeStore(tmp_path / "youtube.json"))

    assert bridge.set_favorite("", True)["success"] is False
