"""番剧的弹幕，和批量下载。

**重点测三件事。**

1. **集数对不对。** 番剧在 B 站上是按季和集组织的，规则站给的是「第 3 集」
   这样的标题，两边要能对上。对不上的时候宁可按顺序猜，也要标出来是猜的。
2. **oid 用的是 ep_id。** 弹幕接口对番剧收的是 ep_id（也就是 aid），不是
   cid——传错了接口不报错，只是安静地返回空，看着像「没有弹幕」。
3. **批量下载真的入队了。** 勾几集、按一次，每一集都该在队列里，而且带
   上了自己的弹幕。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from src.core.bangumi_danmaku import (
    BangumiDanmaku,
    episode_number,
    save_danmaku_file,
)


# ------------------------------------------------------------------ 集数
@pytest.mark.parametrize("text,expected", [
    ("第 3 集", 3),
    ("第3话", 3),
    ("03", 3),
    ("12.5话", 12.5),
    ("EP07", 7),
    ("【字幕组】第12集 1080P", 12),
    ("", None),
    ("特别篇", None),
    ("预告", None),
])
def test_the_episode_number_is_read_out_of_the_title(text, expected):
    assert episode_number(text) == expected


# ------------------------------------------------------------------ 假 B 站
class FakeBiliClient:
    """只回答搜番剧和取选集两个接口。"""

    def __init__(self, seasons=None, episodes=None):
        self.seasons = seasons or []
        self.episodes = episodes or {}
        self.searched: list[str] = []

    def search_pgc(self, keyword, page=1, page_size=20):
        self.searched.append(keyword)
        return list(self.seasons)

    def bangumi_season(self, season_id):
        return {"success": True, "season_id": int(season_id),
                "title": "某番", "cover": "",
                "episodes": list(self.episodes.get(str(season_id), []))}


class FakeReader:
    """弹幕读取器。记下每次拿到的标识。"""

    def __init__(self, items=None):
        self.items = items if items is not None else [
            {"time": 1.5, "mode": 1, "color": 16777215, "text": "2333"},
        ]
        self.calls: list[tuple[str, int]] = []

    def danmaku(self, bvid, cid=0, segments=0):
        self.calls.append((bvid, int(cid)))
        return {"success": True, "items": list(self.items),
                "count": len(self.items), "mask": {}, "message": ""}


def make_danmaku(seasons, episodes, items=None):
    helper = BangumiDanmaku(FakeBiliClient(seasons, episodes))
    helper._reader = FakeReader(items)
    return helper


EPISODES = {
    "100": [
        {"ep_id": 9001, "aid": 9001, "cid": 7001, "title": "1",
         "long_title": "第1话 开场"},
        {"ep_id": 9002, "aid": 9002, "cid": 7002, "title": "2",
         "long_title": "第2话"},
        {"ep_id": 9003, "aid": 9003, "cid": 7003, "title": "3",
         "long_title": "第3话 结局"},
    ]
}


# ------------------------------------------------------------------ 找番
def test_the_season_with_the_same_title_wins():
    helper = make_danmaku(
        [{"season_id": 1, "title": "别的番"}, {"season_id": 100, "title": "葬送的芙莉莲"}],
        EPISODES)
    seasons = helper.search_seasons("葬送的芙莉莲")
    assert seasons[0]["season_id"] == 100


def test_the_episode_is_matched_by_its_number():
    helper = make_danmaku([{"season_id": 100, "title": "葬送的芙莉莲"}], EPISODES)
    episode, how = helper.match_episode(EPISODES["100"], "第 3 集", 0)
    assert episode["aid"] == 9003
    assert how == "number"


def test_the_position_is_only_a_fallback():
    """集数认不出来时按顺序来，但要标出来是按顺序猜的。"""
    helper = make_danmaku([{"season_id": 100, "title": "x"}], EPISODES)
    episode, how = helper.match_episode(EPISODES["100"], "特别篇", 1)
    assert episode["aid"] == 9002
    assert how == "index"


# ------------------------------------------------------------------ 读弹幕
def test_the_danmaku_is_read_with_the_episode_id():
    """oid 必须是 ep_id（番剧的 aid），不是 cid。"""
    helper = make_danmaku([{"season_id": 100, "title": "x"}], EPISODES)
    result = helper.danmaku("某番", "第 2 集", 0)
    assert result["success"] is True
    assert result["count"] == 1
    # (标识, oid)
    assert helper.reader.calls == [("9002", 9002)]
    assert result["episode"]["cid"] == 7002


def test_a_show_that_is_not_on_bilibili_says_so():
    helper = make_danmaku([], {})
    result = helper.danmaku("查无此番", "第 1 集", 0)
    assert result["success"] is False
    assert result["items"] == []
    assert "搜不到" in result["message"]


def test_an_empty_title_is_refused():
    helper = make_danmaku([{"season_id": 100, "title": "x"}], EPISODES)
    result = helper.danmaku("", "第 1 集", 0)
    assert result["success"] is False


def test_the_next_season_is_tried_when_the_episode_does_not_match():
    """第一季里对不上，就看下一季——同一部番在 B 站上常有不同版本。"""
    seasons = [{"season_id": 100, "title": "某番"}, {"season_id": 200, "title": "某番"}]
    episodes = dict(EPISODES)
    episodes["200"] = [{"ep_id": 9109, "aid": 9109, "cid": 7109,
                         "title": "9", "long_title": "第9话"}]
    helper = make_danmaku(seasons, episodes)
    result = helper.danmaku("某番", "第 9 话", 0)
    assert result["success"] is True
    assert result["season_id"] == 200


# ------------------------------------------------------------------ 存盘
def test_the_danmaku_file_is_json(tmp_path: Path):
    path = save_danmaku_file([{"time": 1, "text": "2333"}], tmp_path / "a.danmaku.json")
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    assert payload["format"] == "skycmedia-danmaku"
    assert payload["count"] == 1
    assert payload["items"][0]["text"] == "2333"


def test_an_empty_danmaku_still_writes_a_file(tmp_path: Path):
    path = save_danmaku_file([], tmp_path / "b.danmaku.json")
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    assert payload["count"] == 0


# ------------------------------------------------------------------ 批量下载
class FakeSettings:
    """只给批量下载要用的那几项。"""

    class bangumi:  # noqa: N801 - 模仿 dataclass 的样子
        stream_patterns: list[str] = []
        ech_enabled = False
        ech_curl = ""
        skip_ssl_verify = False
        request_interval = 0.0
        auto_mirror = False
        rule_repos: list[str] = []
        active_rule = "规则A"

    def update_bangumi(self, **kwargs: Any) -> None:
        for key, value in kwargs.items():
            setattr(self.bangumi, key, value)


def make_bridge(tmp_path: Path, *, reader_items=None):
    """一个只够批量下载用的 bridge。"""
    from src.gui.bangumi_bridge import BangumiBridge

    bridge = BangumiBridge()
    bridge.set_settings(FakeSettings())
    bridge._downloader = _FakeDownloader(tmp_path)
    bridge._queue = _FakeQueue()
    helper = make_danmaku([{"season_id": 100, "title": "某番"}], EPISODES,
                           reader_items)
    bridge.set_bilibili(helper.client)
    bridge._danmaku = helper
    # 规则和取页器都是假的：这一段只测「勾选 → 入队」这条路。
    bridge._load_rule = lambda **kwargs: _FakeRule()
    bridge._source_fetcher = lambda **kwargs: None
    return bridge


class _FakeRule:
    name = "规则A"
    referer = ""
    base_url = "https://x.test"


class _FakeDownloader:
    def __init__(self, tmp_path: Path):
        self.download_dir = tmp_path
        self.calls: list[tuple[str, str, list]] = []

    def save_url(self, url, filename="", danmaku=None):
        self.calls.append((url, filename, list(danmaku or [])))
        return {"success": True, "path": filename, "size": 1, "url": url}

    def cancel(self):
        pass

    def reset(self):
        pass


class _FakeQueue:
    def __init__(self):
        self.tasks: list[dict] = []

    def enqueue(self, url, filename="", label="", danmaku=None):
        if not str(url).startswith("http"):
            return {"success": False, "error": "bad_url"}
        self.tasks.append({"url": url, "filename": filename, "label": label,
                           "danmaku": list(danmaku or [])})
        return {"success": True, "id": len(self.tasks) - 1}

    def start(self):
        return True

    def status(self):
        return {"success": True, "tasks": list(self.tasks)}


def test_the_selected_episodes_all_reach_the_queue(tmp_path: Path, monkeypatch):
    """多选集数批量入队：每一集都要在队列里。"""
    bridge = make_bridge(tmp_path)
    monkeypatch.setattr(
        "src.core.bangumi_source.resolve_streams",
        lambda rule, url, fetcher, patterns=None: [
            _FakeStream(f"https://cdn.test/{url.rsplit('/', 1)[-1]}.mp4")])

    result = bridge.enqueue_source_episodes(
        [{"url": "https://x.test/play/1", "title": "第 1 集", "index": 0},
         {"url": "https://x.test/play/2", "title": "第 2 集", "index": 1}],
        rule_name="规则A", title="某番")

    assert result["success"] is True
    assert result["added"] == 2
    assert result["failed"] == 0
    assert len(bridge.queue.tasks) == 2
    assert bridge.queue.tasks[0]["url"].endswith("1.mp4")
    assert bridge.queue.tasks[1]["url"].endswith("2.mp4")


def test_the_danmaku_comes_along_with_the_download(tmp_path: Path, monkeypatch):
    """下下来的片子旁边要有自己的弹幕。"""
    bridge = make_bridge(tmp_path)
    monkeypatch.setattr(
        "src.core.bangumi_source.resolve_streams",
        lambda rule, url, fetcher, patterns=None: [
            _FakeStream("https://cdn.test/a.mp4")])

    result = bridge.enqueue_source_episodes(
        [{"url": "https://x.test/play/1", "title": "第 1 集", "index": 0}],
        rule_name="规则A", title="某番")

    assert result["danmaku"] == 1
    assert bridge.queue.tasks[0]["danmaku"]
    assert bridge.queue.tasks[0]["danmaku"][0]["text"] == "2333"


def test_a_missing_stream_is_reported_not_hidden(tmp_path: Path, monkeypatch):
    """找不到播放地址的那一集要说出来，不能悄悄少下一集。"""
    bridge = make_bridge(tmp_path)
    monkeypatch.setattr("src.core.bangumi_source.resolve_streams",
                        lambda rule, url, fetcher, patterns=None: [])

    result = bridge.enqueue_source_episodes(
        [{"url": "https://x.test/play/1", "title": "第 1 集", "index": 0}],
        rule_name="规则A", title="某番")

    assert result["added"] == 0
    assert result["failed"] == 1
    assert result["problems"]


class _FakeStream:
    def __init__(self, url: str):
        self.url = url
        self.kind = "file"
        self.source = "test"
