"""按 Kazumi 规则搜番、取章节、找播放地址。

三件事分开看：

1. **搜索** —— 规则给 ``searchURL``（``@keyword`` 占位）和几个 XPath，
   取出「标题 + 详情页链接」。这部分纯 XPath，可靠。
2. **章节** —— 拉详情页，用 ``chapterRoads`` / ``chapterResult`` 取出
   线路分组和每集链接。这部分也可靠。
3. **播放地址** —— **规则里没有这个**。Kazumi 是把页面塞进 webview 然后
   hook JS / 拦请求拿到的（仓库 README 写的 "JavaScript hook-based
   parser"）。这里做不到那件事，退一步做两件事：

   * 在剧集页 HTML 里按正则找 m3u8 / mp4（能覆盖把地址写在页面源码里的站点，
     也就是 Kazumi 说的 "legacy parser" 那类）；
   * 找 ``<video src>`` / ``<source src>`` / ``data-src`` 这类属性。

   找得到就能播，找不到就如实说找不到——不编一个地址，也不假装支持。
   JS 里拼出来的 blob/加密流拿不到，这是本模块已知的边界。
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urljoin

from .bangumi_rules import Rule, RuleError, mirrored_urls

log = logging.getLogger(__name__)

#: 页面上找播放地址用的正则。``(\?|$|["'\s])`` 收尾是为了不把 JSON 里的
#: 转义引号吞进去。用户可以在设置里覆盖它。
#: 地址常写在 JSON 里，斜杠是转义的（``https:\/\/...``）。正则必须允许
#: 反斜杠，否则根本匹配不到——解转义发生在匹配之后，那时已经太晚了。
DEFAULT_STREAM_PATTERNS: tuple[str, ...] = (
    r"https?:\\?/\\?/[^\s\"'<>]+?\.m3u8[^\s\"'<>]*",
    r"https?:\\?/\\?/[^\s\"'<>]+?\.mp4[^\s\"'<>]*",
    r"https?:\\?/\\?/[^\s\"'<>]+?\.flv[^\s\"'<>]*",
)

#: 可能藏着播放地址的属性。
_MEDIA_ATTRS = ("src", "data-src", "data-url", "data-video", "data-player", "data-original")

#: 默认 UA。空字符串表示用 requests 自己的。
DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


class FetchError(RuntimeError):
    """页面拿不到。和"拿到了但没找到东西"是两回事，必须能分开。"""


@dataclass
class SearchHit:
    name: str
    url: str

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "url": self.url}


@dataclass
class Chapter:
    group: str
    title: str
    url: str

    def to_dict(self) -> dict[str, str]:
        return {"group": self.group, "title": self.title, "url": self.url}


@dataclass
class Stream:
    url: str
    kind: str          # "hls" | "file" | "page"（还没到媒体文件的那一层）
    source: str        # 是从哪儿找到的，排查时要看

    def to_dict(self) -> dict[str, str]:
        return {"url": self.url, "kind": self.kind, "source": self.source}


class Fetcher:
    """取页面。

    ``skip_ssl_verify`` 和 ``auto_mirror`` 都来自设置，默认都不开：跳过证书
    校验是降低安全性的事，自动镜像会多发好几个请求，两个都该由用户自己决定。

    ``ech_enabled`` 开着的时候，请求交给一个支持 ECH 的 curl 去发（见
    :mod:`src.core.ech`），这样服务器名不会明文出现在连接里。本机没有
    这样的 curl 时自动退回普通请求，不会失败。
    """

    def __init__(
        self,
        *,
        skip_ssl_verify: bool = False,
        auto_mirror: bool = False,
        mirrors: list[str] | None = None,
        interval: float = 0.0,
        timeout: float = 20.0,
        session: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        user_agent: str = "",
        ech_enabled: bool = False,
        ech_curl: str = "",
        doh_enabled: bool = False,
        doh_url: str = "",
        sni_spoof_enabled: bool = False,
        sni_spoof: str = "",
    ) -> None:
        self.skip_ssl_verify = bool(skip_ssl_verify)
        self.auto_mirror = bool(auto_mirror)
        self.mirrors = list(mirrors or [])
        self.interval = max(0.0, float(interval or 0.0))
        self.timeout = max(1.0, float(timeout or 20.0))
        self.user_agent = user_agent or DEFAULT_UA
        self.ech_enabled = bool(ech_enabled)
        self.ech_curl = str(ech_curl or "")
        self.doh_enabled = bool(doh_enabled)
        self.doh_url = str(doh_url or "").strip()
        self.sni_spoof_enabled = bool(sni_spoof_enabled)
        self.sni_spoof = str(sni_spoof or "").strip()
        self._sleep = sleep
        self._last = 0.0
        self._session = session

    # -------------------------------------------------------------- session

    @property
    def session(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def _pace(self) -> None:
        if self.interval <= 0:
            return
        wait = self.interval - (time.monotonic() - self._last)
        if wait > 0:
            self._sleep(wait)
        self._last = time.monotonic()

    # -------------------------------------------------------------- 取

    def _session_get(self, url: str, headers: dict[str, str], timeout: float,
                     verify: bool) -> Any:
        """用注入的 session 发一次请求，返回 :class:`src.core.ech.EchResponse`。

        这条路是 ECH 那条路的退路，也是默认的那条路。
        """
        from src.core import ech

        response = self.session.get(url, headers=headers, timeout=timeout,
                                    verify=verify)
        content = getattr(response, "content", None)
        if content is None:
            text = getattr(response, "text", "")
            content = text.encode("utf-8", "replace") if isinstance(text, str) \
                else bytes(text or b"")
        raw_headers = getattr(response, "headers", {}) or {}
        return ech.EchResponse(
            status_code=int(getattr(response, "status_code", 0) or 0),
            content=bytes(content or b""),
            headers={str(key).lower(): str(value) for key, value in
                     raw_headers.items()},
            url=url,
        )

    def get(self, url: str, *, referer: str = "", use_mirror: bool = False) -> str:
        """拿一页 HTML。失败抛 FetchError，里面带状态码或异常。"""
        if not url:
            raise FetchError("空的地址")

        headers = {"User-Agent": self.user_agent, "Accept-Language": "zh-CN,zh;q=0.9"}
        if referer:
            headers["Referer"] = referer

        candidates = mirrored_urls(url, self.mirrors, auto_mirror=self.auto_mirror) \
            if use_mirror else [url]

        secure = bool(self.ech_enabled or self.doh_enabled
                      or (self.sni_spoof_enabled and self.sni_spoof))
        problems: list[str] = []
        for candidate in candidates:
            self._pace()
            if secure:
                response = self._ech_get(candidate, headers)
                if response.status_code and response.status_code < 400:
                    return response.text
                problems.append(
                    f"{_host(candidate)}: {response.error or f'HTTP {response.status_code}'}")
                continue

            try:
                response = self.session.get(
                    candidate,
                    headers=headers,
                    timeout=self.timeout,
                    verify=not self.skip_ssl_verify,
                )
            except Exception as exc:  # noqa: BLE001 - requests 的异常层数很多
                problems.append(f"{_host(candidate)}: {exc}")
                continue

            if response.status_code >= 400:
                problems.append(f"{_host(candidate)}: HTTP {response.status_code}")
                continue

            # 页面编码不一定是 utf-8；requests 猜错时中文会成乱码，而乱码的 XPath
            # 照样能跑，只是文本全错。用 apparent_encoding 纠一次。
            if not response.encoding or response.encoding.lower() in ("iso-8859-1", "ascii"):
                response.encoding = response.apparent_encoding or "utf-8"
            return response.text

        raise FetchError("；".join(problems) or "取不到页面")

    def _ech_get(self, url: str, headers: dict[str, str]) -> Any:
        """走高级传输（ECH / DoH / SNI 欺骗）拿一页。"""
        from src.core import ech

        return ech.http_get(
            url,
            headers=headers,
            timeout=self.timeout,
            verify=not self.skip_ssl_verify,
            ech_enabled=self.ech_enabled,
            ech_curl=self.ech_curl,
            doh_enabled=self.doh_enabled,
            doh_url=self.doh_url,
            sni_spoof=self.sni_spoof if self.sni_spoof_enabled else "",
            fallback=self._session_get,
        )

    def fetch_rules(self, url: str) -> Any:
        """取一份规则 JSON。规则仓库走镜像候选。"""
        text = self.get(url, use_mirror=True)
        import json

        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise FetchError(f"不是合法 JSON：{exc}") from exc


def _host(url: str) -> str:
    match = re.match(r"^https?://([^/]+)", str(url))
    return match.group(1) if match else str(url)[:40]


# --------------------------------------------------------------------- XPath


def _compile(expr: str, ctx: Any = None) -> Any:
    from lxml import etree

    try:
        return etree.XPath(expr)
    except Exception as exc:  # noqa: BLE001 - 规则写错就是会抛
        raise RuleError(f"XPath 不合法：{expr!r}（{exc}）") from exc


def relative(expr: str) -> str:
    """把一条"看起来是绝对路径"的表达式改成相对当前节点的。

    规则里的 ``searchName`` / ``searchResult`` / ``chapterResult`` 大量写成
    ``//div/...``。XPath 里 ``//x`` 在某个节点上求值仍然是**全文档**搜索，
    不是"这个节点里面"——照原样用，每一行搜索结果都会取到页面上的第一个
    条目、每一条线路都会返回全站的剧集，而且不报错，界面看起来还挺正常。

    所以子表达式要改成相对的：``//a`` -> ``.//a``，``/self::x`` -> ``self::x``。
    带 ``|`` 的并集逐段处理。已经相对（``.``、``@``、``text()``、无斜杠开头）
    的原样返回。
    """
    text = str(expr or "").strip()
    if not text:
        return ""

    def one(part: str) -> str:
        part = part.strip()
        if part.startswith("//"):
            return "." + part
        if part.startswith("/"):
            return part[1:]
        return part

    if "|" in text:
        return " | ".join(one(part) for part in text.split("|"))
    return one(text)


def select_text(ctx: Any, expr: str) -> str:
    """取第一条结果当文本。取不到返回空串，不抛。"""
    if not expr:
        return ""
    result = _compile(expr)(ctx)
    if isinstance(result, list):
        if not result:
            return ""
        first = result[0]
        return str(first).strip() if isinstance(first, str) else \
            (first.text_content() if hasattr(first, "text_content") else str(first)).strip()
    return str(result).strip()


def select_nodes(ctx: Any, expr: str) -> list[Any]:
    if not expr:
        return []
    result = _compile(expr)(ctx)
    return result if isinstance(result, list) else []


def _href_of(node: Any, url_attr: str = "href") -> str:
    """从一个节点上取链接：元素看属性，字符串当链接本身。"""
    if isinstance(node, str):
        return node.strip()
    get = getattr(node, "get", None)
    if callable(get):
        for attr in (url_attr, "href", "data-href", "data-url"):
            value = get(attr)
            if value:
                return str(value).strip()
    return ""


# --------------------------------------------------------------------- 搜索


def search(rule: Rule, keyword: str, fetcher: Fetcher) -> list[SearchHit]:
    """按规则搜。搜不到返回空列表——那是结果，不是错误。"""
    keyword = str(keyword or "").strip()
    if not keyword:
        return []
    if not rule.usable:
        raise RuleError(f"规则 {rule.name} 不能用来搜索（缺少 searchURL 或 searchList）")

    url = rule.search_link(keyword)
    # 有些站点要求关键词已经编码过。原样不行就换编码后的再试一次。
    try:
        html = fetcher.get(url, referer=rule.referer or rule.base_url)
    except FetchError:
        encoded = rule.search_link(quote(keyword))
        if encoded == url:
            raise
        html = fetcher.get(encoded, referer=rule.referer or rule.base_url)

    from lxml import html as lxml_html

    try:
        doc = lxml_html.fromstring(html)
    except Exception as exc:  # noqa: BLE001
        raise FetchError(f"页面解析失败：{exc}") from exc

    hits: list[SearchHit] = []
    name_expr = relative(rule.search_name)
    result_expr = relative(rule.search_result)
    for node in select_nodes(doc, rule.search_list):
        name = select_text(node, name_expr) or select_text(node, result_expr)
        href = _href_of(
            (select_nodes(node, result_expr) or [node])[0]
        )
        if not href:
            continue
        link = rule.absolute(href)
        if not link:
            continue
        hits.append(SearchHit(name=name or link, url=link))
        if len(hits) >= 60:
            break
    return hits


# --------------------------------------------------------------------- 章节


#: 这些路径段是站内功能页（排行榜、搜索、分类……），不是一集。
#:
#: 规则的章节选择器常常写成 ``//li/a``，页面导航栏里的 ``<li><a>`` 也会
#: 被选中。混进剧集列表之后，点开就是一个 404——看着像「站点坏了」。
#: 这些词就是导航栏上会出现的东西。
_NAVIGATION_SEGMENTS = (
    "ranklist", "ranking", "rank", "search", "vodsearch", "sitemap",
    "category", "type", "label", "tag", "special", "videos", "movie",
    "anime", "teleplay", "share", "login", "register", "user", "history",
    "comment", "about", "contact", "help", "api", "static", "template",
)

#: 这些是详情页那一类（``/show/638133.html``、``/detail/1``），不是一集。
_DETAIL_PATTERNS = (
    re.compile(r"/(?:show|voddetail|detail|subject)/[^/]*$", re.I),
)


def _is_detail_page(url: str) -> bool:
    """这个地址是详情页（整部番），不是其中一集。

    详情页永远要排除，不管规则的选择器写得多准——``/show/638133.html``
    就是一部番，不是它的第 1 集。
    """
    text = str(url or "")
    if not text:
        return False
    path = text.split("?", 1)[0].split("#", 1)[0]
    return any(pattern.search(path) for pattern in _DETAIL_PATTERNS)


def _is_navigation_link(url: str) -> bool:
    """这个地址是站内的功能页（排行榜、搜索……），不是一集。"""
    text = str(url or "")
    if not text:
        return False
    path = text.split("?", 1)[0].split("#", 1)[0]
    segments = [part for part in path.split("/") if part]
    for segment in segments:
        # 段名去掉后缀（``ranklist``、``ranklist/``、``ranklist.html``）。
        name = segment.split(".")[0].lower()
        if name in _NAVIGATION_SEGMENTS:
            return True
    return False



def chapters(rule: Rule, detail_url: str, fetcher: Fetcher) -> list[Chapter]:
    """拉详情页，取每条线路下的剧集。

    ``chapterRoads`` 是线路分组，``chapterResult`` 是每集。有的规则不给分组，
    那就整页当一组。
    """
    if not detail_url:
        return []
    html = fetcher.get(detail_url, referer=rule.referer or rule.base_url)

    from lxml import html as lxml_html

    try:
        doc = lxml_html.fromstring(html)
    except Exception as exc:  # noqa: BLE001
        raise FetchError(f"页面解析失败：{exc}") from exc

    out: list[Chapter] = []
    seen: set[str] = set()

    def add(group: str, node: Any, index: int) -> None:
        href = _href_of(node)
        if not href:
            return
        # 页面里的导航栏、占位链接也会被 XPath 选中，它们不是剧集。
        lowered = str(href).strip().lower()
        if lowered.startswith(("javascript:", "#", "mailto:")):
            return
        link = rule.absolute(href)
        if not link or link in seen:
            return
        # 详情页永远不是一集。
        if _is_detail_page(link):
            return
        # 导航链接（``/ranklist/``、``/search/``）会被规则的宽选择器选中，
        # 混进剧集列表之后点开就是 404。
        if _is_navigation_link(link):
            return
        seen.add(link)
        title = ""
        get = getattr(node, "get", None)
        if callable(get):
            title = str(get("title") or "").strip()
        if not title:
            title = select_text(node, "text()") or getattr(node, "text_content", lambda: "")()
            title = str(title).strip()
        out.append(Chapter(group=group or "默认", title=title or f"第 {index} 集", url=link))

    roads = select_nodes(doc, rule.chapter_roads) if rule.chapter_roads else []
    if roads:
        for road_index, road in enumerate(roads, start=1):
            # 线路标题不能拿整块文字顶替：那通常是所有剧集名的拼接，
            # 又长又没意义。只有节点自己带标题属性时才用它。
            group = ""
            get = getattr(road, "get", None)
            if callable(get):
                group = str(get("title") or get("data-title") or "").strip()[:40]
            group = group or f"线路 {road_index}"
            inner = relative(rule.chapter_result) or ".//a"
            for index, node in enumerate(select_nodes(road, inner), start=1):
                add(group, node, index)
    else:
        for index, node in enumerate(select_nodes(doc, relative(rule.chapter_result) or ".//a"), start=1):
            add("", node, index)

    return out


# --------------------------------------------------------------------- 取流


def _absolute(candidate: str, page_url: str) -> str:
    candidate = candidate.replace("\\/", "/").replace("&amp;", "&").strip()
    if not candidate:
        return ""
    try:
        return urljoin(page_url, candidate)
    except ValueError:
        return candidate


def find_streams(
    html: str,
    page_url: str,
    *,
    patterns: list[str] | tuple[str, ...] | None = None,
    config_html: str = "",
) -> list[Stream]:
    """在页面源码里找播放地址。

    两路一起找：正则扫全文，加上 ``<video>`` / ``<source>`` 上的属性。结果去重、
    保持出现顺序——顺序往往就是画质从高到低。
    """
    if not html:
        return []

    found: list[Stream] = []
    seen: set[str] = set()

    def add(raw: str, source: str, *, trust: bool = False) -> None:
        url = _absolute(raw, page_url)
        if not url or url in seen:
            return
        lowered = url.lower()
        if lowered.startswith(("javascript:", "data:", "blob:", "about:")):
            return
        kind = "hls" if ".m3u8" in lowered else "file"
        # ``trust`` 表示这个地址是用户自己的正则找出来的：他既然写了那条
        # 规则，就说明他知道自己要什么，内置的扩展名白名单不该再否决它。
        if not trust and not any(
            ext in lowered for ext in (".m3u8", ".mp4", ".flv", ".mkv", ".ts")
        ):
            return
        seen.add(url)
        found.append(Stream(url=url, kind=kind, source=source))

    # 1) 正则扫全文
    custom = patterns is not None
    for pattern in (patterns or DEFAULT_STREAM_PATTERNS):
        try:
            regex = re.compile(pattern)
        except re.error as exc:
            log.debug("bad stream pattern %r: %s", pattern, exc)
            continue
        for match in regex.finditer(html):
            add(match.group(0), "regex", trust=custom)

    # 2) 属性
    from lxml import html as lxml_html

    try:
        doc = lxml_html.fromstring(html)
    except Exception:  # noqa: BLE001 - 正则已经找过了，解析失败不算致命
        doc = None

    # 3) MacCMS 的 player_aaaa
    for stream in find_mac_player(html, page_url, config_html=config_html):
        if stream.url in seen:
            continue
        seen.add(stream.url)
        found.append(stream)

    if doc is not None:
        # 按属性找，不按标签找。播放地址常挂在 <div data-src> 这种懒加载
        # 容器上，只扫 video/source 会漏掉一大半站点。
        wanted = " or ".join(f"@{attr}" for attr in _MEDIA_ATTRS)
        try:
            carriers = doc.xpath(f"//*[{wanted}]")
        except Exception:  # noqa: BLE001 - 解析出问题就只靠正则
            carriers = []
        for node in carriers:
            tag = getattr(node, "tag", "node")
            if not isinstance(tag, str):
                continue
            for attr in _MEDIA_ATTRS:
                value = node.get(attr)
                if value:
                    add(value, f"<{tag} {attr}>")

    return found


#: MacCMS 系站点（苹果 CMS）把播放地址放在页面里的 ``player_aaaa`` 这个
#: JSON 里。它给的 ``url`` 是编过的，``encrypt`` 说用哪种编法。
#:
#: 这里用「找起点 + 括号配平」取那段 JSON，不能用正则：JSON 里有 ``}``，
#: 用正则匹配到第一个 ``}`` 就断了，地址会被截掉一截（截掉的那截看着
#: 还像地址，更坏）。
_MAC_PLAYER_START = re.compile(r"var\s+player_aaaa\s*=\s*")


def _json_block(text: str, start: int) -> dict[str, Any]:
    """从 ``start`` 处的 ``{`` 开始，按括号配平取出一段 JSON。

    不能用正则：JSON 里有 ``}``，正则匹配到第一个就断了。截出来的 JSON
    看着像对的，解析时才会报「多出一段数据」，报错位置还离出错的地方很远。
    """
    if start < 0 or start >= len(text) or text[start] != "{":
        return {}
    depth = 0
    in_string = False
    escaped = False
    for position in range(start, len(text)):
        char = text[position]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    data = json.loads(text[start:position + 1])
                except ValueError:
                    return {}
                return data if isinstance(data, dict) else {}
    return {}



def _mac_player_json(html: str) -> dict[str, Any]:
    """从页面里取出 ``player_aaaa`` 那一段 JSON。取不到就返回空字典。"""
    match = _MAC_PLAYER_START.search(html)
    if not match:
        return {}
    index = match.end()
    if index >= len(html) or html[index] != "{":
        return {}
    return _json_block(html, index)

#: ``playerconfig.js`` 里的线路表：线路编号 -> 解析地址模板。
_MAC_PLAYER_LIST_START = re.compile(r"MacPlayerConfig\.player_list\s*=\s*")


def _mac_decode_url(value: str, encrypt: int) -> str:
    """把 MacCMS 编过的播放地址解回原样。

    ``encrypt`` 有三种：

    * 0 —— 原样；
    * 1 —— 反斜杠去掉（``https:\\/\\/...``）；
    * 2 —— base64 解出来是百分号编码，解开就是地址。

    解不出来就返回空字符串：地址是假的比没有地址更糟。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if encrypt == 2:
        import base64
        from urllib.parse import unquote

        padded = text + "=" * (-len(text) % 4)
        try:
            raw = base64.b64decode(padded).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - 不是 base64 就是解不了
            return ""
        text = unquote(raw)
    elif encrypt == 1:
        text = text.replace("\\/", "/")
    return text.strip()


#: 页面里引用 ``playerconfig.js`` 的地方。线路表在那份文件里。
_MAC_CONFIG_REF_RE = re.compile(
    r"""<script[^>]+src\s*=\s*["']([^"']*playerconfig\.js[^"']*)["']""", re.I)


def _looks_like_address(value: str) -> bool:
    """这个值本身就是个地址吗？

    令牌长这样：``Doki-4915745f5fd…``——没有协议、没有斜杠、没有点。
    真正的地址至少有一个斜杠（协议后面的 ``//`` 或者路径里的 ``/``）。
    """
    text = str(value or "").strip()
    if not text:
        return False
    if text.startswith(("http://", "https://", "//")):
        return True
    return "/" in text.split("?", 1)[0]


def _mac_line_template(html: str, line: str) -> str:
    """MacCMS 某条线路的解析地址模板。取不到就返回空。

    线路表一般在页面里（``MacPlayerConfig.player_list``），有些站点把它
    放在单独的 ``playerconfig.js`` 里——那个地址写在页面的 ``<script>``
    标签上，这里能读到。
    """
    if not line:
        return ""
    lines = {}
    config = _MAC_PLAYER_LIST_START.search(html)
    if config:
        lines = _json_block(html, config.end())
    if not isinstance(lines, dict) or line not in lines:
        return ""
    entry = lines.get(line)
    if not isinstance(entry, dict):
        return ""
    return str(entry.get("parse") or "")



def find_mac_player(html: str, page_url: str,
                    *, config_html: str = "") -> list[Stream]:
    """从 MacCMS 的剧集页里取出播放地址。

    页面里有一个 ``player_aaaa`` 的 JSON：``url`` 是编过的地址，``from``
    是线路编号，``encrypt`` 说用哪种编法。线路本身在 ``playerconfig.js``
    的 ``player_list`` 里，键就是线路编号。

    找到的就是地址；找不到就返回空列表，不编地址。
    """
    if not html:
        return []
    data = _mac_player_json(html)
    if not data:
        return []

    raw = str(data.get("url") or "")
    if not raw:
        return []
    try:
        encrypt = int(data.get("encrypt") or 0)
    except (TypeError, ValueError):
        encrypt = 0
    url = _mac_decode_url(raw, encrypt)
    if not url:
        return []

    # 线路编号 -> 解析地址模板（``parse`` 里是一个前缀，地址接在后面）。
    line = str(data.get("from") or "")
    template = _mac_line_template(html, line)
    if not template and config_html:
        template = _mac_line_template(config_html, line)
    if template:
        url = template + url
    elif not _looks_like_address(raw):
        # ``player_aaaa.url`` 有时不是地址，是一个不透明的令牌
        # （``Doki-4915745f…``）。令牌必须过线路表才能变成地址，线路表
        # 没有就真的拿不到——把令牌当地址交出去，只会让播放器去请求一个
        # 必然 404 的地址，比说「拿不到」更坏。
        return []

    absolute = _absolute(url, page_url)
    if not absolute:
        return []
    kind = "hls" if ".m3u8" in absolute.lower() else "file"
    return [Stream(url=absolute, kind=kind, source="mac-player")]


def is_player_page(url: str) -> bool:
    """这个地址是播放页（还要再走一步），还是已经是媒体文件。

    媒体文件的地址以 m3u8 / mp4 之类结尾。播放页是 ``.html``——它自己
    里面才有真地址，往往还是 JS 算出来的。分清这两个才知道还要不要再
    追一层。
    """
    text = str(url or "").strip().lower()
    if not text:
        return False
    path = text.split("?", 1)[0].split("#", 1)[0]
    if any(path.endswith(ext) for ext in
           (".m3u8", ".mp4", ".flv", ".mkv", ".ts", ".webm", ".m4s")):
        return False
    return path.endswith((".html", ".htm", ".php", ".asp", ".aspx")) or "." not in path.rsplit("/", 1)[-1]


def resolve_streams_at(
    url: str,
    fetcher: Fetcher,
    *,
    referer: str = "",
    patterns: list[str] | tuple[str, ...] | None = None,
) -> list[Stream]:
    """在任何一个播放页上取地址。

    不管这个地址是从规则搜出来的，还是从上一个播放页跳过来的，都用
    同一套办法：页面上的 ``player_aaaa`` 加上线路表 ``playerconfig.js``。
    追播放页的时候每一层都要用这个——跳过去的那一页多半也是苹果 CMS
    系，地址同样要过线路表才成地址。
    """
    if not url:
        return []
    try:
        html = fetcher.get(url, referer=referer)
    except Exception as exc:  # noqa: BLE001 - 取不到就是取不到
        log.debug("cannot read the player page %s: %s", url, exc)
        return []
    config_html = _mac_fetch_config(html, url, fetcher, referer)
    return find_streams(html, url, patterns=patterns, config_html=config_html)


def resolve_streams(
    rule: Rule,
    episode_url: str,
    fetcher: Fetcher,
    *,
    patterns: list[str] | tuple[str, ...] | None = None,
) -> list[Stream]:
    """从剧集页取出播放地址。取不到就返回空——这是事实，不是错误。

    MacCMS 的线路表有些站点放在单独的 ``playerconfig.js`` 里，页面里没有。
    那就顺着页面上的引用去拉一次，拉不到就只用页面里有的信息。
    """
    if not episode_url:
        return []
    html = fetcher.get(episode_url, referer=rule.referer or rule.base_url)
    # 线路表要先拿。页面上的 ``player_aaaa.url`` 有时只是个令牌，
    # 令牌要靠线路表里的模板才能变成地址。先看页面、看到「有东西」就
    # 返回的话，这个令牌会被当成地址交出去，播放器去请求一个必然 404
    # 的地址，而真正的地址从来没被找过。
    config_html = _mac_fetch_config(html, episode_url, fetcher,
                                    rule.referer or rule.base_url)
    return find_streams(html, episode_url, patterns=patterns,
                        config_html=config_html)


def _mac_fetch_config(html: str, page_url: str, fetcher: Fetcher,
                      referer: str = "") -> str:
    """把页面引用的 ``playerconfig.js`` 拉下来。拉不到就返回空。"""
    match = _MAC_CONFIG_REF_RE.search(html)
    if not match:
        return ""
    url = _absolute(match.group(1), page_url)
    if not url:
        return ""
    try:
        return fetcher.get(url, referer=referer)
    except Exception as exc:  # noqa: BLE001 - 拉不到就只用页面里的信息
        log.debug("cannot fetch the player config: %s", exc)
        return ""
