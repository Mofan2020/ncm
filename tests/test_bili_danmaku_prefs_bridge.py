"""弹幕的个性化设置在桥接层真的生效。

设置项存在 ``BiliSettings`` 里还不够：桥接层得把它读出来、收下去，
还得在返回弹幕之前按它过滤。这三件事各自会静默失效，所以分开盯。
"""
from __future__ import annotations

import pytest

from src.config import settings as settings_module
from src.config.settings import BiliSettings, Settings
from src.core.bili_cache import BiliCache
from src.gui.bilibili_bridge import BilibiliBridge

ITEMS = [
    {"id": "1", "time": 1.0, "mode": 1, "size": 25, "color": 16777215,
     "text": "普通弹幕", "uid_hash": "u1", "time_stamp": 0, "pool": 0, "action": ""},
    {"id": "2", "time": 2.0, "mode": 5, "size": 18, "color": 16711680,
     "text": "顶部弹幕", "uid_hash": "u2", "time_stamp": 0, "pool": 0, "action": ""},
    {"id": "3", "time": 3.0, "mode": 4, "size": 12, "color": 255,
     "text": "底部广告", "uid_hash": "u3", "time_stamp": 0, "pool": 0, "action": ""},
]


@pytest.fixture(autouse=True)
def clear_bili_cache():
    BiliCache().clear()
    yield
    BiliCache().clear()


@pytest.fixture()
def bili_bridge(monkeypatch):
    """A bridge whose danmaku helper always answers with ITEMS."""
    bridge = BilibiliBridge.__new__(BilibiliBridge)
    bridge._cache = BiliCache()

    class Helper:
        @staticmethod
        def danmaku(bvid, cid=0, **kwargs):
            return {"success": True, "items": [dict(item) for item in ITEMS],
                    "count": len(ITEMS), "mask": {}, "message": ""}

    bridge._helper = lambda class_name: Helper()
    return bridge


def _settings(monkeypatch, **fields) -> None:
    """Point the settings singleton at a BiliSettings with these fields."""
    bili = BiliSettings(**fields)
    whole = Settings()
    whole._data.bili = bili
    monkeypatch.setattr(settings_module, "get_settings", lambda: whole)


def test_without_settings_every_danmaku_comes_through(bili_bridge, monkeypatch):
    _settings(monkeypatch)
    payload = bili_bridge.danmaku("BV1xx411c7mD")
    assert payload["success"] is True
    assert len(payload["items"]) == len(ITEMS)
    assert payload["hidden"] == 0


def test_the_hidden_areas_are_dropped(bili_bridge, monkeypatch):
    _settings(monkeypatch, danmaku_areas=["top"])
    payload = bili_bridge.danmaku("BV1xx411c7mD")
    assert [item["text"] for item in payload["items"]] == ["顶部弹幕"]
    assert payload["hidden"] == 2
    # 总数还是原始的条数，界面好说「按设置藏了几条」。
    assert payload["total"] == len(ITEMS)


def test_the_blocked_words_are_dropped(bili_bridge, monkeypatch):
    _settings(monkeypatch, danmaku_blocked_words=["广告"])
    payload = bili_bridge.danmaku("BV1xx411c7mD")
    assert "底部广告" not in [item["text"] for item in payload["items"]]


def test_the_blocked_users_are_dropped(bili_bridge, monkeypatch):
    _settings(monkeypatch, danmaku_blocked_users=["u2"])
    payload = bili_bridge.danmaku("BV1xx411c7mD")
    assert "顶部弹幕" not in [item["text"] for item in payload["items"]]


def test_the_size_range_is_applied(bili_bridge, monkeypatch):
    _settings(monkeypatch, danmaku_size_min=18)
    payload = bili_bridge.danmaku("BV1xx411c7mD")
    assert [item["text"] for item in payload["items"]] == ["普通弹幕", "顶部弹幕"]


def test_the_duplicates_are_merged(bili_bridge, monkeypatch):
    _settings(monkeypatch, danmaku_merge_mode="same_text")
    payload = bili_bridge.danmaku("BV1xx411c7mD")
    # 三条文字都不一样，合并后还是三条。
    assert len(payload["items"]) == len(ITEMS)


def test_a_broken_setting_does_not_break_the_picture(bili_bridge, monkeypatch):
    """设置写坏了（这里是错的类型），弹幕照样要出来。"""
    _settings(monkeypatch, danmaku_areas=["scroll", 42, None])
    payload = bili_bridge.danmaku("BV1xx411c7mD")
    assert payload["success"] is True
    assert payload["items"]
