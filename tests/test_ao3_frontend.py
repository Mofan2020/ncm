"""AO3 页面在界面上的接线。

钉住的是「真的接上了」：页面存在、入口能点、脚本在 app.js 之前加载、
用到的 id 在 HTML 里、引用的桥接方法和翻译键都在。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "src" / "gui" / "assets"
I18N = Path(__file__).resolve().parent.parent / "src" / "i18n"
BRIDGE = (Path(__file__).resolve().parent.parent / "src" / "gui"
          / "bridge.py").read_text(encoding="utf-8")

HTML = (ASSETS / "index.html").read_text(encoding="utf-8")
APP_JS = (ASSETS / "app.js").read_text(encoding="utf-8")
AO3_JS = (ASSETS / "ao3.js").read_text(encoding="utf-8")
STYLE = (ASSETS / "style.css").read_text(encoding="utf-8")


def _catalogue(name: str) -> dict:
    return json.loads((I18N / f"{name}.json").read_text(encoding="utf-8"))


def _flat(data: dict, prefix: str = "") -> dict:
    out: dict = {}
    for key, value in data.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            out.update(_flat(value, path + "."))
        else:
            out[path] = value
    return out


def test_the_page_exists_with_a_top_tab():
    assert 'id="view-ao3"' in HTML
    assert HTML.count('data-view="ao3"') == 1


def test_the_home_page_offers_ao3():
    assert 'id="home-entry-ao3"' in HTML
    assert 'data-entry="ao3"' in HTML
    assert 'id="home-count-ao3"' in HTML


def test_the_page_has_its_three_tabs():
    for tab in ("search", "favorites", "mirrors"):
        assert f'data-ao3-tab="{tab}"' in HTML


def test_the_page_has_search_favorites_and_mirror_controls():
    for element_id in ("ao3-search-input", "ao3-results", "btn-ao3-more",
                       "ao3-favorites", "btn-ao3-export", "btn-ao3-import",
                       "ao3-mirror-list", "ao3-mirror-input",
                       "btn-ao3-mirror-add", "btn-ao3-mirror-reset"):
        assert f'id="{element_id}"' in HTML, element_id


def test_the_page_has_a_detail_panel_and_a_reader():
    for element_id in ("ao3-detail", "ao3-detail-title", "ao3-detail-meta",
                       "ao3-detail-tags", "ao3-detail-intro",
                       "ao3-detail-chapters", "btn-ao3-detail-favorite",
                       "ao3-reader", "ao3-reader-body", "ao3-reader-title",
                       "btn-ao3-reader-prev", "btn-ao3-reader-next"):
        assert f'id="{element_id}"' in HTML, element_id


def test_ao3_js_is_loaded_before_app_js():
    ao3_script = HTML.find('<script src="ao3.js"></script>')
    app_script = HTML.find('<script src="app.js"></script>')
    assert ao3_script != -1 and app_script != -1
    assert ao3_script < app_script


def test_app_js_wires_the_page_into_navigation():
    assert "Ao3UI.init()" in APP_JS
    assert "Ao3UI.enter()" in APP_JS
    assert "if (entry === 'ao3')" in APP_JS
    assert "if (name === 'ao3') return 'ao3';" in APP_JS
    assert "document.getElementById('home-count-ao3')" in APP_JS
    assert "ao3_favorites" in APP_JS


def test_every_element_id_ao3_js_uses_exists():
    ids = set(re.findall(r"ao3El\('([^']+)'\)", AO3_JS))
    # ao3El 也接收拼出来的 id（'ao3-seg-' + name），那一种单独核。
    for name in ("search", "favorites", "mirrors"):
        assert f'id="ao3-seg-{name}"' in HTML
    missing = sorted(i for i in ids if f'id="{i}"' not in HTML)
    assert ids, "ao3.js should look up elements by id"
    assert missing == [], f"ao3.js refers to missing elements: {missing}"


def test_every_bridge_method_ao3_js_calls_exists():
    methods = set(re.findall(r"^    def (\w+)", BRIDGE, re.M))
    called = set(re.findall(r"api\.(ao3_\w+)\(", AO3_JS))
    assert called, "ao3.js should call the bridge"
    missing = sorted(m for m in called if m not in methods)
    assert missing == [], f"ao3.js calls undefined bridge methods: {missing}"


def test_every_i18n_key_ao3_uses_exists_in_both_languages():
    zh = _flat(_catalogue("zh_cn"))
    en = _flat(_catalogue("en_us"))
    used = set(re.findall(r"\bt\('([A-Za-z0-9_.]+)'", AO3_JS))
    used |= set(re.findall(r'data-i18n(?:-title|-placeholder)?="(ao3\.[^"]+)"', HTML))
    missing_zh = sorted(k for k in used if k not in zh)
    missing_en = sorted(k for k in used if k not in en)
    assert used, "ao3.js should use translations"
    assert missing_zh == [], f"missing zh_cn keys: {missing_zh}"
    assert missing_en == [], f"missing en_us keys: {missing_en}"
    # 中英两份的占位符要对得上
    for key in sorted(used):
        if key in zh and key in en:
            assert set(re.findall(r"\{(\w+)\}", zh[key])) == set(
                re.findall(r"\{(\w+)\}", en[key])), key


def test_ao3_styles_exist():
    for selector in (".ao3-card", ".ao3-detail", ".ao3-reader", ".ao3-mirror-row"):
        assert selector in STYLE, selector


def test_the_fandom_tab_and_controls_exist():
    assert 'data-ao3-tab="fandoms"' in HTML
    for element_id in ("ao3-fandom-filter", "ao3-fandom-input", "ao3-fandom-sort",
                       "btn-ao3-fandom-browse", "btn-ao3-fandom-favorite",
                       "ao3-fandom-favorites", "ao3-fandom-results",
                       "ao3-fandom-state", "btn-ao3-fandom-more", "ao3-fandom-title"):
        assert f'id="{element_id}"' in HTML, element_id
    for method in ("ao3_search", "ao3_browse", "ao3_fandoms", "ao3_set_fandom_favorite"):
        assert f"api.{method}(" in AO3_JS, method
