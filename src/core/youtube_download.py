"""YouTube 下载：yt-dlp 取最佳格式（需要时用 ffmpeg 合并音视频）并落盘。

进度通过回调报给桥接层，再推给前端；``cancel`` 是一个 ``threading.Event``，
在进度钩子里看到它被置位就中断下载（yt-dlp 抛出的异常会被收在这里）。

找不到 ffmpeg 时退到「带声音的单一文件」格式：清晰度最高只有 360p 左右，
但不会留下一个只有画面没有声音的文件。
"""
from __future__ import annotations

import logging
import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.core.youtube import YOUTUBE_BASE, _clean_extract_error

log = logging.getLogger(__name__)

__all__ = ["YouTubeDownloader", "find_ffmpeg"]


def find_ffmpeg() -> str | None:
    """imageio-ffmpeg 自带的静态二进制，找不到再看系统 PATH。"""
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe:
            return str(exe)
    except Exception:  # noqa: BLE001 - 可选包，没装就退回系统 ffmpeg
        pass
    return shutil.which("ffmpeg")


class _Cancelled(Exception):
    """Raised from the progress hook when the user cancelled the download."""


def _format_string(quality: int, have_ffmpeg: bool) -> str:
    """yt-dlp 的 -f 表达式。``quality`` 是高度上限，0 表示最高。

    有 ffmpeg 时优先 H.264（avc1）+ AAC 的 mp4：兼容性最好，WebKit 和
    Windows 播放器都能放。没有 ffmpeg 就只挑自带声音的单一文件。
    """
    height = f"[height<={quality}]" if quality > 0 else ""
    if have_ffmpeg:
        return (f"bestvideo{height}[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
                f"bestvideo{height}[ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo{height}+bestaudio/"
                f"best{height}[ext=mp4]/best{height}/best")
    return f"best{height}[ext=mp4]/best{height}"


def _final_path(info: Any) -> str:
    """yt-dlp 下载完之后的落盘路径（合并后优先 requested_downloads）。"""
    if not isinstance(info, dict):
        return ""
    for item in info.get("requested_downloads") or []:
        if isinstance(item, dict):
            path = item.get("filepath") or item.get("_filename")
            if path:
                return str(path)
    path = info.get("filepath") or info.get("_filename") or ""
    return str(path)


class YouTubeDownloader:
    """一次下载一条 YouTube 视频。线程安全由调用方负责（一次一个）。"""

    def __init__(self, download_dir: str | Path) -> None:
        self.download_dir = Path(download_dir).expanduser()

    def download(self, video_id: str, *, quality: int = 0,
                 on_progress: Callable[[dict[str, Any]], None] | None = None,
                 cancel: threading.Event | None = None,
                 title: str = "") -> dict[str, Any]:
        import yt_dlp

        vid = str(video_id or "").strip()
        if not vid:
            return {"success": False, "message": "缺少视频编号"}
        try:
            self.download_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"success": False, "message": f"无法创建下载目录：{exc}"}
        ffmpeg = find_ffmpeg()

        def report(payload: dict[str, Any]) -> None:
            if on_progress is None:
                return
            try:
                on_progress(payload)
            except Exception:  # noqa: BLE001 - 前端回调失败不能中断下载
                log.debug("youtube download progress callback failed", exc_info=True)

        def hook(data: dict[str, Any]) -> None:
            if cancel is not None and cancel.is_set():
                raise _Cancelled()
            status = str(data.get("status") or "")
            info = data.get("info_dict") or {}
            if status == "downloading":
                total = int(data.get("total_bytes") or data.get("total_bytes_estimate") or 0)
                downloaded = int(data.get("downloaded_bytes") or 0)
                percent = (downloaded * 100.0 / total) if total else 0.0
                report({
                    "status": "downloading",
                    "video_id": vid,
                    "title": title,
                    "stage": "video" if info.get("acodec") == "none" else "",
                    "downloaded": downloaded,
                    "total": total,
                    "progress": round(percent, 1),
                    "filename": str(data.get("filename") or ""),
                })
            elif status == "finished":
                report({
                    "status": "merging",
                    "video_id": vid,
                    "title": title,
                    "progress": 100.0,
                    "filename": str(data.get("filename") or ""),
                })

        options: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "format": _format_string(int(quality or 0), bool(ffmpeg)),
            "outtmpl": str(self.download_dir / "%(title).120B [%(id)s].%(ext)s"),
            "merge_output_format": "mp4",
            "progress_hooks": [hook],
        }
        if ffmpeg:
            options["ffmpeg_location"] = ffmpeg

        info: Any = None
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(f"{YOUTUBE_BASE}/watch?v={vid}", download=True)
        except Exception as exc:  # noqa: BLE001 - 取消、网络失败都收在这
            cancelled = isinstance(exc, _Cancelled) or (cancel is not None and cancel.is_set())
            message = "下载已取消" if cancelled else _clean_extract_error(exc)
            log.info("youtube download %s: %s", vid, message)
            report({"status": "cancelled" if cancelled else "failed",
                    "video_id": vid, "title": title, "message": message})
            return {"success": False, "cancelled": cancelled, "message": message}

        path = _final_path(info)
        if not path:
            report({"status": "failed", "video_id": vid, "title": title,
                    "message": "下载完成但找不到文件"})
            return {"success": False, "cancelled": False, "message": "下载完成但找不到文件"}
        report({"status": "completed", "video_id": vid, "title": title,
                "progress": 100.0, "path": path, "filename": Path(path).name})
        return {"success": True, "cancelled": False, "path": path,
                "filename": Path(path).name}
