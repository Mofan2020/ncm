"""YouTube 的公开接口封装：搜索、视频详情、评论。

不发任何写请求：不点赞、不评论、不订阅、不写观看历史，也不登录。

* ``WEB`` InnerTube 客户端用来搜索、翻下一页、取评论（评论在 ``next`` 的
  continuation 里）；
* **播放地址与格式表交给 yt-dlp 解析**（只取信息，不下载）。YouTube 已经
  不再稳定地给 ANDROID 客户端返回带声音的 muxed 直链（2026-12 实测多数
  视频没有），yt-dlp 会挑当下仍可用的客户端、处理 n 签名，取出 muxed 的
  360p MP4 与各清晰度的自适应流。播放走 muxed 直链；下载由
  :mod:`src.core.youtube_download` 用同一张格式表合并音视频。

**测试和开发都别打真实 YouTube**：用假 session 喂下面解析用的固定样本，
免得短时间一串请求把出口 IP 弄进风控。真实请求只在用户点页面时发生。
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any

import requests

log = logging.getLogger(__name__)

__all__ = [
    "YouTubeClient",
    "YouTubeRateLimiter",
    "parse_duration",
    "YOUTUBE_BASE",
    "RATE_LIMIT_MAX",
    "RATE_LIMIT_WINDOW",
]

#: 每个滚动窗口内最多问几次 InnerTube。用户要求的硬上限：5 分钟 4 次。
RATE_LIMIT_MAX = 4
RATE_LIMIT_WINDOW = 300.0

#: 不主动重试、不后台预取；计数按每次 start request 记，失败也算一次。
class YouTubeRateLimiter:
    """Sliding-window limiter shared by every YouTubeClient in this process."""

    def __init__(self, max_calls: int = RATE_LIMIT_MAX,
                 window: float = RATE_LIMIT_WINDOW,
                 clock: Any = time.monotonic) -> None:
        self._max_calls = max(1, int(max_calls))
        self._window = max(0.0, float(window))
        self._clock = clock
        self._calls: list[float] = []
        self._lock = threading.RLock()

    def acquire(self) -> float:
        """Reserve one API call. Returns 0 when allowed, else wait seconds."""
        with self._lock:
            now = float(self._clock())
            cutoff = now - self._window
            while self._calls and self._calls[0] <= cutoff:
                self._calls.pop(0)
            if len(self._calls) >= self._max_calls:
                return max(0.0, self._calls[0] + self._window - now)
            self._calls.append(now)
            return 0.0

    def reset(self) -> None:
        with self._lock:
            self._calls.clear()


_RATE_LIMITER = YouTubeRateLimiter()

YOUTUBE_BASE = "https://www.youtube.com"
_API = YOUTUBE_BASE + "/youtubei/v1"

#: 浏览器 UA。只用于 WEB 客户端的搜索和评论请求。
_WEB_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_WEB_VERSION = "2.20261217.00.00"

_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{6,20}$")


def parse_duration(text: Any) -> int:
    """把 ``3:21`` / ``1:02:03`` 转成秒；读不出来返回 0。"""
    value = str(text or "").strip()
    if not value or ":" not in value:
        return 0
    parts = value.split(":")
    if len(parts) > 3 or any(not part.isdigit() for part in parts):
        return 0
    total = 0
    for part in parts:
        total = total * 60 + int(part)
    return total


def _runs_text(node: Any) -> str:
    """InnerTube 的文本节点：``{runs:[{text}]}`` 或 ``{simpleText}``。"""
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    if isinstance(node.get("simpleText"), str):
        return node["simpleText"]
    runs = node.get("runs")
    if isinstance(runs, list):
        return "".join(str(run.get("text") or "") for run in runs
                       if isinstance(run, dict))
    return ""


def _thumb_url(node: Any) -> str:
    """取一个 thumbnail 节点里最大的一张图。"""
    if not isinstance(node, dict):
        return ""
    thumbs = node.get("thumbnails")
    if not isinstance(thumbs, list):
        return ""
    for item in reversed(thumbs):
        if isinstance(item, dict) and item.get("url"):
            url = str(item["url"])
            return "https:" + url if url.startswith("//") else url
    return ""


def _first_text(node: Any, *keys: str) -> str:
    if isinstance(node, dict):
        for key in keys:
            text = _runs_text(node.get(key))
            if text:
                return text.strip()
    return ""


def _walk_values(node: Any, key: str):
    """按遍历顺序产出所有名为 ``key`` 的子树。"""
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key:
                yield value
            yield from _walk_values(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_values(value, key)


def _continuation_token(item: Any) -> str:
    """一个 ``continuationItemRenderer`` 里的 token。"""
    if not isinstance(item, dict):
        return ""
    renderer = item.get("continuationItemRenderer")
    if not isinstance(renderer, dict):
        return ""
    endpoint = renderer.get("continuationEndpoint")
    command = endpoint.get("continuationCommand") if isinstance(endpoint, dict) else None
    token = command.get("token") if isinstance(command, dict) else None
    return str(token or "")


def _reload_items(response: dict[str, Any]) -> list[Any]:
    """把 ``onResponseReceivedEndpoints`` 里的 continuationItems 摊平。"""
    items: list[Any] = []
    endpoints = response.get("onResponseReceivedEndpoints")
    if not isinstance(endpoints, list):
        return items
    for endpoint in endpoints:
        if not isinstance(endpoint, dict):
            continue
        for command in endpoint.values():
            if not isinstance(command, dict):
                continue
            chunk = command.get("continuationItems")
            if isinstance(chunk, list):
                items.extend(chunk)
    return items


def _has_video(fmt: dict[str, Any]) -> bool:
    """A format that carries a picture (``vcodec: "none"`` is audio-only)."""
    codec = str(fmt.get("vcodec") or "")
    return bool(codec) and codec != "none"


def _has_audio(fmt: dict[str, Any]) -> bool:
    codec = str(fmt.get("acodec") or "")
    return bool(codec) and codec != "none"


def _is_direct(fmt: dict[str, Any]) -> bool:
    """A plain http(s) URL the loopback proxy can pull (not HLS/DASH)."""
    return str(fmt.get("protocol") or "").startswith("http")


def _clean_extract_error(exc: Exception) -> str:
    """把 yt-dlp 的 ``DownloadError`` 收成一句能放在界面上的话。"""
    text = str(exc).strip()
    if text.startswith("ERROR: "):
        text = text[len("ERROR: "):]
    lower = text.lower()
    if "sign in to confirm" in lower or "not a bot" in lower:
        return "YouTube 要求先通过人机验证，请稍后再试"
    if "video unavailable" in lower:
        return "视频不可用"
    if "private video" in lower:
        return "这是私享视频"
    if "members-only" in lower or "join this channel" in lower:
        return "这是频道会员专属视频"
    return text[:200] or "读取视频失败"


class YouTubeClient:
    """无账号的 YouTube 只读客户端。"""

    def __init__(self, session: Any = None, timeout: float = 15.0,
                 limiter: YouTubeRateLimiter | None = None) -> None:
        if session is None:
            session = requests.Session()
            session.headers.update({
                "User-Agent": _WEB_UA,
                "Accept-Language": "en-US,en;q=0.9",
            })
        self._session = session
        self._timeout = timeout
        self._limiter = limiter or _RATE_LIMITER
        self._lock = threading.RLock()
        #: (keyword.lower(), page) -> 下一页的 continuation token。
        self._search_tokens: dict[tuple[str, int], str] = {}
        self.last_error = ""
        self.last_error_key = ""

    # ---------------------------------------------------------------- transport
    def _web_context(self) -> dict[str, Any]:
        return {
            "client": {
                "clientName": "WEB",
                "clientVersion": _WEB_VERSION,
                "hl": "en",
                "gl": "US",
            }
        }

    def _post(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        self.last_error = ""
        self.last_error_key = ""
        wait = self._limiter.acquire()
        if wait > 0:
            seconds = max(1, int(wait + 0.999))
            self.last_error_key = "youtube.rate_limited"
            self.last_error = (
                f"YouTube 请求过于频繁：每 5 分钟最多 {RATE_LIMIT_MAX} 次，"
                f"请在 {seconds} 秒后再试")
            log.warning("youtube rate limit reached; next request in %ss", seconds)
            return None
        headers = {
            "User-Agent": _WEB_UA,
            "Content-Type": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
        }
        url = f"{_API}/{endpoint}?prettyPrint=false"
        try:
            response = self._session.post(
                url, json=payload, headers=headers, timeout=self._timeout)
        except Exception as exc:  # noqa: BLE001 - UI must see a message, not a trace
            self.last_error = f"请求 YouTube 失败：{exc}"
            log.warning("youtube %s request failed: %s", endpoint, exc)
            return None
        if getattr(response, "status_code", 200) != 200:
            self.last_error = f"YouTube 回答 HTTP {getattr(response, 'status_code', '?')}"
            log.warning("youtube %s answered HTTP %s", endpoint,
                        getattr(response, "status_code", "?"))
            return None
        try:
            data = response.json()
        except Exception as exc:  # noqa: BLE001 - HTML 错误页也会走到这
            self.last_error = "YouTube 返回的不是 JSON"
            log.warning("youtube %s returned non-JSON: %s", endpoint, exc)
            return None
        if not isinstance(data, dict):
            self.last_error = "YouTube 返回了意外的数据"
            return None
        return data

    # ----------------------------------------------------------------- search
    def search(self, keyword: str, page: int = 1) -> dict[str, Any]:
        """搜索视频。第一页拿 continuation token，后页凭上一页的 token 翻。"""
        word = str(keyword or "").strip()
        if not word:
            return {"success": False, "results": [], "count": 0,
                    "has_more": False, "error": "请输入关键词"}
        number = max(1, int(page or 1))
        payload: dict[str, Any] = {"context": self._web_context()}
        if number == 1:
            payload["query"] = word
        else:
            with self._lock:
                token = self._search_tokens.get((word.lower(), number - 1), "")
            if not token:
                return {"success": True, "keyword": word, "page": number,
                        "results": [], "count": 0, "has_more": False}
            payload["continuation"] = token

        data = self._post("search", payload)
        if data is None:
            return {"success": False, "keyword": word, "page": number,
                    "results": [], "count": 0, "has_more": False,
                    "error": self.last_error or "搜索失败",
                    "error_key": self.last_error_key}

        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        for renderer in _walk_values(data, "videoRenderer"):
            if not isinstance(renderer, dict):
                continue
            video_id = str(renderer.get("videoId") or "").strip()
            if not video_id or video_id in seen:
                continue
            seen.add(video_id)
            title = _runs_text(renderer.get("title"))
            if not title:
                continue
            length = _first_text(renderer.get("lengthText"), "simpleText")
            views = (_first_text(renderer.get("viewCountText"), "simpleText")
                     or _first_text(renderer.get("shortViewCountText"), "simpleText"))
            published = _first_text(renderer.get("publishedTimeText"), "simpleText")
            owner = _runs_text(renderer.get("ownerText"))
            if not owner:
                owner = _runs_text(renderer.get("longBylineText"))
            snippet = ""
            snippets = renderer.get("detailedMetadataSnippets")
            if isinstance(snippets, list) and snippets:
                first = snippets[0]
                if isinstance(first, dict):
                    snippet = _runs_text(first.get("snippetText"))
            thumb = (_thumb_url(renderer.get("thumbnail"))
                     or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg")
            results.append({
                "id": video_id,
                "title": title,
                "author": owner.strip(),
                "duration": parse_duration(length),
                "duration_text": length,
                "views_text": views,
                "published": published,
                "thumbnail": thumb,
                "description": snippet.strip(),
            })

        next_token = ""
        for item in _walk_values(data, "continuationItemRenderer"):
            next_token = _continuation_token({"continuationItemRenderer": item})
            if next_token:
                break
        with self._lock:
            if next_token:
                self._search_tokens[(word.lower(), number)] = next_token
            else:
                self._search_tokens.pop((word.lower(), number), None)

        return {
            "success": True,
            "keyword": word,
            "page": number,
            "results": results,
            "count": len(results),
            "has_more": bool(next_token),
        }

    # ----------------------------------------------------------------- video
    def _extract_info(self, video_id: str) -> dict[str, Any] | None:
        """用 yt-dlp 取一条视频的元数据与格式表（只取信息，不下载）。

        yt-dlp 的导入放在函数里：只有打开视频时才需要它，搜索和评论不碰。
        测试里把整个方法换掉，就能离线喂一份 ``info`` 字典。
        """
        import yt_dlp

        options = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            "socket_timeout": self._timeout,
        }
        url = f"{YOUTUBE_BASE}/watch?v={video_id}"
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:  # noqa: BLE001 - yt-dlp 的错误要变成一句话
            self.last_error = _clean_extract_error(exc)
            log.warning("youtube %s: extraction failed: %s", video_id, exc)
            return None
        if not isinstance(info, dict) or not info.get("formats"):
            self.last_error = "YouTube 返回了意外的数据"
            return None
        return info

    def video(self, video_id: str) -> dict[str, Any]:
        """视频信息 + 一条可直放的带声音 MP4 直链 + 下载可选的清晰度。

        播放只认带 ``url``、既有画面又有声音的直连格式（webview 的
        ``<video>`` 放不了分轨流）；下载用的自适应流通过 ``qualities`` 告诉
        前端有哪些清晰度可选，由下载器合并音视频。
        """
        vid = str(video_id or "").strip()
        if not _VIDEO_ID.match(vid):
            return {"success": False, "error": "视频编号不正确"}
        wait = self._limiter.acquire()
        if wait > 0:
            seconds = max(1, int(wait + 0.999))
            self.last_error_key = "youtube.rate_limited"
            self.last_error = (
                f"YouTube 请求过于频繁：每 5 分钟最多 {RATE_LIMIT_MAX} 次，"
                f"请在 {seconds} 秒后再试")
            return {"success": False, "error": self.last_error,
                    "error_key": self.last_error_key}

        info = self._extract_info(vid)
        if info is None:
            return {"success": False, "error": self.last_error or "读取视频失败",
                    "error_key": self.last_error_key}

        formats = [item for item in (info.get("formats") or [])
                   if isinstance(item, dict) and item.get("url") and _is_direct(item)]
        muxed = [item for item in formats if _has_video(item) and _has_audio(item)]
        if not muxed:
            return {"success": False, "error": "这个视频没有可直接播放的带声音格式"}
        muxed.sort(key=lambda item: (
            int(item.get("height") or 0),
            int(item.get("tbr") or 0),
            int(item.get("filesize") or item.get("filesize_approx") or 0)), reverse=True)
        chosen = muxed[0]

        details = info
        title = str(details.get("title") or "")
        author = str(details.get("uploader") or details.get("channel") or "")
        channel_id = str(details.get("channel_id") or "")
        description = str(details.get("description") or "")
        thumbnail = str(details.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg")
        duration = 0
        try:
            duration = int(float(details.get("duration") or 0))
        except (TypeError, ValueError):
            duration = 0
        views = details.get("view_count")
        try:
            views = int(views) if views is not None else 0
        except (TypeError, ValueError):
            views = 0

        # 下载可选的清晰度：所有带画面的直连格式的高度，去重、降序。
        heights = sorted({int(item.get("height") or 0) for item in formats
                          if _has_video(item) and item.get("height")}, reverse=True)
        qualities = [{"label": f"{height}p", "height": height} for height in heights[:8]]

        video = {
            "id": vid,
            "title": title,
            "author": author,
            "channel_id": channel_id,
            "duration": duration,
            "views": views,
            "thumbnail": thumbnail,
            "description": description,
        }
        stream = {
            "url": str(chosen.get("url") or ""),
            "mime": "video/mp4",
            "width": int(chosen.get("width") or 0),
            "height": int(chosen.get("height") or 0),
            "quality_label": str(chosen.get("height") or ""),
            "bitrate": int(chosen.get("tbr") or 0),
        }
        if stream["quality_label"]:
            stream["quality_label"] = f"{stream['quality_label']}p"
        return {"success": True, "video": video, "stream": stream,
                "qualities": qualities}

    # --------------------------------------------------------------- comments
    def _comments_first_token(self, video_id: str) -> tuple[str, str]:
        """向 next 问评论面板的开头 token。返回 ``(token, error)``。"""
        data = self._post("next", {
            "context": self._web_context(),
            "videoId": video_id,
        })
        if data is None:
            return "", self.last_error or "读取评论失败"
        panels = data.get("engagementPanels")
        if not isinstance(panels, list):
            return "", ""
        for panel in panels:
            if not isinstance(panel, dict):
                continue
            section = panel.get("engagementPanelSectionListRenderer")
            if not isinstance(section, dict):
                continue
            if str(section.get("targetId") or "") != "engagement-panel-comments-section":
                continue
            tokens: list[str] = []
            for item in _walk_values(section.get("content"), "continuationItemRenderer"):
                token = _continuation_token({"continuationItemRenderer": item})
                if token:
                    tokens.append(token)
            return (tokens[0] if tokens else ""), ""
        return "", ""

    def comments(self, video_id: str, continuation: str = "") -> dict[str, Any]:
        """读一页评论（只读；回复不在这里展开）。"""
        vid = str(video_id or "").strip()
        if not _VIDEO_ID.match(vid):
            return {"success": False, "comments": [], "error": "视频编号不正确"}
        token = str(continuation or "").strip()
        if not token:
            # 评论面板的第一跳 token 也是一次 next 请求；限流时把它原样带回去。
            token, error = self._comments_first_token(vid)
            if error:
                return {"success": False, "comments": [], "error": error,
                        "error_key": self.last_error_key}
            if not token:
                return {"success": True, "comments": [], "continuation": "",
                        "has_more": False}
        data = self._post("next", {
            "context": self._web_context(),
            "continuation": token,
        })
        if data is None:
            return {"success": False, "comments": [],
                    "error": self.last_error or "读取评论失败",
                    "error_key": self.last_error_key}

        payloads: dict[str, dict[str, Any]] = {}
        updates = data.get("frameworkUpdates")
        mutations = ((updates or {}).get("entityBatchUpdate") or {}).get("mutations") \
            if isinstance(updates, dict) else None
        if isinstance(mutations, list):
            for mutation in mutations:
                payload = mutation.get("payload") if isinstance(mutation, dict) else None
                entity = (payload or {}).get("commentEntityPayload") \
                    if isinstance(payload, dict) else None
                if isinstance(entity, dict) and entity.get("key"):
                    payloads[str(entity["key"])] = entity

        comments: list[dict[str, Any]] = []
        for thread in _walk_values(data, "commentThreadRenderer"):
            if not isinstance(thread, dict):
                continue
            view = thread.get("commentViewModel")
            view = view if isinstance(view, dict) else {}
            key = str(view.get("commentKey") or "")
            payload = payloads.get(key)
            if payload is None:
                continue
            props = payload.get("properties")
            props = props if isinstance(props, dict) else {}
            content = props.get("content")
            content = content if isinstance(content, dict) else {}
            text_value = str(content.get("content") or "").strip()
            if not text_value:
                continue
            author = payload.get("author")
            author = author if isinstance(author, dict) else {}
            toolbar = payload.get("toolbar")
            toolbar = toolbar if isinstance(toolbar, dict) else {}
            comments.append({
                "id": str(props.get("commentId") or view.get("commentId") or ""),
                "text": text_value,
                "author": str(author.get("displayName") or ""),
                "avatar": str(author.get("avatarThumbnailUrl") or ""),
                "published": str(props.get("publishedTime") or ""),
                "likes": str(toolbar.get("likeCountLiked")
                              or toolbar.get("likeCountNotliked") or ""),
                "replies": str(toolbar.get("replyCount") or ""),
                "is_creator": bool(author.get("isCreator")),
            })

        next_token = ""
        for item in reversed(_reload_items(data)):
            token = _continuation_token(item)
            if token:
                next_token = token
                break
        if not next_token:
            for item in reversed(list(_walk_values(data, "continuationItemRenderer"))):
                token = _continuation_token({"continuationItemRenderer": item})
                if token:
                    next_token = token
                    break
        return {
            "success": True,
            "comments": comments,
            "continuation": next_token,
            "has_more": bool(next_token),
        }

    # ------------------------------------------------------------------ misc
    def clear_search_tokens(self) -> None:
        """忘掉翻页 token（长会话或换关键词后不必留着）。"""
        with self._lock:
            self._search_tokens.clear()
