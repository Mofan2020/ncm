"""Tests for the Bilibili bridge layer (no network -- the transport is faked).

The bridge is the piece the desktop frontend talks to, so these tests care
about the shape of its answers: ``success`` plus the fields the UI reads,
and a translated ``error_key`` when something goes wrong.
"""
from __future__ import annotations

import json

import pytest

from src.core.bili_cache import BiliCache
from src.core.bilibili import BiliClient
from src.gui.bilibili_bridge import BilibiliBridge


@pytest.fixture(autouse=True)
def clear_bili_cache():
    """Clear the BiliCache between tests to avoid test pollution."""
    BiliCache().clear()
    yield


NAV_PAYLOAD = {
    "code": -101,
    "message": "账号未登录",
    "data": {
        "isLogin": False,
        "wbi_img": {
            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
        },
    },
}

SPI_PAYLOAD = {"code": 0, "data": {"b_3": "B3-DEV", "b_4": "B4-DEV"}}

SEARCH_PAYLOAD = {
    "code": 0,
    "data": {
        "result": [
            {
                "aid": 115021136794799,
                "bvid": "BV1EHbhz6EHw",
                "title": "手搓降调版<em class=\"keyword\">晴天</em>伴奏",
                "author": "Oo柯蟠桃oO",
                "pic": "//i2.hdslb.com/bfs/archive/cover.jpg",
                "duration": "4:54",
                "play": 232,
                "typename": "原创音乐",
                "typeid": "28",
            }
        ]
    },
}

POPULAR_PAYLOAD = {
    "code": 0,
    "data": {
        "list": [
            {
                "aid": 11,
                "bvid": "BV1popular11",
                "title": "热门一",
                "pic": "//i1.hdslb.com/bfs/archive/pop.jpg",
                "duration": 100,
                "tid": 28,
                "tname": "音乐",
                "owner": {"name": "热门UP"},
                "stat": {"view": 999},
            }
        ]
    },
}

VIEW_PAYLOAD = {
    "code": 0,
    "data": {
        "bvid": "BV1EHbhz6EHw",
        "aid": 115021136794799,
        "cid": 25841439697,
        "title": "手搓降调版晴天伴奏",
        "pic": "http://i0.hdslb.com/bfs/archive/cover.jpg",
        "duration": 294,
        "pubdate": 1755083508,
        "desc": "简介内容",
        "tid": 28,
        "tname": "",
        "owner": {"mid": 1, "name": "Oo柯蟠桃oO"},
        "stat": {"view": 232},
    },
}

PLAYURL_PAYLOAD = {
    "code": 0,
    "data": {
        "quality": 32,
        "dash": {
            "audio": [
                {"id": 30216, "bandwidth": 65632,
                 "baseUrl": "https://upos.example/low.m4s", "mimeType": "audio/mp4"},
                {"id": 30280, "bandwidth": 192000,
                 "baseUrl": "https://upos.example/high.m4s", "mimeType": "audio/mp4"},
            ]
        },
    },
}


class FakeJar:
    """Minimal stand-in for a requests cookie jar."""

    def __init__(self):
        self.cookies: dict[str, str] = {}

    def set(self, name, value, domain=None):
        self.cookies[name] = value


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    """Answers the few endpoints the client touches -- no network."""

    def __init__(self, routes=None, default=None):
        self.routes = routes or {}
        self.default = default
        self.jar = FakeJar()
        self.cookies = self.jar
        self.calls: list[dict] = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": dict(params or {}), "headers": headers,
                           "timeout": timeout})
        for fragment, payload in self.routes.items():
            if fragment in url:
                if isinstance(payload, Exception):
                    raise payload
                return FakeResponse(payload)
        if self.default is not None:
            if isinstance(default_exc := self.default, Exception):
                raise default_exc
            return FakeResponse(self.default)
        return FakeResponse({"code": -404, "message": "no route"}, status_code=404)

    def post(self, url, data=None, headers=None, timeout=None, files=None,
             params=None):
        """写操作：收藏、取消收藏、移出。"""
        record = {"url": url, "params": dict(data or {}), "headers": headers,
                  "timeout": timeout}
        if files is not None:
            # 上传：文件部分只记字段名，不读文件内容。
            record["files"] = sorted(files)
        self.calls.append(record)
        for fragment, payload in self.routes.items():
            if fragment in url:
                if isinstance(payload, Exception):
                    raise payload
                return FakeResponse(payload)
        if self.default is not None:
            if isinstance(default_exc := self.default, Exception):
                raise default_exc
            return FakeResponse(self.default)
        return FakeResponse({"code": -404, "message": "no route"}, status_code=404)


ROUTES = {
    "/x/frontend/finger/spi": SPI_PAYLOAD,
    "/x/web-interface/nav": NAV_PAYLOAD,
    "/x/web-interface/wbi/search/type": SEARCH_PAYLOAD,
    "/x/web-interface/popular": POPULAR_PAYLOAD,
    "/x/web-interface/view": VIEW_PAYLOAD,
    "/x/player/wbi/playurl": PLAYURL_PAYLOAD,
}


def make_bridge(routes=None, default=None):
    """A bridge whose client talks to a fake session."""
    session = FakeSession(routes if routes is not None else ROUTES, default)
    return BilibiliBridge(client=BiliClient(session=session)), session


def search_call(session):
    return [call for call in session.calls if "search/type" in call["url"]][-1]


# ---------------------------------------------------------------------- search

def test_search_returns_the_items_and_the_count():
    bridge, _ = make_bridge()
    result = bridge.search("晴天")
    assert result["success"] is True
    assert result["keyword"] == "晴天"
    assert result["count"] == 1
    item = result["items"][0]
    assert item["bvid"] == "BV1EHbhz6EHw"
    assert item["title"] == "手搓降调版晴天伴奏"
    assert item["author"] == "Oo柯蟠桃oO"
    assert item["cover"] == "https://i2.hdslb.com/bfs/archive/cover.jpg"
    assert item["duration"] == 294
    assert item["play_count"] == 232


def test_search_rejects_an_empty_keyword_without_calling_out():
    bridge, session = make_bridge()
    result = bridge.search("   ")
    assert result["success"] is False
    assert result["error_key"] == "player.search_empty"
    assert session.calls == []


def test_search_maps_a_partition_id_onto_the_partition_key():
    bridge, session = make_bridge()
    bridge.search("晴天", category="28")
    assert search_call(session)["params"]["tids"] == 28


def test_search_maps_a_partition_name_onto_the_partition_key():
    bridge, session = make_bridge()
    bridge.search("晴天", category="music")
    assert search_call(session)["params"]["tids"] == 28


def test_search_refuses_an_unknown_partition():
    bridge, session = make_bridge()
    result = bridge.search("晴天", category="nonsense")
    assert result["success"] is False
    assert result["error_key"] == "error.unknown"
    assert session.calls == []


def test_search_maps_the_sort_names_onto_the_api_orders():
    bridge, session = make_bridge()
    bridge.search("晴天", order="play")
    assert search_call(session)["params"]["order"] == "click"
    bridge.search("晴天", order="date")
    assert search_call(session)["params"]["order"] == "pubdate"
    bridge.search("晴天", order="default")
    assert search_call(session)["params"]["order"] == "totalrank"


def test_search_passes_the_page_through():
    bridge, session = make_bridge()
    result = bridge.search("晴天", page=3, page_size=20)
    assert result["page"] == 3
    assert result["page_size"] == 20
    params = search_call(session)["params"]
    assert params["page"] == 3
    assert params["page_size"] == 20


def test_search_clamps_the_page_size():
    bridge, session = make_bridge()
    result = bridge.search("晴天", page_size=500)
    assert result["page_size"] == 50
    assert search_call(session)["params"]["page_size"] == 50


def test_search_survives_a_dead_network():
    bridge, _ = make_bridge(routes={}, default=ConnectionError("boom"))
    result = bridge.search("晴天")
    assert result["success"] is True
    assert result["items"] == []
    assert result["count"] == 0


def test_search_survives_an_api_refusal():
    bridge, _ = make_bridge({
        "/x/frontend/finger/spi": SPI_PAYLOAD,
        "/x/web-interface/nav": NAV_PAYLOAD,
        "/x/web-interface/wbi/search/type": {"code": -412, "message": "请求被拦截"},
    })
    result = bridge.search("晴天")
    assert result["success"] is True
    assert result["items"] == []


# ----------------------------------------------------------------- partitions

def test_partitions_list_the_id_and_the_name_of_each_one():
    bridge, _ = make_bridge()
    result = bridge.partitions()
    assert result["success"] is True
    partitions = result["partitions"]
    assert result["count"] == len(partitions)
    by_key = {item["key"]: item for item in partitions}
    assert by_key["music"]["rid"] == 28
    assert by_key["music"]["name"] == "音乐"
    assert by_key["all"]["rid"] == 0
    assert by_key["music_video"]["rid"] == 29


def test_partitions_never_call_out():
    bridge, session = make_bridge()
    bridge.partitions()
    assert session.calls == []


# -------------------------------------------------------------------- popular

def test_popular_of_the_whole_site():
    bridge, session = make_bridge()
    result = bridge.popular(rid=0)
    assert result["success"] is True
    assert result["rid"] == 0
    assert result["count"] == 1
    assert result["items"][0]["bvid"] == "BV1popular11"
    call = [c for c in session.calls if "popular" in c["url"]][-1]
    assert call["params"]["pn"] == 1
    assert call["params"]["ps"] == 30


def test_popular_of_the_music_partition_uses_the_partition_feed():
    bridge, session = make_bridge()
    result = bridge.popular(rid=28)
    assert result["success"] is True
    assert result["items"][0]["bvid"] == "BV1EHbhz6EHw"
    params = search_call(session)["params"]
    assert params["tids"] == 28
    assert params["order"] == "click"


def test_popular_paginates():
    bridge, session = make_bridge()
    result = bridge.popular(rid=0, page=2, page_size=10)
    assert result["page"] == 2
    assert result["page_size"] == 10
    call = [c for c in session.calls if "popular" in c["url"]][-1]
    assert call["params"]["pn"] == 2
    assert call["params"]["ps"] == 10


def test_popular_refuses_an_unknown_partition():
    bridge, session = make_bridge()
    result = bridge.popular(rid=999)
    assert result["success"] is False
    assert result["error_key"] == "error.unknown"
    assert session.calls == []


def test_popular_survives_a_dead_network():
    bridge, _ = make_bridge(routes={}, default=ConnectionError("boom"))
    result = bridge.popular(rid=0)
    assert result["success"] is True
    assert result["items"] == []


# --------------------------------------------------------------------- audio

def test_audio_url_resolves_the_stream():
    bridge, _ = make_bridge()
    result = bridge.audio_url("BV1EHbhz6EHw")
    assert result["success"] is True
    assert result["url"] == "https://upos.example/high.m4s"
    assert result["mime"] == "audio/mp4"
    assert result["quality"] == 30280
    assert result["need_referer"] is True
    assert result["bvid"] == "BV1EHbhz6EHw"


def test_audio_url_translates_an_api_failure():
    bridge, _ = make_bridge({
        "/x/web-interface/view": VIEW_PAYLOAD,
        "/x/player/wbi/playurl": {"code": -403, "message": "访问权限不足"},
    })
    result = bridge.audio_url("BV1EHbhz6EHw")
    assert result["success"] is False
    assert result["error_key"] == "error.unknown"
    assert result["reason"] == "api_error"
    assert result["message"] == "访问权限不足"


def test_every_error_key_exists_in_the_catalogue(fresh_i18n):
    """A key that is not in the catalogue shows up raw in the UI."""
    bridge, _ = make_bridge()
    failing, _ = make_bridge({
        "/x/web-interface/view": VIEW_PAYLOAD,
        "/x/player/wbi/playurl": {"code": -403, "message": "访问权限不足"},
    })
    failures = [
        bridge.search(""),
        bridge.search("晴天", category="nonsense"),
        bridge.popular(rid=999),
        bridge.audio_url(""),
        failing.audio_url("BV1EHbhz6EHw"),
    ]
    for failure in failures:
        assert failure["success"] is False
        assert failure["error_key"] in fresh_i18n.get_flat_translations()


def test_audio_url_translates_a_missing_cid():
    bridge, _ = make_bridge({"/x/web-interface/view": {"code": 61001}})
    result = bridge.audio_url("BV1nope")
    assert result["success"] is False
    assert result["error_key"] == "error.reason.song_not_found"
    assert result["reason"] == "no_cid"


def test_audio_url_refuses_an_empty_bvid_without_calling_out():
    bridge, session = make_bridge()
    result = bridge.audio_url("")
    assert result["success"] is False
    assert result["error_key"] == "error.reason.song_not_found"
    assert result["reason"] == "invalid_bvid"
    assert session.calls == []


def test_audio_url_survives_a_dead_network():
    bridge, _ = make_bridge(routes={}, default=ConnectionError("boom"))
    result = bridge.audio_url("BV1EHbhz6EHw")
    assert result["success"] is False
    assert result["error_key"] == "error.reason.song_not_found"


# ----------------------------------------------------------- the desktop side

def test_the_bridge_methods_delegate_to_the_source(bridge):
    """The GuiBridge methods must not re-implement the source."""
    from src.gui.bilibili_bridge import BilibiliBridge as Source

    assert isinstance(bridge.bilibili, Source)

    bridge.bilibili, session = make_bridge()
    result = bridge.search_bilibili_tracks("晴天", category="music", order="play")
    assert result["success"] is True
    assert result["count"] == 1
    assert search_call(session)["params"]["tids"] == 28

    bridge.bilibili, session = make_bridge()
    assert bridge.get_bilibili_partitions()["success"] is True

    bridge.bilibili, session = make_bridge()
    assert bridge.get_bilibili_popular(rid=0)["count"] == 1

    bridge.bilibili, session = make_bridge()
    assert bridge.get_bilibili_audio_url("BV1EHbhz6EHw")["url"] == "https://upos.example/high.m4s"


def test_the_bridge_methods_add_tracks_in_the_player_shape(bridge):
    bridge.bilibili, _ = make_bridge()
    result = bridge.search_bilibili_tracks("晴天")
    track = result["tracks"][0]
    assert track["id"] == "BV1EHbhz6EHw"
    assert track["key"] == "bilibili:BV1EHbhz6EHw"
    assert track["source"] == "bilibili"
    assert track["name"] == "手搓降调版晴天伴奏"
    assert track["artists"] == "Oo柯蟠桃oO"
    assert track["album"] == "原创音乐"
    assert track["cover_url"] == "https://i2.hdslb.com/bfs/archive/cover.jpg"
    assert track["duration"] == 294
    assert track["play_count"] == 232
    assert track["url"] == "https://www.bilibili.com/video/BV1EHbhz6EHw"


def test_the_bridge_methods_keep_the_failure_payload(bridge):
    bridge.bilibili, _ = make_bridge()
    result = bridge.search_bilibili_tracks("")
    assert result["success"] is False
    assert result["error_key"] == "player.search_empty"
    assert result["tracks"] == []


def test_every_bridge_method_answers_a_dictionary(bridge):
    """The webview can only carry JSON -- every answer must be a dict."""
    bridge.bilibili, _ = make_bridge()
    answers = [
        bridge.search_bilibili_tracks("晴天"),
        bridge.get_bilibili_partitions(),
        bridge.get_bilibili_popular(rid=28),
        bridge.get_bilibili_audio_url("BV1EHbhz6EHw"),
    ]
    for answer in answers:
        assert isinstance(answer, dict)
        assert "success" in answer


@pytest.mark.parametrize("method,arguments", [
    ("search", ("晴天",)),
    ("partitions", ()),
    ("popular", (28,)),
    ("audio_url", ("BV1EHbhz6EHw",)),
])
def test_the_source_methods_exist_on_the_bridge(method, arguments):
    source, _ = make_bridge()
    assert callable(getattr(source, method))
    answer = getattr(source, method)(*arguments)
    assert isinstance(answer, dict)
    assert "success" in answer


# ------------------------------------------------------- 缓存与它的失效
# 收藏夹、账号信息、合集都要缓存，但写操作之后必须真的清掉——
# 否则用户收藏了新视频，看到的还是收藏前的列表。

class FakeMetaCache:
    """假的磁盘缓存：记住写进去的东西。"""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], object] = {}

    def get(self, kind: str, key: str):
        return self.items.get((kind, key))

    def set(self, kind: str, key: str, value, ttl: float) -> None:
        self.items[(kind, key)] = value

    def discard(self, kind: str, key: str) -> None:
        self.items.pop((kind, key), None)

    def discard_prefix(self, kind: str, prefix: str) -> int:
        gone = 0
        for entry in list(self.items):
            if entry[0] == kind and entry[1].startswith(prefix):
                del self.items[entry]
                gone += 1
        return gone

    def clear(self, kind: str | None = None) -> int:
        gone = 0
        for entry in list(self.items):
            if kind is None or entry[0] == kind:
                del self.items[entry]
                gone += 1
        return gone


LOGGED_IN_NAV = {
    "code": 0,
    "data": {
        "isLogin": True,
        "mid": 1946836486,
        "uname": "深空遗尘",
        "face": "https://i0.hdslb.com/bfs/face/owner.jpg",
        "level_info": {"current_level": 6},
        "vipStatus": 1,
        "vipLabel": "年度大会员",
        "money": 42,
    },
}

FAVORITE_ROUTES = {
    "/x/web-interface/nav": LOGGED_IN_NAV,
    # 写操作之前要先问一次视频详情拿 aid。
    "/x/web-interface/view": {
        "code": 0,
        "data": {"bvid": "BV1EHbhz6EHw", "aid": 11,
                 "title": "收藏的视频", "pic": "//i0.hdslb.com/bfs/archive/v.jpg"},
    },
    "/x/v3/fav/folder/created/list-all": {
        "code": 0,
        "data": {"list": [{"id": "1331779786", "title": "默认收藏夹",
                           "media_count": 383,
                           "cover": "http://archive.biliimg.com/bfs/archive/c.jpg"}]},
    },
    "/x/v3/fav/resource/list": {
        "code": 0,
        "data": {"medias": [{"id": 11, "bvid": "BV1EHbhz6EHw", "title": "收藏的视频",
                             "cover": "http://archive.biliimg.com/bfs/archive/v.jpg",
                             "duration": 294, "upper": {"mid": 7, "name": "UP"},
                             "cnt_info": {"play": 4567, "danmaku": 0, "collect": 0}}],
                 "has_more": False},
    },
    # 三个写操作的路由。
    "/x/v3/fav/resource/deal": {"code": 0, "data": {}},
    "/x/v3/fav/resource/move": {"code": 0, "data": {}},
    "/x/v3/fav/resource/copy": {"code": 0, "data": {}},
    "/x/v3/fav/resource/batch-del": {"code": 0, "data": {}},
}


def make_cached_bridge(routes=None):
    """一个用假缓存的 bridge。"""
    bridge, session = make_bridge(routes or FAVORITE_ROUTES)
    bridge._cache._cache = FakeMetaCache()
    return bridge, session


def test_the_favourite_video_keeps_its_play_count():
    """收藏夹接口的播放数在 cnt_info.play；少了它卡片上全是 0 播放。"""
    bridge, session = make_bridge(FAVORITE_ROUTES)
    bridge._client.set_cookie("SESSDATA=x; DedeUserID=1946836486")

    result = bridge.favorite_videos("1331779786")

    assert result["success"] is True
    assert result["items"][0]["play_count"] == 4567


def test_video_stat_carries_whether_the_video_is_liked():
    bridge, session = make_bridge({
        "/x/web-interface/nav": LOGGED_IN_NAV,
        "/x/web-interface/view": {
            "code": 0,
            "data": {"bvid": "BV1EHbhz6EHw", "aid": 11, "stat": {"view": 10}},
        },
        "/x/web-interface/archive/relation": {"code": 0, "data": {"like": 1}},
    })
    bridge._client.set_cookie("SESSDATA=x; DedeUserID=1946836486")

    result = bridge.video_stat("BV1EHbhz6EHw")

    assert result["success"] is True
    assert result["liked"] is True


def test_the_account_is_cached_and_the_cache_is_dropped_on_a_refresh():
    bridge, session = make_cached_bridge()
    bridge._client.set_cookie("SESSDATA=x; DedeUserID=1946836486")

    first = bridge.account()
    assert first["logged_in"] is True
    assert first["uname"] == "深空遗尘"
    assert first["face"] == "https://i0.hdslb.com/bfs/face/owner.jpg"

    # 第二次不打网络
    calls_after_first = len(session.calls)
    second = bridge.account()
    assert second["uname"] == "深空遗尘"
    assert len(session.calls) == calls_after_first

    # 用户点了刷新：必须真的去问一次
    bridge.account(refresh=True)
    assert len(session.calls) > calls_after_first


def test_the_logout_drops_the_account_cache():
    """登出后留着缓存，下一个登录的人会看到上一个人的头像。"""
    bridge, _session = make_cached_bridge()
    bridge._client.set_cookie("SESSDATA=x; DedeUserID=1946836486")
    bridge.account()
    assert bridge._cache.get("account", "current") is not None

    bridge.logout()

    assert bridge._cache.get("account", "current") is None


def test_favouriting_a_video_drops_the_folder_cache():
    """收藏完必须重取收藏夹，否则界面显示的还是收藏前的列表。"""
    bridge, _session = make_cached_bridge()
    bridge._client.set_cookie("SESSDATA=x; DedeUserID=1946836486")
    bridge.favorites()
    bridge.favorite_videos("1331779786")
    assert bridge._cache.get("folders", "all") is not None
    assert bridge._cache.get("folder_items", "1331779786|1|30") is not None

    bridge.favorite_video("BV1EHbhz6EHw", "1331779786")

    assert bridge._cache.get("folders", "all") is None
    assert bridge._cache.get("folder_items", "1331779786|1|30") is None


def test_favouriting_into_several_folders_drops_the_cache_too():
    """批量收藏走的是另一个接口，它也得清缓存。"""
    bridge, _session = make_cached_bridge()
    bridge._client.set_cookie("SESSDATA=x; DedeUserID=1946836486")
    bridge.favorites()
    bridge.favorite_videos("1331779786")

    bridge.favorite_video_multi("BV1EHbhz6EHw", ["1331779786"], [])

    assert bridge._cache.get("folders", "all") is None
    assert bridge._cache.get("folder_items", "1331779786|1|30") is None


def test_moving_a_video_drops_the_cache_too():
    bridge, _session = make_cached_bridge()
    bridge._client.set_cookie("SESSDATA=x; DedeUserID=1946836486")
    bridge.favorites()
    bridge.favorite_videos("1331779786")

    bridge.favorite_move("1331779786", "4059050486", [11])

    assert bridge._cache.get("folders", "all") is None
    assert bridge._cache.get("folder_items", "1331779786|1|30") is None


def test_removing_a_video_drops_the_cache_too():
    bridge, _session = make_cached_bridge()
    bridge._client.set_cookie("SESSDATA=x; DedeUserID=1946836486")
    bridge.favorites()
    bridge.favorite_videos("1331779786")

    bridge.favorite_batch_delete("1331779786", [11])

    assert bridge._cache.get("folders", "all") is None
    assert bridge._cache.get("folder_items", "1331779786|1|30") is None


# ------------------------------------------------------------------- 私信图片
def test_send_image_message_returns_the_picture_url(tmp_path):
    """桥接层要把图片地址带回去：界面上要用它显示刚发出去的那张图。"""
    picture = tmp_path / "shot.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\n")
    bridge, session = make_bridge({
        "/x/dynamic/feed/draw/upload_bfs": {
            "code": 0,
            "data": {
                "image_url": "https://i0.hdslb.com/bfs/im/up.jpg",
                "image_width": 1024,
                "image_height": 768,
                "img_size": 40960,
            },
        },
        "/web_im/v1/web_im/send_msg": {"code": 0, "data": {}},
    })
    bridge._client.set_cookie(
        "SESSDATA=x; bili_jct=csrf; DedeUserID=42; buvid3=B")

    result = bridge.send_image_message("123", str(picture), session_id="900")

    assert result["success"] is True
    assert result["message"] == ""
    assert result["image_url"] == "https://i0.hdslb.com/bfs/im/up.jpg"
    # 上传走 multipart，文件部分的字段名是 file_up
    uploads = [call for call in session.calls if "upload_bfs" in call["url"]]
    assert uploads, "应该上传过一次"
    assert uploads[0]["files"] == ["file_up"]
    # 消息是以图片类型发出去的
    sends = [call for call in session.calls if "send_msg" in call["url"]]
    assert sends
    assert sends[-1]["params"]["msg[msg_type]"] == "2"
    assert json.loads(sends[-1]["params"]["msg[content]"])["url"] == (
        "https://i0.hdslb.com/bfs/im/up.jpg")


def test_send_image_message_reports_a_failure():
    bridge, _session = make_bridge({
        "/x/dynamic/feed/draw/upload_bfs": {"code": -400, "message": "文件不合法"},
        "/web_im/v1/web_im/send_msg": {"code": 0, "data": {}},
    })
    bridge._client.set_cookie(
        "SESSDATA=x; bili_jct=csrf; DedeUserID=42; buvid3=B")

    result = bridge.send_image_message("123", "/tmp/没有这个文件.png")

    assert result["success"] is False
    assert result["message"]
