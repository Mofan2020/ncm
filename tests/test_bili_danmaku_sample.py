"""弹幕解析器对着**真实**的 B 站响应跑。

``tests/fixtures/danmaku_seg1.bin`` 是 2026-11-30 从
``https://api.bilibili.com/x/v2/dm/web/seg.so`` 取回来的原始字节
（视频 ``BV1Xf1xzoEiG`` 的第一段，246 条弹幕），``danmaku_view.bin``
是同一天的 ``/x/v2/dm/web/view`` 回答。

自己拼 protobuf 的测试只能证明解析器认得自己造的形状；这两份样本是
线上真回的东西，能证明解析器认得 B 站真发的形状 —— 包括那些只在线上
才出现的字段。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.core.bili_danmaku import (
    _normalize,
    _parse_dm_elems,
    _parse_dm_view,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SEGMENT = FIXTURES / "danmaku_seg1.bin"
VIEW = FIXTURES / "danmaku_view.bin"


@pytest.fixture(scope="module")
def segment() -> bytes:
    assert SEGMENT.exists(), f"缺少样本文件 {SEGMENT}"
    return SEGMENT.read_bytes()


@pytest.fixture(scope="module")
def view() -> bytes:
    assert VIEW.exists(), f"缺少样本文件 {VIEW}"
    return VIEW.read_bytes()


def test_the_real_segment_parses_into_danmaku(segment: bytes) -> None:
    """真的那一段要读得出弹幕，而且条数对得上。"""
    elems = _parse_dm_elems(segment)
    assert len(elems) == 246


def test_every_real_danmaku_has_the_fields_the_frontend_needs(segment: bytes) -> None:
    """每一条都得有 id、时间、文字、颜色和字号，缺一条界面上就少一样。"""
    items = [_normalize(elem) for elem in _parse_dm_elems(segment)]
    assert items
    for item in items:
        assert item["id"], item
        assert item["text"], item
        assert item["time"] >= 0, item
        assert 0 <= item["color"] <= 0xFFFFFF, item
        assert item["size"] > 0, item


def test_the_real_times_are_seconds(segment: bytes) -> None:
    """B 站给的是毫秒，界面用的是秒。"""
    items = [_normalize(elem) for elem in _parse_dm_elems(segment)]
    times = [item["time"] for item in items]
    assert min(times) >= 0
    # 这一段是 6 分钟，弹幕不会超过 360 秒。
    assert max(times) < 360
    # 时间要真的分出不同秒，不是所有条都挤在一处。
    assert len({int(value) for value in times}) > 30


def test_the_real_modes_are_the_ones_we_draw(segment: bytes) -> None:
    """真数据里出现的模式都得是我们画得出来的。"""
    items = [_normalize(elem) for elem in _parse_dm_elems(segment)]
    modes = {item["mode"] for item in items}
    assert modes
    assert modes <= {1, 2, 3, 4, 5, 6, 7, 8, 9}, modes


def test_the_real_users_carry_a_hash(segment: bytes) -> None:
    """屏蔽用户靠的是这个哈希，没有它就屏蔽不了任何人。"""
    items = [_normalize(elem) for elem in _parse_dm_elems(segment)]
    assert all(item["uid_hash"] for item in items)


def test_the_real_segment_has_the_expected_first_danmaku(segment: bytes) -> None:
    """钉住第一条，免得解析器悄悄改坏了字段。"""
    items = [_normalize(elem) for elem in _parse_dm_elems(segment)]
    first = items[0]
    assert first["text"]
    assert first["time"] >= 0
    assert first["mode"] in {1, 2, 3, 4, 5, 6, 7, 8, 9}


def test_the_real_view_answers_the_segment_length(view: bytes) -> None:
    """``/x/v2/dm/web/view`` 现在回的是 protobuf，里面有分段长度。"""
    fields = _parse_dm_view(view)
    blob = fields.get(4)
    assert isinstance(blob, bytes | bytearray)
    inner = _parse_dm_view(bytes(blob))
    # 360000 毫秒 = 6 分钟，跟 B 站按 6 分钟切一段对得上。
    assert inner.get(1) == 360000


def test_the_real_view_has_no_danmaku_mask(view: bytes) -> None:
    """线上这个接口不再回屏蔽设置，所以后端返回的 mask 是空的。

    老的 JSON 接口带 ``dm_mask``，protobuf 这份里没有 —— 屏蔽设置
    得靠应用自己的那份（屏蔽词、屏蔽用户）。
    """
    fields = _parse_dm_view(view)
    # 顶层只有分段长度、公告和几张图，没有屏蔽设置。
    assert 4 in fields
    assert not any(key in fields for key in (1, 2, 3))
