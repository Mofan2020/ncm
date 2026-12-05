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

__all__ = ["JjwxcDownloader", "sanitize_filename", "build_chapter_filename"]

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
