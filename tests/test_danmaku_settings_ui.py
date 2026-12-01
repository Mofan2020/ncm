"""弹幕的个性化设置要能从设置页改到。

偏好项早就在 settings.yaml 和显示模块里了，但设置页一个入口都没有，用户
根本改不了。这里盯住三件事：控件在页面上、页面读写时用到它、后端收得下它。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.config.settings import BiliSettings

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "src/gui/assets/index.html").read_text(encoding="utf-8")
APP_JS = (ROOT / "src/gui/assets/app.js").read_text(encoding="utf-8")
BRIDGE = (ROOT / "src/gui/bridge.py").read_text(encoding="utf-8")
DISPLAY_JS = (ROOT / "src/gui/assets/danmaku-display.js").read_text(encoding="utf-8")
PREFS = (ROOT / "src/core/danmaku_prefs.py").read_text(encoding="utf-8")

# (控件 id, 设置里的键, 文案键)
CONTROLS = [
    ("bili-danmaku-speed", "danmaku_speed", "settings_danmaku_speed"),
    ("bili-danmaku-area-scroll", "danmaku_areas", "settings_danmaku_area_scroll"),
    ("bili-danmaku-area-top", "danmaku_areas", "settings_danmaku_area_top"),
    ("bili-danmaku-area-bottom", "danmaku_areas", "settings_danmaku_area_bottom"),
    ("bili-danmaku-display-mode", "danmaku_display_mode", "settings_danmaku_display_mode"),
    ("bili-danmaku-display-area", "danmaku_display_area", "settings_danmaku_display_area"),
    ("bili-danmaku-size-min", "danmaku_size_min", "settings_danmaku_size_min"),
    ("bili-danmaku-size-max", "danmaku_size_max", "settings_danmaku_size_max"),
    ("bili-danmaku-color", "danmaku_color", "settings_danmaku_color"),
    ("bili-danmaku-colors", "danmaku_colors", "settings_danmaku_colors"),
    ("bili-danmaku-blocked-words", "danmaku_blocked_words", "settings_danmaku_blocked_words"),
    ("bili-danmaku-blocked-users", "danmaku_blocked_users", "settings_danmaku_blocked_users"),
    ("bili-danmaku-merge", "danmaku_merge_mode", "settings_danmaku_merge"),
    ("bili-danmaku-density", "danmaku_density", "settings_danmaku_density"),
    ("bili-danmaku-max-count", "danmaku_max_count", "settings_danmaku_max_count"),
]


@pytest.mark.parametrize("control,key,label", CONTROLS)
def test_the_control_is_on_the_settings_page(control: str, key: str, label: str) -> None:
    assert f'id="{control}"' in HTML, f"设置页没有 {control}"
    assert f'data-i18n="bili.{label}"' in HTML, f"{control} 没有文案键"


@pytest.mark.parametrize("control,key,label", CONTROLS)
def test_the_page_reads_and_writes_the_control(control: str, key: str, label: str) -> None:
    # 打开设置时填进控件，保存时从控件读出来，两个方向都得有。
    assert APP_JS.count(control) >= 2, f"{control} 只在一处出现，页面没真正读写它"


@pytest.mark.parametrize("control,key,label", CONTROLS)
def test_the_backend_takes_the_value(control: str, key: str, label: str) -> None:
    assert hasattr(BiliSettings(), key), f"设置里没有 {key}"
    assert f'"{key}"' in BRIDGE, f"桥接层没收 {key}"


@pytest.mark.parametrize("language", ["zh_cn", "en_us"])
def test_the_labels_are_translated(language: str) -> None:
    data = json.loads((ROOT / f"src/i18n/{language}.json").read_text(encoding="utf-8"))
    for _control, _key, label in CONTROLS:
        assert data["bili"].get(label), f"{language} 缺 {label}"


def _options(control: str) -> set[str]:
    block = re.search(rf'id="{control}"[^>]*>(.*?)</select>', HTML, re.S)
    assert block, f"没有 {control} 这个下拉框"
    return set(re.findall(r'value="([^"]+)"', block.group(1)))


def test_the_display_mode_offers_what_the_display_module_knows() -> None:
    offered = _options("bili-danmaku-display-mode")
    known = set(re.findall(r"'([a-z]+)'", DISPLAY_JS.split("mode: [")[1].split("]")[0]))
    assert known, "显示模块里找不到那组显示方式"
    assert offered == known, f"下拉框给的 {offered}，显示模块只认 {known}"


def test_the_merge_offers_what_the_prefs_module_knows() -> None:
    offered = _options("bili-danmaku-merge")
    known = set(re.findall(r'"(none|same_text|same_user)"', PREFS))
    assert known, "弹幕偏好里找不到那组合并方式"
    assert offered == known, f"下拉框给的 {offered}，后端只认 {known}"
