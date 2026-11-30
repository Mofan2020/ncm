"""弹幕的个人偏好：哪些弹幕留下、哪些合并、多少条够。

用的是假弹幕，不打真网络。
"""
from __future__ import annotations

from src.core.danmaku_prefs import apply_preferences, merge_duplicates


def item(text: str, *, mode: int = 1, size: int = 25, color: int = 16777215,
         user: str = "u1", time: float = 0.0) -> dict:
    """一条假弹幕。"""
    return {"text": text, "mode": mode, "size": size, "color": color,
            "uid_hash": user, "time": time}


def texts(items: list[dict]) -> list[str]:
    """只要文字，方便断言。"""
    return [str(entry.get("text") or "") for entry in items]


def test_nothing_set_keeps_everything() -> None:
    items = [item("a"), item("b", mode=5), item("c", size=10)]
    assert texts(apply_preferences(items, {})) == ["a", "b", "c"]
    assert texts(apply_preferences(items, None)) == ["a", "b", "c"]


def test_areas_keep_only_those_positions() -> None:
    items = [item("scroll", mode=1), item("top", mode=5),
             item("bottom", mode=4), item("advanced", mode=6)]
    kept = apply_preferences(items, {"areas": ["top", "bottom"]})
    assert texts(kept) == ["top", "bottom"]


def test_advanced_danmaku_count_as_scrolling() -> None:
    items = [item("scroll", mode=1), item("advanced", mode=6), item("top", mode=5)]
    kept = apply_preferences(items, {"areas": ["scroll"]})
    assert texts(kept) == ["scroll", "advanced"]


def test_size_range_is_inclusive() -> None:
    items = [item("small", size=12), item("mid", size=18), item("big", size=30)]
    assert texts(apply_preferences(items, {"size_min": 18})) == ["mid", "big"]
    assert texts(apply_preferences(items, {"size_max": 18})) == ["small", "mid"]
    assert texts(apply_preferences(items, {"size_min": 18, "size_max": 30})) == ["mid", "big"]


def test_zero_means_no_bound_on_that_side() -> None:
    items = [item("small", size=12), item("big", size=30)]
    assert texts(apply_preferences(items, {"size_min": 0, "size_max": 0})) == ["small", "big"]


def test_only_the_wanted_colours_survive() -> None:
    items = [item("white", color=16777215), item("red", color=16711680)]
    kept = apply_preferences(items, {"colors": [16711680]})
    assert texts(kept) == ["red"]


def test_blocked_words_hide_the_danmaku_that_contain_them() -> None:
    items = [item("前方高能"), item("普通弹幕"), item("广告广告")]
    kept = apply_preferences(items, {"blocked_words": ["广告", "高能"]})
    assert texts(kept) == ["普通弹幕"]


def test_blocked_words_ignore_the_case() -> None:
    items = [item("SPAM"), item("fine")]
    kept = apply_preferences(items, {"blocked_words": ["spam"]})
    assert texts(kept) == ["fine"]


def test_blocked_users_hide_their_danmaku() -> None:
    items = [item("mine", user="u1"), item("theirs", user="u2")]
    kept = apply_preferences(items, {"blocked_users": ["U2"]})
    assert texts(kept) == ["mine"]


def test_the_order_does_not_change() -> None:
    items = [item("a", time=3.0), item("b", time=1.0), item("c", time=2.0)]
    assert texts(apply_preferences(items, {"size_min": 1})) == ["a", "b", "c"]


def test_the_same_text_can_be_merged_into_one() -> None:
    items = [item("哈哈", time=1.0), item("哈哈", time=2.0), item("别的", time=3.0)]
    merged = apply_preferences(items, {"merge": "same_text"})
    assert texts(merged) == ["哈哈", "别的"]
    assert merged[0]["merged"] == 2
    # 并出来的那条保留最早的时间。
    assert merged[0]["time"] == 1.0


def test_the_same_user_can_be_merged_into_one() -> None:
    items = [item("一", user="u1"), item("二", user="u1"), item("三", user="u2")]
    merged = apply_preferences(items, {"merge": "same_user"})
    assert texts(merged) == ["一", "三"]
    assert merged[0]["merged"] == 2


def test_merge_none_keeps_every_danmaku() -> None:
    items = [item("哈哈"), item("哈哈")]
    merged = apply_preferences(items, {"merge": "none"})
    assert texts(merged) == ["哈哈", "哈哈"]


def test_density_keeps_at_most_so_many_per_second() -> None:
    items = [item("a", time=1.0), item("b", time=1.2), item("c", time=1.8),
             item("d", time=2.0)]
    kept = apply_preferences(items, {"density": 2})
    assert texts(kept) == ["a", "b", "d"]


def test_max_count_cuts_the_rest() -> None:
    items = [item("a"), item("b"), item("c")]
    assert texts(apply_preferences(items, {"max_count": 2})) == ["a", "b"]


def test_the_filters_work_together() -> None:
    items = [item("广告", size=10, user="u2"), item("好的", size=20, user="u1"),
             item("好的", size=20, user="u1", time=1.0)]
    kept = apply_preferences(items, {"size_min": 18, "blocked_words": ["广告"],
                                     "blocked_users": ["u2"], "merge": "same_text"})
    assert texts(kept) == ["好的"]
    assert kept[0]["merged"] == 2


def test_merge_duplicates_leaves_the_list_alone_when_the_mode_is_unknown() -> None:
    items = [item("a"), item("a")]
    assert len(merge_duplicates(items, "nonsense")) == 2
    assert len(merge_duplicates([], "same_text")) == 0
