"""YouTube 的界面桥：搜索、详情、评论、本地收藏、下载。"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.core.youtube import YouTubeClient
from src.core.youtube_download import YouTubeDownloader
from src.core.youtube_store import YouTubeStore
from src.core.ytdlp_runtime import YtDlpRuntime

log = logging.getLogger(__name__)

__all__ = ["YouTubeBridge"]


class YouTubeBridge:
    """把 YouTubeClient / YouTubeStore 整理成前端用的 JSON 结构。"""

    def __init__(self, client: YouTubeClient | None = None,
                 store: YouTubeStore | None = None,
                 media: Any = None,
                 runtime: YtDlpRuntime | None = None) -> None:
        self.client = client or YouTubeClient()
        self.store = store or YouTubeStore()
        self.media = media
        self.runtime = runtime or YtDlpRuntime()
        self._download_cancel: threading.Event | None = None
        self._download_lock = threading.Lock()

    def search(self, keyword: str, page: int = 1) -> dict[str, Any]:
        result = self.client.search(keyword, page=page)
        items = result.get("results") or []
        for item in items:
            if isinstance(item, dict) and item.get("id"):
                item["favorite"] = self.store.is_favorite(str(item["id"]))
        return result

    def video(self, video_id: str) -> dict[str, Any]:
        result = self.client.video(video_id)
        if not result.get("success"):
            return {
                "success": False,
                "error": result.get("error") or "读取视频失败",
                "error_key": result.get("error_key") or "",
            }
        video = dict(result.get("video") or {})
        stream = dict(result.get("stream") or {})
        raw_url = str(stream.get("url") or "")
        proxy = None
        if self.media is not None and hasattr(self.media, "url_for_youtube"):
            try:
                proxy = self.media.url_for_youtube(raw_url)
            except Exception as exc:  # noqa: BLE001 - 直链退回给前端
                log.debug("youtube proxy url failed: %s", exc)
        # 代理不可用时不给原始地址：googlevideo 直链在 webview 里会被 CORS/
        # 来源拦下，放一个必然失败的地址只会显示「黑屏」。
        stream["url"] = proxy or ""
        stream["available"] = bool(proxy)
        video["favorite"] = self.store.is_favorite(str(video.get("id") or video_id))
        qualities = result.get("qualities")
        return {"success": True, "video": video, "stream": stream,
                "qualities": qualities if isinstance(qualities, list) else []}

    def comments(self, video_id: str, continuation: str = "") -> dict[str, Any]:
        return self.client.comments(video_id, continuation=continuation)

    def set_favorite(self, video_id: str, favorite: bool = True,
                     meta: dict[str, Any] | None = None) -> dict[str, Any]:
        vid = str(video_id or "").strip()
        if not vid:
            return {"success": False, "error": "缺少视频编号"}
        ok = self.store.set_favorite(vid, bool(favorite), meta=meta)
        if not ok:
            return {"success": False, "error": "收藏保存失败", "favorite": self.store.is_favorite(vid)}
        return {
            "success": True,
            "favorite": self.store.is_favorite(vid),
            "count": len(self.store.favorites()),
        }

    def favorites(self) -> dict[str, Any]:
        items = self.store.favorites()
        return {"success": True, "items": items, "count": len(items)}

    def exportable_state(self) -> dict[str, Any]:
        return self.store.exportable_state()

    def export_json(self) -> dict[str, Any]:
        """收藏导出成一份独立 JSON 的内容（写文件由桥接层做）。"""
        return {
            "success": True,
            "data": {
                "format": "skycmedia-youtube-favorites",
                "version": 1,
                "favorites": self.store.favorites(),
            },
            "filename": "SkycMedia-youtube-favorites.json",
        }

    def import_json(self, payload: Any) -> dict[str, Any]:
        """合并一份导出的收藏 JSON；已经有的视频不重复写。"""
        if isinstance(payload, dict):
            rows = payload.get("favorites")
            if rows is None and payload.get("format") in (
                    None, "skycmedia-youtube-favorites"):
                rows = payload.get("items")
            if not isinstance(rows, list):
                return {"success": False, "error": "文件里没有 YouTube 收藏列表",
                        "added": 0, "count": len(self.store.favorites())}
            added = self.store.merge_favorites(rows)
            return {"success": True, "added": added,
                    "count": len(self.store.favorites())}
        return {"success": False, "error": "文件格式不正确", "added": 0,
                "count": len(self.store.favorites())}

    # ---------------------------------------------------------------- download
    def download(self, video_id: str = "", *, quality: int = 0,
                 meta: dict[str, Any] | None = None,
                 download_dir: str = "",
                 progress: Callable[[dict[str, Any]], None] | None = None,
                 url: str = "") -> dict[str, Any]:
        """Download one video (or a pasted link) through :class:`YouTubeDownloader`.

        One download at a time: a second call while one is in flight is
        refused instead of silently starting a parallel yt-dlp.
        """
        vid = str(video_id or "").strip()
        link = str(url or "").strip()
        if not vid and not link:
            return {"success": False, "message": "缺少视频编号或链接"}
        with self._download_lock:
            if self._download_cancel is not None:
                return {"success": False, "busy": True, "message": "已有下载在进行"}
            cancel = threading.Event()
            self._download_cancel = cancel
        try:
            title = str((meta or {}).get("title") or "")
            directory = download_dir or str(Path.home() / "Downloads")
            downloader = YouTubeDownloader(directory)
            if hasattr(downloader, "runtime"):
                downloader.runtime = self.runtime
            return downloader.download(
                vid, quality=int(quality or 0), on_progress=progress,
                cancel=cancel, title=title, url=link)
        finally:
            with self._download_lock:
                if self._download_cancel is cancel:
                    self._download_cancel = None

    def cancel_download(self, video_id: str = "") -> dict[str, Any]:
        """Ask the running download to stop (its progress hook raises)."""
        with self._download_lock:
            cancel = self._download_cancel
        if cancel is None:
            return {"success": False, "cancelled": False,
                    "message": "没有正在进行的下载"}
        cancel.set()
        return {"success": True, "cancelled": True}

    # ---------------------------------------------------------------- yt-dlp
    def ytdlp_status(self) -> dict[str, Any]:
        """返回内置与独立更新过的 yt-dlp 版本，供界面显示。"""
        return {"success": True, **self.runtime.status()}

    def update_ytdlp(self, *,
                     progress: Callable[[dict[str, Any]], None] | None = None,
                     verify: bool = True) -> dict[str, Any]:
        """下载并启用最新的独立 yt-dlp；内置副本始终保留。"""
        return self.runtime.update(on_progress=progress, verify=verify)
