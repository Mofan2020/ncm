"""The webview probe has to find the address the page's own JS computes.

The pages that only hand out a player page (``.html``) put the real media
address together in their own scripts -- sometimes in obfuscated ones.  The
probe loads that page in a hidden webview, injects a small script and waits
for the address to show up.
"""
from __future__ import annotations

from src.core import bangumi_source
from src.core.bangumi_webview import WebviewProbe


class _FakeEvents:
    """The bit of ``window.events`` the probe uses."""

    def __init__(self) -> None:
        self.loaded = []


class _FakeWindow:
    """A window whose script only starts running after it is asked to."""

    def __init__(self, url: str, script: str = "") -> None:
        self.url = url
        self.events = _FakeEvents()
        self.destroyed = False
        self._script = script
        self._running = False
        self.injected: list[str] = []
        #: 页面报地址的回调（探针把它设成 ``on_bgm_stream``）。
        self.on_report = None

    def evaluate_js(self, script: str) -> object:
        # 注入的脚本：先看有没有跑起来，没跑起来就执行它。
        if "watching" in script and "not-started" in script:
            return "watching" if self._running else "not-started"
        self.injected.append(script)
        self._running = True
        # 页面里的脚本跑起来之后把地址报回去。
        if self.on_report is not None:
            self.on_report("https://cdn.example.test/live/index.m3u8", "video")
        return "watching"

    def destroy(self) -> None:
        self.destroyed = True


class _FakeWebview:
    """A fake ``webview`` module: it hands out windows and remembers them."""

    def __init__(self, script: str = "") -> None:
        self.script = script
        self.windows: list[_FakeWindow] = []
        #: 页面报地址的回调。
        self.on_report = None

    def create_window(self, title: str = "", url: str = "", **kwargs) -> _FakeWindow:
        window = _FakeWindow(url, self.script)
        window.on_report = self.on_report
        self.windows.append(window)
        return window


def test_no_webview_means_no_address():
    """没有 webview 就拿不到地址，返回空的，不要报错。"""
    probe = WebviewProbe(None)
    assert probe.resolve("https://example.test/play/1.html") == []


def test_an_empty_url_is_refused():
    probe = WebviewProbe(_FakeWebview())
    assert probe.resolve("") == []


def test_the_address_the_page_reports_is_returned():
    """页面报上来的地址要被带回来。

    真实流程是：窗口打开 -> 页面里的脚本算出地址 -> 报给 Python ->
    Python 拿到。假窗口在 ``evaluate_js`` 里报，模拟的就是这个顺序。
    """
    fake = _FakeWebview()
    probe = WebviewProbe(fake, timeout=3.0)

    def report(url: str, how: str) -> None:
        probe.on_bgm_stream(url, how)

    fake.on_report = report
    found = probe.resolve("https://example.test/play/1.html")
    assert [item["url"] for item in found] == [
        "https://cdn.example.test/live/index.m3u8"]


def test_the_javascript_ones_are_not_addresses():
    """javascript: 和 blob: 不是地址，是页面的内部动作。"""
    probe = WebviewProbe(_FakeWebview())
    probe.on_bgm_stream("javascript:void(0)", "video")
    probe.on_bgm_stream("blob:https://example.test/1234", "video")
    probe.on_bgm_stream("data:text/html,<b>x</b>", "video")
    assert probe.resolve("https://example.test/play/1.html") == []


def test_the_same_address_is_reported_once():
    """同一个地址报多次只算一条。"""
    probe = WebviewProbe(_FakeWebview())
    probe.on_bgm_stream("https://cdn.example.test/a.m3u8", "video")
    probe.on_bgm_stream("https://cdn.example.test/a.m3u8", "html")
    with probe._lock:
        count = len(probe._streams)
    assert count == 1


def test_the_window_is_closed_again():
    """用完的窗口要关掉，不然界面上会攒下一堆看不见的窗口。"""
    fake = _FakeWebview()
    probe = WebviewProbe(fake, timeout=2.0)
    probe.resolve("https://example.test/play/1.html")
    assert fake.windows, "the probe should have opened a window"
    assert all(window.destroyed for window in fake.windows)


def test_the_probe_script_has_no_top_level_return():
    """注入的脚本顶层不能有 ``return``。

    pywebview 用 ``eval(script)`` 执行它，而 ``eval`` 里的顶层 ``return``
    是语法错误（"Return statements are only valid inside functions"），
    脚本会整段不执行——不报错，只是永远拿不到地址。
    """
    from src.core.bangumi_webview import _JS_CHECK, _JS_WATCH

    for script in (_JS_WATCH, _JS_CHECK):
        stripped = script.strip()
        # 顶层 return：不在任何函数体里的 return。
        assert not stripped.startswith("return"), script[:80]
        depth = 0
        for index, char in enumerate(script):
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
            elif char == "r" and script[index:index + 6] == "return" and depth == 0:
                raise AssertionError(f"top level return at {index}: {script[:80]}")


def test_the_probe_script_watches_every_place():
    """探针要看播放器标签、iframe、全局变量和页面源码——少一处就漏掉一批站。

    iframe 不能少：苹果 CMS 的本地播放器（``/static/player/*.js``）把
    真正的地址写在 iframe 的 src 上，而且是在延时之后才写的。只扫
    ``video`` 和 ``source`` 的话，这一层整个看不见。
    """
    from src.core.bangumi_webview import _JS_WATCH

    assert "querySelectorAll('video, source, iframe')" in _JS_WATCH
    assert "m3u8_url" in _JS_WATCH
    assert "m3u8" in _JS_WATCH
    # 苹果 CMS 的本地播放器把地址挂在 MacPlayer 上。
    assert "MacPlayer" in _JS_WATCH


def test_the_probe_reports_through_the_js_api():
    """页面向 Python 报地址走的是 pywebview 的 js_api。"""
    from src.core.bangumi_webview import _JS_WATCH

    assert "window.pywebview.api.on_bgm_stream" in _JS_WATCH
    assert hasattr(WebviewProbe, "on_bgm_stream")


def test_a_player_page_is_not_a_media_file():
    """``.html`` 结尾的是播放页，要再追一层；m3u8 是媒体文件，不用追。"""
    assert bangumi_source.is_player_page("https://x.test/play/7817_1_1.html")
    assert bangumi_source.is_player_page("https://x.test/bgmplay/a-5-1.html")
    assert not bangumi_source.is_player_page("https://x.test/live/index.m3u8")
    assert not bangumi_source.is_player_page("https://x.test/video.mp4")
    assert not bangumi_source.is_player_page("")


def test_reset_drops_the_previous_result():
    """查下一集之前要清掉上一集的地址，不然两集会串。"""
    probe = WebviewProbe(_FakeWebview())
    probe.on_bgm_stream("https://cdn.example.test/a.m3u8", "video")
    probe.reset()
    with probe._lock:
        assert probe._streams == []
    assert not probe._ready.is_set()
