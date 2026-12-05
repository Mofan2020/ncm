"""ncmbk 备份里的晋江那一节。

要验的三件事：

* 导出的文件里有晋江的收藏、阅读历史、阅读进度、下载记录；
* 导入的时候把它们写回本地；
* **导入不发任何网络请求**——晋江没有账号，那些数据本来就只在本机。

最后一件事用「没有 session 可用」来证明：导入一个备份不应该因为拿不到
客户端而失败。
"""
from __future__ import annotations

from pathlib import Path

from src.core import backup
from src.core.backup import (
    BACKUP_FORMAT,
    BACKUP_VERSION,
    apply_import,
    export_jjwxc_data,
    plan_import,
    read_backup_file,
    write_backup_file,
)
from src.core.jjwxc_store import JjwxcStore


class FakeStore:
    """假 store：记下合并了些什么。"""

    def __init__(self, favorites=None, history=None, progress=None, downloads=None):
        self.state = {
            "favorites": list(favorites or []),
            "history": list(history or []),
            "progress": list(progress or []),
            "downloads": list(downloads or []),
        }
        self.merged = {}

    def exportable_state(self):
        return {key: list(value) for key, value in self.state.items()}

    def _merge(self, name, entries):
        self.merged[name] = list(entries or [])
        return len(self.merged[name])

    def merge_favorites(self, entries):
        return self._merge("favorites", entries)

    def merge_history(self, entries):
        return self._merge("history", entries)

    def merge_progress(self, entries):
        return self._merge("progress", entries)

    def merge_downloads(self, entries):
        return self._merge("downloads", entries)


def _sample_store():
    return FakeStore(
        favorites=[{"novel_id": "123", "title": "某书", "author": "某人",
                    "cover": "https://x/c.jpg", "tags": ["古言"], "added": 100.0}],
        history=[{"novel_id": "123", "chapter_id": "45", "chapter_title": "第一章",
                  "read_at": 200.0}],
        progress=[{"novel_id": "123", "chapter_id": "45", "percent": 0.5,
                   "updated": 300.0}],
        downloads=[{"novel_id": "123", "path": "/tmp/某书.txt", "chapters": 12,
                    "updated": 400.0}],
    )


def test_export_picks_up_every_part():
    section = export_jjwxc_data(_sample_store())
    assert section["errors"] == []
    assert section["favorites"][0]["novel_id"] == "123"
    assert section["favorites"][0]["tags"] == ["古言"]
    assert section["history"][0]["chapter_id"] == "45"
    assert section["progress"][0]["percent"] == 0.5
    assert section["downloads"][0]["path"] == "/tmp/某书.txt"


def test_export_skips_broken_rows():
    store = FakeStore(
        favorites=[{"title": "没有编号"}, {"novel_id": "1", "title": "好的"}],
        history=[{"novel_id": "1"}, "不是字典"],
        progress=[{"novel_id": "1"}],
        downloads=[{"path": "/tmp/x.txt"}],
    )
    section = export_jjwxc_data(store)
    assert len(section["favorites"]) == 1
    assert section["history"] == []
    assert section["progress"] == []
    assert section["downloads"] == []


def test_export_survives_a_broken_store():
    class BrokenStore:
        def exportable_state(self):
            raise RuntimeError("磁盘坏了")

    section = export_jjwxc_data(BrokenStore())
    assert section["favorites"] == []
    assert section["progress"] == []
    assert section["errors"]


def test_export_reports_progress():
    seen = []
    export_jjwxc_data(FakeStore(), progress=lambda p, c, t: seen.append(p))
    assert seen
    assert seen[0] == "jjwxc"


def test_export_only_writes_the_picked_sections():
    section = export_jjwxc_data(_sample_store(), sections=["jjwxc.favorites"])
    assert section["favorites"]
    assert section["history"] == []
    assert section["progress"] == []
    assert section["downloads"] == []


def test_roundtrip_through_a_backup_file(tmp_path: Path):
    payload = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "jjwxc": export_jjwxc_data(_sample_store()),
    }
    path = tmp_path / "backup.ncmbk"
    write_backup_file(path, payload)
    loaded = read_backup_file(path)
    assert len(loaded["jjwxc"]["favorites"]) == 1
    assert loaded["jjwxc"]["progress"][0]["percent"] == 0.5


def test_the_sections_are_listed():
    keys = backup.ALL_SECTIONS
    for key in ("jjwxc.favorites", "jjwxc.history", "jjwxc.progress",
                "jjwxc.downloads"):
        assert key in keys
    section = backup.SECTION_BY_KEY["jjwxc.progress"]
    assert section.group == "jjwxc"
    assert section.path == ("jjwxc", "progress")


def test_keep_sections_keeps_only_the_picked_jjwxc_part():
    payload = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "jjwxc": {"favorites": [{"novel_id": "1"}], "history": [],
                  "progress": [], "downloads": []},
    }
    out = backup.keep_sections(payload, ["jjwxc.favorites"])
    assert out["jjwxc"] == {"favorites": [{"novel_id": "1"}]}


def test_plan_reports_the_jjwxc_section():
    payload = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "jjwxc": export_jjwxc_data(_sample_store()),
    }
    plan = plan_import(_NoApi(), payload, uid="")
    assert plan["jjwxc"]["available"] is True
    assert plan["jjwxc"]["favorite_count"] == 1
    assert plan["jjwxc"]["progress_count"] == 1
    assert plan["jjwxc"]["download_count"] == 1


def test_plan_without_the_section_is_not_available():
    plan = plan_import(_NoApi(), {"format": BACKUP_FORMAT,
                                  "version": BACKUP_VERSION}, uid="")
    assert plan["jjwxc"]["available"] is False
    assert plan["jjwxc"]["favorites"] == []


def test_apply_writes_everything_back_without_a_session():
    """没有网易云会话也照样把晋江那一节写回本地。"""
    store = FakeStore()
    payload = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "jjwxc": export_jjwxc_data(_sample_store()),
    }
    plan = plan_import(_NoApi(), payload, uid="")
    result = apply_import(_NoApi(), payload, plan, {}, jjwxc=store)
    assert result["ok"] is True
    assert result["jjwxc"]["favorites_added"] == 1
    assert result["jjwxc"]["history_added"] == 1
    assert result["jjwxc"]["progress_added"] == 1
    assert result["jjwxc"]["downloads_added"] == 1
    assert store.merged["progress"][0]["percent"] == 0.5


def test_apply_without_a_store_does_not_fail():
    payload = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "jjwxc": export_jjwxc_data(_sample_store()),
    }
    plan = plan_import(_NoApi(), payload, uid="")
    result = apply_import(_NoApi(), payload, plan, {}, jjwxc=None)
    assert result["ok"] is True
    assert result["jjwxc"]["favorites_added"] == 0


def test_apply_skips_a_section_the_backup_does_not_have():
    store = FakeStore()
    payload = {"format": BACKUP_FORMAT, "version": BACKUP_VERSION}
    plan = plan_import(_NoApi(), payload, uid="")
    result = apply_import(_NoApi(), payload, plan, {}, jjwxc=store)
    assert result["jjwxc"]["favorites_added"] == 0
    assert store.merged == {}


def test_real_store_round_trip(tmp_path: Path):
    """真 store：导出一份再导回去，进度还在。"""
    source = JjwxcStore(tmp_path / "source.json")
    source.set_favorite("1", True, {"title": "甲"})
    source.record_reading("1", "10", {"chapter_title": "第一章"})
    source.set_progress("1", "10", percent=0.6)
    source.record_download("1", "/tmp/甲.txt", chapters=3)

    payload = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "jjwxc": export_jjwxc_data(source),
    }
    plan = plan_import(_NoApi(), payload, uid="")
    target = JjwxcStore(tmp_path / "target.json")
    result = apply_import(_NoApi(), payload, plan, {}, jjwxc=target)
    assert result["jjwxc"]["favorites_added"] == 1
    assert target.is_favorite("1") is True
    assert target.progress("1")["percent"] == 0.6
    assert target.download("1")["chapters"] == 3


class _NoApi:
    """网易云那边的假客户端：没有会话的时候什么都不会被调用。"""

    def get_user_playlists_all(self, uid, fresh=False):
        raise AssertionError("晋江那一节不该发任何请求")

    def get_liked_ids(self, uid):
        raise AssertionError("晋江那一节不该发任何请求")
