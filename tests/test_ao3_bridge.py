"""AO3 桥接层：镜像清单、收藏、导出导入、设置往返。

不碰网络：Ao3Client 用假的 session 换掉 ``_extract`` 那层 —— 这里只测
「桥接层把什么交给前端、存到哪里」，页面解析归 test_ao3.py 管。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from src.core.ao3 import DEFAULT_MIRRORS
from src.core.ao3_store import Ao3Store
from src.gui.ao3_bridge import Ao3Bridge, clean_mirrors


class _StubClient:
    """只记调用、按 canned 返回的客户端替身。"""

    def __init__(self, *, search=None, work=None, chapter=None):
        self.mirrors = list(DEFAULT_MIRRORS)
        self.last_error = ""
        self.last_mirror = None
        self.calls: list[tuple[Any, ...]] = []
        self._search = search
        self._work = work
        self._chapter = chapter

    def search(self, keyword, page=1, sort="", fandom=""):
        self.calls.append(("search", keyword, page, sort, fandom))
        return self._search(keyword, page) if self._search else {
            "success": True, "results": [], "has_more": False, "error": "", "mirror": ""}

    def browse(self, fandom, page=1, sort="updated"):
        self.calls.append(("browse", fandom, page, sort))
        return self._search(fandom, page) if self._search else {
            "success": True, "results": [], "has_more": False, "error": "", "mirror": ""}

    def work(self, work_id):
        self.calls.append(("work", work_id))
        return self._work(work_id) if self._work else {"success": False, "error": "无"}

    def chapter(self, work_id, chapter_id=None):
        self.calls.append(("chapter", work_id, chapter_id))
        return self._chapter(work_id, chapter_id) if self._chapter else {
            "success": True, "title": "Chapter 1", "text": "正文"}


def _bridge(tmp_path: Path, client: _StubClient | None = None) -> Ao3Bridge:
    return Ao3Bridge(client=client or _StubClient(),
                     store=Ao3Store(tmp_path / "ao3.json"))


def test_search_marks_the_locally_favorited_works(tmp_path):
    client = _StubClient(search=lambda _w, _p: {
        "success": True, "has_more": True,
        "results": [{"id": "111", "title": "A"}, {"id": "222", "title": "B"}],
        "error": "", "mirror": "",
    })
    bridge = _bridge(tmp_path, client)
    bridge.set_favorite("111", True, {"title": "A", "author": "x"})

    result = bridge.search("harry", page=2)

    assert client.calls == [("search", "harry", 2, "", "")]
    assert [row["favorite"] for row in result["results"]] == [True, False]


def test_work_and_chapter_pass_through_and_flag_the_favorite(tmp_path):
    client = _StubClient(
        work=lambda wid: {"success": True, "id": wid, "title": "T",
                          "chapter_list": [{"id": "9", "title": "One", "index": 1}],
                          "tags": {"fandoms": ["F"], "freeform": []}},
        chapter=lambda wid, cid: {"success": True, "title": "One", "text": "hello"},
    )
    bridge = _bridge(tmp_path, client)
    bridge.set_favorite("123", True, {"title": "T"})

    detail = bridge.work("123")
    chapter = bridge.chapter("123", "9")

    assert detail["success"] is True and detail["favorite"] is True
    assert detail["chapter_list"][0]["id"] == "9"
    assert chapter == {"success": True, "title": "One", "text": "hello"}
    assert ("chapter", "123", "9") in client.calls


def test_set_favorite_round_trips_into_the_local_json(tmp_path):
    bridge = _bridge(tmp_path)

    saved = bridge.set_favorite(
        "456", True,
        {"title": "Work", "author": "Writer", "fandoms": ["Fandom"],
         "tags": ["Fluff"], "words": 1200, "kudos": 5, "chapters": 2})

    assert saved["success"] is True and saved["favorite"] is True and saved["count"] == 1
    on_disk = json.loads((tmp_path / "ao3.json").read_text(encoding="utf-8"))
    assert on_disk["favorites"][0]["id"] == "456"
    assert on_disk["favorites"][0]["title"] == "Work"
    listing = bridge.favorites()
    assert listing["count"] == 1 and listing["items"][0]["author"] == "Writer"

    removed = bridge.set_favorite("456", False)
    assert removed["success"] is True and removed["favorite"] is False
    assert bridge.favorites()["count"] == 0


def test_set_favorite_rejects_a_non_numeric_id(tmp_path):
    bridge = _bridge(tmp_path)
    bad = bridge.set_favorite("abc", True)
    assert bad["success"] is False
    assert bridge.favorites()["count"] == 0


def test_export_and_import_merge_without_duplicates(tmp_path):
    bridge = _bridge(tmp_path)
    bridge.set_favorite("1", True, {"title": "One"})
    payload = bridge.export_json()
    assert payload["data"]["format"] == "skycmedia-ao3-favorites"
    assert payload["data"]["favorites"][0]["id"] == "1"

    other = _bridge(tmp_path / "other")
    other.set_favorite("2", True, {"title": "Two"})
    merged = other.import_json(payload["data"])
    assert merged["success"] is True and merged["added"] == 1 and merged["count"] == 2
    again = other.import_json(payload["data"])
    assert again["added"] == 0 and again["count"] == 2


def test_import_rejects_a_file_without_a_favorites_list(tmp_path):
    bridge = _bridge(tmp_path)
    bad = bridge.import_json({"favorites": "nope"})
    assert bad["success"] is False
    assert "收藏" in bad["error"]


def test_mirrors_default_to_the_builtin_list(tmp_path):
    bridge = _bridge(tmp_path)
    listing = bridge.mirrors()
    assert listing["mirrors"] == list(DEFAULT_MIRRORS)
    assert len(listing["mirrors"]) >= 3
    # 自带清单里至少三个第三方镜像（官方和官方别名不算镜像站）
    third_party = [m for m in listing["defaults"] if "archiveofourown" not in m]
    assert len(third_party) >= 3


def test_set_mirrors_updates_the_client_and_empty_restores_defaults(tmp_path):
    bridge = _bridge(tmp_path)
    custom = bridge.set_mirrors(["https://a.example", "a.example", "", "https://b.example/"])
    assert custom["custom"] is True
    assert custom["mirrors"] == ["https://a.example", "https://b.example"]
    assert bridge.client.mirrors == ["https://a.example", "https://b.example"]

    reset = bridge.set_mirrors([])
    assert reset["custom"] is False
    assert reset["mirrors"] == list(DEFAULT_MIRRORS)


def test_clean_mirrors_normalises_user_input():
    assert clean_mirrors("  https://x.example/ \n\ny.example\nftp://z") == [
        "https://x.example", "https://y.example"]


def test_gui_bridge_round_trips_the_mirror_setting(bridge):
    """设置存进 settings.yaml 之后重新读回来还是用户填的那份。"""
    bridge.ao3.store = Ao3Store(Path(bridge.settings.config_path).with_name("ao3.json"))

    result = bridge.ao3_set_mirrors(["https://mirror.example"])
    assert result["success"] is True and result["custom"] is True
    assert bridge.settings.ao3.mirrors == ["https://mirror.example"]
    settings_block = bridge.get_settings()["ao3"]
    assert settings_block["mirrors"] == ["https://mirror.example"]
    assert bridge.ao3_mirrors()["mirrors"] == ["https://mirror.example"]

    # 从磁盘重新读一遍（模拟重启）
    bridge.settings.load()
    assert bridge.settings.ao3.mirrors == ["https://mirror.example"]

    # 清空 = 回到默认镜像
    reset = bridge.ao3_set_mirrors([])
    assert reset["custom"] is False
    assert reset["mirrors"] == list(DEFAULT_MIRRORS)
    assert bridge.settings.ao3.mirrors == []


def test_gui_bridge_export_writes_a_readable_file(bridge, tmp_path, monkeypatch):
    bridge.ao3.store = Ao3Store(tmp_path / "ao3.json")
    bridge.ao3.set_favorite("7", True, {"title": "Seven"})

    class _Window:
        def __init__(self):
            self.path = tmp_path / "out.json"

        def create_file_dialog(self, *args, **kwargs):
            return [str(self.path)]

    bridge._window = _Window()
    exported = bridge.ao3_export_favorites()
    assert exported["success"] is True and exported["count"] == 1
    assert json.loads(Path(exported["path"]).read_text(encoding="utf-8"))["favorites"][0]["id"] == "7"

    bridge._window = None
    assert bridge.ao3_export_favorites()["cancelled"] is True


@pytest.mark.parametrize("method", [
    "ao3_search", "ao3_work", "ao3_chapter", "ao3_favorites", "ao3_set_favorite",
    "ao3_export_favorites", "ao3_import_favorites", "ao3_mirrors", "ao3_set_mirrors",
])
def test_gui_bridge_exposes_the_ao3_methods(bridge, method):
    assert callable(getattr(bridge, method))


def test_search_passes_fandom_and_sort_through(tmp_path):
    client = _StubClient(search=lambda _w, _p: {
        "success": True, "results": [], "has_more": False, "error": "", "mirror": ""})
    bridge = _bridge(tmp_path, client)
    bridge.search("", page=3, fandom="鸣潮 | Wuthering Waves", sort="updated")
    assert client.calls == [("search", "", 3, "updated", "鸣潮 | Wuthering Waves")]


def test_browse_fandom_marks_favorites_and_rejects_empty(tmp_path):
    client = _StubClient(search=lambda _w, _p: {
        "success": True, "results": [{"id": "333", "title": "C"}], "has_more": False,
        "error": "", "mirror": ""})
    bridge = _bridge(tmp_path, client)
    bridge.set_favorite("333", True, {"title": "C"})
    result = bridge.browse("鸣潮", page=2, sort="posted")
    assert client.calls == [("browse", "鸣潮", 2, "posted")]
    assert result["results"][0]["favorite"] is True
    empty = bridge.browse("")
    assert empty["success"] is False and "分区" in empty["error"]


def test_fandom_favorites_persist_and_roundtrip(tmp_path):
    store = Ao3Store(tmp_path / "ao3.json")
    bridge = Ao3Bridge(client=_StubClient(), store=store)
    assert bridge.fandoms()["count"] == 0
    assert bridge.set_fandom_favorite("原神", True)["favorite"] is True
    assert bridge.set_fandom_favorite("鸣潮", True)["count"] == 2
    assert bridge.fandoms()["items"][0]["name"] == "鸣潮"
    # 重新打开文件还在
    again = Ao3Store(tmp_path / "ao3.json")
    assert [row["name"] for row in again.fandoms()] == ["鸣潮", "原神"]
    assert again.is_favorite_fandom("原神") is True
    # 取消收藏
    assert bridge.set_fandom_favorite("原神", False)["favorite"] is False
    assert [row["name"] for row in bridge.fandoms()["items"]] == ["鸣潮"]
    # 导出 / 导入带上分区
    exported = bridge.export_json()["data"]
    assert [row["name"] for row in exported["fandoms"]] == ["鸣潮"]
    other = Ao3Bridge(client=_StubClient(), store=Ao3Store(tmp_path / "other.json"))
    imported = other.import_json({"favorites": [], "fandoms": [{"name": "原神"}]})
    assert imported["success"] is True and imported["fandoms_added"] == 1
    assert other.fandoms()["items"][0]["name"] == "原神"
