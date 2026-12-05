"""晋江本地数据的读写。

这里的用例只碰临时目录里的那份 JSON，不碰用户真正的 ``jjwxc.json``。
"""
import json

from src.core.jjwxc_store import (
    MAX_FAVORITES,
    MAX_HISTORY,
    JjwxcStore,
)


def _store(tmp_path):
    return JjwxcStore(tmp_path / "jjwxc.json")


def test_favorite_round_trip(tmp_path):
    store = _store(tmp_path)
    assert store.is_favorite("123") is False
    assert store.set_favorite("123", True, {"title": "某书", "author": "某人"}) is True
    assert store.is_favorite("123") is True
    entry = store.favorite("123")
    assert entry["title"] == "某书"
    assert entry["author"] == "某人"
    assert store.remove_favorite("123") is True
    assert store.favorites() == []


def test_favorite_needs_an_id(tmp_path):
    store = _store(tmp_path)
    assert store.set_favorite("", True) is False
    assert store.set_favorite("None", True) is False


def test_favorites_survive_a_reload(tmp_path):
    store = _store(tmp_path)
    store.set_favorite("7", True, {"title": "书", "tags": ["古言"]})
    again = _store(tmp_path)
    assert [item["novel_id"] for item in again.favorites()] == ["7"]
    assert again.favorites()[0]["tags"] == ["古言"]


def test_favorites_are_capped(tmp_path):
    store = _store(tmp_path)
    for index in range(MAX_FAVORITES + 5):
        store.set_favorite(str(index), True)
    assert len(store.favorites()) == MAX_FAVORITES


def test_history_keeps_one_row_per_book(tmp_path):
    store = _store(tmp_path)
    store.record_reading("1", "10", {"title": "甲", "chapter_title": "第一章"})
    store.record_reading("1", "11", {"title": "甲", "chapter_title": "第二章"})
    store.record_reading("2", "20", {"title": "乙"})
    rows = store.history()
    assert len(rows) == 2
    assert rows[0]["novel_id"] == "2"      # 最近读的那本排最前
    first = store.history_for("1")
    assert first["chapter_id"] == "11"
    assert first["chapter_title"] == "第二章"


def test_history_is_capped(tmp_path):
    store = _store(tmp_path)
    for index in range(MAX_HISTORY + 3):
        store.record_reading(str(index), str(index))
    assert len(store.history()) == MAX_HISTORY


def test_clear_history_returns_the_count(tmp_path):
    store = _store(tmp_path)
    store.record_reading("1", "1")
    store.record_reading("2", "2")
    assert store.clear_history() == 2
    assert store.history() == []


def test_progress_records_chapter_and_ratio(tmp_path):
    store = _store(tmp_path)
    entry = store.set_progress("1", "10", percent=0.4,
                               meta={"title": "甲", "chapter_title": "第一章"})
    assert entry["chapter_id"] == "10"
    assert entry["percent"] == 0.4
    assert store.progress("1")["chapter_title"] == "第一章"
    assert store.progress("999") is None


def test_progress_ratio_is_clamped(tmp_path):
    store = _store(tmp_path)
    assert store.set_progress("1", "1", percent=5)["percent"] == 1.0
    assert store.set_progress("1", "1", percent=-3)["percent"] == 0.0
    assert store.set_progress("1", "1", percent="abc")["percent"] == 0.0


def test_progress_keeps_the_book_meta_when_scrolling(tmp_path):
    """滚动条只报得出比例，书的标题不能跟着丢。"""
    store = _store(tmp_path)
    store.set_progress("1", "10", percent=0.2, meta={"title": "甲", "author": "某人"})
    entry = store.set_progress("1", "10", percent=0.6)
    assert entry["title"] == "甲"
    assert entry["author"] == "某人"
    assert entry["percent"] == 0.6


def test_progress_without_a_change_does_not_touch_the_disk(tmp_path):
    store = _store(tmp_path)
    store.set_progress("1", "10", percent=0.5)
    stamp = (tmp_path / "jjwxc.json").stat().st_mtime_ns
    entry = store.set_progress("1", "10", percent=0.51)
    assert entry["percent"] == 0.51
    assert (tmp_path / "jjwxc.json").stat().st_mtime_ns == stamp


def test_progress_persists_when_the_chapter_changes(tmp_path):
    store = _store(tmp_path)
    store.set_progress("1", "10", percent=0.5)
    stamp = (tmp_path / "jjwxc.json").stat().st_mtime_ns
    store.set_progress("1", "11", percent=0.0)
    assert (tmp_path / "jjwxc.json").stat().st_mtime_ns != stamp


def test_clear_progress(tmp_path):
    store = _store(tmp_path)
    store.set_progress("1", "1")
    store.set_progress("2", "2")
    assert store.clear_progress("1") == 1
    assert store.progress("1") is None
    assert store.clear_progress() == 1
    assert store.all_progress() == []


def test_download_record(tmp_path):
    store = _store(tmp_path)
    entry = store.record_download("1", "/tmp/甲.txt", chapters=12,
                                  meta={"title": "甲", "author": "某人"})
    assert entry["path"] == "/tmp/甲.txt"
    assert entry["chapters"] == 12
    assert store.download("1")["title"] == "甲"
    assert store.remove_download("1") is True
    assert store.download("1") is None


def test_merge_favorites_only_adds_what_is_missing(tmp_path):
    store = _store(tmp_path)
    store.set_favorite("1", True, {"title": "本地"})
    added = store.merge_favorites([
        {"novel_id": "1", "title": "备份里的"},
        {"novel_id": "2", "title": "新书"},
        {"title": "没有编号"},
        "不是字典",
    ])
    assert added == 1
    assert store.favorite("1")["title"] == "本地"
    assert store.favorite("2")["title"] == "新书"


def test_merge_history_keeps_the_newer_row(tmp_path):
    store = _store(tmp_path)
    store.record_reading("1", "10", {"chapter_title": "旧"})
    added = store.merge_history([
        {"novel_id": "1", "chapter_id": "11", "read_at": 0.0},
        {"novel_id": "2", "chapter_id": "20", "read_at": 5.0},
    ])
    assert added == 1
    assert store.history_for("1")["chapter_id"] == "10"
    assert store.history_for("2")["chapter_id"] == "20"


def test_merge_history_overwrites_with_a_newer_backup_row(tmp_path):
    store = _store(tmp_path)
    store.record_reading("1", "10")
    store._data["history"][0]["read_at"] = 100.0
    assert store.merge_history([
        {"novel_id": "1", "chapter_id": "11", "read_at": 200.0},
    ]) == 1
    assert store.history_for("1")["chapter_id"] == "11"


def test_merge_progress_keeps_the_newer_row(tmp_path):
    store = _store(tmp_path)
    store.set_progress("1", "10", percent=0.3)
    store._data["progress"]["1"]["updated"] = 100.0
    assert store.merge_progress([
        {"novel_id": "1", "chapter_id": "11", "percent": 0.9, "updated": 50.0},
        {"novel_id": "2", "chapter_id": "20", "percent": 0.1, "updated": 10.0},
    ]) == 1
    assert store.progress("1")["chapter_id"] == "10"
    assert store.progress("2")["chapter_id"] == "20"


def test_merge_progress_needs_a_chapter(tmp_path):
    store = _store(tmp_path)
    assert store.merge_progress([{"novel_id": "1"}, {"chapter_id": "2"}]) == 0
    assert store.all_progress() == []


def test_exportable_state_is_json_safe(tmp_path):
    store = _store(tmp_path)
    store.set_favorite("1", True, {"title": "甲"})
    store.record_reading("1", "10")
    store.set_progress("1", "10", percent=0.5)
    store.record_download("1", "/tmp/甲.txt", chapters=3)
    state = store.exportable_state()
    json.dumps(state)  # 不能抛
    assert {item["novel_id"] for item in state["favorites"]} == {"1"}
    assert [item["chapter_id"] for item in state["progress"]] == ["10"]
    assert [item["path"] for item in state["downloads"]] == ["/tmp/甲.txt"]


def test_a_broken_file_does_not_crash_the_store(tmp_path):
    path = tmp_path / "jjwxc.json"
    path.write_text("{不是 JSON", encoding="utf-8")
    store = JjwxcStore(path)
    assert store.favorites() == []
    store.set_favorite("1", True)
    assert JjwxcStore(path).is_favorite("1") is True


def test_progress_written_as_a_list_is_accepted(tmp_path):
    """备份文件里进度是列表，读回来照样认。"""
    path = tmp_path / "jjwxc.json"
    path.write_text(json.dumps({
        "favorites": [],
        "history": [],
        "progress": [{"novel_id": "9", "chapter_id": "3", "percent": 0.7}],
        "downloads": [{"novel_id": "9", "path": "/tmp/x.txt"}],
    }, ensure_ascii=False), encoding="utf-8")
    store = JjwxcStore(path)
    assert store.progress("9")["percent"] == 0.7
    assert store.download("9")["path"] == "/tmp/x.txt"
