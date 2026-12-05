"""The aggregated search has to look at the platforms the user picked.

The platform control is a set of buttons, not a radio group: several
platforms can be on at once, and "all" is the sum of them.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = (ROOT / "src" / "gui" / "assets" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "src" / "gui" / "assets" / "index.html").read_text(encoding="utf-8")


def _function(name: str) -> str:
    """The body of one function, braces balanced."""
    start = APP.index(f"function {name}(")
    depth = 0
    seen = False
    for index in range(APP.index("{", start), len(APP)):
        char = APP[index]
        if char == "{":
            depth += 1
            seen = True
        elif char == "}":
            depth -= 1
            if seen and depth == 0:
                return APP[start:index + 1]
    raise AssertionError(f"the end of {name} was not found")


def _block(marker: str, until: str) -> str:
    """The text between two markers."""
    start = APP.index(marker)
    end = APP.index(until, start)
    return APP[start:end]


def test_the_platform_list_names_every_source():
    """Every platform the search can ask has to be in the list."""
    match = re.search(r"const COMBINED_SOURCES = \[([^\]]*)\]", APP)
    assert match, "COMBINED_SOURCES is missing"
    sources = re.findall(r"'([a-z]+)'", match.group(1))
    assert sources == ["netease", "bilibili", "bangumi", "pixiv", "jjwxc"], sources


def test_the_platform_buttons_are_there():
    """The control offers every platform plus "all"."""
    block = re.search(r'id="aggr-source"[^>]*>(.*?)</div>', HTML, re.S)
    assert block, "the platform control is missing"
    values = re.findall(r'data-value="([a-z]+)"', block.group(1))
    assert values == ["all", "netease", "bilibili", "bangumi", "pixiv", "jjwxc"], values


def test_no_platform_means_all_of_them():
    """Nothing ticked means every platform, not nothing at all."""
    body = _function("combinedSources")
    assert "COMBINED_SOURCES.slice()" in body
    assert "picked.length ? picked" in body


def test_setting_the_platforms_ticks_exactly_those():
    """The control shows the platforms that are on."""
    body = _function("setCombinedSources")
    assert "picked.indexOf(value) >= 0" in body
    # "all" is lit only when every platform is on.
    assert "picked.length === COMBINED_SOURCES.length" in body


def test_the_click_handler_toggles_a_platform():
    """Clicking a platform adds it; clicking it again takes it away."""
    body = _block("const value = tab.dataset.value;\n            if (value === 'all')",
                  "prepareCombinedFilters().then(")
    assert "current.indexOf(value) >= 0" in body
    assert "current.filter((name) => name !== value)" in body


def test_only_the_picked_platforms_are_asked():
    """A platform that is off must not be asked for anything."""
    body = _block("const wanted = [];", "await Promise.all(wanted);")
    for source in ("netease", "bilibili", "bangumi", "pixiv"):
        assert f"sources.indexOf('{source}') >= 0" in body, source
    assert "loadCombinedBangumi(requestId)" in body


def test_bangumi_is_part_of_the_aggregated_search():
    """Bangumi has its own loader and its own row."""
    assert "async function loadCombinedBangumi(" in APP
    assert "function bangumiSubjectRow(" in APP
    assert "state.api.search_bangumi" in APP


def test_a_bangumi_row_opens_the_bangumi_page():
    """Picking a Bangumi result goes to the Bangumi page."""
    body = _function("openCombinedRow")
    assert "row.source === 'bangumi'" in body
    assert "openBangumiSubject(" in body


def test_the_bangumi_row_says_how_many_episodes_it_has():
    """The sub-line of a Bangumi row is the date, the platform and the count."""
    assert "sub_bangumi_eps" in APP
