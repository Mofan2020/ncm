"""聚合搜索的筛选表：每个来源一套。

要钉住的是「控件上摆着的东西真的对」：

* 每个来源都有自己的条目，界面上不会出现「这个下拉是给谁用的」；
* 每个筛选的默认值必须真的在选项里，否则下拉框画出来是空的；
* 每个文案键两种语言都有——键写错了界面上就是 ``search.filter_kind``
  这串东西，不报错、不报警；
* 晋江那套直接来自 ``SEARCH_FILTERS``，不另写一份；
* 默认值是 **0** 的那些（晋江的「不限」）不能被当成「没填」换掉。
"""
from __future__ import annotations

import json
from pathlib import Path

from src.core import jjwxc, search_filters

ROOT = Path(__file__).resolve().parent.parent
I18N = ROOT / "src" / "i18n"


def _translations(lang: str) -> dict:
    return json.loads((I18N / f"{lang}.json").read_text(encoding="utf-8"))


def _flatten(data: dict, prefix: str = "") -> dict:
    out: dict = {}
    for key, value in data.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(_flatten(value, name))
        else:
            out[name] = value
    return out


def test_every_source_has_its_own_entry():
    """五个来源各有各的一条，没有哪个被落掉。"""
    described = [entry["source"] for entry in search_filters.describe()["sources"]]
    assert described == list(search_filters.SOURCES)
    for name in search_filters.SOURCES:
        assert name in search_filters.FILTERS, name


def test_a_source_may_have_no_filter_at_all():
    """格式允许某个来源一个条件都没有。"""
    assert search_filters.describe(["bangumi"])["sources"][0]["source"] == "bangumi"
    assert isinstance(search_filters.FILTERS["bangumi"], list)


def test_every_filter_is_usable():
    """每个筛选都得有 key、文案键、默认值和选项。"""
    for source, filters in search_filters.FILTERS.items():
        assert filters, f"{source} 没有任何筛选"
        for item in filters:
            assert item["key"], source
            assert item["label_key"], f"{source}.{item['key']}"
            assert item["type"] == "select", f"{source}.{item['key']}"
            assert item["options"], f"{source}.{item['key']} 没有选项"
            # 默认值必须在选项里：不在的话下拉框画出来一个都不选中，
            # 界面上看着像是「还没选」，而后端收到的却是空值。
            values = [option["value"] for option in item["options"]]
            assert item["default"] in values, (
                f"{source}.{item['key']} 的默认值 {item['default']} 不在选项 {values} 里"
            )
            # 选项值不许重复：重复的那个永远选不到。
            assert len(values) == len(set(values)), (
                f"{source}.{item['key']} 的选项值重复了：{values}"
            )


def test_the_jjwxc_filters_come_from_the_one_table():
    """晋江的八个条件只有一个来源：``SEARCH_FILTERS``。"""
    described = {item["key"]: item for item in search_filters.FILTERS["jjwxc"]}
    for key, spec in jjwxc.SEARCH_FILTERS.items():
        assert key in described, f"晋江的 {key} 没有出现在聚合搜索的筛选表里"
        item = described[key]
        assert item["default"] == str(spec["default"]), key
        assert len(item["options"]) == len(spec["options"]), key
        for (value, _label), option in zip(spec["options"], item["options"],
                                            strict=True):
            assert option["value"] == str(value), key
            assert option["label_key"] == f"jjwxc.filter.{key}.{value}", key


def test_the_jjwxc_defaults_survive_as_zero():
    """「不限」是 0，不能被当成「没填」换成第一个真实选项。

    这是晋江那边踩过的坑：页面把下拉框初值设成 1（言情），照抄就等于默认
    只搜一个性向。聚合搜索这边同样不能把 0 弄丢。
    """
    for item in search_filters.FILTERS["jjwxc"]:
        if item["key"] == "bq":
            continue
        spec = jjwxc.SEARCH_FILTERS[item["key"]]
        assert spec["default"] == 0, item["key"]
        assert item["default"] == "0", item["key"]


def test_every_label_key_exists_in_both_languages():
    """文案键两种语言都得有。

    键写错了 ``t()`` 会把键名原样印到界面上，不报错也不报警——只有人真的
    看到那一串 ``search.filter_kind`` 才会发现。
    """
    zh = _flatten(_translations("zh_cn"))
    en = _flatten(_translations("en_us"))
    missing: list[str] = []
    for source, filters in search_filters.FILTERS.items():
        for item in filters:
            keys = [item["label_key"]]
            if item["hint_key"]:
                keys.append(item["hint_key"])
            keys.extend(option["label_key"] for option in item["options"])
            for key in keys:
                if key not in zh:
                    missing.append(f"zh_cn:{key} ({source})")
                if key not in en:
                    missing.append(f"en_us:{key} ({source})")
    assert not missing, "缺文案：" + ", ".join(missing)


def test_the_source_labels_exist_too():
    """来源名字也要有文案。"""
    zh = _flatten(_translations("zh_cn"))
    en = _flatten(_translations("en_us"))
    for source, key in search_filters.SOURCE_LABELS.items():
        assert key in zh, f"zh_cn 缺 {key}（{source}）"
        assert key in en, f"en_us 缺 {key}（{source}）"


def test_bangumi_types_match_what_the_endpoint_takes():
    """番剧的类型值是 Bangumi 接口认的那几个：2 动画 1 书 4 游戏 3 音乐 6 三次元。

    实测 ``POST /v0/search/subjects``：filter.type=[3] 回来的是专辑
    （「孤独マテリアル」），[6] 回来的是真人剧（「孤独のグルメ」）。
    以前这张表写反了，选「音乐」实际搜的是三次元。
    """
    item = search_filters.FILTERS["bangumi"][0]
    values = [option["value"] for option in item["options"]]
    assert values == ["2", "1", "4", "3", "6"], values
    assert item["default"] == "2", "默认应该是动画"


def test_pixiv_kinds_are_the_ones_the_client_accepts():
    """Pixiv 的 kind 必须是客户端真的能路由到对应接口的那几个。

    以前这里写 ``illust``，而 ``PixivClient.search`` 的路由表里只有
    ``illustrations`` —— 选「插画」会悄悄退回「全部作品」，界面看着有筛选、
    实际什么都没筛。所以这里既要钉值，也要钉「值真的能路由」。
    """
    items = {item["key"]: item for item in search_filters.FILTERS["pixiv"]}
    kinds = [option["value"] for option in items["kind"]["options"]]
    assert kinds == ["artworks", "illustrations", "manga"], kinds
    orders = [option["value"] for option in items["order"]["options"]]
    assert set(orders) <= {"date_d", "date", "popular_d"}, orders

    source = (Path(__file__).resolve().parent.parent / "src" / "core" / "pixiv.py").read_text(
        encoding="utf-8")
    route_block = source.split("route = {", 1)[1].split("}.get(kind", 1)[0]
    for kind in kinds:
        assert f'"{kind}"' in route_block, f"PixivClient 不认识 kind={kind}"


def test_the_dead_duration_filter_is_gone():
    """「时长」那一条从来没有后端读过它，别再加回来。"""
    for source, filters in search_filters.FILTERS.items():
        for item in filters:
            assert item["key"] != "duration", source
