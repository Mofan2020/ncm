"""Bangumi（番组计划）入口暂时下线：三个页面入口和设置页签都收起。

规则源现在不可用，整个 Bangumi 先不在界面上露出来。页面代码、bridge 与
后端配置留着，所以恢复时只要把入口加回去（见 index.html 和 app.js 的注释）。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = (ROOT / "src" / "gui" / "assets" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "src" / "gui" / "assets" / "index.html").read_text(encoding="utf-8")


def _aggr_source_block() -> str:
    match = re.search(r'id="aggr-source"[^>]*>(.*?)</div>', HTML, re.S)
    assert match, "the platform control is missing"
    return match.group(1)


def test_no_top_tab_opens_bangumi():
    assert 'data-view="bangumi"' not in HTML


def test_the_home_card_is_hidden():
    """The card stays in the DOM (app.js looks its counter up by id) but hidden."""
    card = re.search(r'<button[^>]*id="home-entry-bangumi"[^>]*>', HTML)
    assert card, "the home card is missing"
    assert "hidden" in card.group(0), card.group(0)


def test_aggregated_search_does_not_offer_bangumi():
    assert 'data-value="bangumi"' not in _aggr_source_block()
    match = re.search(r"const COMBINED_SOURCES = \[([^\]]*)\]", APP)
    assert match, "COMBINED_SOURCES is missing"
    assert "bangumi" not in match.group(1)


def test_the_settings_tab_and_panel_are_hidden():
    tab = re.search(r'<button[^>]*data-tab="bangumi"[^>]*>', HTML)
    panel = re.search(r'<div[^>]*data-panel="bangumi"[^>]*>', HTML)
    assert tab and "hidden" in tab.group(0), tab
    assert panel and "hidden" in panel.group(0), panel


def test_the_page_and_its_code_stay_for_re_enabling():
    assert 'id="view-bangumi"' in HTML
    assert "function openBangumiSubject(" in APP
    assert "function renderBangumiResults(" in APP


def test_combined_search_does_not_wait_for_bangumi_forever():
    """Bangumi is not in COMBINED_SOURCES, so its done flag must start finished."""
    assert re.search(r"\bbangumiDone:\s*true\b", APP)
    assert not re.search(r"combined\.bangumiDone\s*=\s*false\b", APP)
    assert re.search(r"combined\.bangumiDone\s*=\s*true\b", APP)
