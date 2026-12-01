"""按节挑选：一节一节地挑，挑完的内容要正好是选中的那些。"""
from __future__ import annotations

from src.core import backup


def _payload() -> dict:
    return {
        "format": backup.BACKUP_FORMAT,
        "version": backup.BACKUP_VERSION,
        "created_at": "2026-12-01T10:00:00",
        "app_version": "3.31.0",
        "sources": {"netease": "cloud"},
        "errors": [],
        "account": {"user_id": "1", "nickname": "某人"},
        "liked_song_ids": [1, 2, 3],
        "playlists": [{"id": "p1", "name": "歌单"}],
        "followed_artists": [{"id": "a1"}],
        "liked_albums": [],
        "subscribed_djradios": [],
        "liked_mvs": [],
        "play_record": [],
        "local_state": {"play_counts": {"1": 3}, "favorites": [], "recent": []},
        "bilibili": {
            "account": {"mid": "2", "uname": "某人"},
            "folders": [{"id": "9", "title": "收藏夹", "videos": []}],
        },
        "bangumi": {"favorites": [{"id": "b1"}], "history": []},
        "pixiv": {
            "account": {"id": "3"},
            "bookmarks": [{"id": "p1"}],
            "following": [],
        },
    }


def test_nothing_picked_keeps_everything():
    """没挑就是全都要。"""
    payload = _payload()
    assert backup.keep_sections(payload, None) == payload


def test_one_section_leaves_only_that_one():
    """只挑网易云的收藏：别的节都该没���。"""
    out = backup.keep_sections(_payload(), ["netease.favorites"])
    assert out["liked_song_ids"] == [1, 2, 3]
    assert "playlists" not in out
    assert "account" not in out
    assert "bilibili" not in out
    assert "bangumi" not in out
    assert "pixiv" not in out


def test_a_group_section_keeps_only_its_own_part():
    """B站那一节是两个小块：挑收藏夹就不该带账号资料。"""
    out = backup.keep_sections(_payload(), ["bilibili.folders"])
    assert out["bilibili"] == {"folders": [{"id": "9", "title": "收藏夹", "videos": []}]}


def test_two_sections_from_different_groups():
    """跨组挑：网易云一节加番剧一节。"""
    out = backup.keep_sections(_payload(), ["netease.playlists", "bangumi.favorites"])
    assert out["playlists"] == [{"id": "p1", "name": "歌单"}]
    assert out["bangumi"] == {"favorites": [{"id": "b1"}]}
    assert "liked_song_ids" not in out


def test_the_header_stays_so_the_file_can_be_read_back():
    """文件头那几行不能丢，不然读回来认不出格式。"""
    out = backup.keep_sections(_payload(), ["netease.favorites"])
    assert out["format"] == backup.BACKUP_FORMAT
    assert out["version"] == backup.BACKUP_VERSION
    assert out["created_at"] == "2026-12-01T10:00:00"
    assert out["app_version"] == "3.31.0"


def test_an_unknown_section_is_ignored():
    """认不出来的编号丢掉，剩下的照旧。"""
    out = backup.keep_sections(_payload(), ["nope.nothing", "netease.favorites"])
    assert out["liked_song_ids"] == [1, 2, 3]


def test_every_section_has_a_path_and_a_label_key():
    """每一节都要说清楚自己在文件里的位置，界面上也要有个名字。"""
    for section in backup.SECTIONS:
        assert section.path, f"{section.key} has no path"
        assert section.label_key.startswith("backup.section."), section.label_key


def test_sections_in_payload_reads_the_list():
    """文件里写了节清单，读回来就照着它答。"""
    payload = _payload()
    payload["sections"] = ["netease.favorites", "bilibili.folders"]
    assert backup.sections_in_payload(payload) == ["netease.favorites", "bilibili.folders"]


def test_sections_in_payload_falls_back_to_the_content():
    """老文件没有清单，就看内容里有没有那几块。"""
    payload = _payload()
    payload.pop("sections", None)
    found = backup.sections_in_payload(payload)
    assert "netease.favorites" in found
    assert "bilibili.folders" in found
    assert "netease.mvs" not in found
