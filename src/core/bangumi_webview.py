"""用 webview 跑页面里的 JS，把播放地址取出来。

有的站点不给地址，只给一个「播放页」：页面里的 JS 跑完才会跳到真正的
媒体文件。这类页面静态抓不到——地址是 JS 拼的，甚至整个 JS 都是混淆的
（jsjiami）。这里开一个看不见的 webview 窗口加载那个页面，在里面注入
一小段脚本，拦下播放器真正要用的地址。

这是「webview hook」那条路的纯 Python 版本：不需要读懂混淆过的 JS，
只需要在它算出地址的那一刻把它记下来。

拿不到就如实说拿不到：返回空列表，不编地址。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

log = logging.getLogger(__name__)

#: 在页面里再等一会儿，把地址也盯住：有的站点在 setTimeout 里才拼地址。
_JS_WATCH = r"""
(function () {
    if (window.__bgmWatched) return;
    window.__bgmWatched = true;
    // 记下这一页的地址：后面它变了，就是页面跳走了，跳去的地方就是
    // 要播的地址。有些站点把真地址藏在 ``href.js`` 这种混淆过的跳转里，
    // 页面上根本看不到，只有「跳到哪了」能看出来。
    try { window.__bgmHref = window.location.href; } catch (e) {}
    var seen = {};
    // 页面里的地址可能是相对的（「/media/x.m3u8」）。播放器要的是一个
    // 能直接用的地址，所以在这里按这一页的地址补全。
    function absolute(url) {
        try {
            if (/^https?:\/\//i.test(url)) return url;
            if (/^\/\//.test(url)) return window.location.protocol + url;
            return new URL(url, window.location.href).href;
        } catch (e) {
            return url;
        }
    }
    function report(url, how) {
        if (!url) return;
        var text = absolute(String(url));
        if (text.indexOf('javascript:') === 0) return;
        if (text.indexOf('data:') === 0) return;
        if (text.indexOf('blob:') === 0) return;
        // 只报真地址。有些站点给的 ``player_aaaa.url`` 是一个不透明的
        // 令牌（``1071_0bc33…``），不是地址，报出去只会让人去请求一个
        // 必然 404 的东西。
        if (!/^https?:\/\//i.test(text) && text.indexOf('//') !== 0) return;
        if (seen[text]) return;
        seen[text] = true;
        // 通知外层：地址找到了。
        try {
            if (window.pywebview && window.pywebview.api &&
                    window.pywebview.api.on_bgm_stream) {
                window.pywebview.api.on_bgm_stream(text, how);
            }
        } catch (e) { /* 外层没接上就算了 */ }
    }
    function scan() {
        try {
            // 1) 播放器挂上去的地址。
            //    iframe 也在里面：苹果 CMS 的本地播放器（``/static/player/*.js``）
            //    把真正的地址写在 iframe 的 src 上，而且是在延时之后才写
            //    的——只扫 video 和 source 的话，这一层整个看不到。
            var nodes = document.querySelectorAll('video, source, iframe');
            for (var i = 0; i < nodes.length; i += 1) {
                report(nodes[i].getAttribute('src'), 'video');
                report(nodes[i].getAttribute('data-src'), 'video-data');
            }
            // 2) HLS 库会把地址放进全局变量。
            var names = ['url', 'videoUrl', 'play_url', 'playUrl', 'm3u8_url',
                         'm3u8Url', 'source', 'src', 'file'];
            for (var n = 0; n < names.length; n += 1) {
                try {
                    var value = window[names[n]];
                    if (typeof value === 'string') report(value, 'global.' + names[n]);
                } catch (e) { /* 取不到就算了 */ }
            }
            // 3) 页面源码里直接写着的地址。
            var html = document.documentElement ? document.documentElement.innerHTML : '';
            var re = /https?:\\?\/\\?\/[^\s"'<>]+?\.(?:m3u8|mp4|flv)[^\s"'<>]*/gi;
            var match;
            while ((match = re.exec(html)) !== null) {
                report(match[0].replace(/\\\//g, '/'), 'html');
            }
            // 4) MacCMS 的 player_aaaa：url 字段是编过的，但 player.js
            //    已经把它解开了，挂在全局变量上。
            try {
                var data = window.player_aaaa;
                if (data && typeof data.url === 'string') {
                    report(data.url, 'player_aaaa');
                }
            } catch (e) { /* 没有就算了 */ }
            // 5) 苹果 CMS 的本地播放器：地址在 MacPlayer 上。
            try {
                var player = window.MacPlayer;
                if (player) {
                    if (typeof player.PlayUrl === 'string') {
                        report(player.PlayUrl, 'MacPlayer.PlayUrl');
                    }
                    if (typeof player.Parse === 'string') {
                        report(player.Parse, 'MacPlayer.Parse');
                    }
                }
            } catch (e) { /* 没有就算了 */ }
        } catch (e) { /* 页面还在改结构，下一轮再看 */ }
    }
    scan();
    window.__bgmTimer = window.setInterval(scan, 300);
})()
"""

#: 注入之后确认一下：脚本真的跑起来了吗。
#:
#: pywebview 用 ``eval(script)`` 执行注入的代码，``eval`` 里的顶层
#: ``return`` 是语法错误（"Return statements are only valid inside
#: functions"），脚本会整段不执行。所以探针脚本一律包在 IIFE 里，
#: 末尾不写 ``return``；要返回值就用下面这个表达式。
_JS_CHECK = "(function () { return window.__bgmWatched ? 'watching' : 'not-started'; })()"

#: 读这一页当前的地址。页面跳走之后这里会变。
_JS_LOCATION = "(function () { return window.location ? window.location.href : ''; })()"

#: 媒体文件的后缀。地址以这些结尾就是能播的文件，不用再追了。
_MEDIA_SUFFIXES = (".m3u8", ".mp4", ".flv", ".mkv", ".ts", ".webm", ".m4s", ".mp3", ".m4a")


def _is_media_url(url: str) -> bool:
    """这个地址是媒体文件吗？

    播放页（``.html``、没有扩展名的解析页）后面还有一层，媒体文件不用。
    """
    text = str(url or "").strip().lower()
    if not text:
        return False
    path = text.split("?", 1)[0].split("#", 1)[0]
    return path.endswith(_MEDIA_SUFFIXES)


class WebviewProbe:
    """在 webview 里找播放地址。

    ``webview_module`` 是 ``webview`` 这个包（pywebview）；传 ``None``
    表示这台机器上没有它，那就什么都做不了。

    探针页自己会把地址报回来（``js_api.on_bgm_stream``），Python 端只等
    回调：``evaluate_js`` 是同步的，跨线程调它会等 GUI 线程，而 GUI 线程
    那边的 WebView 未必允许别的线程碰它。

    拿不到就如实说拿不到：返回空列表，不编地址。
    """

    #: 探针页面自己知道的接口名。pywebview 把它挂在 window.pywebview.api 上。
    API_NAME = "bgm_probe"

    def __init__(
        self,
        webview_module: Any = None,
        *,
        timeout: float = 15.0,
    ) -> None:
        self._webview = webview_module
        self._timeout = max(2.0, float(timeout or 15.0))
        self._lock = threading.Lock()
        self._streams: list[tuple[str, str]] = []
        self._ready = threading.Event()
        self._window: Any = None
        self._injector: threading.Thread | None = None

    # ------------------------------------------------------------- 对外
    def resolve(self, page_url: str, *, referer: str = "") -> list[dict[str, str]]:
        """在 ``page_url`` 这一页里找播放地址。找不到就返回空列表。

        同一个探针可以连着查好几页：每查一页会清掉上一页的结果。批量
        下载时一集一页，不该每集都开一个窗口。
        """
        url = str(page_url or "").strip()
        if not url or self._webview is None:
            return []
        # 上一查的结果不算数：那是另一页的地址。调用方在两次查询之间
        # 调一次 :meth:`reset` 就行；这里不替它做，免得把「页面里的 JS
        # 比窗口开起来还早、先报了地址」这种情况也清掉。
        window = self._open_window(url)
        if window is None:
            return []
        try:
            # 不是第一个结果就收手：这一页给出的往往还是播放页，要再
            # 等一会儿，等它跳到真正的媒体地址。跳不过去就等到超时，
            # 把拿到的都交出去。
            deadline = time.monotonic() + self._timeout
            while time.monotonic() < deadline:
                with self._lock:
                    found = list(self._streams)
                if any(_is_media_url(item[0]) for item in found):
                    break
                time.sleep(0.3)
        finally:
            self._close_window(window)
        with self._lock:
            items = [{"url": item[0], "how": item[1]} for item in self._streams]
        seen: set[str] = set()
        unique: list[dict[str, str]] = []
        for item in items:
            if item["url"] in seen:
                continue
            seen.add(item["url"])
            unique.append(item)
        return unique

    def reset(self) -> None:
        """清掉上一次的结果，等下一页。

        取完一次的结果之后调它：下一次查的是另一页，上一页的地址留着
        会串。调用方在两次查询之间调一次就行。
        """
        with self._lock:
            self._streams.clear()
        self._ready.clear()

    # ------------------------------------------------------ 给 JS 调的接口
    def on_bgm_stream(self, url: str, how: str = "") -> None:
        """探针页发现地址时调这个。

        它由页面里的 JS 直接调用（经 pywebview 的 js_api），所以签名要
        简单，参数要都是字符串。
        """
        text = str(url or "").strip()
        if not text:
            return
        lowered = text.lower()
        if lowered.startswith(("javascript:", "data:", "blob:", "about:")):
            return
        with self._lock:
            for known, _ in self._streams:
                if known == text:
                    self._ready.set()
                    return
            self._streams.append((text, str(how or "js")))
        self._ready.set()

    # ------------------------------------------------------------- 内部
    def _open_window(self, url: str) -> Any:
        """开一个看不见的窗口加载那一页。

        直接加载目标页，不套 iframe：套了就读不到跨域页面的内容（iframe
        是另一个源），地址就永远读不到。页面加载完之后再注入一小段脚本，
        脚本在那一页自己的上下文里跑，该看到什么就看到什么。
        """
        try:
            window = self._webview.create_window(
                title="SkycMedia",
                url=url,
                js_api=self,
                width=640,
                height=360,
                hidden=True,
                easy_drag=False,
            )
        except Exception as exc:  # noqa: BLE001 - 拿不到窗口就当没有
            log.warning("cannot open the probe window: %s", exc)
            return None
        if window is None:
            return None
        self._window = window
        # 页面加载完的那一刻注入脚本最好，但 ``loaded`` 事件不一定触发
        # （窗口建在 GUI 线程之外时尤其如此）。所以这里自己轮询：每半
        # 秒问一次「脚本跑起来没有」，没有就注入一次。
        #
        # 注入的脚本是幂等的（它先看 ``window.__bgmWatched``），所以
        # 重复注入没有副作用。
        self._injector = threading.Thread(
            target=self._inject_loop, args=(window,), daemon=True)
        self._injector.start()
        return window

    def _inject_loop(self, window: Any) -> None:
        """一直试着把探针脚本注入进去，直到它跑起来。

        ``evaluate_js`` 遇到语法错误时会把异常包成字典返回，不检查的话
        就会静默地什么都拿不到——所以每轮都要问一句「脚本跑起来没有」。
        """
        deadline = time.monotonic() + self._timeout
        last_href = ""
        while time.monotonic() < deadline:
            try:
                state = window.evaluate_js(_JS_CHECK)
            except Exception:  # noqa: BLE001 - 页面还没准备好
                time.sleep(0.4)
                continue
            if state != "watching":
                # 没在跑就注入一次。页面跳到下一个地址之后，注入的脚本
                # 就没了（新的页面是新的上下文），所以这一轮要一直注入，
                # 不能注入成功就收手。
                try:
                    window.evaluate_js(_JS_WATCH)
                except Exception as exc:  # noqa: BLE001 - 注入失败就下一轮
                    log.debug("cannot inject the probe: %s", exc)
                    time.sleep(0.4)
                    continue
                try:
                    state = window.evaluate_js(_JS_CHECK)
                except Exception:  # noqa: BLE001
                    continue
                if state != "watching":
                    # 页面还没加载好的时候 evaluate_js 会返回 None，
                    # 这不是错误，只是还没准备好。刷屏没有意义，
                    # 真正失败（一直起不来）会在超时后由调用方报出来。
                    log.debug("the probe is not running yet: %r", state)
                    time.sleep(0.4)
                    continue
            # 这一页现在是哪个地址。变了就是跳走了。
            try:
                href = window.evaluate_js(_JS_LOCATION)
            except Exception:  # noqa: BLE001 - 跳转过程中会短暂地读不到
                href = ""
            if isinstance(href, str) and href and href != last_href:
                if last_href:
                    # 跳到了别的地方：那个地方就是答案。
                    self.on_bgm_stream(href, "location")
                last_href = href
            time.sleep(0.3)

    def _close_window(self, window: Any) -> None:
        try:
            window.destroy()
        except Exception:  # noqa: BLE001 - 关不掉就算了
            pass
        if self._window is window:
            self._window = None
