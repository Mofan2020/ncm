"""The frontend/backend contract: ids, i18n keys and bridge method names.

None of this shows up as a Python error at runtime -- a missing key renders a raw
`player.play` on screen and a missing id silently kills a button -- so the three
links are checked here.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ASSETS = Path(__file__).resolve().parent.parent / "src" / "gui" / "assets"
I18N = Path(__file__).resolve().parent.parent / "src" / "i18n"
BRIDGE = Path(__file__).resolve().parent.parent / "src" / "gui" / "bridge.py"
JS = (ASSETS / "app.js").read_text(encoding="utf-8")
HTML = (ASSETS / "index.html").read_text(encoding="utf-8")
#: The icon helpers live in their own file (icons.js), which index.html loads
#: before app.js.  The identifier check has to see both.
ICONS_JS = (ASSETS / "icons.js").read_text(encoding="utf-8")
#: The danmaku rules live in their own file, which index.html loads
#: before app.js.  The identifier check has to see it, or every name it
#: defines reads as undefined in app.js.
DANMAKU_JS = (ASSETS / "danmaku-display.js").read_text(encoding="utf-8")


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


def _used_keys() -> set[str]:
    keys = set(re.findall(r"\bt\(['\"]([A-Za-z0-9_.]+)['\"]", JS))
    keys |= set(re.findall(r'data-i18n(?:-title|-placeholder)?="([^"]+)"', HTML))
    return keys


def _dynamic_prefixes() -> set[str]:
    """``t('player.mode_' + mode)`` -> ``player.mode_``."""
    return set(re.findall(r"\bt\(['\"]([A-Za-z0-9_.]+_)['\"]\s*\+", JS))


def test_every_element_id_the_script_uses_exists():
    ids = set(re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", JS))

    missing = sorted(i for i in ids if f'id="{i}"' not in HTML)

    assert ids, "the script should look up elements by id"
    assert missing == [], f"app.js refers to missing elements: {missing}"


def test_every_i18n_key_the_frontend_uses_exists():
    catalogue = _flat_catalogue("zh_cn")
    used = _used_keys() | _dynamic_prefixes()
    # A trailing "_" or "." means "built by concatenation", checked per family.
    literal = {key for key in used if not key.endswith(("_", "."))}

    missing = sorted(k for k in literal if k not in catalogue)

    assert missing == [], f"frontend uses undefined i18n keys: {missing}"


def test_dynamic_i18n_families_are_complete():
    """The concatenated keys must exist for every value the code can produce."""
    catalogue = _flat_catalogue("zh_cn")
    families = {
        # `none` has no label: the UI clears the line instead (and an empty
        # translation is rejected by the i18n test), so it is not a key here.
        "lyrics.source_": ["netease", "sidecar", "embedded"],
        "player.mode_": re.findall(r"mode: '([a-z_]+)'", JS),
        "settings.theme_": ["light", "dark", "system"],
        "player.badge_": ["online", "local"],
        "download.status_": re.findall(r"status: '([a-z_]+)'", JS),
        # updateStatus() builds 'status.<key>' at the call site.
        "status.": re.findall(r"updateStatus\('([a-z_]+)'", JS),
    }
    for prefix, values in families.items():
        for value in sorted(set(values)):
            key = prefix + value
            if key not in catalogue:
                pytest.fail(f"missing i18n key {key}")

    assert "error.reason.no_local_copy" in catalogue


def test_every_bridge_method_the_frontend_calls_exists():
    methods = set(re.findall(r"^    def (\w+)", BRIDGE.read_text(encoding="utf-8"), re.M))
    called = set(re.findall(r"state\.api\.(\w+)\(", JS))

    missing = sorted(m for m in called if m not in methods)

    assert called, "the script should call the bridge"
    assert missing == [], f"app.js calls undefined bridge methods: {missing}"


def test_backend_pushes_have_a_matching_frontend_handler():
    """`_call_js('onFoo')` must land on a global `onFoo` in app.js."""
    pushed = set(re.findall(r'_call_js\(\s*["\'](\w+)["\']', BRIDGE.read_text(encoding="utf-8")))

    missing = sorted(name for name in pushed if f"function {name}(" not in JS)

    assert pushed, "the bridge should push at least one event"
    assert missing == [], f"app.js has no handler for: {missing}"


#: Built-ins and browser globals that are legitimately not defined in app.js.
_JS_GLOBALS = {
    "console", "document", "window", "setTimeout", "clearTimeout", "setInterval",
    "clearInterval", "requestAnimationFrame", "parseInt", "parseFloat", "isNaN",
    "isFinite", "fetch", "alert", "confirm", "encodeURIComponent",
    "decodeURIComponent", "Boolean", "Error", "JSON", "Object", "Array", "Math",
    "Date", "String", "Number", "Promise", "Map", "Set", "Image", "URL", "Blob",
    "RegExp", "Infinity", "NaN", "undefined", "arguments", "true", "false",
    "null", "this", "globalThis", "Intl", "Audio", "Event", "FileReader",
    "MediaMetadata", "localStorage", "navigator", "prompt", "sessionStorage",
    "performance", "location", "history", "screen", "crypto", "indexedDB",
    "l", "panel", "ResizeObserver", "AbortController",
    # Pixiv 的界面在 pixiv.js 里（index.html 在 app.js 之前加载它），
    # 这个名字是那边定义、这边调用的跨文件全局。
    "PixivUI",
    # 晋江的界面在 jjwxc.js 里（index.html 在 app.js 之前加载它）。
    "JjwxcUI",
    "jjwxcState",
    # YouTube 页在 youtube.js 里（也在 app.js 之前加载）。
    "YouTubeUI",
    # AO3 页在 ao3.js 里（也在 app.js 之前加载）。
    "Ao3UI",
    # 音效链在 audio-fx.js 里（也在 app.js 之前加载）。
    "AudioFx",
    # 弹幕的显示规则在 danmaku-display.js 里，主窗口和播放窗口都加载它。
    "DanmakuDisplay",
}

#: Reserved words: they are not variables, so they never need a declaration.
_JS_KEYWORDS = {
    "if", "for", "while", "switch", "catch", "finally", "try", "function",
    "return", "typeof", "instanceof", "new", "do", "await", "delete", "void",
    "in", "of", "else", "case", "async", "yield", "throw", "break", "continue",
    "const", "let", "var", "class", "extends", "super", "import", "export",
    "default", "get", "set", "static",
}


def _skip_quoted(source: str, start: int) -> int:
    """Index just past the ``'``/``"``/``` ` ``` string that opens at ``start``."""
    quote = source[start]
    index = start + 1
    while index < len(source):
        if source[index] == "\\":
            index += 2
            continue
        if source[index] == quote:
            return index + 1
        index += 1
    return len(source)


def _skip_template(source: str, start: int) -> int:
    """Index just past the template literal that opens at ``start``.

    ``${...}`` holes are code, but they are dropped along with the literal text
    (checked elsewhere); they still have to be counted correctly or a ``}`` of
    a nested object ends the scan in the wrong place.
    """
    index = start + 1
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == "`":
            return index + 1
        if char == "$" and source[index + 1:index + 2] == "{":
            depth, index = 1, index + 2
            while index < len(source) and depth:
                inner = source[index]
                if inner in "'\"`":
                    index = _skip_quoted(source, index)
                    continue
                if inner == "{":
                    depth += 1
                elif inner == "}":
                    depth -= 1
                index += 1
            continue
        index += 1
    return len(source)


#: After these, a ``/`` opens a regex literal rather than dividing.
_JS_REGEX_PRECEDERS = set("(,=:[!&|?{};+-*%^~<>") | {
    "return", "typeof", "case", "in", "of", "new", "delete", "do", "else",
    "yield", "await", "instanceof", "void",
}


def _skip_regex(source: str, start: int) -> int:
    """Index just past the regex literal that opens at ``start``."""
    index = start + 1
    in_class = False
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == "[":
            in_class = True
        elif char == "]":
            in_class = False
        elif char == "/" and not in_class:
            index += 1
            while index < len(source) and source[index].isalpha():
                index += 1  # flags
            return index
        elif char == "\n":
            break
        index += 1
    return start + 1  # not a literal after all: leave the slash as code


def _js_code(source: str | None = None) -> str:
    """app.js reduced to code: comments, literals and props blanked out.

    A hand-rolled scanner rather than a pile of regexes -- an apostrophe in a
    comment, a ``//`` inside a string or a ``${}`` hole desynchronises any of
    them, and a wrong answer here is worse than no check at all.  Regex literals
    matter too: ``/^https?:\\/\\//`` would otherwise look like a comment.

    Pass ``source`` to scan another file (icons.js).
    """
    JS_source = JS if source is None else source
    out: list[str] = []
    index, length = 0, len(JS_source)
    previous = ""  # last significant character, to tell regex from division
    while index < length:
        pair = JS_source[index:index + 2]
        if pair == "//":
            newline = JS_source.find("\n", index)
            index = length if newline < 0 else newline
            continue
        if pair == "/*":
            end = JS_source.find("*/", index + 2)
            index = length if end < 0 else end + 2
            out.append(" ")
            previous = " "
            continue
        char = JS_source[index]
        if char == "`":
            index = _skip_template(JS_source, index)
            out.append(" '' ")
            previous = "'"
            continue
        if char in "'\"":
            index = _skip_quoted(JS_source, index)
            out.append(" '' ")
            previous = "'"
            continue
        if char == "/" and (previous in _JS_REGEX_PRECEDERS or previous == ""):
            index = _skip_regex(JS_source, index)
            out.append(" '' ")
            previous = " "
            continue
        if not char.isspace():
            # A keyword counts as a whole word, so `return /re/` is seen correctly.
            if char.isalpha() or char in "_$":
                end = index
                while end < length and (JS_source[end].isalnum() or JS_source[end] in "_$"):
                    end += 1
                word = JS_source[index:end]
                out.append(word)
                # `return /re/` only reads as a regex if the keyword itself
                # survives as the precedent; blanking every keyword to " "
                # made the regex body leak out as identifiers.
                if word in _JS_REGEX_PRECEDERS:
                    previous = word
                else:
                    previous = word if word not in _JS_KEYWORDS else " "
                index = end
                continue
            previous = char
        out.append(char)
        index += 1
    code = "".join(out)
    # `foo.bar` -> `foo.`: a property name is not a variable.
    return re.sub(r"\.[A-Za-z_$][\w$]*", ".", code)


def test_every_identifier_the_script_uses_is_defined():
    """A name nobody declares is a ReferenceError at runtime.

    Python cannot see it, so the window just comes up half dead -- v3.0.0 shipped
    a `renderSourceHeader()` call with no definition, which aborted boot() before
    the login badge was refreshed (the app looked logged out) and left the whole
    player uninitialised.  The check is on every *reference*, not only on call
    syntax, so a function handed to `safeRender()` is covered too.
    """
    code = _js_code()
    icons_code = _js_code(ICONS_JS)
    danmaku_code = _js_code(DANMAKU_JS)
    defined = set(re.findall(r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", code))
    defined |= set(re.findall(r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", icons_code))
    defined |= set(re.findall(r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", danmaku_code))
    defined |= set(re.findall(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\b", icons_code))
    defined |= set(re.findall(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\b", danmaku_code))
    defined |= set(re.findall(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\b", code))
    # Parameter names are defined too: `function safeRender(name, fn)` is why
    # `fn()` resolves, and `(resolve) => {}` is why `resolve(...)` does.
    signatures = re.findall(r"\b(?:async\s+)?function\s*[A-Za-z_$][\w$]*\s*\(([^)]*)\)", code)
    signatures += re.findall(r"\(([^()]*)\)\s*=>", code)
    signatures += re.findall(r"\b(?:async\s+)?function\s*\(([^)]*)\)", code)
    signatures += re.findall(r"\bcatch\s*\(([^)]*)\)", code)
    for params in signatures:
        defined |= set(re.findall(r"[A-Za-z_$][\w$]*", params))
    # Object literal keys (`{ kind, id, name }`) name nothing either.
    defined |= set(re.findall(r"([A-Za-z_$][\w$]*)\s*:", code))
    used = set(re.findall(r"[A-Za-z_$][\w$]*", code))

    missing = sorted(used - defined - _JS_GLOBALS - _JS_KEYWORDS)

    assert used, "the script should use variables"
    assert missing == [], f"app.js uses undefined identifiers: {missing}"


# --------------------------------------------------------------- the refresh
def test_the_refresh_button_exists_and_is_wired_up():
    """There must be a way to re-read the list without restarting."""
    assert 'id="btn-refresh-list"' in HTML
    assert "btn-refresh-list" in JS
    assert "refreshCurrentSource" in JS


def test_the_refresh_button_has_a_title_in_both_languages():
    for lang in ("zh_cn", "en_us"):
        flat = _flat_catalogue(lang)
        assert flat.get("player.refresh_list"), f"{lang} misses player.refresh_list"


def test_the_refresh_skips_the_cache():
    """A refresh that reads the cache is not a refresh."""
    assert re.search(r"loadLiked\(true\)", JS), "the liked list must be read fresh"
    assert re.search(r"loadPlaylists\(true\)", JS), "the playlist list must be read fresh"
    assert re.search(r"openPlaylist\(\s*player\.playlistOpen\s*,\s*true\s*\)", JS), \
        "an open playlist must be re-read fresh"


def test_a_favorite_refreshes_the_list_it_came_from():
    """After a like the list on screen has to show the new state."""
    assert "result.liked_dirty" in JS
    assert re.search(r"if \(result\.liked_dirty\)\s*refreshCurrentSource\(\)", JS)


def test_the_bridge_passes_the_fresh_flag_through():
    bridge = BRIDGE.read_text(encoding="utf-8")
    assert "def get_playlist_tracks(self, playlist_id: str, fresh: bool = False)" in bridge
    assert "def get_playlists(self, fresh: bool = False)" in bridge
    assert "def get_liked_tracks(self, fresh: bool = False)" in bridge
    assert re.search(r"get_liked_song_ids\(\s*user\.user_id,\s*\n?\s*use_cache=not fresh\)", bridge)


# ---------------------------------------------------------------- followed artists
CSS = (ASSETS / "style.css").read_text(encoding="utf-8")


def test_the_followed_artists_source_is_in_the_sidebar():
    """"Followed artists" has to be reachable, not only via a search."""
    match = re.search(r'data-source="followed_artists"', HTML)
    assert match, "no sidebar entry for the followed artists"
    assert 'data-i18n="player.source_followed_artists"' in HTML


def test_the_followed_artists_source_is_selected_and_paged():
    assert re.search(r"source === 'followed_artists'\)\s*await loadFollowedArtists\(\)", JS)
    assert re.search(r"loadFollowedArtists\(true\)", JS), "the list has to be pageable"
    assert "FOLLOWED_PAGE" in JS


def test_the_followed_list_is_read_from_the_bridge():
    assert "state.api.get_followed_artists(" in JS
    assert "def get_followed_artists(" in BRIDGE.read_text(encoding="utf-8")


def test_an_artist_row_opens_the_artist_page():
    """A search result artist is not a track; it opens the page."""
    assert "function openArtistDetail(artist)" in JS
    assert "state.api.get_artist_detail(" in JS
    assert "def get_artist_detail(" in BRIDGE.read_text(encoding="utf-8")


def test_the_artist_page_has_a_working_follow_button():
    assert "state.api.follow_artist(" in JS
    assert "def follow_artist(" in BRIDGE.read_text(encoding="utf-8")
    # Both labels exist: a button that cannot say what it will do is a trap.
    for lang in ("zh_cn", "en_us"):
        flat = _flat_catalogue(lang)
        assert flat.get("player.artist_follow"), f"{lang} misses player.artist_follow"
        assert flat.get("player.artist_unfollow"), f"{lang} misses player.artist_unfollow"


def test_a_follow_refreshes_the_list_it_came_from():
    """The followed list is wrong the moment the follow changes."""
    assert re.search(
        r"if \(player\.sourceTab === 'followed_artists'\)\s*\{\s*await loadFollowedArtists\(\)",
        JS,
    )


def test_the_artist_page_classes_have_styles():
    """An unstyled artist page renders as a wall of text."""
    for selector in (".artist-detail-header", ".artist-detail-cover",
                     ".artist-detail-meta", ".artist-detail-actions",
                     ".artist-section", ".album-row"):
        assert selector + " " in CSS or selector + "{" in CSS or selector + "," in CSS, \
            f"{selector} has no rule in style.css"


def test_the_follow_state_is_told_apart_from_the_idle_state():
    """A followed artist must look followed."""
    assert ".artist-detail-actions .btn.is-active" in CSS


# ------------------------------------------------------- detail-page headers
def test_a_detail_header_survives_a_track_list_rerender():
    """The album/artist header lives in the same container as the rows.

    ``renderTrackList()`` clears that container before rebuilding the rows,
    which used to take the header (cover, name, bio, follow button) with it
    -- so both detail pages rendered as a bare list of song names.
    """
    assert "data-list-header" in JS, "no marker for a persistent header"
    # The clear has to keep the marked node.
    assert re.search(
        r"const keptHeader = list\.querySelector\(':scope > \[data-list-header\]'\)",
        JS,
    ), "renderTrackList does not look for the header before clearing"
    assert re.search(r"list\.innerHTML = '';\s*\n\s*if \(keptHeader\) list\.appendChild\(keptHeader\);", JS), \
        "renderTrackList does not restore the header after clearing"


def test_both_detail_pages_mark_their_header():
    """A page that forgets the marker loses its header again."""
    for klass in ("artist-detail-header", "album-detail-header"):
        assert re.search(rf"className = '{klass}';\s*\n\s*//[^\n]*\n\s*\w+\.dataset\.listHeader = '1';", JS), \
            f"{klass} is not marked as a persistent list header"


def test_the_next_track_preload_does_not_shadow_the_function_it_calls():
    """``const nextIndex = nextIndex(true)`` throws: the const shadows the
    function for the whole block, so the call hits the temporal dead zone."""
    assert not re.search(r"const nextIndex = nextIndex\(", JS), \
        "the local shadows the function it calls"


# ------------------------------------------------------- the layout at small sizes

def _media_blocks(css: str) -> list[tuple[str, str]]:
    """Every ``@media`` block as (condition, body)."""
    blocks: list[tuple[str, str]] = []
    for match in re.finditer(r"@media([^{]+)\{", css):
        start = match.end()
        depth = 1
        index = start
        while depth and index < len(css):
            if css[index] == "{":
                depth += 1
            elif css[index] == "}":
                depth -= 1
            index += 1
        blocks.append((match.group(1).strip(), css[start:index - 1]))
    return blocks


def test_only_the_phone_layout_folds_the_two_columns():
    """A narrow window must not move the source list on top of the content.

    The two-column layout used to fold into one column below 1024px, which
    put the sidebar above the content: the opposite of what a short screen
    needs, and the reason the interface looked broken on small displays.
    """
    css = (ASSETS / "style.css").read_text(encoding="utf-8")
    for condition, body in _media_blocks(css):
        if ".layout { grid-template-columns: minmax(0, 1fr);" in body:
            assert "720px" in condition, (
                f"the two-column layout is folded in {condition!r}; "
                "only the phone layout may do that")


# ------------------------------------------------------- bilibili: 互动与评论
def test_the_video_detail_panel_has_its_three_buttons():
    """点赞、投币、收藏三个按钮必须都在，而且都得接到后端方法上。"""
    for element_id in ("btn-bili-like", "btn-bili-coin", "btn-bili-favorite"):
        assert f'id="{element_id}"' in HTML, f"{element_id} is missing"
    for method in ("bili_like_video(", "bili_coin_video(", "bili_favorite_video("):
        assert f"state.api.{method}" in JS, f"{method} is never called"


def test_the_comment_box_can_read_write_and_like():
    """评论要能看、能发、能回复、能点赞，四件事缺一不可。"""
    assert 'id="bili-comment-input"' in HTML
    assert 'id="btn-bili-comment-send"' in HTML
    assert 'id="btn-bili-comment-more"' in HTML
    assert 'id="btn-bili-comment-cancel"' in HTML
    for method in ("get_bilibili_comments(", "bili_post_comment(", "bili_like_comment("):
        assert f"state.api.{method}" in JS, f"{method} is never called"
    # 回复是把对方的 rpid 一起发出去；楼中楼还要带上主楼的 rpid。
    assert re.search(r"bili_post_comment\(bvid, text, parent, root\)", JS)


def test_the_danmaku_can_be_sent_and_filtered():
    """弹幕要能发，也要能按位置和文字筛。"""
    assert 'id="bili-danmaku-input"' in HTML
    assert 'id="btn-bili-danmaku-send"' in HTML
    assert 'id="bili-danmaku-keyword"' in HTML
    assert "state.api.bili_send_danmaku(" in JS
    assert "state.api.get_bilibili_danmaku(" in JS


def test_the_bilibili_tabs_reach_the_history():
    """观看历史得有自己的标签，不是只能从别处绕进去。"""
    assert 'data-tab="history"' in HTML
    assert "loadBiliHistory(" in JS
    assert 'id="bili-history"' in HTML


def test_the_uploader_page_and_the_messages_have_their_panels():
    """个人主页、私信、投稿各有一个面板，而且都从桥接层拿数据。"""
    for element_id in ("bili-space-modal", "bili-messages-modal", "bili-upload-modal"):
        assert f'id="{element_id}"' in HTML, f"{element_id} is missing"
    for method in ("get_bilibili_space(", "get_bilibili_space_videos(",
                   "bili_follow_user(", "get_bilibili_messages(",
                   "get_bilibili_message_history(", "bili_send_message(",
                   "bili_upload_video("):
        assert f"state.api.{method}" in JS, f"{method} is never called"


def test_the_upload_panel_shows_every_step():
    """投稿分好几步，每一步的结果都要能看到。"""
    assert 'id="bili-upload-steps"' in HTML
    assert "bili-upload-step" in CSS
    assert re.search(r"biliUpload\.steps = \(result && result\.steps\)", JS)


def test_the_bilibili_detail_classes_have_styles():
    """没有样式的详情面板就是一堵字。"""
    for selector in (".bili-detail", ".bili-comment", ".bili-danmaku-list",
                     ".bili-space-head", ".bili-im-session", ".bili-upload-steps"):
        assert selector + " " in CSS or selector + "{" in CSS or selector + "," in CSS, \
            f"{selector} has no rule in style.css"


def test_the_ids_in_the_page_are_unique():
    """同一个 id 出现两次，浏览器只认第一个，另一个按钮就是死的。

    「订阅的合集」和合集详情里两个「加载更多」都叫
    btn-bili-collection-more，点哪个都不对。
    """
    ids = re.findall(r'\sid="([^"]+)"', HTML)
    duplicates = sorted({name for name in ids if ids.count(name) > 1})
    assert duplicates == [], f"these ids are used more than once: {duplicates}"


def test_the_favourites_tabs_are_visible():
    """收藏夹/订阅的合集/追的番剧 这三个标签要能看见。

    .filter-chips 是搜索那行的可折叠样式，套到标签行上就变成
    高度 0、看不见了。
    """
    assert 'id="bili-fav-segments"' in HTML
    assert 'id="bili-space-segments"' in HTML
    for selector in ("#bili-fav-segments", "#bili-space-segments"):
        assert selector in CSS, f"{selector} has no style of its own"
    # 那两行不能被折叠掉。
    block = CSS.split("#bili-fav-segments")[1].split("}")[0]
    assert "max-height" in block and "none" in block


def test_the_subscribed_collections_are_reachable():
    """订阅的合集要能从收藏页进去，而且能往下翻。"""
    assert 'data-seg="collections"' in HTML
    assert 'id="bili-seg-collections"' in HTML
    assert 'id="bili-collection-results"' in HTML
    assert "loadBiliCollections(" in JS
    assert "renderBiliCollections(" in JS
    assert 'id="btn-bili-collection-more"' in HTML
    assert "loadMoreBiliCollections" in JS


def test_the_folders_can_be_managed():
    """收藏夹管理：新建、改名、删除、公开/私密。"""
    assert 'id="bili-folder-modal"' in HTML
    assert 'id="bili-folder-list"' in HTML
    assert 'id="btn-bili-folder-manage"' in HTML
    assert 'id="btn-bili-folder-create"' in HTML
    for method in ("bili_create_favorite_folder(", "bili_edit_favorite_folder(",
                   "bili_delete_favorite_folder("):
        assert f"state.api.{method}" in JS, f"{method} is never called"
    for word in ("createBiliFolder(", "renameBiliFolder(", "deleteBiliFolder(",
                 "toggleBiliFolderPrivacy("):
        assert word in JS, f"{word} is never called"


def test_the_followings_and_the_followers_can_be_read():
    """账号要能看自己关注了谁、谁关注了自己。"""
    assert 'id="bili-relations-modal"' in HTML
    assert 'id="bili-relations-list"' in HTML
    for method in ("get_bilibili_followings(", "get_bilibili_followers("):
        assert f"state.api.{method}" in JS, f"{method} is never called"
    assert "openBiliRelations(" in JS


def test_the_replies_of_a_comment_can_be_opened():
    """楼中楼：能把主楼下面的回复都拉出来。"""
    assert "expandBiliCommentReplies(" in JS
    assert "get_bilibili_comment_replies(" in JS
    assert "bili.comment_replies" in json.dumps(
        _flat_catalogue("zh_cn"), ensure_ascii=False)


def test_a_reply_carries_the_thread_it_belongs_to():
    """回复楼中楼要同时带上主楼和被回复的那条。"""
    assert re.search(r"bili_post_comment\(bvid, text, parent, root\)", JS)
    assert "root_rpid" in BRIDGE.read_text(encoding="utf-8")
