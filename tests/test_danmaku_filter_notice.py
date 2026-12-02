"""弹幕被设置滤光的时候，界面得说真话。

B站的普通弹幕原始字号是 25。「弹幕最大字号」填 14 的时候，一条弹幕都
留不下，界面上却写着「这个视频还没有弹幕」——用户看到的是假信息，还
以为接口坏了。

这里盯住四件事：

* 桥接层报出「一共多少条」和「被设置藏起来多少条」；
* 空状态分得清「本来就没有弹幕」和「被你的设置滤掉了」；
* 字号上下限只能选 B 站真有的字号，选不出来的旧值按「不限」读；
* 这几条守卫自己会对坏掉的实现变红。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.config.settings import BiliSettings
from src.core.bilibili import BiliClient
from src.core.danmaku_prefs import apply_preferences
from src.gui.bilibili_bridge import BilibiliBridge

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "src/gui/assets/index.html").read_text(encoding="utf-8")
APP_JS = (ROOT / "src/gui/assets/app.js").read_text(encoding="utf-8")


def _function_body(source: str, name: str) -> str:
    """The body of a function in the frontend source, braces balanced."""
    match = re.search(rf"function {name}\(", source)
    assert match, f"{name} 不在前端里"
    start = source.index("{", match.end() - 1)
    depth = 0
    for index in range(start, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start:index + 1]
    raise AssertionError(f"{name} 的结尾没找到")


# --------------------------------------------------------------- the filter

def test_a_limit_below_the_real_size_hides_every_danmaku() -> None:
    """B站普通弹幕的原始字号是 25，字号上限填 14 时一条都留不下。

    这是用户看到的那个现象的根因，所以这里用真实的字号值钉住它。
    """
    items = [
        {"text": "第一条", "size": 25, "mode": 1, "color": 16777215,
         "time": 1.0, "uid_hash": "a"},
        {"text": "第二条", "size": 25, "mode": 1, "color": 16777215,
         "time": 2.0, "uid_hash": "b"},
    ]
    assert apply_preferences(items, {"size_max": 25}) == items
    assert apply_preferences(items, {"size_max": 14}) == []


class _FakeBiliClient(BiliClient):
    """Only there to have the right type; none of its methods are called."""

    def __init__(self) -> None:  # noqa: D107 - the parent's does real work
        pass


class _FakeCache:
    """A cache that keeps nothing, so the test never touches the disk."""

    def remember(self, kind: str, key: str, factory):
        return factory(), False

    def discard(self, kind: str, key: str) -> None:
        return None


class _FakeHelper:
    """Answers with three danmaku of the size Bilibili uses."""

    def danmaku(self, bvid: str, cid: int = 0, segments: int = 0) -> dict:
        return {
            "success": True,
            "items": [
                {"text": f"第{n}条", "size": 25, "mode": 1, "color": 16777215,
                 "time": float(n), "uid_hash": str(n)}
                for n in range(1, 4)
            ],
            "count": 3,
            "mask": {},
            "message": "",
        }


def test_the_bridge_says_how_many_the_settings_hid(monkeypatch) -> None:
    """The bridge has to report the total, or the interface cannot tell the
    two kinds of "nothing here" apart."""
    from src.config import settings as settings_module

    bili = BiliSettings()
    bili.danmaku_size_max = 14
    monkeypatch.setattr(
        settings_module, "get_settings",
        lambda: SimpleNamespace(bili=bili),
    )

    bridge = BilibiliBridge(client=_FakeBiliClient())
    monkeypatch.setattr(bridge, "_cache", _FakeCache())

    def _fake_helper(class_name: str):
        return _FakeHelper()

    monkeypatch.setattr(bridge, "_helper", _fake_helper)

    result = bridge.danmaku("BV1xx411c7mD")
    assert result["success"] is True
    assert result["count"] == 0, "字号上限 14 应该把所有弹幕滤掉"
    assert result["total"] == 3, "总数是拉回来的条数，不是滤完的条数"
    assert result["hidden"] == 3, "被藏起来的条数要报出来"


# ------------------------------------------------------------- the empty state

def _empty_state_is_honest(body: str) -> bool:
    """The empty state has to separate the two cases.

    ``total > 0`` means the video does have danmaku and the settings hid
    them; only the ``else`` branch may say "this video has no danmaku".
    """
    return bool(re.search(
        r"if \(total > 0\) \{.*?bili\.danmaku_all_filtered.*?\} else \{.*?bili\.danmaku_empty",
        body, re.S,
    ))


def test_the_empty_state_tells_the_settings_apart_from_the_video() -> None:
    body = _function_body(APP_JS, "renderBiliDanmaku")
    assert _empty_state_is_honest(body), (
        "弹幕全被设置滤掉的时候不能说「这个视频还没有弹幕」"
    )


def test_the_guard_notices_a_broken_empty_state() -> None:
    """The guard has to be able to fail, otherwise it proves nothing."""
    broken = APP_JS.replace("bili.danmaku_all_filtered", "bili.danmaku_empty")
    body = _function_body(broken, "renderBiliDanmaku")
    assert not _empty_state_is_honest(body), "守卫对坏掉的空状态没有反应"


def test_the_total_reaches_the_frontend() -> None:
    """Without the total the interface cannot tell the two cases apart."""
    body = _function_body(APP_JS, "loadBiliDanmaku")
    assert "result.total" in body, "前端没接桥接层报出来的总数"


# -------------------------------------------------------------- the size limits

def _options(control: str) -> set[str]:
    block = re.search(rf'id="{control}"[^>]*>(.*?)</select>', HTML, re.S)
    assert block, f"没有 {control} 这个下拉框"
    return set(re.findall(r'value="([^"]+)"', block.group(1)))


@pytest.mark.parametrize("control", ["bili-danmaku-size-min", "bili-danmaku-size-max"])
def test_the_size_limit_is_a_dropdown(control: str) -> None:
    """A free number field is how a size Bilibili never uses got in."""
    assert re.search(rf'<select id="{control}"', HTML), f"{control} 不是下拉框"
    assert re.search(rf'<input[^>]*id="{control}"', HTML) is None


@pytest.mark.parametrize("control", ["bili-danmaku-size-min", "bili-danmaku-size-max"])
def test_the_size_limit_offers_the_sizes_bilibili_uses(control: str) -> None:
    assert _options(control) == {"0", "12", "18", "25"}


@pytest.mark.parametrize("language", ["zh_cn", "en_us"])
def test_the_size_limits_are_explained(language: str) -> None:
    data = json.loads((ROOT / f"src/i18n/{language}.json").read_text(encoding="utf-8"))
    bili = data["bili"]
    for key in ("settings_danmaku_size_any", "settings_danmaku_size_hint",
                "settings_danmaku_font_hint", "danmaku_all_filtered",
                "danmaku_all_filtered_hint", "danmaku_open_settings"):
        assert bili.get(key), f"{language} 缺 {key}"
    assert "{count}" in bili["danmaku_all_filtered"]
