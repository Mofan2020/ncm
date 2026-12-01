"""弹幕在播放时能不能画出来。

游标写错过一次：先推游标再看时间，第一帧就把「还没到时间」的弹幕跳过去了，
整张列表再也不会画出一条。两处渲染器的写法都要盯住。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_JS = (ROOT / "src/gui/assets/app.js").read_text(encoding="utf-8")
PLAYER_JS = (ROOT / "src/gui/assets/bili-player-window.js").read_text(encoding="utf-8")


def _block(text: str, marker: str) -> str:
    index = text.index(marker)
    return text[index:index + 600]


def test_the_main_window_keeps_the_cursor_on_a_danmaku_that_is_not_due_yet() -> None:
    block = _block(APP_JS, "while (biliDetail.danmakuCursor < visible.length)")
    start = block.index("const item = ")
    check = block.index("> now")
    assert "danmakuCursor += 1" not in block[start:check], (
        "主窗口先推了游标再看时间，还没到的弹幕会被永远跳过")


def test_the_player_window_keeps_the_cursor_on_a_danmaku_that_is_not_due_yet() -> None:
    block = _block(PLAYER_JS, "while (state.danmakuCursor < state.danmaku.length)")
    start = block.index("const item = ")
    check = block.index("> now")
    assert "danmakuCursor += 1" not in block[start:check], (
        "播放窗口先推了游标再看时间，还没到的弹幕会被永远跳过")


def test_the_display_area_setting_reaches_both_windows() -> None:
    # 设置里的「显示区域」要能落到两个渲染器上。
    assert "danmaku_display_area" in APP_JS
    assert "danmaku_display_area" in PLAYER_JS
