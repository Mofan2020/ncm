"""聚合搜索的筛选条件表：每个来源各有一套。

聚合搜索以前是一条筛选栏套所有来源：一个「排序」下拉、一个「时长」下拉、
一个「分类」下拉，不管当前选的是哪个平台。问题是这几项对大多数来源根本
不成立——网易云的搜索接口不接受排序，B站不接受时长，晋江的八个条件一个
都对不上。界面上那些控件看着能用，选了什么也不会变（时长那一条从头到尾
没有任何后端读过它）。

现在改成：每个来源自己声明它能接受哪些条件，界面按当前选中的来源把它们
画出来，值只发给支持它的那个来源。

数据都在这儿，不让前后端各写一份——前端只负责把它画成控件。
"""

from __future__ import annotations

from typing import Any

from src.core import jjwxc

__all__ = ["FILTERS", "SOURCES", "describe", "options_for"]

#: 聚合搜索里的来源，顺序就是界面上的顺序。
SOURCES = ("netease", "bilibili", "bangumi", "pixiv", "jjwxc")

#: 每个来源在界面上叫什么。
SOURCE_LABELS = {
    "netease": "search.source_netease",
    "bilibili": "search.source_bili",
    "bangumi": "search.source_bangumi",
    "pixiv": "search.source_pixiv",
    "jjwxc": "search.source_jjwxc",
}


def _option(value: Any, label_key: str) -> dict[str, Any]:
    return {"value": str(value), "label_key": label_key}


def _select(key: str, label_key: str, default: Any,
            options: list[dict[str, Any]], *, hint_key: str = "",
            client_side: bool = False,
            options_from: str = "") -> dict[str, Any]:
    return {
        "key": key,
        "label_key": label_key,
        "hint_key": hint_key,
        "type": "select",
        "default": str(default),
        "options": options,
        # 选项不是写死的：前端拿这个标记去问后端要（B站分区、晋江标签）。
        "options_from": options_from,
        # 客户端筛选：不用重新请求，直接在已有的结果里筛。
        "client_side": client_side,
    }


def _jjwxc_filters() -> list[dict[str, Any]]:
    """晋江的八个条件，直接从 ``SEARCH_FILTERS`` 来。

    文案用晋江那一页已有的键（``jjwxc.filter_label.*`` / ``jjwxc.filter.*.*``），
    不另写一份。
    """
    entries: list[dict[str, Any]] = []
    for key, spec in jjwxc.SEARCH_FILTERS.items():
        options = [
            _option(value, f"jjwxc.filter.{key}.{value}")
            for value, _label in spec.get("options") or []
        ]
        entries.append(_select(
            key,
            f"jjwxc.filter_label.{key}",
            spec.get("default", 0),
            options,
        ))
    return entries


#: 每个来源能接受的筛选条件。空列表就是「这个来源没有筛选」。
FILTERS: dict[str, list[dict[str, Any]]] = {
    "netease": [
        _select(
            "kind", "search.filter_kind", "all",
            [
                _option("all", "search.category_all"),
                _option("song", "search.category_song"),
                _option("playlist", "search.category_playlist"),
                _option("video", "search.category_video"),
                _option("artist", "search.category_artist"),
                _option("album", "search.category_album"),
                _option("user", "search.category_user"),
            ],
            hint_key="search.filter_kind_hint",
            client_side=True,
        ),
    ],
    "bilibili": [
        _select(
            "order", "search.filter_order", "default",
            [
                _option("default", "search.order_default"),
                _option("play", "search.order_play"),
                _option("date", "search.order_date"),
            ],
        ),
        _select(
            "partition", "search.filter_partition", "all",
            [_option("all", "search.partition_all")],
            options_from="bilibili_partitions",
        ),
    ],
    "bangumi": [
        _select(
            "subject_type", "search.filter_bangumi_type", "2",
            [
                _option(2, "search.bangumi_type_anime"),
                _option(1, "search.bangumi_type_book"),
                _option(4, "search.bangumi_type_game"),
                # Bangumi 的编号：3 是音乐，6 是三次元。以前这里写反了，
                # 选「音乐」实际请求的是真人剧，选「三次元」拿回来的是专辑。
                _option(3, "search.bangumi_type_music"),
                _option(6, "search.bangumi_type_real"),
            ],
        ),
    ],
    "pixiv": [
        _select(
            "order", "search.filter_order", "date_d",
            [
                _option("date_d", "search.pixiv_order_new"),
                _option("popular_d", "search.pixiv_order_popular"),
                _option("date", "search.pixiv_order_old"),
            ],
        ),
        _select(
            "kind", "search.filter_kind", "artworks",
            [
                _option("artworks", "search.pixiv_kind_all"),
                _option("illustrations", "search.pixiv_kind_illust"),
                _option("manga", "search.pixiv_kind_manga"),
            ],
        ),
    ],
    "jjwxc": _jjwxc_filters() + [
        _select(
            "bq", "jjwxc.filter_tag", "0",
            [_option(0, "jjwxc.filter_tag_all")],
            options_from="jjwxc_tags",
        ),
    ],
}


def describe(sources: list[str] | None = None) -> dict[str, Any]:
    """给界面用的整张表。

    前端只需要问一次，之后按当前选中的来源挑着画。
    """
    wanted = list(sources or SOURCES)
    entries = []
    for name in wanted:
        if name not in FILTERS:
            continue
        entries.append({
            "source": name,
            "label_key": SOURCE_LABELS.get(name, ""),
            "filters": [dict(f) for f in FILTERS[name]],
        })
    return {"sources": entries}


def options_for(source: str) -> list[dict[str, Any]]:
    """某个来源有哪些筛选条件（只看 key，不要文案）。"""
    return [dict(f) for f in FILTERS.get(source, [])]


def defaults(source: str) -> dict[str, str]:
    """某个来源的默认值。"""
    return {f["key"]: f["default"] for f in FILTERS.get(source, [])}
