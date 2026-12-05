"""晋江小说的下载：把免费章节存成 TXT。

**只下免费章节。** 不登录就拿不到 VIP 正文，下载器遇到 VIP 章节直接跳过，
并在结果里说清楚跳过了几章——用户看到的进度条和最终文件里都不会出现空章。

输出两种：

* 一本书一个 TXT（``书名 - 作者.txt``），章节按顺序拼在一起
* 一本书一个目录，每章一个 TXT（``书名 - 作者/第1章 标题.txt``）

进度回调的参数是 ``{"novel_id", "index", "total", "path", "status"}``，
``status`` 是 ``downloading`` / ``done`` / ``skipped`` / ``failed``。
"""
from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.core.jjwxc import JjwxcClient

__all__ = ["JjwxcDownloader", "JjwxcDownloadQueue",
           "sanitize_filename", "build_chapter_filename"]

log = logging.getLogger(__name__)

#: 文件名最长长度（留着扩展名）。
MAX_NAME = 120

#: 非法字符：Windows 那套最严，全平台统一按它清。
_ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n\t]')


def sanitize_filename(name: str, max_len: int = MAX_NAME) -> str:
    """把任意字符串清成一个能当文件名的名字。"""
    text = _ILLEGAL.sub("_", str(name or "")).strip()
    text = text.strip(". ")
    if not text:
        text = "unnamed"
    if len(text) > max_len:
        text = text[:max_len].rstrip(". ")
    return text or "unnamed"


def build_chapter_filename(novel_title: str, chapter: dict[str, Any]) -> str:
    """一章的文件名：``第12章 标题.txt``。"""
    index = int(chapter.get("index") or 0)
    title = str(chapter.get("title") or "").strip()
    name = f"第{index}章" if index else "章节"
    if title:
        name = f"{name} {title}"
    return sanitize_filename(name + ".txt", MAX_NAME)


class JjwxcDownloader:
    """把一本晋江小说的免费章节下载到本地。"""

    def __init__(
        self,
        client: JjwxcClient | None = None,
        *,
        root: str | os.PathLike[str],
    ) -> None:
        self.client = client or JjwxcClient()
        self.root = Path(root).expanduser()
        self.logger = logging.getLogger("ncm.jjwxc.downloader")
        self._cancel = threading.Event()

    # ------------------------------------------------------------------ 控制
    def cancel(self) -> None:
        """请求中止当前下载。"""
        self._cancel.set()

    def reset(self) -> None:
        """清掉取消标记，为下一次下载做准备。"""
        self._cancel.clear()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    # ------------------------------------------------------------------ 工具
    @staticmethod
    def _emit(on_progress: Callable[[dict[str, Any]], None] | None,
              novel_id: str, index: int, total: int, path: str,
              status: str, error: str = "") -> None:
        if on_progress is None:
            return
        payload: dict[str, Any] = {"novel_id": novel_id, "index": index,
                                   "total": total, "path": path,
                                   "status": status}
        if error:
            payload["error"] = error
        try:
            on_progress(payload)
        except Exception as exc:  # noqa: BLE001 - 回调坏了不该打断下载
            log.debug("晋江下载进度回调失败: %s", exc)

    def _book_dir(self, novel: dict[str, Any]) -> Path:
        title = sanitize_filename(str(novel.get("title") or ""), 60)
        author = sanitize_filename(str(novel.get("author") or ""), 40)
        name = f"{title} - {author}" if author else title
        return self.root / sanitize_filename(name, 100)

    # ------------------------------------------------------------------ 主流程
    def download(
        self,
        novel_id: int | str,
        *,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        single_file: bool = True,
    ) -> dict[str, Any]:
        """下载一本书。

        返回：

        .. code-block:: json

            {
              "ok": true,
              "path": "/path/书名 - 作者.txt",
              "chapters": 12,
              "skipped_vip": 76,
              "failed": 0
            }
        """
        novel_id = str(novel_id or "").strip()
        if not novel_id:
            return {"ok": False, "error": "缺少小说编号"}

        detail = self.client.novel_detail(novel_id)
        if detail.get("error"):
            return {"ok": False, "error": str(detail.get("error"))}

        chapters = [item for item in (detail.get("chapters") or [])
                    if isinstance(item, dict)]
        title = str(detail.get("title") or "")
        author = str(detail.get("author") or "")
        if not title:
            title = f"晋江小说 {novel_id}"

        book_dir = self._book_dir(detail)
        try:
            book_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "error": f"下载目录建不出来：{exc}"}

        total = len(chapters)
        written = 0
        skipped_vip = 0
        failed = 0
        parts: list[str] = []

        for position, chapter in enumerate(chapters, start=1):
            if self._cancel.is_set():
                break
            chapter_id = str(chapter.get("chapter_id") or "")
            if not chapter_id:
                continue
            if chapter.get("is_vip"):
                # VIP 章节不登录就拿不到正文，直接跳过，不发请求。
                skipped_vip += 1
                self._emit(on_progress, novel_id, position, total, "",
                           "skipped")
                continue

            self._emit(on_progress, novel_id, position, total, "",
                       "downloading")
            payload = self.client.chapter_content(novel_id, chapter_id)
            content = str(payload.get("content") or "")
            if payload.get("is_vip") or not content.strip():
                skipped_vip += 1
                self._emit(on_progress, novel_id, position, total, "",
                           "skipped")
                continue

            chapter_title = str(chapter.get("title") or
                                payload.get("title") or "")
            header = f"{chapter.get('index') or position}. {chapter_title}".strip()
            body = f"{header}\n\n{content}\n"

            if single_file:
                parts.append(body)
                written += 1
                self._emit(on_progress, novel_id, position, total, "",
                           "done")
                continue

            path = book_dir / build_chapter_filename(title, chapter)
            try:
                path.write_text(body, encoding="utf-8")
            except OSError as exc:
                failed += 1
                self._emit(on_progress, novel_id, position, total, "",
                           "failed", str(exc))
                continue
            written += 1
            self._emit(on_progress, novel_id, position, total, str(path),
                       "done")

        target = book_dir
        if single_file:
            name = sanitize_filename(
                f"{title} - {author}.txt" if author else f"{title}.txt", MAX_NAME)
            target = book_dir / name
            header = f"{title}\n作者：{author}\n来源：晋江文学城（免费章节）\n\n"
            try:
                target.write_text(header + "\n".join(parts), encoding="utf-8")
            except OSError as exc:
                return {"ok": False, "error": f"写文件失败：{exc}"}

        return {
            "ok": True,
            "path": str(target),
            "chapters": written,
            "skipped_vip": skipped_vip,
            "failed": failed,
            "total": total,
            "cancelled": self._cancel.is_set(),
            "title": title,
            "author": author,
        }


class JjwxcDownloadQueue:
    """一串「下载一本书」的任务，一次只下一本。

    为什么要排队：一本书就是几十上百个章节请求，串着下，界面上能看见
    「下到第几章了」，也能中途停掉。跟番剧的下载队列一个形状。

    用法::

        queue = JjwxcDownloadQueue()
        queue.enqueue("5432622", title="某书", author="某人")
        queue.start()
        queue.status()   # {"tasks": [...], "pending": 1, "running": 0, ...}
        queue.cancel()

    每个任务的状态是 ``pending`` / ``running`` / ``done`` / ``failed`` /
    ``cancelled``。任务里带 ``index`` / ``total``（下到第几章、共几章）。
    """

    def __init__(self, client: JjwxcClient | None = None) -> None:
        self.client = client or JjwxcClient()
        self.logger = logging.getLogger("ncm.jjwxc.download.queue")
        self._tasks: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._downloader: JjwxcDownloader | None = None
        self._on_finish: Callable[[dict[str, Any]], None] | None = None

    # ------------------------------------------------------------------ 队列
    def set_finish_callback(
            self, callback: Callable[[dict[str, Any]], None] | None) -> None:
        """一本书下完时叫一声。拿它把下载记录写进本地库。"""
        self._on_finish = callback

    def enqueue(self, novel_id: int | str, *, title: str = "",
                author: str = "", root: str | os.PathLike[str],
                single_file: bool = True) -> dict[str, Any]:
        """加一个任务。返回任务的描述（含 ``id``）。

        ``root`` 是这一次下载落盘的目录——每次都现传，用户改了设置不用
        重启就能生效。
        """
        key = str(novel_id or "").strip()
        if not key:
            return {"success": False, "error": "缺少小说编号"}
        with self._lock:
            index = len(self._tasks)
            task = {
                "id": index,
                "novel_id": key,
                "title": title,
                "author": author,
                "status": "pending",
                "error": "",
                "path": "",
                "index": 0,
                "total": 0,
                "chapters": 0,
                "skipped_vip": 0,
                "root": str(root),
                "single_file": bool(single_file),
            }
            self._tasks.append(task)
        self.start()
        return {"success": True, "id": index, "task": dict(task)}

    def clear(self) -> int:
        """清掉已经结束的任务。正在下的不动。"""
        with self._lock:
            before = len(self._tasks)
            self._tasks = [task for task in self._tasks
                           if task["status"] in ("pending", "running")]
            return before - len(self._tasks)

    def status(self) -> dict[str, Any]:
        """队列的整体状态和每个任务的状态。"""
        with self._lock:
            tasks = [dict(task) for task in self._tasks]
        counts = {"pending": 0, "running": 0, "done": 0, "failed": 0,
                  "cancelled": 0}
        for task in tasks:
            name = task.get("status") or "pending"
            counts[name] = counts.get(name, 0) + 1
        return {"tasks": tasks, **counts}

    def cancel(self) -> int:
        """停掉整个队列，包括正在下的那一本。"""
        self._stop.set()
        with self._lock:
            downloader = self._downloader
        if downloader is not None:
            downloader.cancel()
        with self._lock:
            stopped = 0
            for task in self._tasks:
                if task["status"] in ("pending", "running"):
                    task["status"] = "cancelled"
                    stopped += 1
        return stopped

    # ------------------------------------------------------------------ 干活
    def start(self) -> None:
        """开一条工作线程（已经有了就不再来一条）。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run,
                                            name="jjwxc-download",
                                            daemon=True)
            self._thread.start()

    def _next_task(self) -> dict[str, Any] | None:
        with self._lock:
            for task in self._tasks:
                if task["status"] == "pending":
                    task["status"] = "running"
                    return dict(task)
        return None

    def _run(self) -> None:
        while not self._stop.is_set():
            task = self._next_task()
            if task is None:
                return
            self._download(task)

    def _download(self, task: dict[str, Any]) -> None:
        task_id = task["id"]
        downloader = JjwxcDownloader(self.client, root=task["root"])
        with self._lock:
            self._downloader = downloader

        def on_progress(payload: dict[str, Any]) -> None:
            with self._lock:
                current = self._task_by_id(task_id)
                if current is None:
                    return
                current["index"] = int(payload.get("index") or 0)
                current["total"] = int(payload.get("total") or 0)

        try:
            result = downloader.download(task["novel_id"],
                                         on_progress=on_progress,
                                         single_file=bool(task["single_file"]))
        except Exception as exc:  # noqa: BLE001 - 界面不能看到这个
            self.logger.warning("晋江下载失败: %s", exc)
            result = {"ok": False, "error": str(exc)}
        finally:
            with self._lock:
                self._downloader = None

        with self._lock:
            current = self._task_by_id(task_id)
            if current is None:
                return
            if result.get("ok"):
                current["status"] = "done"
                current["path"] = str(result.get("path") or "")
                current["chapters"] = int(result.get("chapters") or 0)
                current["skipped_vip"] = int(result.get("skipped_vip") or 0)
                current["total"] = int(result.get("total") or 0)
                current["index"] = current["total"]
            elif downloader.cancelled or self._stop.is_set():
                current["status"] = "cancelled"
            else:
                current["status"] = "failed"
                current["error"] = str(result.get("error") or "")
            finished = dict(current)
        if self._on_finish is not None and finished.get("status") == "done":
            try:
                self._on_finish(finished)
            except Exception as exc:  # noqa: BLE001 - 回调坏了不该影响下载
                log.debug("晋江下载完成回调失败: %s", exc)

    def _task_by_id(self, task_id: int) -> dict[str, Any] | None:
        for task in self._tasks:
            if task.get("id") == task_id:
                return task
        return None
