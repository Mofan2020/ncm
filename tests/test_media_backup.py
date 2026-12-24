"""ncmbk 备份里的 YouTube 与 AO3 本地收藏。

要验的三件事：

* 导出的文件里有两边的收藏，字段够恢复（标题、作者、标签……）；
* 导入的时候写回本地 store，按 id 去重；
* **全程不发任何网络请求**——两边的收藏都只在本机，没登录也能导出、导入。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from src.core import backup
from src.core.ao3_store import Ao3Store
from src.core.backup import (
    BACKUP_FORMAT,
    BACKUP_VERSION,
    apply_import,
    export_ao3_data,
    export_youtube_data,
    plan_import,
    read_backup_file,
    write_backup_file,
)
from src.core.youtube_store import YouTubeStore


class _NoApi:
    """没有会话的网易云客户端：两边的本地收藏不该向它要任何东西。"""

    def get_user_playlists_all(self, uid, fresh=False):
        raise AssertionError("本地收藏不该发任何请求")

    def get_liked_ids(self, uid):
        raise AssertionError("本地收藏不该发任何请求")


def _youtube_store(tmp_path: Path) -> YouTubeStore:
    store = YouTubeStore(tmp_path / "youtube.json")
    store.set_favorite("vid001", True, {
        "title": "Me at the zoo",
        "author": "jawed",
        "duration": 19,
        "thumbnail": "https://i.ytimg.com/vi/vid001/hqdefault.jpg",
        "description": "第一支 YouTube 视频",
    })
    return store


def _ao3_store(tmp_path: Path) -> Ao3Store:
    store = Ao3Store(tmp_path / "ao3.json")
    store.set_favorite("123456", True, {
        "title": "作品甲",
        "author": "作者甲",
        "fandoms": ["Harry Potter"],
        "tags": ["Fluff"],
        "rating": "General Audiences",
        "warnings": ["No Archive Warnings Apply"],
        "summary": "一句话摘要",
        "language": "en",
        "words": 4321,
        "chapters": 3,
        "kudos": 12,
        "hits": 34,
        "bookmarks": 5,
        "updated": "2026-12-01",
    })
    return store


# ------------------------------------------------------------------ 导出


def test_export_youtube_keeps_the_fields_needed_to_restore(tmp_path: Path):
    section = export_youtube_data(_youtube_store(tmp_path))
    assert section["errors"] == []
    assert len(section["favorites"]) == 1
    row = section["favorites"][0]
    assert row["id"] == "vid001"
    assert row["title"] == "Me at the zoo"
    assert row["author"] == "jawed"
    assert row["duration"] == 19
    assert row["thumbnail"].endswith("hqdefault.jpg")


def test_export_ao3_keeps_the_fields_needed_to_restore(tmp_path: Path):
    section = export_ao3_data(_ao3_store(tmp_path))
    assert section["errors"] == []
    row = section["favorites"][0]
    assert row["id"] == "123456"
    assert row["title"] == "作品甲"
    assert row["author"] == "作者甲"
    assert row["fandoms"] == ["Harry Potter"]
    assert row["tags"] == ["Fluff"]
    assert row["words"] == 4321
    assert row["chapters"] == 3
    assert row["updated"] == "2026-12-01"


def test_broken_rows_are_dropped_and_a_broken_store_does_not_stop_the_export():
    class Broken:
        def exportable_state(self):
            raise RuntimeError("boom")

    section = export_youtube_data(Broken())
    assert section["favorites"] == []
    assert section["errors"][0]["section"] == "youtube"

    class Mixed:
        def exportable_state(self):
            return {"favorites": [
                {"id": "", "title": "no id"},
                "not a dict",
                {"id": "ok1", "title": "ok"},
            ]}

    section = export_ao3_data(Mixed())
    assert [row["id"] for row in section["favorites"]] == ["ok1"]


def test_section_selection_only_keeps_the_picked_part(tmp_path: Path):
    # 两份都在同一组：选了 youtube.favorites 就不能把 AO3 也带上。
    youtube = export_youtube_data(_youtube_store(tmp_path),
                                  sections=["youtube.favorites"])
    ao3 = export_ao3_data(_ao3_store(tmp_path), sections=["ao3.favorites"])
    assert len(youtube["favorites"]) == 1
    assert len(ao3["favorites"]) == 1
    none_picked = export_youtube_data(_youtube_store(tmp_path),
                                      sections=["ao3.favorites"])
    assert none_picked["favorites"] == []
    none_ao3 = export_ao3_data(_ao3_store(tmp_path),
                               sections=["youtube.favorites"])
    assert none_ao3["favorites"] == []


def test_progress_is_reported_for_the_new_phases(tmp_path: Path):
    seen: list[tuple[str, int, int]] = []
    export_youtube_data(_youtube_store(tmp_path),
                        progress=lambda *args: seen.append(args))
    export_ao3_data(_ao3_store(tmp_path),
                    progress=lambda *args: seen.append(args))
    assert ("youtube", 0, 1) in seen and ("youtube", 1, 1) in seen
    assert ("ao3", 0, 1) in seen and ("ao3", 1, 1) in seen


def test_the_sections_are_listed():
    keys = backup.ALL_SECTIONS
    assert "youtube.favorites" in keys
    assert "ao3.favorites" in keys
    assert backup.SECTION_BY_KEY["youtube.favorites"].group == "youtube"
    assert backup.SECTION_BY_KEY["ao3.favorites"].path == ("ao3", "favorites")


def test_roundtrip_through_a_backup_file(tmp_path: Path):
    payload = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "youtube": export_youtube_data(_youtube_store(tmp_path)),
        "ao3": export_ao3_data(_ao3_store(tmp_path)),
    }
    path = tmp_path / "backup.ncmbk"
    write_backup_file(path, payload)
    loaded = read_backup_file(path)
    assert loaded["youtube"]["favorites"][0]["title"] == "Me at the zoo"
    assert loaded["ao3"]["favorites"][0]["title"] == "作品甲"


# ------------------------------------------------------------------ 导入计划


def test_plan_reports_both_local_sections(tmp_path: Path):
    payload = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "youtube": export_youtube_data(_youtube_store(tmp_path)),
        "ao3": export_ao3_data(_ao3_store(tmp_path)),
    }
    plan = plan_import(_NoApi(), payload, uid="")
    assert plan["youtube"]["available"] is True
    assert plan["youtube"]["favorite_count"] == 1
    assert plan["ao3"]["available"] is True
    assert plan["ao3"]["favorite_count"] == 1


def test_plan_without_the_sections_is_not_available():
    plan = plan_import(_NoApi(), {"format": BACKUP_FORMAT,
                                  "version": BACKUP_VERSION}, uid="")
    assert plan["youtube"]["available"] is False
    assert plan["youtube"]["favorites"] == []
    assert plan["ao3"]["available"] is False
    assert plan["ao3"]["favorites"] == []


def test_apply_writes_both_stores_back_without_a_session(tmp_path: Path):
    payload = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "youtube": export_youtube_data(_youtube_store(tmp_path)),
        "ao3": export_ao3_data(_ao3_store(tmp_path)),
    }
    plan = plan_import(_NoApi(), payload, uid="")
    target_youtube = YouTubeStore(tmp_path / "new-youtube.json")
    target_ao3 = Ao3Store(tmp_path / "new-ao3.json")

    result = apply_import(_NoApi(), payload, plan, {},
                          youtube=target_youtube, ao3=target_ao3)

    assert result["ok"] is True
    assert result["youtube"]["favorites_added"] == 1
    assert result["ao3"]["favorites_added"] == 1
    assert target_youtube.is_favorite("vid001") is True
    assert target_ao3.is_favorite("123456") is True
    assert target_ao3.favorites()[0]["tags"] == ["Fluff"]


def test_apply_twice_does_not_duplicate(tmp_path: Path):
    source = _ao3_store(tmp_path)
    payload = {"format": BACKUP_FORMAT, "version": BACKUP_VERSION,
               "ao3": export_ao3_data(source)}
    target = Ao3Store(tmp_path / "target.json")
    plan = plan_import(_NoApi(), payload, uid="")
    first = apply_import(_NoApi(), payload, plan, {}, ao3=target)
    plan2 = plan_import(_NoApi(), payload, uid="")
    second = apply_import(_NoApi(), payload, plan2, {}, ao3=target)
    assert first["ao3"]["favorites_added"] == 1
    assert second["ao3"]["favorites_added"] == 0
    assert len(target.favorites()) == 1


def test_apply_without_stores_does_not_fail(tmp_path: Path):
    payload = {"format": BACKUP_FORMAT, "version": BACKUP_VERSION,
               "youtube": export_youtube_data(_youtube_store(tmp_path))}
    plan = plan_import(_NoApi(), payload, uid="")
    result = apply_import(_NoApi(), payload, plan, {}, youtube=None, ao3=None)
    assert result["ok"] is True
    assert result["youtube"]["favorites_added"] == 0
    assert result["ao3"]["favorites_added"] == 0


# -------------------------------------------------------------- GuiBridge


def _no_accounts(bridge, monkeypatch):
    monkeypatch.setattr(bridge, "login_manager", SimpleNamespace(user_info=None))
    monkeypatch.setattr(bridge, "bilibili", SimpleNamespace(session=None, client=None))
    monkeypatch.setattr(bridge, "_bili_signed_in", lambda: False)
    monkeypatch.setattr(bridge, "_pixiv_account_info", lambda: {})
    monkeypatch.setattr(bridge, "_pixiv_signed_in", lambda: False)


def test_bridge_exports_local_favorites_without_any_login(bridge, monkeypatch,
                                                          tmp_path: Path):
    _no_accounts(bridge, monkeypatch)
    bridge.youtube.store.set_favorite("vid001", True,
                                      {"title": "Me at the zoo", "author": "jawed"})
    bridge.ao3.store.set_favorite("123456", True, {"title": "作品甲"})
    target = tmp_path / "local.ncmbk"
    monkeypatch.setattr(bridge, "_choose_backup_save_path",
                        lambda nickname: str(target))

    result = bridge.export_account_backup()

    assert result["success"] is True
    assert result["netease"] is False
    assert result["youtube_favorites"] == 1
    assert result["ao3_favorites"] == 1
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["youtube"]["favorites"][0]["id"] == "vid001"
    assert saved["ao3"]["favorites"][0]["id"] == "123456"


def test_bridge_imports_local_only_backup_without_any_login(
        bridge, monkeypatch, tmp_path: Path):
    _no_accounts(bridge, monkeypatch)
    path = tmp_path / "local.ncmbk"
    write_backup_file(path, {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "account": {},
        "liked_song_ids": [],
        "playlists": [],
        "followed_artists": [],
        "youtube": {"favorites": [{"id": "vid001", "title": "Me at the zoo"}]},
        "ao3": {"favorites": [{"id": "123456", "title": "作品甲"}]},
    })

    plan = bridge.import_account_backup(str(path))

    assert plan["success"] is True
    assert plan["youtube"]["favorite_count"] == 1
    assert plan["ao3"]["favorite_count"] == 1
    applied = bridge.apply_account_backup(None)
    assert applied["success"] is True
    assert applied["youtube"]["favorites_added"] == 1
    assert applied["ao3"]["favorites_added"] == 1
    assert bridge.youtube.store.is_favorite("vid001") is True
    assert bridge.ao3.store.is_favorite("123456") is True


def test_bridge_still_refuses_when_there_is_nothing_to_export(
        bridge, monkeypatch, tmp_path: Path):
    _no_accounts(bridge, monkeypatch)
    target = tmp_path / "empty.ncmbk"
    monkeypatch.setattr(bridge, "_choose_backup_save_path",
                        lambda nickname: str(target))

    result = bridge.export_account_backup()

    assert result == {"success": False, "error_key": "backup.login_required"}
    assert not target.exists()
