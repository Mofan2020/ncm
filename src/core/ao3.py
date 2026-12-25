"""AO3（archiveofourown.org）无登录只读客户端。

官方站对本机出口 IP 经常回 429（"The bot servers are currently
overloaded..."），所以默认按顺序尝试一组第三方镜像，记住上次成功的那个。
镜像前面是 DokiNet 的 JS 工作量证明：页面内联脚本给出 ``TOKEN``/``TRACE``/
``VERIFY``，先算一个满足前导零比特数的 nonce，等 ``waitMs`` 之后 POST 到
``/__pin_uam/verify``，拿到 ``pin_uam_pass`` cookie（requests.Session 自动
保存）再重发原 GET。

对外只有三个读方法，全部不抛异常：

* ``search(keyword, page=1, sort="")``
* ``work(work_id)``
* ``chapter(work_id, chapter_id=None)``

任何网络/解析失败都返回带 ``success=False`` 和中文 ``error`` 的字典，
并在 ``last_error`` 里记下每个镜像各自的失败原因。
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
import urllib.parse
from typing import Any

import requests
from lxml import html as lxml_html

log = logging.getLogger(__name__)

__all__ = [
    "Ao3Client",
    "DEFAULT_MIRRORS",
    "parse_challenge",
    "parse_search",
    "parse_work",
    "parse_chapter",
    "solve_pow",
    "leading_zero_bits",
    "leading_zero_bits_hex",
]

#: 默认镜像顺序：官方 + 官方备用域 + 三个第三方镜像（都实测可用）。
#: 会话统一走 :func:`make_session`：DokiNet 网关（go3-cn 一系）和官方站对
#: OpenSSL 的 TLS 指纹都会回 400/429，必须用 curl_cffi 的 Chrome 指纹。
DEFAULT_MIRRORS = [
    "https://archiveofourown.org",
    "https://archiveofourown.gay",
    "https://go3-cn.online",
    "https://go3-cn.xyz",
    "https://ao3-agent.org",
    "https://ao3-agent.co",
    "https://sbxz.org",
]

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

#: 模块级别名：测试可以 monkeypatch ``ao3._sleep`` / ``ao3._clock``。
_sleep = time.sleep
_clock = time.monotonic

_TOKEN_RE = re.compile(r"""var\s+TOKEN\s*=\s*["']([^"']+)["']""")
_TRACE_RE = re.compile(r"""var\s+TRACE\s*=\s*["']([^"']*)["']""")
_VERIFY_RE = re.compile(r"""var\s+VERIFY\s*=\s*["']([^"']+)["']""")
_COOKIE_GATE_RE = re.compile(r"""document\.cookie\s*=\s*["']([A-Za-z0-9_]+)=([^;"']+)""")
_RETRY_AFTER_RE = re.compile(r"""retry_after_ms\s*["']?\s*[:=]\s*(\d+)""")
_ID_RE = re.compile(r"^\d+$")
_CHAPTER_HREF_RE = re.compile(r"/works/(\d+)/chapters/(\d+)")


# ============================== 文本与 HTML 小工具 ==============================


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


def _parse_html(text: str) -> Any:
    """把 HTML 文本解析成 lxml 节点；空内容或非 HTML 返回 None。"""
    if not text or "<" not in text:
        return None
    try:
        return lxml_html.fromstring(text)
    except (ValueError, TypeError):
        # lxml 不接受带 encoding 声明的 unicode 字符串，转 bytes 再来一次。
        try:
            return lxml_html.fromstring(text.encode("utf-8", "replace"))
        except Exception:  # noqa: BLE001 - 解析失败统一由调用方处理
            return None
    except Exception:  # noqa: BLE001
        return None


def _raw_text(el: Any) -> str:
    """取节点文字，``<br>`` 换成换行，保留文本节点顺序。"""
    chunks: list[str] = []

    def walk(node: Any) -> None:
        if not isinstance(node.tag, str):
            return
        if node.tag.lower() == "br":
            chunks.append("\n")
            return
        if node.text:
            chunks.append(node.text)
        for child in node:
            walk(child)
            if child.tail:
                chunks.append(child.tail)

    walk(el)
    return "".join(chunks)


def _normalize_lines(raw: str, sep: str = "\n") -> str:
    lines = [" ".join(line.split()) for line in str(raw or "").splitlines()]
    lines = [line for line in lines if line]
    return sep.join(lines)


def _block_text(node: Any) -> str:
    """块级正文转纯文本：``<p>`` 之间用 ``\\n\\n``，段内 ``<br>`` 用换行。"""
    if node is None:
        return ""
    paragraphs = node.xpath(".//p")
    if paragraphs:
        parts = [_normalize_lines(_raw_text(p)) for p in paragraphs]
        parts = [part for part in parts if part]
        if parts:
            return "\n\n".join(parts)
    text = _normalize_lines(_raw_text(node), sep="\n\n")
    if text:
        return text
    return _normalize_lines(node.text_content(), sep="\n\n")


def _doc_text(xpath_result: list[Any]) -> str:
    for node in xpath_result:
        if isinstance(node, str):
            text = _clean(node)
            if text:
                return text
        else:
            text = _clean(node.text_content())
            if text:
                return text
    return ""


def _date_text(node: Any) -> str:
    times = node.xpath(".//time")
    if times:
        value = _clean(times[0].text_content()) or _clean(times[0].get("datetime"))
        if value:
            return value
    text = _clean(node.text_content())
    return re.sub(r"^(Updated|Published|Completed)\s*:\s*", "", text, flags=re.I)


def _int_stat(value: Any) -> int:
    match = re.search(r"-?\d+", str(value or "").replace(",", ""))
    if not match:
        return 0
    try:
        return max(0, int(match.group(0)))
    except ValueError:
        return 0


def _valid_id(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text if _ID_RE.match(text) else None


def _date_like(value: str) -> bool:
    return bool(re.search(r"\d{4}-\d{2}-\d{2}", value or ""))


# ============================== 列表 / 详情解析 ==============================


def _dl_map(root: Any) -> dict[str, str]:
    """解析 ``<dl>`` 里的 dt/dd 成 ``{类名: 文本}``。"""
    out: dict[str, str] = {}
    for dl in root.xpath(".//dl"):
        children = [child for child in dl if isinstance(child.tag, str)]
        for index, child in enumerate(children):
            if child.tag.lower() != "dt":
                continue
            classes = (child.get("class") or "").split()
            if classes:
                key = classes[0].lower()
            else:
                key = _clean(child.text_content()).rstrip(":").strip().lower()
            if not key or key in out:
                continue
            for nxt in children[index + 1:]:
                tag = nxt.tag.lower()
                if tag == "dt":
                    break
                if tag == "dd":
                    out[key] = _clean(nxt.text_content())
                    break
    return out


def _has_next_page(doc: Any) -> bool:
    if doc.xpath(
        "//ol[contains(concat(' ', normalize-space(@class), ' '), ' pagination ')]"
        "//li[contains(concat(' ', normalize-space(@class), ' '), ' next ')]//a"
    ):
        return True
    if doc.xpath("//a[@rel='next']"):
        return True
    return False


def _parse_blurb(li: Any) -> dict[str, Any] | None:
    match = re.search(r"work_(\d+)", str(li.get("id") or ""))
    work_id: str | None = match.group(1) if match else None
    heading_links = li.xpath(
        ".//h4[contains(concat(' ', normalize-space(@class), ' '), ' heading ')]"
        "//a[contains(@href, '/works/')]"
    )
    if work_id is None:
        for link in heading_links or li.xpath(".//a[contains(@href, '/works/')]"):
            href = str(link.get("href") or "")
            found = re.search(r"/works/(\d+)", href)
            if found:
                work_id = found.group(1)
                break
    if work_id is None:
        return None

    title = ""
    for link in heading_links:
        if f"/works/{work_id}" in str(link.get("href") or ""):
            title = _clean(link.text_content())
            if title:
                break
    if not title and heading_links:
        title = _clean(heading_links[0].text_content())
    if not title:
        title = _clean(li.xpath("string(.//h4)"))

    author_nodes = li.xpath(".//a[@rel='author']")
    authors = _unique([_clean(node.text_content()) for node in author_nodes])
    author = ", ".join(authors)

    fandoms = _unique([
        _clean(node.text_content())
        for node in li.xpath(
            ".//h5[contains(concat(' ', normalize-space(@class), ' '), ' fandoms ')]//a"
        )
    ])
    if not fandoms:
        fandoms = _unique([
            _clean(node.text_content())
            for node in li.xpath(
                ".//ul[contains(concat(' ', normalize-space(@class), ' '), ' tags ')]"
                "//li[contains(concat(' ', normalize-space(@class), ' '), ' fandoms ')]//a"
            )
        ])

    tags = _unique([
        _clean(node.text_content())
        for node in li.xpath(
            ".//ul[contains(concat(' ', normalize-space(@class), ' '), ' tags ')]"
            "//a[contains(concat(' ', normalize-space(@class), ' '), ' tag ')]"
        )
    ])
    # 有的页面把 fandoms 也放进 ul.tags：已经单列就不重复放进 tags。
    if fandoms:
        tags = [tag for tag in tags if tag not in fandoms]

    rating = ""
    warnings: list[str] = []
    status = ""
    for span in li.xpath(
        ".//ul[contains(concat(' ', normalize-space(@class), ' '), ' required-tags ')]//span"
    ):
        value = _clean(span.get("title") or span.text_content())
        if not value:
            continue
        classes = (span.get("class") or "").split()
        for cls in classes:
            if cls.startswith("rating-") and not rating:
                rating = value
            elif cls.startswith("warning-") and value not in warnings:
                warnings.append(value)
            elif cls.startswith("complete-") and not status:
                status = value

    summary_node = li.xpath(
        ".//blockquote[contains(concat(' ', normalize-space(@class), ' '), ' summary ')]"
    )
    summary = _block_text(summary_node[0]) if summary_node else ""

    updated = ""
    datetime_nodes = li.xpath(
        ".//p[contains(concat(' ', normalize-space(@class), ' '), ' datetime ')]"
    )
    if datetime_nodes:
        updated = _date_text(datetime_nodes[0])

    stats = _dl_map(li)
    chapters = _clean(stats.get("chapters"))

    return {
        "id": int(work_id),
        "title": title,
        "author": author,
        "fandoms": fandoms,
        "tags": tags,
        "rating": rating,
        "warnings": warnings,
        "status": status,
        "language": _clean(stats.get("language")),
        "updated": updated,
        "summary": summary,
        "words": _int_stat(stats.get("words")),
        "kudos": _int_stat(stats.get("kudos")),
        "hits": _int_stat(stats.get("hits")),
        "bookmarks": _int_stat(stats.get("bookmarks")),
        "chapters": chapters,
    }


def parse_search(html_text: str) -> dict[str, Any]:
    """解析 AO3 搜索/列表页，返回 ``{"results": [...], "has_more": bool}``。"""
    doc = _parse_html(html_text)
    if doc is None:
        raise ValueError("搜索页内容不是有效 HTML")
    items = doc.xpath("//li[starts-with(@id, 'work_')]")
    if not items:
        items = doc.xpath(
            "//li[contains(concat(' ', normalize-space(@class), ' '), ' blurb ')]"
        )
    results: list[dict[str, Any]] = []
    seen: set[int] = set()
    for li in items:
        row = _parse_blurb(li)
        if row is not None and row["id"] not in seen:
            seen.add(row["id"])
            results.append(row)
    return {"results": results, "has_more": _has_next_page(doc)}


def _dd_tags(root: Any, key: str) -> list[str]:
    xpath = (
        f".//dd[contains(concat(' ', normalize-space(@class), ' '), ' tags ') "
        f"and contains(concat(' ', normalize-space(@class), ' '), ' {key} ')]"
        "//a[contains(concat(' ', normalize-space(@class), ' '), ' tag ')]"
    )
    nodes = root.xpath(xpath)
    if not nodes:
        nodes = root.xpath(
            f".//dd[contains(concat(' ', normalize-space(@class), ' '), ' {key} ')]"
            "//a[contains(concat(' ', normalize-space(@class), ' '), ' tag ')]"
        )
    return _unique([_clean(node.text_content()) for node in nodes])


def _parse_chapter_list(doc: Any) -> list[dict[str, Any]]:
    chapters: list[dict[str, Any]] = []
    seen: set[int] = set()
    for position, option in enumerate(doc.xpath("//select[@id='selected_id']/option"), 1):
        raw_id = _valid_id(option.get("value"))
        if raw_id is None:
            continue
        chapter_id = int(raw_id)
        if chapter_id in seen:
            continue
        raw_title = _clean(option.text_content())
        match = re.match(r"^(\d+)\.\s*(.*)$", raw_title)
        if match:
            index = int(match.group(1))
            title = match.group(2).strip()
        else:
            index = position
            title = raw_title
        seen.add(chapter_id)
        chapters.append({"id": chapter_id, "title": title, "index": index})
    if chapters:
        return chapters
    for position, link in enumerate(doc.xpath(
        "//ul[contains(concat(' ', normalize-space(@class), ' '), ' index ')]"
        "//a[contains(@href, '/chapters/')]"
    ), 1):
        match = _CHAPTER_HREF_RE.search(str(link.get("href") or ""))
        if not match:
            continue
        chapter_id = int(match.group(2))
        if chapter_id in seen:
            continue
        raw_title = _clean(link.text_content())
        lead = re.match(r"^(\d+)\.\s*(.*)$", raw_title)
        if lead:
            index = int(lead.group(1))
            title = lead.group(2).strip()
        else:
            index = position
            title = raw_title
        seen.add(chapter_id)
        chapters.append({"id": chapter_id, "title": title, "index": index})
    return chapters


def parse_work(html_text: str) -> dict[str, Any]:
    """解析 AO3 作品详情页。"""
    doc = _parse_html(html_text)
    if doc is None:
        raise ValueError("作品页内容不是有效 HTML")

    title = _doc_text(doc.xpath(
        "//h2[contains(concat(' ', normalize-space(@class), ' '), ' title ')]"
    ))
    if not title:
        title = _doc_text(doc.xpath("//meta[@property='og:title']/@content"))

    authors = _unique([
        _clean(node.text_content())
        for node in doc.xpath(
            "//h3[contains(concat(' ', normalize-space(@class), ' '), ' byline ')]//a[@rel='author']"
        )
    ])
    if not authors:
        byline = _doc_text(doc.xpath(
            "//h3[contains(concat(' ', normalize-space(@class), ' '), ' byline ')]"
        ))
        if byline:
            authors = [re.sub(r"^by\s+", "", byline, flags=re.I).strip()]

    summary_nodes = doc.xpath("//div[@id='summary']//blockquote")
    if not summary_nodes:
        summary_nodes = doc.xpath(
            "//div[contains(concat(' ', normalize-space(@class), ' '), ' summary ')]//blockquote"
        )
    summary = _block_text(summary_nodes[0]) if summary_nodes else ""

    notes_nodes = doc.xpath("//div[@id='notes']//blockquote")
    if not notes_nodes:
        notes_nodes = doc.xpath(
            "//div[contains(concat(' ', normalize-space(@class), ' '), ' notes ')]//blockquote"
        )
    notes = _block_text(notes_nodes[0]) if notes_nodes else ""

    meta_stats = _dl_map(doc)
    stats_dl = doc.xpath(
        "//dl[contains(concat(' ', normalize-space(@class), ' '), ' stats ')]"
    )
    if stats_dl:
        stats_map = _dl_map(stats_dl[0])
    else:
        stats_map = {}
    if not stats_map:
        stats_map = meta_stats

    language = _clean(stats_map.get("language") or meta_stats.get("language"))
    if not language:
        language = _doc_text(doc.xpath(
            "//dd[contains(concat(' ', normalize-space(@class), ' '), ' language ')]"
        ))

    chapters_text = _clean(stats_map.get("chapters") or meta_stats.get("chapters"))
    chapters_total = _int_stat(chapters_text) if chapters_text else 0

    published = _clean(stats_map.get("published") or meta_stats.get("published"))
    updated = _clean(
        stats_map.get("updated")
        or stats_map.get("status")
        or stats_map.get("completed")
        or meta_stats.get("updated")
        or meta_stats.get("status")
        or ""
    )
    if updated and not _date_like(updated) and not re.search(r"\d", updated):
        updated = ""

    tags = {
        "rating": (_dd_tags(doc, "rating") or [""])[0],
        "warnings": _dd_tags(doc, "warning"),
        "relationships": _dd_tags(doc, "relationship"),
        "characters": _dd_tags(doc, "character"),
        "freeform": _dd_tags(doc, "freeform"),
        "fandoms": _dd_tags(doc, "fandom"),
    }
    if not tags["fandoms"]:
        # 极端情况下没有 dd.fandom，退回页面里的 fandom tag 链接。
        tags["fandoms"] = _unique([
            _clean(node.text_content())
            for node in doc.xpath(
                "//dd[contains(concat(' ', normalize-space(@class), ' '), ' fandom ')]//a"
            )
        ])

    chapter_list = _parse_chapter_list(doc)

    return {
        "title": title,
        "author": ", ".join(authors),
        "authors": authors,
        "summary": summary,
        "notes": notes,
        "tags": tags,
        "language": language,
        "words": _int_stat(stats_map.get("words") or meta_stats.get("words")),
        "chapters_total": chapters_total,
        "kudos": _int_stat(stats_map.get("kudos") or meta_stats.get("kudos")),
        "hits": _int_stat(stats_map.get("hits") or meta_stats.get("hits")),
        "bookmarks": _int_stat(stats_map.get("bookmarks") or meta_stats.get("bookmarks")),
        "published": published,
        "updated": updated,
        "chapter_list": chapter_list,
    }


def parse_chapter(
    html_text: str, work_id: Any = None, chapter_id: Any = None,
) -> dict[str, Any]:
    """解析章节页（或作品页里的第一章），返回 ``{"title", "text"}``。

    正文只在作品区域里找：``#chapters``，没有就看作品皮肤 ``#workskin``。
    页面顶部的站点公告 ``#admin-banner`` 里也有一个 ``div.userstuff``，
    范围放宽到整页时会把「AO3 is now up!…」这种全站通知当成正文——受限作品
    页、登录墙或者没有公开章节的作品页上就只剩那段通知。
    """
    doc = _parse_html(html_text)
    if doc is None:
        raise ValueError("章节页内容不是有效 HTML")

    chapters_root = doc.xpath("//div[@id='chapters']")
    workskin_root = doc.xpath("//div[@id='workskin']")
    root = chapters_root[0] if chapters_root else (
        workskin_root[0] if workskin_root else None)
    if root is None:
        raise ValueError("未找到章节正文（可能需要登录，或该作品没有公开正文）")

    chapter_nodes = root.xpath(
        ".//div[contains(concat(' ', normalize-space(@class), ' '), ' chapter ')]"
    )
    container = None
    for node in chapter_nodes:
        if node.xpath(
            ".//div[contains(concat(' ', normalize-space(@class), ' '), ' userstuff ')"
            " and not(ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' notes ')])]"
        ):
            container = node
            break
    if container is None and chapter_nodes:
        container = chapter_nodes[0]
    if container is None:
        container = root

    body_nodes = container.xpath(
        ".//div[contains(concat(' ', normalize-space(@class), ' '), ' userstuff ')"
        " and not(ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' notes ')])]"
    )
    if not body_nodes:
        body_nodes = root.xpath(
            ".//div[contains(concat(' ', normalize-space(@class), ' '), ' userstuff ')"
            " and not(ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' notes ')])]"
        )
    if not body_nodes:
        raise ValueError("未找到章节正文（可能需要登录，或该作品没有公开正文）")

    text = _block_text(body_nodes[0])
    if not text.strip():
        raise ValueError("章节正文为空")

    title = ""
    title_nodes = container.xpath(
        ".//h3[contains(concat(' ', normalize-space(@class), ' '), ' title ')]"
    )
    if not title_nodes:
        title_nodes = root.xpath(
            ".//div[contains(concat(' ', normalize-space(@class), ' '), ' chapter ')]"
            "//h3[contains(concat(' ', normalize-space(@class), ' '), ' title ')]"
        )
    if not title_nodes:
        title_nodes = doc.xpath(
            "//h2[contains(concat(' ', normalize-space(@class), ' '), ' title ')]"
        )
    if title_nodes:
        title = _clean(title_nodes[0].text_content())
    if not title:
        title = _doc_text(doc.xpath(
            "//h2[contains(concat(' ', normalize-space(@class), ' '), ' title ')]"
        ))

    return {"title": title, "text": text}


# ============================== DokiNet 工作量证明 ==============================


def leading_zero_bits(digest: bytes) -> int:
    """字节摘要的二进制前导零比特数。"""
    bits = 0
    for byte in digest:
        if byte == 0:
            bits += 8
            continue
        bits += 8 - int(byte).bit_length()
        break
    return bits


def leading_zero_bits_hex(digest_hex: str) -> int:
    """十六进制摘要的前导零比特数（0 计 4，1 计 3，2/3 计 2，4-7 计 1）。"""
    bits = 0
    for ch in digest_hex.lower():
        try:
            value = int(ch, 16)
        except ValueError:
            break
        if value == 0:
            bits += 4
            continue
        if value == 1:
            bits += 3
        elif value < 4:
            bits += 2
        elif value < 8:
            bits += 1
        break
    return bits


def parse_challenge(text: str) -> dict[str, Any] | None:
    """识别 DokiNet 检查页，取出 PoW 参数；不是检查页返回 None。"""
    if not text:
        return None
    token_match = _TOKEN_RE.search(text)
    if not token_match:
        return None
    token = token_match.group(1)
    parts = token.split("|")
    if len(parts) < 11:
        return None
    try:
        wait_ms = int(parts[2])
        bits = int(parts[4])
    except (TypeError, ValueError):
        return None
    salt = parts[10].split(".", 1)[0]
    if not salt:
        return None
    trace_match = _TRACE_RE.search(text)
    verify_match = _VERIFY_RE.search(text)
    return {
        "token": token,
        "trace": trace_match.group(1) if trace_match else "",
        "verify": verify_match.group(1) if verify_match else "/__pin_uam/verify",
        "wait_ms": max(0, wait_ms),
        "bits": max(0, bits),
        "salt": salt,
    }


def solve_pow(salt: str, bits: int, max_attempts: int = 10_000_000) -> str:
    """找最小十进制 nonce，使 ``sha256(salt + ":" + n)`` 有至少 bits 个前导零比特。"""
    target = max(0, int(bits))
    prefix = f"{salt}:".encode()
    for nonce in range(max(1, int(max_attempts))):
        digest = hashlib.sha256(prefix + str(nonce).encode()).digest()
        if leading_zero_bits(digest) >= target:
            return str(nonce)
    raise RuntimeError(f"在 {max_attempts} 次尝试内没解出 {target} 比特的 PoW")


def _retry_after_ms(text: str | None) -> int | None:
    if not text:
        return None
    match = _RETRY_AFTER_RE.search(str(text))
    if not match:
        return None
    try:
        return max(0, int(match.group(1)))
    except ValueError:
        return None


def _is_bot_page(text: str) -> bool:
    lowered = (text or "").lower()
    return (
        "bot servers are currently overloaded" in lowered
        or "think you may be a robot" in lowered
        or "because our systems think you may be a robot" in lowered
    )


def _cookie_gate(text: str) -> tuple[str, str] | None:
    """DokiNet 的 ``Checking your browser`` cookie 门（pin_cf_chl=...）。"""
    if not text or "document.cookie" not in text:
        return None
    match = _COOKIE_GATE_RE.search(text)
    if not match:
        return None
    return match.group(1), match.group(2)


def _looks_like_content(text: str) -> bool:
    if not text or len(text) < 2000:
        return False
    lowered = text.lower()
    if "<html" not in lowered and "<!doctype" not in lowered:
        return False
    if parse_challenge(text) is not None:
        return False
    return not (_is_bot_page(text) or _cookie_gate(text))


# ============================== 客户端 ==============================


def make_session() -> Any:
    """一个「看起来像 Chrome」的 HTTP 会话。

    DokiNet 网关（go3-cn 一系镜像）按 TLS 指纹放行：venv 里的 OpenSSL
    3.x + requests/urllib3 会被回 ``400 {"ok":false,"error":"invalid"}``，
    官方站在这种指纹下也常被判成机器人回 429。curl_cffi 用
    curl-impersonate 复刻 Chrome 的握手与头顺序，两个都正常。没有
    curl_cffi 时退回 requests（只影响部分站点的可用性）。
    """
    try:
        from curl_cffi import requests as curl_requests

        return curl_requests.Session(impersonate="chrome")
    except Exception:  # noqa: BLE001 - 没装 curl_cffi 就退回 requests
        return requests.Session()


class Ao3Client:
    """按镜像顺序取 AO3 公开页的只读客户端。"""

    def __init__(
        self,
        mirrors: list[str] | None = None,
        session: Any | None = None,
        timeout: float = 20,
        min_interval: float = 1.0,
    ) -> None:
        raw_mirrors = list(mirrors) if mirrors else list(DEFAULT_MIRRORS)
        cleaned: list[str] = []
        for mirror in raw_mirrors:
            text = str(mirror or "").strip().rstrip("/")
            if not text:
                continue
            if not text.startswith(("http://", "https://")):
                text = "https://" + text
            if text not in cleaned:
                cleaned.append(text)
        self.mirrors: list[str] = cleaned
        self._session = session if session is not None else make_session()
        headers = getattr(self._session, "headers", None)
        if headers is not None:
            try:
                headers.update(DEFAULT_HEADERS)
            except Exception:  # noqa: BLE001 - 自定义 session 可能没有可写的头
                pass
        self._timeout = max(1.0, float(timeout))
        self._min_interval = max(0.0, float(min_interval))
        self._lock = threading.RLock()
        self._last_request: dict[str, float] = {}
        self.last_mirror: str | None = None
        self.last_error: str = ""

    # ------------------------------------------------------------ 请求与 PoW
    def _pace(self, mirror: str) -> None:
        host = urllib.parse.urlparse(mirror).netloc or mirror
        if self._min_interval <= 0:
            with self._lock:
                self._last_request[host] = _clock()
            return
        with self._lock:
            now = _clock()
            last = self._last_request.get(host)
            delay = 0.0 if last is None else max(0.0, self._min_interval - (now - last))
            if delay <= 0:
                self._last_request[host] = now
                return
        _sleep(delay)
        with self._lock:
            self._last_request[host] = _clock()

    def _remember_cookie(self, name: str, value: str) -> None:
        jar = getattr(self._session, "cookies", None)
        if jar is None:
            return
        try:
            jar.set(name, value)
        except Exception:  # noqa: BLE001 - 自定义 session 可能没有完整 cookie jar
            pass

    def _ordered_mirrors(self) -> list[str]:
        if not self.mirrors:
            return []
        if self.last_mirror in self.mirrors:
            return [self.last_mirror] + [m for m in self.mirrors if m != self.last_mirror]
        return list(self.mirrors)

    def _solve_challenge(
        self, mirror: str, challenge: dict[str, Any],
    ) -> tuple[Any | None, str, bool]:
        """解 DokiNet PoW 并 POST verify。返回 ``(response, error, retryable)``。"""
        wait_ms = int(challenge.get("wait_ms") or 0)
        if wait_ms > 0:
            _sleep(wait_ms / 1000.0)
        try:
            nonce = solve_pow(challenge["salt"], int(challenge["bits"]))
        except Exception as exc:  # noqa: BLE001
            return None, f"DokiNet 工作量证明求解失败: {exc}", False
        payload = {
            "token": challenge["token"],
            "solution": nonce,
            "trace": challenge["trace"],
        }
        verify = str(challenge.get("verify") or "/__pin_uam/verify")
        if verify.startswith(("http://", "https://")):
            verify_url = verify
        else:
            verify_url = mirror + (verify if verify.startswith("/") else "/" + verify)

        retried_rate_limit = False
        while True:
            self._pace(mirror)
            try:
                resp = self._session.post(
                    verify_url, json=payload, timeout=self._timeout,
                )
            except Exception as exc:  # noqa: BLE001
                return None, f"DokiNet 验证请求异常: {type(exc).__name__}: {exc}", False
            status = int(getattr(resp, "status_code", 0) or 0)
            text = getattr(resp, "text", "") or ""
            if status == 200:
                return resp, "", False
            if status == 429:
                wait = _retry_after_ms(text)
                if wait is not None and not retried_rate_limit and wait <= 30_000:
                    _sleep(wait / 1000.0)
                    retried_rate_limit = True
                    continue
                detail = f"（retry_after_ms={wait}）" if wait is not None else ""
                return None, f"DokiNet 验证被限流(HTTP 429){detail}", False
            if status in (400, 409):
                return None, f"DokiNet 验证 token 已过期(HTTP {status})", True
            return None, f"DokiNet 验证失败(HTTP {status})", False

    def _get_via_mirror(self, mirror: str, path: str) -> tuple[Any | None, str]:
        url = mirror + path
        for _ in range(3):
            self._pace(mirror)
            try:
                resp = self._session.get(url, timeout=self._timeout)
            except Exception as exc:  # noqa: BLE001
                return None, f"网络错误: {type(exc).__name__}: {exc}"
            status = int(getattr(resp, "status_code", 0) or 0)
            text = getattr(resp, "text", "") or ""
            if status == 429:
                wait = _retry_after_ms(text)
                detail = f"（retry_after_ms={wait}）" if wait is not None else ""
                return None, f"HTTP 429 限流{detail}"
            if status != 200:
                if status == 404:
                    return None, "HTTP 404 未找到"
                if status == 403:
                    return None, "HTTP 403 拒绝访问"
                return None, f"HTTP {status} 错误"

            challenge = parse_challenge(text)
            if challenge is not None:
                vresp, verr, retryable = self._solve_challenge(mirror, challenge)
                if vresp is None:
                    if retryable:
                        continue
                    return None, verr
                vtext = getattr(vresp, "text", "") or ""
                if _looks_like_content(vtext):
                    return vresp, ""
                # 校验通过，会话已有 cookie：回去重发原 GET。
                continue

            if _is_bot_page(text):
                return None, "被 AO3 判定为机器人（bot servers overloaded 限制页）"

            gate = _cookie_gate(text)
            if gate is not None and len(text) < 5000:
                self._remember_cookie(gate[0], gate[1])
                continue

            return resp, ""
        return None, "DokiNet 检查页重试多次仍未通过"

    def _fetch(self, path: str) -> tuple[Any | None, str, str]:
        """按镜像顺序取页面。返回 ``(response, mirror, error)``。"""
        mirrors = self._ordered_mirrors()
        if not mirrors:
            self.last_error = "没有配置 AO3 镜像"
            return None, "", self.last_error
        errors: list[str] = []
        for mirror in mirrors:
            resp, reason = self._get_via_mirror(mirror, path)
            if resp is not None:
                with self._lock:
                    self.last_mirror = mirror
                self.last_error = ""
                return resp, mirror, ""
            host = urllib.parse.urlparse(mirror).netloc or mirror
            errors.append(f"{host}: {reason}")
            log.debug("AO3 镜像 %s 失败: %s", host, reason)
        self.last_error = "所有 AO3 镜像均不可用：" + "；".join(errors)
        return None, "", self.last_error

    # ------------------------------------------------------------ 公开方法
    def search(self, keyword: str, page: int = 1, sort: str = "",
               fandom: str = "") -> dict[str, Any]:
        """搜索作品。``fandom`` 限定在某个分区（fandom 标签）里搜。"""
        empty: dict[str, Any] = {
            "success": False, "results": [], "has_more": False, "error": "", "mirror": "",
        }
        try:
            try:
                page_num = max(1, int(page))
            except (TypeError, ValueError):
                page_num = 1
            params: dict[str, str] = {"work_search[query]": str(keyword or "").strip()}
            fandom_text = str(fandom or "").strip()
            if fandom_text:
                params["work_search[fandom_names]"] = fandom_text
            sort_text = str(sort or "").strip()
            if sort_text:
                params["work_search[sort_column]"] = sort_text
            if page_num > 1:
                params["page"] = str(page_num)
            path = "/works/search?" + urllib.parse.urlencode(params)
            resp, mirror, err = self._fetch(path)
            if resp is None:
                return {**empty, "error": err}
            text = getattr(resp, "text", "") or ""
            parsed = parse_search(text)
            return {
                "success": True,
                "results": parsed["results"],
                "has_more": parsed["has_more"],
                "error": "",
                "mirror": mirror,
            }
        except Exception as exc:  # noqa: BLE001
            return {**empty, "error": f"搜索 AO3 失败: {exc}"}

    _SORT_COLUMNS = {
        "updated": "revised_at",
        "revised_at": "revised_at",
        "posted": "posted",
        "kudos": "kudos_count",
        "kudos_count": "kudos_count",
        "hits": "hits_count",
        "hits_count": "hits_count",
    }

    def browse(self, fandom: str, page: int = 1, sort: str = "updated") -> dict[str, Any]:
        """不搜索，直接看某个分区（fandom 标签）下的作品，默认按最新更新排。"""
        empty: dict[str, Any] = {
            "success": False, "results": [], "has_more": False, "error": "", "mirror": "",
        }
        tag = str(fandom or "").strip()
        if not tag:
            return {**empty, "error": "分区不能为空"}
        try:
            try:
                page_num = max(1, int(page))
            except (TypeError, ValueError):
                page_num = 1
            sort_column = self._SORT_COLUMNS.get(str(sort or "").strip(), "revised_at")
            params: dict[str, str] = {
                "work_search[sort_column]": sort_column,
                "work_search[sort_direction]": "desc",
            }
            if page_num > 1:
                params["page"] = str(page_num)
            path = (f"/tags/{urllib.parse.quote(tag, safe='')}/works?"
                    + urllib.parse.urlencode(params))
            resp, mirror, err = self._fetch(path)
            # 标签页 404（用户填的是简称或别名）时退回全站搜索的 fandom 过滤
            if resp is None and "404" in (err or ""):
                fallback_params: dict[str, str] = {
                    "work_search[fandom_names]": tag,
                    "work_search[sort_column]": sort_column,
                    "work_search[sort_direction]": "desc",
                }
                if page_num > 1:
                    fallback_params["page"] = str(page_num)
                fallback_path = ("/works/search?"
                                 + urllib.parse.urlencode(fallback_params))
                resp, mirror, err = self._fetch(fallback_path)
            if resp is None:
                return {**empty, "error": err}
            text = getattr(resp, "text", "") or ""
            parsed = parse_search(text)
            return {
                "success": True,
                "results": parsed["results"],
                "has_more": parsed["has_more"],
                "error": "",
                "mirror": mirror,
            }
        except Exception as exc:  # noqa: BLE001
            return {**empty, "error": f"读取 AO3 分区失败: {exc}"}

    def work(self, work_id: Any) -> dict[str, Any]:
        """取作品详情（标签、统计、章节列表）。"""
        wid = _valid_id(work_id)
        if wid is None:
            return {"success": False, "error": "作品 ID 无效", "mirror": ""}
        try:
            resp, mirror, err = self._fetch(f"/works/{wid}?view_adult=true")
            if resp is None:
                return {"success": False, "error": err, "mirror": ""}
            detail = parse_work(getattr(resp, "text", "") or "")
            detail["id"] = int(wid)
            detail["success"] = True
            detail["error"] = ""
            detail["mirror"] = mirror
            return detail
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"解析 AO3 作品失败: {exc}", "mirror": ""}

    def chapter(self, work_id: Any, chapter_id: Any = None) -> dict[str, Any]:
        """取章节正文。``chapter_id=None`` 取作品页上的第一章/整篇。"""
        wid = _valid_id(work_id)
        if wid is None:
            return {"success": False, "title": "", "text": "", "error": "作品 ID 无效", "mirror": ""}
        cid: str | None = None
        if chapter_id is not None and str(chapter_id).strip() != "":
            cid = _valid_id(chapter_id)
            if cid is None:
                return {
                    "success": False, "title": "", "text": "",
                    "error": "章节 ID 无效", "mirror": "",
                }
        try:
            if cid is not None:
                path = f"/works/{wid}/chapters/{cid}?view_adult=true"
            else:
                path = f"/works/{wid}?view_adult=true"
            resp, mirror, err = self._fetch(path)
            if resp is None:
                return {"success": False, "title": "", "text": "", "error": err, "mirror": ""}
            parsed = parse_chapter(getattr(resp, "text", "") or "", wid, cid)
            return {
                "success": True,
                "title": parsed["title"],
                "text": parsed["text"],
                "error": "",
                "mirror": mirror,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "success": False, "title": "", "text": "",
                "error": f"解析 AO3 章节失败: {exc}", "mirror": "",
            }
