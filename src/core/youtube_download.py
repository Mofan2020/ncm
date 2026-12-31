"""YouTube 下载：yt-dlp 取最佳格式（需要时用 ffmpeg 合并音视频）并落盘。

进度通过回调报给桥接层，再推给前端；``cancel`` 是一个 ``threading.Event``，
在进度钩子里看到它被置位就中断下载（yt-dlp 抛出的异常会被收在这里）。

``YtDlpRuntime`` 找到用户单独更新过的 yt-dlp 时，下载走它的 CLI；没有就退回
打包在应用里的 ``yt_dlp`` Python 模块。两条路径接受相同的参数：视频编号或
直接输入的链接。

找不到 ffmpeg 时退到「带声音的单一文件」格式：清晰度最高只有 360p 左右，
但不会留下一个只有画面没有声音的文件。
"""
from __future__ import annotations

import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from src.core.youtube import YOUTUBE_BASE, _clean_extract_error
from src.core.ytdlp_runtime import YtDlpRuntime

log = logging.getLogger(__name__)

__all__ = ["YouTubeDownloader", "find_ffmpeg"]

_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{6,20}$")
_URL_SCHEME = re.compile(r"^https?://", re.IGNORECASE)
_PROGRESS_PREFIX = "skycprog|"
_FILE_PREFIX = "skycfile:"
_TITLE_PREFIX = "skyctitle:"


def find_ffmpeg() -> str | None:
    """imageio-ffmpeg 自带的静态二进制，找不到再看系统 PATH 与常见安装位置。

    应用从 Finder / 开始菜单启动时 PATH 通常只有系统目录，Homebrew 的
    ``/opt/homebrew/bin`` 不在里面；所以不能只靠 ``shutil.which``。
    """
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return str(exe)
    except Exception:  # noqa: BLE001 - 可选包，没装就退回系统 ffmpeg
        pass
    found = shutil.which("ffmpeg")
    if found:
        return found
    candidates: list[str] = []
    if sys.platform == "darwin":
        candidates = [
            "/opt/homebrew/bin/ffmpeg",
            "/usr/local/bin/ffmpeg",
            "/usr/bin/ffmpeg",
        ]
    elif os.name == "nt":
        candidates = [
            r"C:\ffmpeg\bin\ffmpeg.exe",
            r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
        ]
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


class _Cancelled(Exception):
    """Raised from the progress hook when the user cancelled the download."""


def _format_string(quality: int, have_ffmpeg: bool) -> str:
    """yt-dlp 的 -f 表达式。``quality`` 是高度上限，0 表示最高。

    有 ffmpeg 时优先 H.264（avc1）+ AAC 的 mp4：兼容性最好，系统播放器都能放。
    没有 ffmpeg 就只挑自带声音的单一文件。
    """
    height = f"[height<={quality}]" if quality > 0 else ""
    if have_ffmpeg:
        return (f"bestvideo{height}[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
                f"bestvideo{height}[ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo{height}+bestaudio/"
                f"best{height}[ext=mp4]/best{height}/best")
    # 没有 ffmpeg 时只能挑音视频合一的文件。YouTube 现在常常只给分轨格式，
    # 所以选择器要明确排除纯音频/纯视频，找不到时由 _download_error 给出能
    # 看懂的原因，而不是把 yt-dlp 的英文「Requested format is not available」丢给用户。
    return (f"best{height}[ext=mp4][acodec!=none][vcodec!=none]/"
            f"best{height}[acodec!=none][vcodec!=none]/"
            f"best[ext=mp4][acodec!=none][vcodec!=none]/"
            f"best[acodec!=none][vcodec!=none]")


def _download_error(message: str, ffmpeg: str | None) -> str:
    """把「找不到格式」翻成用户能处理的中文说明。"""
    lower = str(message or "").lower()
    if "requested format is not available" not in lower:
        return message
    if not ffmpeg:
        return "缺少 ffmpeg，无法合并 YouTube 的音视频；请重新安装应用或安装 ffmpeg"
    return "没有找到可下载的视频格式，请先更新 yt-dlp 后再试"


def _extract_video_id(value: str) -> str:
    """从常见 YouTube 链接里取视频编号，取不到就返回空串。"""
    text = str(value or "").strip()
    if _VIDEO_ID.match(text):
        return text
    if not _URL_SCHEME.match(text):
        return ""
    try:
        parsed = urlparse(text)
    except ValueError:
        return ""
    host = (parsed.hostname or "").lower()
    if host.endswith("youtu.be"):
        candidate = parsed.path.strip("/").split("/")[0]
        return candidate if _VIDEO_ID.match(candidate) else ""
    query = parse_qs(parsed.query)
    candidate = (query.get("v") or [""])[0]
    if _VIDEO_ID.match(candidate):
        return candidate
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
        candidate = parts[1]
        if _VIDEO_ID.match(candidate):
            return candidate
    return ""


def _target_url(video_id: str, url: str = "") -> tuple[str, str]:
    """把「视频编号」或「直接输入的链接」整理成 (页面地址, 进度里的标识)。"""
    explicit_url = str(url or "").strip()
    raw = str(video_id or "").strip()
    if explicit_url:
        return explicit_url, (_extract_video_id(explicit_url) or explicit_url)
    if _URL_SCHEME.match(raw):
        return raw, (_extract_video_id(raw) or raw)
    if raw.startswith("www.") or raw.startswith("youtu.be/") or raw.startswith("youtube.com/"):
        candidate = f"https://{raw}"
        return candidate, (_extract_video_id(candidate) or candidate)
    if _VIDEO_ID.match(raw):
        return f"{YOUTUBE_BASE}/watch?v={raw}", raw
    return "", raw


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


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _start_process(args: list[str]) -> subprocess.Popen[str]:
    """启动 yt-dlp CLI；单独包成函数，测试里可以换成假进程。"""
    return subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=_creation_flags(),
    )


def _stop_process(proc: Any) -> None:
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
    except Exception:  # noqa: BLE001 - 收尾失败不能盖住返回结果
        log.debug("cannot stop yt-dlp process", exc_info=True)


def _to_int(value: Any) -> int:
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


class YouTubeDownloader:
    """一次下载一条 YouTube 视频。线程安全由调用方负责（一次一个）。"""

    def __init__(self, download_dir: str | Path, *,
                 runtime: YtDlpRuntime | None = None) -> None:
        self.download_dir = Path(download_dir).expanduser()
        self.runtime = runtime or YtDlpRuntime()

    def download(self, video_id: str = "", *, quality: int = 0,
                 on_progress: Callable[[dict[str, Any]], None] | None = None,
                 cancel: threading.Event | None = None,
                 title: str = "", url: str = "") -> dict[str, Any]:
        target_url, key = _target_url(video_id, url)
        if not target_url:
            return {"success": False, "message": "请输入视频链接或视频编号"}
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

        managed = self.runtime.resolve()
        if managed:
            return self._download_with_cli(
                managed, target_url, key, quality=int(quality or 0), ffmpeg=ffmpeg,
                title=title, report=report, cancel=cancel,
            )
        return self._download_with_module(
            target_url, key, quality=int(quality or 0), ffmpeg=ffmpeg,
            title=title, report=report, cancel=cancel,
        )

    # -- Python module fallback -------------------------------------------

    def _download_with_module(self, target_url: str, key: str, *, quality: int,
                              ffmpeg: str | None, title: str,
                              report: Callable[[dict[str, Any]], None],
                              cancel: threading.Event | None) -> dict[str, Any]:
        import yt_dlp

        resolved_title = title

        def hook(data: dict[str, Any]) -> None:
            nonlocal resolved_title
            if cancel is not None and cancel.is_set():
                raise _Cancelled()
            status = str(data.get("status") or "")
            info = data.get("info_dict") or {}
            if not resolved_title and isinstance(info, dict):
                resolved_title = str(info.get("title") or "")
            if status == "downloading":
                total = int(data.get("total_bytes") or data.get("total_bytes_estimate") or 0)
                downloaded = int(data.get("downloaded_bytes") or 0)
                percent = (downloaded * 100.0 / total) if total else 0.0
                report({
                    "status": "downloading",
                    "video_id": key,
                    "title": resolved_title,
                    "stage": "video" if info.get("acodec") == "none" else "",
                    "downloaded": downloaded,
                    "total": total,
                    "progress": round(percent, 1),
                    "filename": str(data.get("filename") or ""),
                })
            elif status == "finished":
                report({
                    "status": "merging",
                    "video_id": key,
                    "title": resolved_title,
                    "progress": 100.0,
                    "filename": str(data.get("filename") or ""),
                })

        options: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "format": _format_string(quality, bool(ffmpeg)),
            "outtmpl": str(self.download_dir / "%(title).120B [%(id)s].%(ext)s"),
            "merge_output_format": "mp4",
            "progress_hooks": [hook],
        }
        if ffmpeg:
            options["ffmpeg_location"] = ffmpeg

        info: Any = None
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(target_url, download=True)
        except Exception as exc:  # noqa: BLE001 - 取消、网络失败都收在这
            cancelled = isinstance(exc, _Cancelled) or (cancel is not None and cancel.is_set())
            message = "下载已取消" if cancelled else _download_error(_clean_extract_error(exc), ffmpeg)
            log.info("youtube download %s: %s", key, message)
            report({"status": "cancelled" if cancelled else "failed",
                    "video_id": key, "title": resolved_title, "message": message})
            return {"success": False, "cancelled": cancelled, "message": message}

        path = _final_path(info)
        if not path:
            report({"status": "failed", "video_id": key, "title": resolved_title,
                    "message": "下载完成但找不到文件"})
            return {"success": False, "cancelled": False, "message": "下载完成但找不到文件"}
        report({"status": "completed", "video_id": key, "title": resolved_title,
                "progress": 100.0, "path": path, "filename": Path(path).name})
        return {"success": True, "cancelled": False, "path": path,
                "filename": Path(path).name}

    # -- managed standalone CLI -------------------------------------------

    def _cli_args(self, executable: str, target_url: str, *, quality: int,
                  ffmpeg: str | None) -> list[str]:
        args = [
            executable,
            "--ignore-config",
            "--no-playlist",
            "--no-warnings",
            "--newline",
            "--progress",
            "--no-simulate",
            "--progress-template",
            f"download:{_PROGRESS_PREFIX}%(progress.status)s|%(progress.downloaded_bytes)s|"
            "%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|%(progress.filename)s",
            "--print", f"before_dl:{_TITLE_PREFIX}%(title)s",
            "--print", f"after_move:{_FILE_PREFIX}%(filepath)s",
            "-f", _format_string(quality, bool(ffmpeg)),
            "--merge-output-format", "mp4",
            "-o", str(self.download_dir / "%(title).120B [%(id)s].%(ext)s"),
        ]
        if ffmpeg:
            args.extend(["--ffmpeg-location", ffmpeg])
        args.append(target_url)
        return args

    def _download_with_cli(self, executable: str, target_url: str, key: str, *,
                           quality: int, ffmpeg: str | None, title: str,
                           report: Callable[[dict[str, Any]], None],
                           cancel: threading.Event | None) -> dict[str, Any]:
        args = self._cli_args(executable, target_url, quality=quality, ffmpeg=ffmpeg)
        resolved_title = title
        lines: list[str] = []
        file_path = ""
        last_filename = ""
        last_error = ""
        try:
            proc = _start_process(args)
        except Exception as exc:  # noqa: BLE001 - 起不来就报一句
            message = f"无法启动 yt-dlp：{exc}"
            report({"status": "failed", "video_id": key, "title": resolved_title,
                    "message": message})
            return {"success": False, "cancelled": False, "message": message}

        chunks: queue.Queue[str | None] = queue.Queue()

        def pump() -> None:
            try:
                stream = proc.stdout
                if stream is None:
                    return
                for raw_line in stream:
                    chunks.put(str(raw_line))
            except Exception:  # noqa: BLE001 - 被终止的进程读流会报错，收掉即可
                pass
            finally:
                chunks.put(None)

        reader = threading.Thread(target=pump, name="ytdlp-reader", daemon=True)
        reader.start()
        cancelled = False

        try:
            while True:
                if cancel is not None and cancel.is_set():
                    cancelled = True
                    break
                try:
                    line = chunks.get(timeout=0.2)
                except queue.Empty:
                    if proc.poll() is not None and not reader.is_alive():
                        break
                    continue
                if line is None:
                    break
                text = line.strip()
                if not text:
                    continue
                if text.startswith(_PROGRESS_PREFIX):
                    parts = text.split("|", 5)
                    status = parts[1] if len(parts) > 1 else ""
                    downloaded = _to_int(parts[2] if len(parts) > 2 else 0)
                    total = _to_int(parts[3] if len(parts) > 3 else 0)
                    estimate = _to_int(parts[4] if len(parts) > 4 else 0)
                    total = total or estimate
                    filename = parts[5] if len(parts) > 5 else ""
                    if filename:
                        last_filename = filename
                    if status == "finished":
                        report({"status": "merging", "video_id": key,
                                "title": resolved_title, "progress": 100.0,
                                "filename": filename})
                    else:
                        percent = (downloaded * 100.0 / total) if total else 0.0
                        report({
                            "status": "downloading",
                            "video_id": key,
                            "title": resolved_title,
                            "stage": "",
                            "downloaded": downloaded,
                            "total": total,
                            "progress": round(percent, 1),
                            "filename": filename,
                        })
                elif text.startswith(_TITLE_PREFIX):
                    found = text[len(_TITLE_PREFIX):].strip()
                    if found and not resolved_title:
                        resolved_title = found
                elif text.startswith(_FILE_PREFIX):
                    file_path = text[len(_FILE_PREFIX):].strip()
                else:
                    lines.append(text)
                    if "ERROR:" in text:
                        last_error = text
        finally:
            if cancelled:
                _stop_process(proc)
            elif proc.poll() is None:
                try:
                    proc.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    _stop_process(proc)
            reader.join(timeout=2)

        if cancelled:
            if last_filename:
                try:
                    part = Path(last_filename + ".part") if not last_filename.endswith(".part") else Path(last_filename)
                    part.unlink(missing_ok=True)
                except OSError:
                    pass
            report({"status": "cancelled", "video_id": key, "title": resolved_title,
                    "message": "下载已取消"})
            return {"success": False, "cancelled": True, "message": "下载已取消"}

        try:
            code = proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            code = proc.returncode if proc.returncode is not None else 1
        if code != 0:
            detail = last_error or next((item for item in reversed(lines) if item.strip()), "")
            message = _download_error(_clean_extract_error(RuntimeError(detail or "yt-dlp 退出异常")), ffmpeg)
            log.info("youtube download %s: %s", key, message)
            report({"status": "failed", "video_id": key, "title": resolved_title,
                    "message": message})
            return {"success": False, "cancelled": False, "message": message}

        path = file_path
        if not path and last_filename:
            path = last_filename
            if path.endswith(".part"):
                path = path[:-5]
        if not path or not Path(path).is_file():
            message = "下载完成但找不到文件"
            report({"status": "failed", "video_id": key, "title": resolved_title,
                    "message": message})
            return {"success": False, "cancelled": False, "message": message}
        report({"status": "completed", "video_id": key, "title": resolved_title,
                "progress": 100.0, "path": path, "filename": Path(path).name})
        return {"success": True, "cancelled": False, "path": path,
                "filename": Path(path).name}
