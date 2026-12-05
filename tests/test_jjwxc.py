"""晋江核心模块：用**真实抓下来的页面**做解析测试。

``tests/fixtures/`` 里的文件是 2026-12-04 从晋江真实抓的：

* ``jjwxc_search_rows.html`` —— ``bookbase.php`` 的结果表格
* ``jjwxc_onebook.html``      —— ``onebook.php`` 的详情页（简介、元信息、章节表）
* ``jjwxc_chapter.json``      —— ``androidapi/chapterContent`` 的返回
* ``jjwxc_tags.json``         —— ``lib/getattrib.php`` 的标签清单

用真页面做断言，才不会在解析器跟真实结构对不上的时候还全绿。
"""
from __future__ import annotations

import json
from pathlib import Path

from src.core.jjwxc import (
    SEARCH_FILTERS,
    _decode_gbk,
    _encode_gbk,
    _parse_app_chapter,
    _parse_chapter_list,
    _parse_novel_detail,
    _parse_search_rows,
    _parse_total_pages,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ----------------------------------------------------------------- 编码

def test_the_keyword_is_encoded_as_gbk():
    """关键词必须按 GB18030 编码——用 UTF-8 搜出来的是乱码。"""
    assert _encode_gbk("总裁") == "%D7%DC%B2%C3"
    assert _encode_gbk("难哄") == "%C4%D1%BA%E5"
    # GB18030 是 GBK 的超集，两字以上的词也编码得出来
    assert _encode_gbk("修仙") == "%D0%DE%CF%C9"


def test_the_response_is_decoded_as_gbk():
    assert _decode_gbk(b"\xd7\xdc\xb2\xc3") == "总裁"


# ----------------------------------------------------------------- 搜索

def test_the_search_rows_are_parsed():
    rows = _parse_search_rows(_read("jjwxc_search_rows.html"))
    assert rows, "真实的结果表格至少要解析出一行"
    first = rows[0]
    assert first["novel_id"]
    assert first["title"]
    assert first["author"]
    # 「原创-言情-近代现代-爱情-女主」要拆开
    assert first["originality"] == "原创"
    assert first["orientation"] == "言情"
    assert first["era"] == "近代现代"
    assert first["genre"] == "爱情"
    assert first["viewpoint"] == "女主"
    assert first["word_count"] > 0
    assert first["progress"] in ("连载", "完结")


def test_the_search_rows_carry_a_cover():
    """搜索结果要带封面地址，不然卡片是一片灰。

    结果表格里没有图片字段，但封面地址只要小说号就能拼出来（实测
    ``novelimage.php?novelid=…`` 直接回图，不需要 coverid / ver）。
    """
    rows = _parse_search_rows(_read("jjwxc_search_rows.html"))
    assert rows
    for row in rows:
        assert row["cover"], row
        assert f"novelid={row['novel_id']}" in row["cover"]
        assert row["cover"].startswith("https://")


def test_the_search_rows_keep_the_intro_and_the_tags():
    """作品那一格的 title 属性里带着简介和标签。"""
    rows = _parse_search_rows(_read("jjwxc_search_rows.html"))
    with_intro = [row for row in rows if row["intro"]]
    assert with_intro, "简介要从 title 属性里取出来"
    assert with_intro[0]["intro"]
    with_tags = [row for row in rows if row["tags"]]
    assert with_tags, "标签要从 title 属性里取出来"
    assert all(isinstance(tag, str) and tag for tag in with_tags[0]["tags"])


def test_an_empty_page_parses_to_nothing():
    assert _parse_search_rows("") == []
    assert _parse_search_rows("<html><body>没有结果</body></html>") == []


def test_the_total_pages_are_read():
    assert _parse_total_pages("共 <font color=\"red\"> 6 </font> 页") == 6
    assert _parse_total_pages("没有页数") == 0


# ----------------------------------------------------------------- 详情

def test_the_detail_is_parsed():
    detail = _parse_novel_detail(_read("jjwxc_onebook.html"))
    assert detail["title"] == "难哄"
    assert detail["author"] == "竹已"
    assert detail["cover"].startswith("https://")
    assert detail["intro"]
    assert detail["article_type"].startswith("原创")
    assert detail["viewpoint"]
    assert detail["progress"] in ("连载", "完结")
    assert detail["word_count"] > 0
    assert detail["favorites"] > 0
    assert detail["reviews"] > 0


def test_the_detail_reads_the_protagonist_and_the_tags():
    detail = _parse_novel_detail(_read("jjwxc_onebook.html"))
    assert "温以凡" in detail["protagonist"]
    assert detail["tags"], "标签要从 meta Keywords 里取出来"


def test_an_empty_detail_page_does_not_crash():
    detail = _parse_novel_detail("")
    assert detail["title"] == ""
    assert detail["word_count"] == 0
    assert detail["tags"] == []


# ----------------------------------------------------------------- 章节

def test_the_chapter_list_marks_the_vip_chapters():
    """免费章有 href，VIP 章只有 rel——两种都要认出来。"""
    chapters = _parse_chapter_list(_read("jjwxc_onebook.html"))
    assert len(chapters) >= 3
    free = [item for item in chapters if not item["is_vip"]]
    vip = [item for item in chapters if item["is_vip"]]
    assert free, "免费章要认出来"
    assert vip, "VIP 章要认出来"
    assert all(item["chapter_id"] for item in chapters)
    assert all(item["index"] > 0 for item in chapters)
    assert free[0]["title"]
    assert free[0]["word_count"] > 0


def test_an_empty_chapter_list():
    assert _parse_chapter_list("") == []
    assert _parse_chapter_list("<table></table>") == []


# ----------------------------------------------------------------- 正文

def test_a_free_chapter_is_parsed():
    data = json.loads(_read("jjwxc_chapter.json"))
    chapter = _parse_app_chapter(data)
    assert chapter["is_vip"] is False
    assert chapter["title"] == "难哄"
    assert chapter["content"], "免费章节要有正文"
    assert chapter["word_count"] > 0
    # 正文里的全角缩进要去掉，行结构留着
    assert "\n\n" in chapter["content"]
    assert "　" not in chapter["content"].split("\n")[0]


def test_a_vip_chapter_is_marked_and_has_no_text():
    """VIP 章节不登录拿不到正文——标出来，不给假内容。"""
    chapter = _parse_app_chapter({
        "code": 1004,
        "chapterName": "难哄",
        "message": "该章节为VIP章节，请登入继续操作!",
        "vipChapterid": "15",
    })
    assert chapter["is_vip"] is True
    assert chapter["content"] == ""


def test_the_isvip_flag_alone_marks_it():
    chapter = _parse_app_chapter({"chapterId": "15", "isvip": 1,
                                  "content": "不该出现的正文"})
    assert chapter["is_vip"] is True
    assert chapter["content"] == ""


# ----------------------------------------------------------------- 筛选

def test_every_filter_has_options_and_a_default():
    for key, spec in SEARCH_FILTERS.items():
        assert spec["options"], f"{key} 没有选项"
        assert "label" in spec
        values = [value for value, _ in spec["options"]]
        assert spec["default"] in values, f"{key} 的默认值不在选项里"
        assert len(values) == len(set(values)), f"{key} 的选项有重复"


def test_the_filters_cover_the_ones_the_user_needs():
    """性向、时代、类型、视角、进度、排序——这几个是筛选的核心。"""
    for key in ("xx", "sd", "lx", "mainview", "yc", "isfinish", "sortType", "fw"):
        assert key in SEARCH_FILTERS


def test_every_filter_defaults_to_unlimited():
    """默认必须是 0（不限），不是「第一个真实选项」。

    晋江自己的页面把下拉框初始值设成 1（言情、男主……），但那个 1 是
    **筛选条件**：发 ``xx=1`` 就只返回言情，发 ``mainview=1`` 就只返回
    男主视角。默认发 1 等于默认把一半的书藏起来。
    """
    for key, spec in SEARCH_FILTERS.items():
        assert spec["default"] == 0, f"{key} 的默认值不是「不限」"
        values = [value for value, _ in spec["options"]]
        assert 0 in values, f"{key} 的选项里没有「不限」"


def test_the_unlimited_option_is_the_first_one():
    """下拉框的第一项应该是「不限」，这样用户一眼就知道怎么取消筛选。"""
    for key, spec in SEARCH_FILTERS.items():
        if key == "sortType":
            continue  # 排序的 0 是「默认」，不是「不限」
        assert spec["options"][0][0] == 0, f"{key} 的第一项不是「不限」"


def test_a_zero_filter_survives_the_conversion():
    """0 不能在转换时被换成默认值。

    写成 ``chosen.get(key) or 默认值`` 的话，0 会被换成 1，筛选就悄悄
    变成了「只返回言情」。
    """
    from src.core.jjwxc import _filter_int

    assert _filter_int({}, "xx") == 0
    assert _filter_int({"xx": 0}, "xx") == 0
    assert _filter_int({"xx": 2}, "xx") == 2
    assert _filter_int({"xx": None}, "xx") == 0
    assert _filter_int({"xx": "bogus"}, "xx") == 0


def test_the_filter_options_have_translations_in_both_languages():
    """筛选选项的文案两种语言都得有。

    选项表在后端（下拉框从它生成），所以英文界面的选项名只能靠翻译键
    拿到——没有翻译就退回中文，英文用户会看到一排中文。
    """
    import json
    from pathlib import Path

    from src.i18n import flatten_translations

    i18n = Path(__file__).resolve().parent.parent / "src" / "i18n"
    catalogues = {}
    for code in ("zh_cn", "en_us"):
        raw = json.loads((i18n / f"{code}.json").read_text(encoding="utf-8"))
        catalogues[code] = flatten_translations(raw)

    for key, spec in SEARCH_FILTERS.items():
        assert f"jjwxc.filter_label.{key}" in catalogues["zh_cn"], key
        assert f"jjwxc.filter_label.{key}" in catalogues["en_us"], key
        for value, _ in spec["options"]:
            path = f"jjwxc.filter.{key}.{value}"
            assert path in catalogues["zh_cn"], path
            assert path in catalogues["en_us"], path
            # 英文的那条不能还是中文
            assert catalogues["en_us"][path] != catalogues["zh_cn"][path], path


def test_the_tag_list_is_parsed_out_of_its_jsonp_wrapper():
    """标签接口回的是 ``([...])``，外层的括号要剥掉。"""

    from src.core.jjwxc import _parse_tag_list

    payload = '[{"tagid":"39","tagname":"情有独钟","hot":1}]'
    assert _parse_tag_list("(" + payload + ")") == [
        {"id": "39", "name": "情有独钟", "hot": 1}]
    # 裸 JSON 也要认（万一接口哪天改了）
    assert _parse_tag_list(payload) == [
        {"id": "39", "name": "情有独钟", "hot": 1}]
    assert _parse_tag_list("not json at all") == []


# ----------------------------------------------------------------- 标签

def test_the_tag_list_is_read():
    tags = json.loads(_read("jjwxc_tags.json"))
    assert tags
    assert all("tagid" in item for item in tags)
    assert all("tagname" in item for item in tags)
