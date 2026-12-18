"""YouTube 的公开接口封装：搜索、视频详情、评论。

不发任何写请求：不点赞、不评论、不订阅、不写观看历史，也不登录。只用两个
不需要 cookie 的 InnerTube 客户端：

* ``WEB`` 用来搜索、翻下一页、取评论（评论在 ``next`` 的 continuation 里）；
* ``ANDROID`` 用来取视频信息和播放地址。Android 客户端返回一条带声音的
  ``video/mp4``（360p，itag 18）直链，恰好是网页 ``<video>`` 能直接放的；
  更高分辨率的自适应流没有直链，不去追。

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
#: Android 客户端的 UA 和版本。player 请求用这一套，不需要 PO token/JS。
_ANDROID_UA = "com.google.android.youtube/21.26.364 (Linux; U; Android 11) gzip"
_ANDROID_VERSION = "21.26.364"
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

    def _android_context(self) -> dict[str, Any]:
        return {
            "client": {
                "clientName": "ANDROID",
                "clientVersion": _ANDROID_VERSION,
                "androidSdkVersion": 30,
                "userAgent": _ANDROID_UA,
                "osName": "Android",
                "osVersion": "11",
                "hl": "en",
                "gl": "US",
            }
        }

    def _post(self, endpoint: str, payload: dict[str, Any], *,
              android: bool = False) -> dict[str, Any] | None:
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
            "User-Agent": _ANDROID_UA if android else _WEB_UA,
            "Content-Type": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if android:
            headers.update({
                "X-YouTube-Client-Name": "3",
                "X-YouTube-Client-Version": _ANDROID_VERSION,
            })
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
    def video(self, video_id: str) -> dict[str, Any]:
        """视频信息 + 一条可直放的带声音 MP4 直链。

        只认带 ``url``、不是 storyboard 的 muxed 格式；自适应流在这里没有
        URL（要 PO token），所以不给用户一个放不出来的假选择。
        """
        vid = str(video_id or "").strip()
        if not _VIDEO_ID.match(vid):
            return {"success": False, "error": "视频编号不正确"}
        data = self._post("player", {
            "context": self._android_context(),
            "videoId": vid,
            "contentCheckOk": True,
            "racyCheckOk": True,
        }, android=True)
        if data is None:
            return {"success": False, "error": self.last_error or "读取视频失败",
                    "error_key": self.last_error_key}

        playability = data.get("playabilityStatus")
        status = str((playability or {}).get("status") or "")
        if status and status != "OK":
            reason = str((playability or {}).get("reason") or status)
            return {"success": False, "error": reason}

        streaming = data.get("streamingData")
        formats = streaming.get("formats") if isinstance(streaming, dict) else None
        candidates: list[dict[str, Any]] = []
        if isinstance(formats, list):
            for item in formats:
                if not isinstance(item, dict) or not item.get("url"):
                    continue
                mime = str(item.get("mimeType") or "")
                if "video/mp4" not in mime or "avc1" not in mime:
                    continue
                if "mp4a" not in mime:
                    continue
                candidates.append(item)
        if not candidates:
            return {"success": False, "error": "这个视频没有可直接播放的带声音格式"}
        candidates.sort(key=lambda item: (
            int(item.get("height") or 0), int(item.get("bitrate") or 0)), reverse=True)
        chosen = candidates[0]
        details = data.get("videoDetails")
        details = details if isinstance(details, dict) else {}
        duration = 0
        try:
            duration = int(details.get("lengthSeconds") or 0)
        except (TypeError, ValueError):
            duration = 0
        views = details.get("viewCount")
        try:
            views = int(views) if views is not None else 0
        except (TypeError, ValueError):
            views = 0
        video = {
            "id": vid,
            "title": str(details.get("title") or ""),
            "author": str(details.get("author") or ""),
            "channel_id": str(details.get("channelId") or ""),
            "duration": duration,
            "views": views,
            "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            "description": str(details.get("shortDescription") or ""),
        }
        stream = {
            "url": str(chosen.get("url") or ""),
            "mime": str(chosen.get("mimeType") or "video/mp4"),
            "width": int(chosen.get("width") or 0),
            "height": int(chosen.get("height") or 0),
            "quality_label": str(chosen.get("qualityLabel") or ""),
            "bitrate": int(chosen.get("bitrate") or 0),
        }
        return {"success": True, "video": video, "stream": stream}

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
