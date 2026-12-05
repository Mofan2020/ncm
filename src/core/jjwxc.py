"""晋江文学城：搜索、书籍详情、章节列表、章节正文。

**不做登录**，只用匿名可访问的公开接口。VIP/付费章节能识别并跳过。

接口是实测出来的（2026-12-04），不是照文档猜的：

====================  ==========================================  ==========
用途                  端点                                        编码
====================  ==========================================  ==========
搜索 + 筛选            ``www.jjwxc.net/bookbase.php``             GB18030
详情 + 章节列表        ``www.jjwxc.net/onebook.php?novelid=``     GB18030
章节正文                ``app.jjwxc.org/androidapi/chapterContent``  UTF-8 JSON
标签清单                ``www.jjwxc.net/lib/getattrib.php``       UTF-8 JSON
====================  ==========================================  ==========

**关键词必须按 GB18030 编码。** 晋江整站是 gb18030，用 UTF-8 发过去就是乱码，
搜出来的东西跟关键词没关系（实测：``总裁`` 的 GBK 是 ``%D7%DC%B2%C3``）。

**搜索走 ``bookbase.php``，不是 ``search.php``。** ``search.php`` 认关键词但
**完全无视筛选条件**——把 ``xx`` 从言情改成纯爱，返回的结果一字不差。而
``bookbase.php`` 的每一个筛选参数都真的生效（实测：言情 85 条、纯爱 61 条、
百合 18 条，完结筛选再砍到 11 条）。

**请求 ``bookbase.php`` 时不能带 ``m_p``。** 带上它之后关键词搜索会退化成
只搜标题完全包含关键词的新书，搜「难哄」只能搜到一本同名的衍生文，
真正的《难哄》不见了。``m_p`` 是晋江自己站内跳转时带的标记，外部请求
不要带。

**章节正文走 App 的 JSON 接口。** ``app.jjwxc.org/androidapi/chapterContent``
直接给结构化数据，还带 ``isvip`` 标记：VIP 章节回 ``code=1004``，正文
是空的。网页版要解析 HTML，而且 VIP 页面会 302 到登录页。

**VIP 章节拿不到正文。** 不登录就只有免费章节能看——这一点在界面上说
清楚，不假装能读。
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
from typing import Any

import requests

from src.core.metacache import get_meta_cache

__all__ = [
    "JjwxcClient",
    "JjwxcSearchError",
    "search_novels",
    "get_novel_detail",
    "get_chapter_list",
    "get_chapter_content",
    "get_cover_url",
    "get_tags",
    "SEARCH_FILTERS",
]

log = logging.getLogger(__name__)

# ============================== 基础配置 ==============================

BASE_WWW = "https://www.jjwxc.net"
BASE_APP = "https://app.jjwxc.org"

#: 晋江整站是 gb18030（GBK 超集）。请求和响应都按这个编码处理。
DEFAULT_ENCODING = "gb18030"

#: 请求头：普通浏览器的样子。
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    "Referer": f"{BASE_WWW}/",
}

#: 两次请求之间的最小间隔（秒）。晋江不欢迎连着打。
MIN_REQUEST_INTERVAL = 1.0

# 缓存键前缀
CACHE_PREFIX = "jjwxc"

#: 搜索缓存的版本号。筛选的默认值改了就换它——不然旧结果会被当成新的用。
SEARCH_CACHE_VERSION = "2"

# 缓存 TTL（秒）
TTL_SEARCH = 600          # 搜索结果 10 分钟
TTL_DETAIL = 3600         # 书籍详情 1 小时
TTL_TAGS = 86400          # 标签清单 1 天


class JjwxcSearchError(Exception):
    """搜索失败。消息给界面看，不要带堆栈。"""


# ============================== 筛选条件 ==============================

#: ``bookbase.php`` 的筛选参数。每一项是 ``{label, default, options}``，
#: 选项是 ``(值, 中文名)``。前端的下拉框从这里生成，不另写一份。
#:
#: 选项全部是实测出来的（读晋江自己的页面），不是猜的。
#: 每一项的默认值都是 **0（不限）**，不是「第一个真实选项」。
#:
#: 晋江自己的页面把下拉框的初始值设成 1（言情、男主、近代现代……），
#: 但那个 1 是**筛选条件**，不是「全部」：把 ``xx=1`` 发过去就只返回言情，
#: 把 ``mainview=1`` 发过去就只返回男主视角（实测：搜「总裁」共 126 页，
#: 发 ``xx=2&mainview=1`` 一条都不剩）。真正的「不限」是 0。
SEARCH_FILTERS: dict[str, dict[str, Any]] = {
    "fw": {
        "label": "范围",
        "default": 0,
        "options": [
            (0, "不限"), (1, "全站"), (2, "完结半价"), (3, "VIP库"),
            (4, "短篇包月"), (6, "免费"), (7, "阅文衍生"), (5, "冬日囤文"),
            (11, "福利番外"),
        ],
    },
    "yc": {
        "label": "原创性",
        "default": 0,
        "options": [(0, "不限"), (1, "原创"), (2, "衍生")],
    },
    "xx": {
        "label": "性向",
        "default": 0,
        "options": [
            (0, "不限"), (1, "言情"), (2, "纯爱"), (3, "百合"), (5, "无CP"),
            (6, "多元"),
        ],
    },
    "mainview": {
        "label": "视角",
        "default": 0,
        "options": [
            (0, "不限"), (1, "男主"), (2, "女主"), (3, "主攻"), (4, "主受"),
            (5, "互攻"), (8, "不明"), (9, "其他"), (12, "双视角"), (13, "多视角"),
        ],
    },
    "sd": {
        "label": "时代",
        "default": 0,
        "options": [
            (0, "不限"), (1, "近代现代"), (2, "古色古香"), (4, "架空历史"),
            (5, "幻想未来"),
        ],
    },
    "lx": {
        "label": "类型",
        "default": 0,
        "options": [
            (0, "不限"), (1, "爱情"), (2, "武侠"), (3, "奇幻"), (4, "仙侠"),
            (5, "游戏"), (6, "传奇"), (7, "科幻"), (8, "童话"), (9, "惊悚"),
            (10, "悬疑"), (16, "剧情"), (17, "轻小说"), (20, "古典衍生"),
            (18, "东方衍生"), (19, "西方衍生"), (21, "其他衍生"), (22, "儿歌"),
            (23, "散文"), (24, "寓言"), (25, "童谣"), (27, "儿童小说"),
        ],
    },
    "isfinish": {
        "label": "进度",
        "default": 0,
        "options": [(0, "无限制"), (1, "连载"), (2, "完结")],
    },
    "sortType": {
        "label": "排序",
        "default": 0,
        "options": [
            (0, "默认"), (1, "最近更新"), (2, "积分"), (3, "最新发表"),
            (4, "收藏数"), (5, "字数"), (9, "随机排序"), (10, "完结高分"),
        ],
    },
}

#: 标签（``bq``）不在这里：它有 279 个，动态从 ``getattrib.php`` 取。


def _filter_int(chosen: dict[str, Any], key: str) -> int:
    """取一个筛选条件的值。

    **0 是有意义的值**（「不限」），所以不能用 ``chosen.get(k) or 默认``——
    那样 0 会被换成默认的 1。默认值取自 :data:`SEARCH_FILTERS`。
    """
    spec = SEARCH_FILTERS.get(key) or {}
    fallback = int(spec.get("default", 0) or 0)
    value = chosen.get(key, None)
    if value is None or value == "":
        return fallback
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _encode_gbk(text: str) -> str:
    """按 GB18030 编码成 URL 组件。晋江的关键词必须这样编码。"""
    return urllib.parse.quote(str(text or ""), encoding=DEFAULT_ENCODING)


def _decode_gbk(data: bytes) -> str:
    """按 GB18030 解码响应体。"""
    return data.decode(DEFAULT_ENCODING, errors="replace")


def _clean_html(text: str) -> str:
    """去掉 HTML 标签和实体，空白压成单个空格。"""
    if not text:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&")
            .replace("&lt;", "<").replace("&gt;", ">")
            .replace("&quot;", '"').replace("&#39;", "'"))
    return re.sub(r"[ \t\r\f\v]+", " ", text).strip()


def _cache() -> Any:
    return get_meta_cache()


def _cache_get(kind: str, key: str) -> Any | None:
    return _cache().get(CACHE_PREFIX, f"{kind}:{key}")


def _cache_set(kind: str, key: str, value: Any, ttl: float) -> None:
    _cache().set(CACHE_PREFIX, f"{kind}:{key}", value, ttl)


# ============================== 解析器 ==============================

#: ``bookbase.php`` 结果表格里作品那一格：``class="track" href=... title=...>名字</a>``
_ROW_TITLE = re.compile(
    r'class="track"[^>]*href="onebook\.php\?novelid=(\d+)"[^>]*'
    r'title="([^"]*)"[^>]*>([^<]*)</a>',
    re.S,
)
_ROW_TITLE_FALLBACK = re.compile(
    r'href="onebook\.php\?novelid=(\d+)"[^>]*>([^<]*)</a>',
    re.S,
)


#: 封面图主机。``i9-static`` 直接回图片，其它前缀会 301 到它那里。
COVER_HOST = "i9-static.jjwxc.net"


def _cover_url(novel_id: str) -> str:
    """封面图地址。

    晋江的封面是 ``novelimage.php?novelid=…&coverid=…&ver=…``——后两个是
    详情页上才有的（``ver`` 是图的哈希）。**只要小说号就够**：同一个地址
    照样回封面（实测 200，400x560）。搜索结果里没有图片字段，卡片要是照
    详情页那样等详情回来才画，等于一片灰。
    """
    key = str(novel_id or "").strip()
    if not key:
        return ""
    return f"https://{COVER_HOST}/novelimage.php?novelid={key}"


def _split_tags(raw: str) -> tuple[str, list[str]]:
    """把 ``简介：xxx&#10;标签：a b c`` 拆成简介和标签。"""
    text = (raw or "").replace("&#10;", "\n").replace("&amp;", "&")
    intro = ""
    tags: list[str] = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        if line.startswith("简介："):
            intro = line[3:].strip()
        elif line.startswith("标签："):
            tags = [item for item in line[3:].split() if item]
    return intro, tags


def _parse_search_rows(html: str) -> list[dict[str, Any]]:
    """解析 ``bookbase.php`` 的结果表格。

    每一行是 ``<tr>``，七个单元格：作者、作品、类型、进度、字数、积分、
    发表时间。作品那一格的 ``title`` 属性里带着简介和标签。
    """
    results: list[dict[str, Any]] = []
    for row in re.findall(r"<tr[^>]*>.*?</tr>", html, re.S):
        if "onebook.php?novelid=" not in row:
            continue
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)

        def cell(index: int, cells: list[str] = cells) -> str:
            if index >= len(cells):
                return ""
            return _clean_html(cells[index])

        novel_id = ""
        title = ""
        intro = ""
        tags: list[str] = []
        match = _ROW_TITLE.search(row)
        if match:
            novel_id = match.group(1)
            intro, tags = _split_tags(match.group(2))
            title = _clean_html(match.group(3))
        else:
            match = _ROW_TITLE_FALLBACK.search(row)
            if not match:
                continue
            novel_id = match.group(1)
            title = _clean_html(match.group(2))
        if not novel_id:
            continue

        # 「原创-言情-近代现代-爱情-女主」拆成几段，前端要分开显示
        type_parts = [part for part in cell(2).split("-") if part]
        results.append({
            "novel_id": novel_id,
            "title": title,
            # 搜索结果表格里没有图片，但封面地址只要小说号就能拼出来。
            "cover": _cover_url(novel_id),
            "author": cell(0),
            "type": cell(2),
            "originality": type_parts[0] if len(type_parts) > 0 else "",
            "orientation": type_parts[1] if len(type_parts) > 1 else "",
            "era": type_parts[2] if len(type_parts) > 2 else "",
            "genre": type_parts[3] if len(type_parts) > 3 else "",
            "viewpoint": type_parts[4] if len(type_parts) > 4 else "",
            "progress": cell(3),
            "word_count": int(re.sub(r"\D", "", cell(4)) or 0),
            "score": int(re.sub(r"\D", "", cell(5)) or 0),
            "updated": cell(6),
            "intro": intro,
            "tags": tags,
        })
    return results


def _parse_total_pages(html: str) -> int:
    """从「共 N 页」里取页数。"""
    match = re.search(r'共\s*<font[^>]*>\s*(\d+)\s*</font>\s*页', html)
    if match:
        return int(match.group(1))
    return 0


def _parse_tag_list(text: str) -> list[dict[str, Any]]:
    """解析标签清单。

    晋江这个接口回的是 JSONP 套壳——``([{"tagid":...}])``，外面那对括号
    不是 JSON 的一部分，直接 ``json.loads`` 会炸。先剥掉再解析。
    """
    body = str(text or "").strip()
    if body.startswith("("):
        body = body[1:]
    if body.endswith(")"):
        body = body[:-1]
    try:
        data = json.loads(body)
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    tags: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict) or not item.get("tagid"):
            continue
        try:
            hot = int(item.get("hot") or 0)
        except (TypeError, ValueError):
            hot = 0
        tags.append({
            "id": str(item.get("tagid")),
            "name": str(item.get("tagname") or ""),
            "hot": hot,
        })
    tags.sort(key=lambda item: item["hot"], reverse=True)
    return tags


def _prop_text(html: str, prop: str) -> str:
    """取 ``itemprop="X"`` 里的文字。

    晋江把书籍信息放在 schema.org 的属性上（``genre`` / ``updataStatus`` /
    ``collectedCount`` ……），比按中文标签找稳。
    """
    match = re.search(rf'itemprop="{re.escape(prop)}"[^>]*>(.*?)</',
                      html, re.S)
    if not match:
        return ""
    return _clean_html(match.group(1))


def _prop_int(html: str, prop: str) -> int:
    """取 ``itemprop="X"`` 里的整数。"""
    text = _prop_text(html, prop)
    digits = re.sub(r"\D", "", text)
    return int(digits) if digits else 0


def _label_text(html: str, label: str) -> str:
    """取中文标签后面的那点字。

    「作品视角： 女主」这种：标签在自己的 span 里，值紧跟在后面。
    """
    match = re.search(rf"{re.escape(label)}[：:]\s*(?:</span>)?\s*"
                      r"(?:<[^>]+>\s*)*([^<\n]+)", html)
    if not match:
        return ""
    return _clean_html(match.group(1))


def _parse_novel_detail(html: str) -> dict[str, Any]:
    """解析 ``onebook.php`` 的详情页。"""
    # 标题
    title = ""
    match = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
    if match:
        title = _clean_html(match.group(1))

    # 作者：itemprop="author"（<h2> 里是「作者：<a><span>竹已</span></a>」）
    author = _prop_text(html, "author")
    if not author:
        match = re.search(r"<h2[^>]*>(.*?)</h2>", html, re.S)
        if match:
            text = _clean_html(match.group(1))
            if "作者" in text:
                author = text.split("作者", 1)[1].lstrip("：: ").strip()

    # 封面：官方图用 _src，src 是作者空间里的临时图
    cover = ""
    match = re.search(r'<img[^>]*itemprop="image"[^>]*_src="([^"]+)"', html)
    if match:
        cover = match.group(1)
    if not cover:
        match = re.search(r'<img[^>]*itemprop="image"[^>]*src="([^"]+)"', html)
        if match:
            cover = match.group(1)

    # 简介
    intro = ""
    match = re.search(r'id="novelintro"[^>]*>(.*?)</div>', html, re.S)
    if match:
        intro = _clean_html(match.group(1))

    # 文章类型：晋江把它放在 itemprop="genre" 里（<li> 列表的一项）。
    article_type = _prop_text(html, "genre")
    # 作品视角：标签后面直接是字，没有自己的 span。
    viewpoint = _label_text(html, "作品视角")
    # 进度：itemprop="updataStatus"
    progress = _prop_text(html, "updataStatus")
    # 字数：全书的那个 itemprop="wordCount"（章节里还有同名的，要排除）
    word_count = _prop_int(html, "wordCount")

    # 收藏数 / 书评数 / 积分
    favorites = _prop_int(html, "collectedCount")
    reviews = _prop_int(html, "reviewCount")
    score = _prop_int(html, "scoreCount")

    # 主角 / 配角 / 标签：在 meta Keywords 里
    # 「《难哄》,竹已,欢喜冤家 天之骄子 甜文 轻松,主角：温以凡，桑延 ┃ 配角： ┃ 其它：|...」
    protagonist = ""
    supporting = ""
    tags: list[str] = []
    match = re.search(r'<meta name="Keywords" content="([^"]*)"', html)
    if match:
        keywords = match.group(1)
        parts = keywords.split(",")
        # 前两段是书名和作者，第三段往后是标签和人物
        for part in parts[2:]:
            part = part.strip()
            if part.startswith("主角："):
                protagonist = part[3:].replace("┃", "").strip()
            elif part.startswith("配角："):
                supporting = part[3:].replace("┃", "").strip()
            elif part and not part.startswith("其它：") and "|" not in part:
                tags.extend(item for item in part.split() if item)
    if not tags:
        match = re.search(r"其它：\s*([^|]*)", html)
        if match:
            tags = [item for item in match.group(1).replace("┃", "").split()
                    if item]

    return {
        "title": title,
        "author": author,
        "cover": cover,
        "intro": intro,
        "article_type": article_type,
        "viewpoint": viewpoint,
        "progress": progress,
        "word_count": word_count,
        "favorites": favorites,
        "reviews": reviews,
        "score": score,
        "protagonist": protagonist,
        "supporting": supporting,
        "tags": tags,
    }


def _parse_chapter_list(html: str) -> list[dict[str, Any]]:
    """解析 ``onebook.php`` 的章节列表。

    免费章的链接是 ``href="...&chapterid=1"``；VIP 章没有 ``href``，
    只有 ``rel="...onebook_vip.php?...&chapterid=15"`` 和一个 ``[VIP]``
    标记。两者的 ``chapterid`` 都能拿到。
    """
    chapters: list[dict[str, Any]] = []
    rows = re.findall(r'<tr itemprop="chapter".*?</tr>', html, re.S)
    for row in rows:
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)

        def cell(index: int, cells: list[str] = cells) -> str:
            if index >= len(cells):
                return ""
            return _clean_html(cells[index])

        index = int(re.sub(r"\D", "", cell(0)) or 0)
        title = ""
        chapter_id = ""
        is_vip = False

        link = re.search(r'href="[^"]*chapterid=(\d+)"', row)
        if link:
            chapter_id = link.group(1)
        else:
            link = re.search(r'rel="[^"]*chapterid=(\d+)"', row)
            if link:
                chapter_id = link.group(1)
                is_vip = True
        if not chapter_id:
            continue

        # 标题在 itemprop="headline" 那个 span 里
        match = re.search(r'itemprop="headline".*?</span>', row, re.S)
        if match:
            block = match.group(0)
            name = re.search(r'chapterid=\d+"[^>]*>([^<]*)</a>', block)
            if name:
                title = _clean_html(name.group(1))
            else:
                title = _clean_html(re.sub(r"<[^>]+>", " ", block))
        if not title:
            title = f"第 {index} 章"

        word_count = int(re.sub(r"\D", "", cell(3)) or 0)
        updated = ""
        match = re.search(r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})", row)
        if match:
            updated = match.group(1)

        chapters.append({
            "chapter_id": chapter_id,
            "index": index,
            "title": title,
            "intro": cell(2),
            "word_count": word_count,
            "updated": updated,
            "is_vip": is_vip,
        })
    return chapters


def _parse_app_chapter(data: dict[str, Any]) -> dict[str, Any]:
    """解析 ``androidapi/chapterContent`` 的 JSON。

    免费章：``content`` 是正文（带全角缩进），``sayBody`` 是作者的「说两句」。
    VIP 章：``code=1004``，正文是空的。
    """
    code = data.get("code")
    is_vip = code == 1004 or bool(data.get("isvip"))
    content = str(data.get("content") or "")
    # 正文用全角空格缩进，去掉行首的缩进留段落结构
    content = "\n".join(line.strip() for line in content.split("\n"))
    content = re.sub(r"\n{3,}", "\n\n", content).strip()
    return {
        "chapter_id": str(data.get("chapterId") or ""),
        "title": str(data.get("chapterName") or ""),
        "intro": str(data.get("chapterIntro") or ""),
        "author_note": str(data.get("sayBody") or "").strip(),
        "word_count": int(data.get("chapterSize") or 0),
        "updated": str(data.get("chapterDate") or ""),
        "is_vip": is_vip,
        "content": "" if is_vip else content,
    }


# ============================== 客户端 ==============================

class JjwxcClient:
    """晋江文学城匿名客户端。"""

    def __init__(self, session: requests.Session | None = None) -> None:
        self._session = session or requests.Session()
        self._session.headers.update(DEFAULT_HEADERS)
        self._last_request = 0.0

    # ------------------------------------------------------------------ 节流
    def _pace(self) -> None:
        """两次请求之间留一点间隔。"""
        now = time.monotonic()
        wait = MIN_REQUEST_INTERVAL - (now - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def _get(self, url: str, *, params: dict[str, Any] | None = None,
             timeout: float = 20.0) -> requests.Response:
        self._pace()
        response = self._session.get(url, params=params, timeout=timeout)
        response.raise_for_status()
        return response

    # ---------------------------------------------------------- 搜索
    def search(
        self,
        keyword: str,
        *,
        page: int = 1,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """搜索小说。

        ``filters`` 是 ``SEARCH_FILTERS`` 里的那些键（``fw`` / ``yc`` /
        ``xx`` / ``mainview`` / ``sd`` / ``lx`` / ``isfinish`` /
        ``sortType``），外加 ``bq``（标签 id）。

        返回：

        .. code-block:: json

            {
              "results": [...],
              "page": 1,
              "total_pages": 6,
              "has_more": true,
              "keyword": "总裁"
            }
        """
        keyword = str(keyword or "").strip()
        page = max(1, int(page or 1))
        chosen = dict(filters or {})

        # 0 是「不限」，**不能**写成 `chosen.get(k) or 默认值`——那样 0 会被
        # 换成默认的 1，筛选就悄悄变成了「只返回言情」。
        params: dict[str, Any] = {
            "fw": _filter_int(chosen, "fw"),
            "yc": _filter_int(chosen, "yc"),
            "xx": _filter_int(chosen, "xx"),
            "mainview": _filter_int(chosen, "mainview"),
            "sd": _filter_int(chosen, "sd"),
            "lx": _filter_int(chosen, "lx"),
            "isfinish": _filter_int(chosen, "isfinish"),
            "sortType": _filter_int(chosen, "sortType"),
            "version": 1,
            "page": page,
        }
        tag = chosen.get("bq")
        if tag not in (None, "", "-1"):
            params["bq"] = str(tag)
        if keyword:
            # 关键词按 GB18030 编码——这是全篇最要紧的一行。
            params["searchkeywords"] = _encode_gbk(keyword)

        # 缓存键用**真正发出去的参数**，不是用户填的那几个：默认值改了、
        # 键却没变的话，旧条目会被当成新结果用。
        cache_key = _search_cache_key(keyword, page, params)
        cached = _cache_get("search", cache_key)
        if cached is not None:
            return cached

        url = f"{BASE_WWW}/bookbase.php"
        try:
            response = self._get(url, params=params)
        except requests.exceptions.RequestException as exc:
            raise JjwxcSearchError(f"请求晋江失败：{exc}") from exc

        html = _decode_gbk(response.content)
        results = _parse_search_rows(html)
        total_pages = _parse_total_pages(html)

        payload = {
            "results": results,
            "page": page,
            "total_pages": total_pages,
            "has_more": bool(results) and (total_pages <= 0 or page < total_pages),
            "keyword": keyword,
            "filters": {key: chosen.get(key) for key in chosen},
        }
        _cache_set("search", cache_key, payload, TTL_SEARCH)
        return payload

    # ---------------------------------------------------------- 书籍详情
    def novel_detail(self, novel_id: int | str) -> dict[str, Any]:
        """书籍详情（含章节列表）。"""
        novel_id = str(novel_id or "").strip()
        if not novel_id:
            return {"novel_id": "", "error": "缺少小说编号"}
        cache_key = f"detail:{novel_id}"
        cached = _cache_get("detail", cache_key)
        if cached is not None:
            return cached

        url = f"{BASE_WWW}/onebook.php"
        try:
            response = self._get(url, params={"novelid": novel_id})
        except requests.exceptions.RequestException as exc:
            log.warning("晋江详情失败 %s: %s", novel_id, exc)
            return {"novel_id": novel_id, "error": f"请求晋江失败：{exc}"}

        html = _decode_gbk(response.content)
        payload = {
            "novel_id": novel_id,
            "chapters": _parse_chapter_list(html),
            **_parse_novel_detail(html),
        }
        _cache_set("detail", cache_key, payload, TTL_DETAIL)
        return payload

    # ---------------------------------------------------------- 章节列表
    def chapter_list(self, novel_id: int | str) -> list[dict[str, Any]]:
        """只拿章节列表（走详情页的缓存）。"""
        return self.novel_detail(novel_id).get("chapters", [])

    # ---------------------------------------------------------- 章节正文
    def chapter_content(self, novel_id: int | str,
                        chapter_id: int | str) -> dict[str, Any]:
        """章节正文。

        VIP 章节返回 ``is_vip=True``、正文为空——不登录就拿不到，这是事实，
        不是失败。
        """
        novel_id = str(novel_id or "").strip()
        chapter_id = str(chapter_id or "").strip()
        if not novel_id or not chapter_id:
            return {"content": "", "is_vip": False, "error": "缺少参数"}

        url = f"{BASE_APP}/androidapi/chapterContent"
        try:
            response = self._get(url,
                                 params={"novelId": novel_id,
                                         "chapterId": chapter_id},
                                 timeout=15.0)
            data = response.json()
        except (requests.exceptions.RequestException, ValueError) as exc:
            log.warning("晋江章节失败 %s-%s: %s", novel_id, chapter_id, exc)
            return {"chapter_id": chapter_id, "content": "", "is_vip": False,
                    "error": f"请求晋江失败：{exc}"}

        payload = _parse_app_chapter(data)
        payload["novel_id"] = novel_id
        return payload

    # ---------------------------------------------------------- 封面图
    def cover_url(self, novel_id: int | str) -> str:
        """封面图 URL（走详情页的缓存）。"""
        return str(self.novel_detail(novel_id).get("cover") or "")

    # ---------------------------------------------------------- 标签清单
    def tags(self) -> list[dict[str, Any]]:
        """标签清单（``bq`` 筛选用）。

        晋江有 279 个标签，静态写死一份会跟站点脱节，所以动态取。
        """
        cached = _cache_get("tags", "all")
        if cached is not None:
            return cached
        url = f"{BASE_WWW}/lib/getattrib.php"
        try:
            response = self._get(url, timeout=15.0)
        except requests.exceptions.RequestException as exc:
            log.warning("晋江标签清单失败: %s", exc)
            return []
        # 这个接口回的是 JSONP 套壳：``([{"tagid":...}])``，不是裸 JSON。
        # 直接 .json() 会炸（"Expecting value: line 1 column 1"），所以交给
        # _parse_tag_list 把外层的括号剥掉。
        tags = _parse_tag_list(response.text)
        if not tags:
            log.warning("晋江标签清单是空的")
            return []
        _cache_set("tags", "all", tags, TTL_TAGS)
        return tags


def _search_cache_key(keyword: str, page: int,
                      params: dict[str, Any]) -> str:
    """搜索的缓存键。

    用真正发出去的参数，而且带一个版本号——筛选的默认值改过一次，旧键
    里的结果和新的对不上，不换版本号就会一直读到旧缓存。
    """
    parts = [SEARCH_CACHE_VERSION, keyword, str(page)]
    for key in sorted(params):
        parts.append(f"{key}={params[key]}")
    return "|".join(parts)


# ============================== 便捷函数 ==============================

_default_client: JjwxcClient | None = None


def _get_client() -> JjwxcClient:
    global _default_client
    if _default_client is None:
        _default_client = JjwxcClient()
    return _default_client


def search_novels(keyword: str, *, page: int = 1,
                  filters: dict[str, Any] | None = None) -> dict[str, Any]:
    """搜索小说。"""
    return _get_client().search(keyword, page=page, filters=filters)


def get_novel_detail(novel_id: int | str) -> dict[str, Any]:
    """书籍详情。"""
    return _get_client().novel_detail(novel_id)


def get_chapter_list(novel_id: int | str) -> list[dict[str, Any]]:
    """章节列表。"""
    return _get_client().chapter_list(novel_id)


def get_chapter_content(novel_id: int | str,
                        chapter_id: int | str) -> dict[str, Any]:
    """章节正文。"""
    return _get_client().chapter_content(novel_id, chapter_id)


def get_cover_url(novel_id: int | str) -> str:
    """封面图 URL。"""
    return _get_client().cover_url(novel_id)


def get_tags() -> list[dict[str, Any]]:
    """标签清单。"""
    return _get_client().tags()
