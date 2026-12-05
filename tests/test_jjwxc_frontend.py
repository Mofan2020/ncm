"""晋江这一摊在界面上的接线。

新加一个来源最容易出的错是「做了一半」：后端有了、页面没有；页面有了、
聚合搜索里没有；备份里有、设置里没有。这个文件把该接的地方都钉住，
钉的是**真的接上了**（能数出来的），不是「字符串出现过」。

对照的清单来自 ``webview-app-development`` 的 ``new-source-integration``：
账号中心 / 设置 / 聚合搜索 / 详情页 / 备份 / i18n / 契约测试。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "src" / "gui" / "assets"
I18N = Path(__file__).resolve().parent.parent / "src" / "i18n"
BRIDGE = (Path(__file__).resolve().parent.parent / "src" / "gui"
          / "bridge.py").read_text(encoding="utf-8")
BACKUP = (Path(__file__).resolve().parent.parent / "src" / "core"
          / "backup.py").read_text(encoding="utf-8")

HTML = (ASSETS / "index.html").read_text(encoding="utf-8")
APP_JS = (ASSETS / "app.js").read_text(encoding="utf-8")
JJWXC_JS = (ASSETS / "jjwxc.js").read_text(encoding="utf-8")
READER_JS = (ASSETS / "jjwxc-reader.js").read_text(encoding="utf-8")
READER_WINDOW_JS = (ASSETS / "jjwxc-reader-window.js").read_text(encoding="utf-8")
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


# ---------------------------------------------------------------- 页面

def test_the_page_exists():
    """晋江有自己的一页，一个顶格标签指过去。"""
    assert 'id="view-jjwxc"' in HTML
    assert HTML.count('data-view="jjwxc"') == 1


def test_the_page_has_its_three_tabs():
    """搜索、收藏、阅读记录。"""
    for tab in ("search", "favorites", "history"):
        assert f'data-jjwxc-tab="{tab}"' in HTML


def test_the_page_has_a_search_box_and_a_result_list():
    assert 'id="jjwxc-search-input"' in HTML
    assert 'id="jjwxc-results"' in HTML
    assert 'id="jjwxc-filters"' in HTML
    assert 'id="jjwxc-tag"' in HTML


def test_the_page_has_a_detail_panel_and_a_reader():
    assert 'id="jjwxc-detail"' in HTML
    assert 'id="jjwxc-detail-chapters"' in HTML
    assert 'id="jjwxc-reader"' in HTML
    assert 'id="jjwxc-reader-scroller"' in HTML


def test_the_home_page_offers_the_novels():
    assert 'id="home-entry-jjwxc"' in HTML
    assert 'data-entry="jjwxc"' in HTML


def test_the_scripts_are_loaded_in_the_right_order():
    """jjwxc.js 在 app.js 之前（它要用 app.js 的 state / t）。

    顺序反了的话，jjwxc.js 里的全局名字在 app.js 加载前就定型了。
    """
    order = [m.group(1) for m in re.finditer(
        r'<script src="([^"]+)"></script>', HTML)]
    assert "jjwxc-reader.js" in order
    assert "jjwxc.js" in order
    assert order.index("jjwxc.js") < order.index("app.js")


# ---------------------------------------------------------------- 桥

def test_every_bridge_method_the_page_calls_exists():
    """页面调的每一个 jjwxc_* 方法，后端都得有。"""
    called = set(re.findall(r"\bjjwxc_([a-z_]+)\s*\(", APP_JS + JJWXC_JS))
    called |= set(re.findall(r"\bjjwxc_([a-z_]+)\s*\(", READER_WINDOW_JS))
    for name in sorted(called):
        assert f"def jjwxc_{name}(" in BRIDGE, f"jjwxc_{name} is missing"


def test_the_bridge_hands_out_the_filter_options():
    """筛选选项表是界面上的下拉框的来源。"""
    assert "def jjwxc_filters(" in BRIDGE
    assert "def jjwxc_tags(" in BRIDGE


def test_the_reader_window_is_opened_through_the_bridge():
    """开新窗口是后端的事（要拿到 webview）。"""
    assert "def jjwxc_open_reader(" in BRIDGE
    assert "jjwxc-reader.html" in BRIDGE


# ---------------------------------------------------------------- 聚合搜索

def test_the_novels_are_part_of_the_aggregated_search():
    """聚合搜索要认晋江这个来源。"""
    assert "'jjwxc'" in APP_JS
    assert "async function loadCombinedJjwxc(" in APP_JS
    assert "state.api.jjwxc_search" in APP_JS


def test_a_novel_row_opens_the_novel_page():
    body = APP_JS[APP_JS.find("function openCombinedRow("):]
    body = body[:body.find("\n}\n") + 3]
    assert "row.source === 'jjwxc'" in body
    assert "JjwxcUI.openDetail" in body


def test_the_platform_button_is_there():
    block = re.search(r'id="aggr-source"[^>]*>(.*?)</div>', HTML, re.S)
    assert block
    assert 'data-value="jjwxc"' in block.group(1)


def test_the_aggregated_search_counts_the_novels_as_a_source():
    """「都翻完了」的判断要算上晋江，否则那一行永远不出现。"""
    body = APP_JS[APP_JS.find("function combinedExhausted("):]
    body = body[:body.find("\n}\n") + 3]
    assert "combined.jjwxcDone" in body


# ---------------------------------------------------------------- 备份

def test_the_backup_has_a_jjwxc_section():
    assert "GROUP_JJWXC" in BACKUP
    assert "def export_jjwxc_data(" in BACKUP
    for key in ("jjwxc.favorites", "jjwxc.history", "jjwxc.progress",
                "jjwxc.downloads"):
        assert key in BACKUP, key


def test_the_bridge_wires_the_backup_both_ways():
    """导出和导入都要过晋江这一段。"""
    assert "export_jjwxc_data(" in BRIDGE
    assert "jjwxc=self.jjwxc.store" in BRIDGE


# ---------------------------------------------------------------- i18n

def test_both_languages_have_the_jjwxc_keys():
    zh = _flat(_catalogue("zh_cn"))
    en = _flat(_catalogue("en_us"))
    assert "jjwxc.title" in zh and "jjwxc.title" in en
    assert zh["jjwxc.title"] != en["jjwxc.title"]


def test_the_keys_the_markup_uses_exist():
    """页面上的 data-i18n 键都要在目录里。"""
    zh = _flat(_catalogue("zh_cn"))
    used = set(re.findall(r'data-i18n(?:-title|-placeholder)?="(jjwxc\.[^"]+)"',
                          HTML))
    assert used
    missing = sorted(key for key in used if key not in zh)
    assert not missing, f"the catalogue is missing keys: {missing}"


def test_the_keys_the_scripts_use_exist():
    zh = _flat(_catalogue("zh_cn"))
    used = set(re.findall(r"\bt\('(jjwxc\.[a-z_.]+)'\)",
                          APP_JS + JJWXC_JS + READER_WINDOW_JS))
    missing = sorted(key for key in used if key not in zh)
    assert not missing, f"the catalogue is missing keys: {missing}"


# ---------------------------------------------------------------- 页面逻辑

def test_the_vip_chapters_are_marked_and_not_readable():
    """VIP 章节要标出来，点开只提示，不去取正文。"""
    assert "is_vip" in JJWXC_JS
    assert "jjwxc.vip_cannot_read" in JJWXC_JS
    # 点 VIP 章的时候不能去取正文
    row = JJWXC_JS[JJWXC_JS.find("function jjwxcChapterRow("):]
    row = row[:row.find("\n}\n") + 3]
    assert "chapter.is_vip" in row
    assert "jjwxc_chapter" not in row


def test_the_reader_is_shared_by_both_places():
    """主窗口里的内嵌阅读器和独立窗口共用一份渲染代码。"""
    assert "JjwxcReader.render" in JJWXC_JS
    assert "JjwxcReader.render" in READER_WINDOW_JS


def test_the_reader_settings_reach_both_places():
    """字号、背景、行距、字体四项，两边都要用上。

    四项都在共用的排版代码（``jjwxc-reader.js``）里落地，两个页面把设置
    交给它——主窗口交的是整份 ``settings.jjwxc``，独立窗口也自己读一份。
    独立窗口另外要按名字碰其中两项（字号和背景，它有加减号和换背景的按钮）。
    """
    for field in ("reader_font_size", "reader_background", "reader_line_height",
                  "reader_font_family"):
        assert field in READER_JS, field
    assert "JjwxcReader.applySettings" in JJWXC_JS
    assert "jjwxcState.readerSettings" in JJWXC_JS
    assert "JjwxcReader.applySettings" in READER_WINDOW_JS
    for field in ("reader_font_size", "reader_background"):
        assert field in READER_WINDOW_JS, field


def test_the_reader_window_can_close_itself():
    """关窗口要请后端关。

    ``window.close()`` 在 pywebview 的独立窗口里是空操作——那个 API 只对
    浏览器里 window.open 出来的弹窗有效。所以开窗口时发一个 token 下去，
    阅读器拿它请后端销毁那个窗口。
    """
    assert "def jjwxc_close_reader(" in BRIDGE
    assert '"w": token' in BRIDGE, "the token has to travel in the url"
    assert "jjwxc_close_reader" in READER_WINDOW_JS
    assert "state.token" in READER_WINDOW_JS


def test_the_reader_background_goes_onto_the_root_element():
    """背景写在根节点上，不是正文那个 div 上。

    CSS 变量只往下继承，写在 #jr-reader 上的话，画背景的 .jr-root 收不到，
    换背景按钮点了看着没反应。
    """
    assert "applySettings(el('jr-root')" in READER_WINDOW_JS
    assert "applySettings(el('jr-reader')" not in READER_WINDOW_JS
    # 「跟随应用」要留标记，深色规则靠它匹配
    assert "dataset.jjwxcBackground = 'system'" in READER_JS


def test_the_reader_window_is_a_user_setting():
    """开不开新窗口由设置说了算。"""
    assert "reader_window" in JJWXC_JS
    assert "reader_window" in BRIDGE


def test_the_reader_setting_is_read_from_the_loaded_settings():
    """设置要从 app.js 的 state.settings 里读。

    页面自己那份（jjwxcState.readerSettings）只有保存过设置之后才有值——
    只用它的话，「阅读时开新窗口」在重启后是不生效的，读着读着又回到主
    窗口里读。
    """
    assert "jjwxcSettings()" in JJWXC_JS
    helper = JJWXC_JS[JJWXC_JS.find("function jjwxcSettings("):]
    helper = helper[:helper.find("\n}\n") + 3]
    assert "state.settings" in helper
    assert "state.settings.jjwxc" in helper


def test_the_choose_folder_buttons_say_choose_a_folder():
    """「选下载目录」的按钮不能写成「选择图片」。"""
    for button in ("btn-bangumi-choose-dir", "btn-pixiv-choose-dir",
                   "btn-jjwxc-choose-dir"):
        block = re.search(rf'id="{button}".*?</button>', HTML, re.S)
        assert block, f"{button} is missing"
        assert 'data-i18n="settings.choose_dir"' in block.group(0), button
        assert "choose_background" not in block.group(0), button


def test_every_choose_folder_button_is_wired():
    """每个「选下载目录」的按钮都要有事件。"""
    for button in ("btn-pixiv-choose-dir", "btn-jjwxc-choose-dir"):
        assert button in APP_JS, f"{button} has no handler"


def test_the_folder_dialog_does_not_touch_the_global_download_dir():
    """选目录不能顺手改掉全局的下载目录。

    每个来源各有各的下载目录，动全局的会连累别的来源。
    """
    body = BRIDGE[BRIDGE.find("def choose_folder("):]
    body = body[:body.find("\n    def ") if "\n    def " in body else 2000]
    assert "update_download" not in body
    assert '"success": True' in body


def test_the_favourite_button_shows_that_it_is_favourited():
    """收藏了要看得见：图标填上、按钮变红。"""
    assert "setIcon(favButton, 'star', { filled: favorite })" in JJWXC_JS
    assert "jjwxc-detail-actions .btn-icon.is-active" in STYLE
    assert "is-active" in JJWXC_JS
