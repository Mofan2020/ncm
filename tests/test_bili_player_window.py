"""The Bilibili player window: the page, its contract and the bridge method.

The player window is a page of its own with its own script, so it needs the
same three links as the main interface: the ids of the markup, the i18n keys
and the names of the bridge methods.  A missing one shows up as an empty
button or a raw key on screen, never as a Python error.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "src" / "gui" / "assets"
I18N = ROOT / "src" / "i18n"

PLAYER_HTML = (ASSETS / "bili-player.html").read_text(encoding="utf-8")
PLAYER_JS = (ASSETS / "bili-player-window.js").read_text(encoding="utf-8")
PLAYER_CSS = (ASSETS / "bili-player.css").read_text(encoding="utf-8")


def _flat_catalogue(name: str) -> dict[str, str]:
    data = json.loads((I18N / f"{name}.json").read_text(encoding="utf-8"))
    flat: dict[str, str] = {}

    def walk(node: dict, prefix: str = "") -> None:
        for key, value in node.items():
            path = f"{prefix}{key}"
            if isinstance(value, dict):
                walk(value, path + ".")
            else:
                flat[path] = value

    walk(data)
    return flat


def test_the_player_assets_are_there():
    """A missing file only shows up as an empty window."""
    for name in ("bili-player.html", "bili-player.css", "bili-player-window.js"):
        assert (ASSETS / name).exists(), name


def test_the_page_loads_its_own_script_and_style():
    assert 'href="bili-player.css"' in PLAYER_HTML
    assert 'src="bili-player.js"' in PLAYER_HTML
    assert 'src="bili-player-window.js"' in PLAYER_HTML


def test_every_element_id_the_player_script_uses_exists():
    # The player script has its own little `el()` helper, so both spellings
    # have to be looked at.
    ids = set(re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", PLAYER_JS))
    ids |= set(re.findall(r"\bel\(['\"]([^'\"]+)['\"]\)", PLAYER_JS))
    missing = sorted(i for i in ids if f'id="{i}"' not in PLAYER_HTML)
    assert ids, "the player script should look up elements by id"
    assert missing == [], f"the player script refers to missing elements: {missing}"


def test_the_favourite_dialog_can_create_a_folder_at_the_bottom():
    """收藏弹窗底部要有新建收藏夹：输入名字、私密、建好直接勾上。"""
    assert (PLAYER_HTML.index('id="bp-fav-list"')
            < PLAYER_HTML.index('id="bp-fav-new-title"')
            < PLAYER_HTML.index('id="bp-fav-save"'))
    for element_id in ("bp-fav-new-title", "bp-fav-new-private", "bp-fav-new-create"):
        assert f'id="{element_id}"' in PLAYER_HTML, f"{element_id} is missing"
    assert "async function createFavoriteFolder" in PLAYER_JS
    assert "bili_create_favorite_folder(" in PLAYER_JS
    assert "bili.folder_create_title" in PLAYER_JS
    assert "bili.folder_private" in PLAYER_JS
    assert "'bp-fav-new-create', 'bili.folder_create'" in PLAYER_JS
    # 建完的新行是勾上的，保存时才算得进 add_media_ids。
    assert "check.dataset.was = '0'" in PLAYER_JS
    assert "favNewCreate.addEventListener('click', createFavoriteFolder)" in PLAYER_JS


def test_the_comments_show_the_pin_badge_and_the_order():
    """置顶评论要带可见的「置顶」标签，顺序是置顶 > 自己的 > 其他。"""
    app_js = (ASSETS / "app.js").read_text(encoding="utf-8")
    style = (ASSETS / "style.css").read_text(encoding="utf-8")
    for source in (PLAYER_JS, app_js):
        assert "bili.comment_pinned" in source
        assert "comment.pinned" in source
        assert "comment.is_owner" in source
    assert ".bp-comment-pin" in PLAYER_CSS
    assert ".bili-comment-pin" in style
    for language in ("zh_cn", "en_us"):
        catalogue = _flat_catalogue(language)
        assert catalogue.get("bili.comment_pinned", "").strip()


def _function_source(js: str, name: str) -> str:
    """The source of one function (async included), braces counted."""
    start = js.find(f"function {name}(")
    assert start >= 0, f"{name} is not defined"
    if js[max(0, start - 6):start] == "async ":
        start -= 6
    index = js.find("{", start)
    depth = 0
    while index < len(js):
        if js[index] == "{":
            depth += 1
        elif js[index] == "}":
            depth -= 1
            if depth == 0:
                return js[start:index + 1]
        index += 1
    raise AssertionError(f"the function {name} is not closed")


def test_the_player_window_create_folder_ticks_the_new_row(tmp_path):
    """建好收藏夹后新行是勾上的（data-was=0），保存时才会进 add 列表。"""
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        import pytest
        pytest.skip("node is not installed")
    fn = _function_source(PLAYER_JS, "createFavoriteFolder")
    script = f"""
const calls = [];
const nodes = {{
  'bp-fav-new-title': {{value: '新夹子'}},
  'bp-fav-new-private': {{checked: true}},
  'bp-fav-new-create': {{disabled: false}},
  'bp-fav-list': {{
    children: [], querySelector: () => null,
    appendChild(c) {{ this.children.push(c); return c; }}
  }},
  'bp-status': {{textContent: ''}}
}};
function el(id) {{ return nodes[id] || null; }}
function t(key) {{ return key; }}
function makeElement() {{
  return {{
    children: [], dataset: {{}},
    appendChild(c) {{ this.children.push(c); return c; }}
  }};
}}
const document = {{ createElement: () => makeElement() }};
const state = {{
  api: {{
    bili_create_favorite_folder: async (title, intro, privacy) => {{
      calls.push({{title, intro, privacy}});
      return {{success: true, id: '888'}};
    }}
  }}
}};
{fn}
(async () => {{
  await createFavoriteFolder();
  const row = nodes['bp-fav-list'].children[0];
  const check = row ? row.children[0] : null;
  console.log(JSON.stringify({{
    calls,
    rowClass: row ? row.className : '',
    folder: check ? check.dataset.folder : '',
    checked: check ? !!check.checked : false,
    was: check ? check.dataset.was : '',
    title: nodes['bp-fav-new-title'].value,
    status: nodes['bp-status'].textContent
  }}));
}})();
"""
    path = tmp_path / "check-player-folder.mjs"
    path.write_text(script, encoding="utf-8")
    done = subprocess.run([node, str(path)], capture_output=True, text=True,
                          timeout=30, encoding="utf-8", errors="replace")
    assert done.returncode == 0, done.stderr
    data = json.loads(done.stdout.strip().splitlines()[-1])
    assert data["calls"] == [{"title": "新夹子", "intro": "", "privacy": 1}]
    assert data["rowClass"] == "bp-fav-check"
    assert data["folder"] == "888"
    assert data["checked"] is True
    assert data["was"] == "0"
    assert data["title"] == ""
    assert data["status"] == "bili.folder_created"


def test_the_like_button_uses_the_liked_copy_and_red_style():
    """已点赞时按钮要变红、文字写「已点赞」，不是简单的「已赞」。"""
    zh = _flat_catalogue("zh_cn")
    assert zh["bili.like"] == "点赞"
    assert zh["bili.liked"] == "已点赞"
    assert "is-liked" in PLAYER_JS
    assert "#bp-like.is-liked" in PLAYER_CSS
    assert "#f43f5e" in PLAYER_CSS
    style = (ASSETS / "style.css").read_text(encoding="utf-8")
    assert "#btn-bili-like.is-active" in style


def test_the_player_like_button_shows_and_toggles_state(tmp_path):
    """已点赞再点一次是取消，未点赞点一次是点赞，按钮跟着变。"""
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        import pytest
        pytest.skip("node is not installed")
    parts = "\n".join(
        _function_source(PLAYER_JS, name)
        for name in ("renderStats", "toggleLike")
    )
    script = f"""
const calls = [];
const likeNode = {{
  textContent: '', pressed: '',
  classes: {{}},
  classList: {{
    toggle(name, on) {{ likeNode.classes[name] = !!on; }}
  }},
  setAttribute(name, value) {{ likeNode[name] = value; }}
}};
const nodes = {{
  'bp-stats': {{children: [], appendChild(c) {{ this.children.push(c); return c; }} }},
  'bp-like': likeNode,
  'bp-status': {{textContent: ''}}
}};
function el(id) {{ return nodes[id] || null; }}
function formatCount(value) {{ return String(value); }}
function t(key) {{
  return {{'bili.plays': '播放 {{count}}', 'bili.stat_danmaku': '弹幕 {{count}}',
           'bili.stat_reply': '评论 {{count}}', 'bili.stat_like': '点赞 {{count}}',
           'bili.like': '点赞', 'bili.liked': '已点赞'}}[key] || key;
}}
const document = {{ createElement: () => ({{
  textContent: '', appendChild(c) {{ this.children = this.children || []; return c; }}
}}) }};
const state = {{
  bvid: 'BV1', liked: true, stat: {{view: 10, danmaku: 2, reply: 3, like: 4}},
  api: {{
    bili_like_video: async (bvid, next) => {{
      calls.push({{bvid, next}});
      return {{success: true}};
    }}
  }}
}};
{parts}
(async () => {{
  renderStats();
  const first = {{text: likeNode.textContent, liked: !!likeNode.classes['is-liked'],
                  pressed: likeNode['aria-pressed']}};
  await toggleLike();
  const second = {{liked: state.liked, text: likeNode.textContent,
                   likedClass: !!likeNode.classes['is-liked']}};
  await toggleLike();
  const third = {{liked: state.liked, text: likeNode.textContent,
                  likedClass: !!likeNode.classes['is-liked']}};
  console.log(JSON.stringify({{calls, first, second, third}}));
}})();
"""
    path = tmp_path / "check-player-like.mjs"
    path.write_text(script, encoding="utf-8")
    done = subprocess.run([node, str(path)], capture_output=True, text=True,
                          timeout=30, encoding="utf-8", errors="replace")
    assert done.returncode == 0, done.stderr
    data = json.loads(done.stdout.strip().splitlines()[-1])
    assert data["first"] == {"text": "已点赞", "liked": True, "pressed": "true"}
    assert data["calls"] == [
        {"bvid": "BV1", "next": False},
        {"bvid": "BV1", "next": True},
    ]
    assert data["second"] == {"liked": False, "text": "点赞", "likedClass": False}
    assert data["third"] == {"liked": True, "text": "已点赞", "likedClass": True}


def test_every_i18n_key_the_player_uses_exists():
    catalogue = _flat_catalogue("zh_cn")
    used = set(re.findall(r"\bt\(['\"]([A-Za-z0-9_.]+)['\"]", PLAYER_JS))
    missing = sorted(key for key in used if key not in catalogue)
    assert missing == [], f"the player uses undefined i18n keys: {missing}"


def test_every_bridge_method_the_player_uses_exists():
    from src.gui.bridge import GuiBridge

    used = set(re.findall(r"\bapi\.([a-z_][a-z0-9_]*)\(", PLAYER_JS))
    missing = sorted(
        name for name in used
        if not hasattr(GuiBridge, name) and name != "playBiliVideo"
    )
    assert used, "the player should call the bridge"
    assert missing == [], f"the player calls methods the bridge does not have: {missing}"


def test_the_player_window_is_opened_by_the_bridge(bridge):
    """A video opens in a window of its own, with the id in the address."""
    captured: dict = {}

    class FakeEvent:
        """Stands in for pywebview's event object."""

        def __init__(self):
            self.handlers: list = []

        def __iadd__(self, other):
            self.handlers.append(other)
            return self

    class FakeEvents:
        def __init__(self):
            self.closed = FakeEvent()

    class FakeWindow:
        def __init__(self):
            self.events = FakeEvents()
            self.destroyed = False

        def restore(self):
            return None

        def destroy(self):
            self.destroyed = True

    class FakeModule:
        @staticmethod
        def create_window(**kwargs):
            captured.update(kwargs)
            return FakeWindow()

    bridge._webview_module = FakeModule
    bridge._call_js = lambda *a, **k: None

    result = bridge.open_bili_player_window("BV1xx411c7mD", 2, 16)

    assert result["success"] is True
    assert result["opened"] is True
    assert captured.get("js_api") is bridge
    url = captured.get("url") or ""
    query = parse_qs(urlparse(url).query)
    assert query.get("bvid") == ["BV1xx411c7mD"], url
    assert query.get("page") == ["2"], url
    assert query.get("quality") == ["16"], url
    assert "bili-player.html" in url, url
    assert bridge._bili_player_windows, "the window has to be remembered"


def test_an_open_video_is_not_opened_twice(bridge):
    """The second click brings the window to the front instead."""
    calls: list = []

    class FakeEvent:
        """Stands in for pywebview's event object."""

        def __init__(self):
            self.handlers: list = []

        def __iadd__(self, other):
            self.handlers.append(other)
            return self

    class FakeEvents:
        def __init__(self):
            self.closed = FakeEvent()

    class FakeWindow:
        def __init__(self):
            self.events = FakeEvents()
            self.restored = 0

        def restore(self):
            self.restored += 1

    class FakeModule:
        @staticmethod
        def create_window(**kwargs):
            calls.append(kwargs)
            return FakeWindow()

    bridge._webview_module = FakeModule
    bridge._call_js = lambda *a, **k: None

    first = bridge.open_bili_player_window("BV1xx411c7mD")
    second = bridge.open_bili_player_window("BV1xx411c7mD")

    assert first["opened"] is True
    assert second["opened"] is False
    assert len(calls) == 1


def test_a_closed_window_is_forgotten(bridge):
    """The window is closed by the user: the next click opens a new one."""
    class FakeEvent:
        """Stands in for pywebview's event object."""

        def __init__(self):
            self.handlers: list = []

        def __iadd__(self, other):
            self.handlers.append(other)
            return self

    class FakeEvents:
        def __init__(self):
            self.closed = FakeEvent()

    class FakeWindow:
        def __init__(self):
            self.events = FakeEvents()

        def restore(self):
            return None

    class FakeModule:
        @staticmethod
        def create_window(**kwargs):
            return FakeWindow()

    bridge._webview_module = FakeModule
    bridge._call_js = lambda *a, **k: None

    bridge.open_bili_player_window("BV1xx411c7mD")
    window = bridge._bili_player_windows["BV1xx411c7mD"]
    for handler in window.events.closed.handlers:
        handler()

    assert "BV1xx411c7mD" not in bridge._bili_player_windows


def test_a_missing_video_id_is_refused(bridge):
    result = bridge.open_bili_player_window("")
    assert result["success"] is False


def test_the_frontend_opens_the_window_instead_of_the_modal():
    """The video plays in its own window, so the main window stays usable."""
    app_js = (ASSETS / "app.js").read_text(encoding="utf-8")
    assert "open_bili_player_window" in app_js
    assert "function openBiliPlayerWindowFallback" in app_js
