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
def _reset_youtube_rate_limiter(tmp_path, monkeypatch):
    """Every test starts with an empty shared window (no real requests).

    Also points the managed yt-dlp directory at a temp folder so a copy the
    user updated on their machine can never change the test path.
    """
    from src.core import ytdlp_runtime

    monkeypatch.setattr(ytdlp_runtime, "_tools_dir", lambda: tmp_path / "ytdlp-tools")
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


def _video_info(*, muxed: bool = True, adaptive_only: bool = False,
                hls_only: bool = False) -> dict[str, Any]:
    """What yt-dlp's ``extract_info`` returns for one video (trimmed)."""
    formats: list[dict[str, Any]] = []
    if not adaptive_only:
        formats.append({
            "format_id": "18", "ext": "mp4", "protocol": "https",
            "vcodec": "avc1.42001E", "acodec": "mp4a.40.2",
            "width": 640, "height": 360, "tbr": 500.0,
            "url": "https://rr1---sn.googlevideo.com/videoplayback?id=1",
        })
        formats.append({
            "format_id": "22", "ext": "mp4", "protocol": "https",
            "vcodec": "avc1.64001F", "acodec": "mp4a.40.2",
            "width": 1280, "height": 720, "tbr": 1500.0,
            "url": "https://rr2---sn.googlevideo.com/videoplayback?id=2",
        })
    formats.append({
        "format_id": "137", "ext": "mp4", "protocol": "https",
        "vcodec": "avc1.640028", "acodec": "none",
        "width": 1920, "height": 1080, "tbr": 4000.0,
        "url": "https://rr3---sn.googlevideo.com/adaptive",
    })
    formats.append({
        "format_id": "140", "ext": "m4a", "protocol": "https",
        "vcodec": "none", "acodec": "mp4a.40.2",
        "url": "https://rr4---sn.googlevideo.com/audio",
    })
    if hls_only:
        formats.append({
            "format_id": "95", "ext": "mp4", "protocol": "m3u8_native",
            "vcodec": "avc1.42001E", "acodec": "mp4a.40.2",
            "height": 480, "url": "https://manifest.googlevideo.com/api/manifest/hls",
        })
    return {
        "title": "Never Gonna Give You Up",
        "uploader": "Rick Astley",
        "channel_id": "UCuAXFkgsw1L7xaCfnd5JJOw",
        "duration": 213,
        "view_count": 1234567,
        "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
        "description": "Official video",
        "formats": formats,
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


def _stub_extract(client: YouTubeClient, info: dict[str, Any] | None,
                  calls: list[str] | None = None) -> None:
    """Replace yt-dlp with a canned ``info`` dict (no network)."""
    def fake(video_id: str) -> dict[str, Any] | None:
        if calls is not None:
            calls.append(video_id)
        if info is None:
            client.last_error = "视频不可用"
            return None
        return info
    client._extract_info = fake  # type: ignore[method-assign]


def test_video_prefers_the_best_muxed_mp4_from_yt_dlp():
    client = YouTubeClient(session=FakeSession({}))
    _stub_extract(client, _video_info())

    result = client.video("dQw4w9WgXcQ")

    assert result["success"] is True
    assert result["video"]["title"] == "Never Gonna Give You Up"
    assert result["video"]["duration"] == 213
    assert result["video"]["views"] == 1234567
    # The 720p muxed entry wins over 360p; the adaptive-only 1080p entry has
    # no sound and must not be chosen for playback.
    assert result["stream"]["height"] == 720
    assert result["stream"]["quality_label"] == "720p"
    assert result["stream"]["url"].startswith("https://rr2---sn.googlevideo.com/")
    # Download choices: every height with a picture, de-duplicated, high to low.
    assert [item["height"] for item in result["qualities"]] == [1080, 720, 360]


def test_video_ignores_hls_manifests_for_playback():
    client = YouTubeClient(session=FakeSession({}))
    _stub_extract(client, _video_info(hls_only=True))

    result = client.video("dQw4w9WgXcQ")

    assert result["success"] is True
    assert result["stream"]["height"] == 720


def test_video_rejects_an_invalid_id_without_a_request():
    calls: list[str] = []
    client = YouTubeClient(session=FakeSession({}))
    _stub_extract(client, _video_info(), calls)

    result = client.video("../etc/passwd")

    assert result["success"] is False
    assert calls == []


def test_video_reports_extraction_failures():
    client = YouTubeClient(session=FakeSession({}))
    _stub_extract(client, None)

    result = client.video("dQw4w9WgXcQ")

    assert result["success"] is False
    assert result["error"] == "视频不可用"


def test_video_with_only_adaptive_streams_is_refused():
    client = YouTubeClient(session=FakeSession({}))
    _stub_extract(client, _video_info(adaptive_only=True))

    result = client.video("dQw4w9WgXcQ")

    assert result["success"] is False
    assert "带声音" in result["error"]


def test_video_counts_against_the_shared_rate_limit():
    client = YouTubeClient(session=FakeSession({}),
                           limiter=YouTubeRateLimiter(max_calls=1, window=300))
    _stub_extract(client, _video_info())
    assert client.video("dQw4w9WgXcQ")["success"] is True
    second = client.video("dQw4w9WgXcQ")
    assert second["success"] is False
    assert second["error_key"] == "youtube.rate_limited"


def test_extraction_error_messages_are_made_readable():
    from src.core.youtube import _clean_extract_error

    assert "人机验证" in _clean_extract_error(
        Exception("ERROR: Sign in to confirm you're not a bot"))
    assert _clean_extract_error(Exception("ERROR: Video unavailable")) == "视频不可用"
    assert _clean_extract_error(Exception("ERROR: something odd happened")) == "something odd happened"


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


def test_youtube_download_accepts_a_pasted_link(monkeypatch, tmp_path):
    import yt_dlp

    from src.core.youtube_download import YouTubeDownloader
    from src.core.ytdlp_runtime import YtDlpRuntime

    out = tmp_path / "out.mp4"
    out.write_bytes(b"x")
    _FakeYDL.result_path = str(out)
    _FakeYDL.last_url = ""
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _FakeYDL)

    link = "https://youtu.be/dQw4w9WgXcQ?t=42"
    result = YouTubeDownloader(tmp_path, runtime=YtDlpRuntime(tmp_path / "tools")).download(
        "", url=link)

    assert result["success"] is True
    assert _FakeYDL.last_url == link
    assert result["path"] == str(out)


def test_youtube_download_rejects_text_that_is_not_a_link(tmp_path):
    from src.core.youtube_download import YouTubeDownloader
    from src.core.ytdlp_runtime import YtDlpRuntime

    result = YouTubeDownloader(tmp_path, runtime=YtDlpRuntime(tmp_path / "tools")).download(
        "not a video link")
    assert result["success"] is False
    assert "链接" in result["message"]


def test_youtube_download_prefers_the_managed_cli(monkeypatch, tmp_path):
    from src.core import youtube_download
    from src.core.youtube_download import YouTubeDownloader
    from src.core.ytdlp_runtime import YtDlpRuntime

    runtime = YtDlpRuntime(tmp_path / "tools")
    monkeypatch.setattr(runtime, "resolve", lambda: "/opt/fake/yt-dlp")
    out = tmp_path / "out.mp4"
    out.write_bytes(b"x")
    seen_args: list[list[str]] = []

    class FakeProcess:
        def __init__(self, lines):
            self.stdout = iter(lines)
            self.returncode = 0

        def poll(self):
            return None

        def wait(self, timeout=None):
            self.returncode = 0
            return 0

        def terminate(self):
            self.returncode = -15

        def kill(self):
            self.returncode = -9

    def fake_start(args):
        seen_args.append(list(args))
        return FakeProcess([
            "skyctitle:Real title\n",
            "skycprog|downloading|50|100|NA|/tmp/out.mp4.part\n",
            "skycprog|finished|100|100|100|/tmp/out.mp4\n",
            f"skycfile:{out}\n",
        ])

    monkeypatch.setattr(youtube_download, "_start_process", fake_start)
    events: list[dict[str, Any]] = []
    result = YouTubeDownloader(tmp_path, runtime=runtime).download(
        "", url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        on_progress=events.append)

    assert result["success"] is True
    assert result["path"] == str(out)
    assert seen_args
    args = seen_args[0]
    assert args[0] == "/opt/fake/yt-dlp"
    assert "--no-simulate" in args
    assert "--print" in args and any("skycfile:" in item for item in args)
    assert args[-1] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    kinds = [event["status"] for event in events]
    assert "downloading" in kinds and "merging" in kinds and kinds[-1] == "completed"
    assert any(event.get("title") == "Real title" for event in events)


def test_managed_cli_cancel_terminates_the_process(monkeypatch, tmp_path):
    import threading

    from src.core import youtube_download
    from src.core.youtube_download import YouTubeDownloader
    from src.core.ytdlp_runtime import YtDlpRuntime

    runtime = YtDlpRuntime(tmp_path / "tools")
    monkeypatch.setattr(runtime, "resolve", lambda: "/opt/fake/yt-dlp")
    state = {"terminated": 0}

    class FakeProcess:
        def __init__(self):
            self.stdout = iter(["skycprog|downloading|1|100|NA|/tmp/a.mp4.part\n"])
            self.returncode = None

        def poll(self):
            return None

        def wait(self, timeout=None):
            self.returncode = 0
            return 0

        def terminate(self):
            state["terminated"] += 1
            self.returncode = -15

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(youtube_download, "_start_process", lambda args: FakeProcess())
    cancel = threading.Event()
    cancel.set()
    result = YouTubeDownloader(tmp_path, runtime=runtime).download(
        "dQw4w9WgXcQ", cancel=cancel)
    assert result["success"] is False and result["cancelled"] is True
    assert state["terminated"] == 1


# ------------------------------------------------------------------- bridge


class ProxyMedia:
    def url_for_youtube(self, url: str) -> str:
        return "http://127.0.0.1:9999/m/token/yt?u=" + str(url)


def test_bridge_marks_favorites_and_proxies_the_stream(tmp_path):
    session = FakeSession({"search": [_search_reply("")]})
    client = YouTubeClient(session=session)
    _stub_extract(client, _video_info())
    store = YouTubeStore(tmp_path / "youtube.json")
    store.set_favorite("dQw4w9WgXcQ", True, {"title": "Saved"})
    bridge = YouTubeBridge(client=client, store=store, media=ProxyMedia())

    found = bridge.search("rick")
    assert found["results"][0]["favorite"] is True

    detail = bridge.video("dQw4w9WgXcQ")
    assert detail["success"] is True
    assert detail["video"]["favorite"] is True
    assert detail["stream"]["available"] is True
    assert detail["stream"]["url"].startswith("http://127.0.0.1:9999/m/token/yt?u=")
    assert detail["qualities"][0]["height"] == 1080


def test_bridge_without_media_marks_the_stream_unavailable(tmp_path):
    client = YouTubeClient(session=FakeSession({}))
    _stub_extract(client, _video_info())
    bridge = YouTubeBridge(client=client,
                           store=YouTubeStore(tmp_path / "youtube.json"))

    detail = bridge.video("dQw4w9WgXcQ")

    assert detail["success"] is True
    assert detail["stream"]["available"] is False
    assert detail["stream"]["url"] == ""


def test_bridge_set_favorite_requires_an_id(tmp_path):
    bridge = YouTubeBridge(client=YouTubeClient(session=FakeSession({})),
                           store=YouTubeStore(tmp_path / "youtube.json"))

    assert bridge.set_favorite("", True)["success"] is False


# ------------------------------------------------------------------ download


class _FakeYDL:
    """Stands in for ``yt_dlp.YoutubeDL``: feeds hooks then returns an info dict."""

    last_options: dict[str, Any] = {}
    last_url = ""
    result_path = ""

    def __init__(self, options: dict[str, Any]) -> None:
        _FakeYDL.last_options = options
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def extract_info(self, url, download=True):
        _FakeYDL.last_url = url
        for hook in self.options.get("progress_hooks") or []:
            hook({"status": "downloading", "downloaded_bytes": 40, "total_bytes": 100,
                  "filename": "part.webm",
                  "info_dict": {"acodec": "none", "vcodec": "avc1"}})
            hook({"status": "downloading", "downloaded_bytes": 100, "total_bytes": 100,
                  "filename": "part.webm",
                  "info_dict": {"acodec": "none", "vcodec": "avc1"}})
            hook({"status": "finished", "filename": "part.webm"})
        return {"id": "dQw4w9WgXcQ", "title": "Never Gonna Give You Up",
                "requested_downloads": [{"filepath": _FakeYDL.result_path}]}


def test_youtube_download_reports_progress_and_returns_the_path(monkeypatch, tmp_path):
    import yt_dlp

    from src.core.youtube_download import YouTubeDownloader

    out = tmp_path / "Never Gonna Give You Up [dQw4w9WgXcQ].mp4"
    out.write_bytes(b"x")
    _FakeYDL.result_path = str(out)
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _FakeYDL)
    events: list[dict[str, Any]] = []

    result = YouTubeDownloader(tmp_path).download(
        "dQw4w9WgXcQ", quality=720, on_progress=events.append, title="t")

    assert result["success"] is True
    assert result["path"] == str(out)
    kinds = [event["status"] for event in events]
    assert "downloading" in kinds and "merging" in kinds and kinds[-1] == "completed"
    assert events[0]["stage"] == "video"
    assert max(event.get("progress", 0) for event in events) == 100.0
    options = _FakeYDL.last_options
    assert "height<=720" in options["format"]
    assert options["merge_output_format"] == "mp4"
    assert options["noplaylist"] is True


def test_youtube_format_without_ffmpeg_only_picks_muxed_formats():
    from src.core.youtube_download import _format_string

    fmt = _format_string(0, False)
    assert "+" not in fmt
    assert "acodec!=none" in fmt and "vcodec!=none" in fmt
    limited = _format_string(720, False)
    assert "height<=720" in limited


def test_youtube_format_unavailable_without_ffmpeg_explains_the_missing_tool():
    from src.core.youtube_download import _download_error

    raw = "Requested format is not available. Use --list-formats for a list of available formats"
    assert "ffmpeg" in _download_error(raw, None)
    assert "yt-dlp" in _download_error(raw, "/usr/bin/ffmpeg")
    assert _download_error("视频不可用", None) == "视频不可用"


def test_youtube_download_without_ffmpeg_falls_back_to_a_single_file(monkeypatch, tmp_path):
    import yt_dlp

    from src.core import youtube_download
    from src.core.youtube_download import YouTubeDownloader

    _FakeYDL.result_path = str(tmp_path / "out.mp4")
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _FakeYDL)
    monkeypatch.setattr(youtube_download, "find_ffmpeg", lambda: None)

    YouTubeDownloader(tmp_path).download("dQw4w9WgXcQ")

    options = _FakeYDL.last_options
    assert "+" not in options["format"]
    assert "ffmpeg_location" not in options


def test_youtube_download_can_be_cancelled_from_the_hook(monkeypatch, tmp_path):
    import threading

    import yt_dlp

    from src.core.youtube_download import YouTubeDownloader

    cancel = threading.Event()

    class _CancelYDL(_FakeYDL):
        def extract_info(self, url, download=True):
            cancel.set()
            for hook in self.options.get("progress_hooks") or []:
                hook({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 100,
                      "info_dict": {}})
            return {}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", _CancelYDL)
    result = YouTubeDownloader(tmp_path).download("dQw4w9WgXcQ", cancel=cancel)
    assert result["success"] is False
    assert result["cancelled"] is True
    assert result["message"] == "下载已取消"


def test_bridge_download_emits_progress_and_refuses_a_second_job(monkeypatch, tmp_path):
    import threading

    class _FakeDownloader:
        def __init__(self, directory):
            self.directory = directory

        def download(self, video_id, **kwargs):
            callback = kwargs.get("on_progress")
            if callback:
                callback({"status": "completed", "progress": 100, "path": "/tmp/a.mp4"})
            return {"success": True, "path": "/tmp/a.mp4"}

    monkeypatch.setattr("src.gui.youtube_bridge.YouTubeDownloader", _FakeDownloader)
    bridge = YouTubeBridge(store=YouTubeStore(tmp_path / "youtube.json"))
    events: list[dict[str, Any]] = []
    result = bridge.download("dQw4w9WgXcQ", quality=720, download_dir=str(tmp_path),
                             progress=events.append)
    assert result["success"] is True
    assert events[0]["status"] == "completed"
    # a second concurrent job is refused while one is registered
    bridge._download_cancel = threading.Event()
    busy = bridge.download("dQw4w9WgXcQ", download_dir=str(tmp_path))
    assert busy["success"] is False and busy.get("busy") is True
    bridge._download_cancel = None


def test_bridge_reports_and_updates_managed_ytdlp(tmp_path):
    class FakeRuntime:
        def __init__(self):
            self.verify = None
            self.events = []

        def status(self):
            return {
                "bundled_version": "2026.12.12",
                "managed_version": "2026.12.30",
                "version": "2026.12.30",
                "active": "managed",
                "managed_path": "/tmp/yt-dlp",
                "updated_at": "2026-12-31T10:00:00+0800",
            }

        def update(self, *, on_progress=None, verify=True):
            self.verify = verify
            if on_progress:
                on_progress({"status": "checking"})
                self.events.append("checking")
            return {"success": True, "up_to_date": False, "version": "2026.12.30"}

    runtime = FakeRuntime()
    bridge = YouTubeBridge(store=YouTubeStore(tmp_path / "youtube.json"), runtime=runtime)
    status = bridge.ytdlp_status()
    assert status["success"] is True
    assert status["active"] == "managed"
    assert status["version"] == "2026.12.30"
    updates: list[dict[str, Any]] = []
    result = bridge.update_ytdlp(progress=updates.append, verify=False)
    assert result["success"] is True
    assert runtime.verify is False
    assert updates[0]["status"] == "checking"


def test_bridge_download_accepts_a_pasted_link(monkeypatch, tmp_path):
    class _FakeDownloader:
        def __init__(self, directory):
            self.directory = directory

        def download(self, video_id, **kwargs):
            return {"success": True, "video_id": video_id, "url": kwargs.get("url")}

    monkeypatch.setattr("src.gui.youtube_bridge.YouTubeDownloader", _FakeDownloader)
    bridge = YouTubeBridge(store=YouTubeStore(tmp_path / "youtube.json"))
    result = bridge.download("", url="https://youtu.be/dQw4w9WgXcQ",
                             download_dir=str(tmp_path))
    assert result["success"] is True
    assert result["video_id"] == ""
    assert result["url"] == "https://youtu.be/dQw4w9WgXcQ"
    missing = bridge.download("")
    assert missing["success"] is False
