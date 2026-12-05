"""晋江的本地收藏、阅读历史、阅读进度和下载记录。

**只存在本地。** 这个模块不登录晋江，不发 cookie，不写云端：晋江的账号
体系整个不碰，收藏、读到哪一章、读了多少，都只是本机的一份 JSON
（``jjwxc.json``）。所以能看的只有公开免费的章节，VIP 章节拿不到正文，
这一点在界面上说清楚。

这跟 B 站那份 ``bilibili.json``、番剧那份 ``bangumi.json`` 是三套互相
独立的数据：各存各的文件，ncmbk 备份的时候各导各的段。

收藏项记 ``{novel_id, title, author, cover, intro, tags, word_count,
status, added}``；历史项记 ``{novel_id, title, author, cover, chapter_id,
chapter_title, chapter_index, read_at}``；进度项记 ``{novel_id, chapter_id,
chapter_title, chapter_index, percent, updated}``。

**不要不停地写盘。** 进度是每翻一次页就会变的，只有真的变了才落盘
（``save(force=False)``）。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

__all__ = ["JjwxcStore", "MAX_FAVORITES", "MAX_HISTORY", "MAX_DOWNLOADS"]

log = logging.getLogger(__name__)

#: 各张表各留多少条。
MAX_FAVORITES = 500
MAX_HISTORY = 1000
MAX_DOWNLOADS = 500

#: 进度里「读了多少」低于这个比例就不算变化，不落盘——滚动条在小范围里
#: 抖一下不该每次都写文件。
_PROGRESS_EPSILON = 0.02


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _float(value: Any, fallback: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


class JjwxcStore:
    """本地收藏、阅读历史、阅读进度、下载记录。"""

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self._lock = threading.RLock()
        self._path = Path(path) if path else self.default_path()
        self._data: dict[str, Any] = {
            "favorites": [],
            "history": [],
            "progress": {},
            "downloads": {},
        }
        self._load()

    # ------------------------------------------------------------ 存储位置
    @staticmethod
    def default_path() -> Path:
        """默认位置，跟番剧那份 ``bangumi.json`` 放一起。"""
        base = Path.home() / "Library" / "Application Support" / "NeteaseMusicDownloader"
        if not base.exists():
            base = Path.home() / ".config" / "NeteaseMusicDownloader"
        return base / "jjwxc.json"

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> None:
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            log.warning("读晋江本地数据失败 %s: %s", self._path, exc)
            return
        try:
            data = json.loads(raw)
        except (ValueError, TypeError) as exc:
            log.warning("晋江本地数据不是合法 JSON %s: %s", self._path, exc)
            return
        if not isinstance(data, dict):
            return
        favorites = [item for item in (data.get("favorites") or [])
                     if isinstance(item, dict)]
        history = [item for item in (data.get("history") or [])
                   if isinstance(item, dict)]
        progress_raw = data.get("progress")
        progress: dict[str, Any] = {}
        if isinstance(progress_raw, dict):
            for key, item in progress_raw.items():
                if isinstance(item, dict) and _clean_text(key):
                    progress[_clean_text(key)] = dict(item)
        elif isinstance(progress_raw, list):
            # 备份文件里进度是一张列表，读进来照样收下。
            for item in progress_raw:
                if not isinstance(item, dict):
                    continue
                key = _clean_text(item.get("novel_id"))
                if key:
                    progress[key] = dict(item)
        downloads_raw = data.get("downloads")
        downloads: dict[str, Any] = {}
        if isinstance(downloads_raw, dict):
            for key, item in downloads_raw.items():
                if isinstance(item, dict) and _clean_text(key):
                    downloads[_clean_text(key)] = dict(item)
        elif isinstance(downloads_raw, list):
            for item in downloads_raw:
                if not isinstance(item, dict):
                    continue
                key = _clean_text(item.get("novel_id"))
                if key:
                    downloads[key] = dict(item)
        self._data = {
            "favorites": favorites[:MAX_FAVORITES],
            "history": history[:MAX_HISTORY],
            "progress": progress,
            "downloads": downloads,
        }

    def save(self, *, force: bool = False) -> None:
        """写盘。

        ``force=False`` 时只在有改动后才写——收藏这类操作不频繁，没必要
        每次都碰磁盘；进度是高频的，所以由调用方决定要不要强制写。
        """
        with self._lock:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                payload = json.dumps(self._data, ensure_ascii=False, indent=2)
                tmp = self._path.with_suffix(self._path.suffix + ".tmp")
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, self._path)
            except OSError as exc:
                log.warning("写晋江本地数据失败 %s: %s", self._path, exc)

    # -------------------------------------------------------------- 收藏
    def favorites(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._data["favorites"]]

    def is_favorite(self, novel_id: int | str) -> bool:
        key = _clean_text(novel_id)
        if not key:
            return False
        with self._lock:
            return any(_clean_text(item.get("novel_id")) == key
                       for item in self._data["favorites"])

    def favorite(self, novel_id: int | str) -> dict[str, Any] | None:
        key = _clean_text(novel_id)
        if not key:
            return None
        with self._lock:
            for item in self._data["favorites"]:
                if _clean_text(item.get("novel_id")) == key:
                    return dict(item)
        return None

    def set_favorite(self, novel_id: int | str, favorite: bool,
                     meta: dict[str, Any] | None = None) -> bool:
        """收藏 / 取消收藏。返回收藏后的状态。"""
        key = _clean_text(novel_id)
        if not key or key == "None":
            return False
        with self._lock:
            existing = [item for item in self._data["favorites"]
                        if _clean_text(item.get("novel_id")) != key]
            if favorite:
                entry: dict[str, Any] = {
                    "novel_id": key,
                    "title": "",
                    "author": "",
                    "cover": "",
                    "intro": "",
                    "tags": [],
                    "word_count": 0,
                    "status": "",
                    "added": time.time(),
                }
                for field in ("title", "author", "cover", "intro", "tags",
                              "word_count", "status"):
                    if meta and field in meta:
                        entry[field] = meta[field]
                self._data["favorites"] = [entry, *existing][:MAX_FAVORITES]
            else:
                self._data["favorites"] = existing
        self.save(force=True)
        return bool(favorite)

    def remove_favorite(self, novel_id: int | str) -> bool:
        return not self.set_favorite(novel_id, False)

    # ---------------------------------------------------------- 阅读历史
    def history(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._data["history"]]

    def history_for(self, novel_id: int | str) -> dict[str, Any] | None:
        key = _clean_text(novel_id)
        if not key:
            return None
        with self._lock:
            for item in self._data["history"]:
                if _clean_text(item.get("novel_id")) == key:
                    return dict(item)
        return None

    def record_reading(self, novel_id: int | str, chapter_id: int | str,
                       meta: dict[str, Any] | None = None) -> bool:
        """记一条阅读历史。同一本书只留最新读到的那一章。"""
        nkey = _clean_text(novel_id)
        ckey = _clean_text(chapter_id)
        if not nkey or nkey == "None" or not ckey or ckey == "None":
            return False
        with self._lock:
            others = [item for item in self._data["history"]
                      if _clean_text(item.get("novel_id")) != nkey]
            entry: dict[str, Any] = {
                "novel_id": nkey,
                "title": "",
                "author": "",
                "cover": "",
                "chapter_id": ckey,
                "chapter_title": "",
                "chapter_index": 0,
                "read_at": time.time(),
            }
            for field in ("title", "author", "cover", "chapter_title",
                          "chapter_index"):
                if meta and field in meta:
                    entry[field] = meta[field]
            self._data["history"] = [entry, *others][:MAX_HISTORY]
        self.save(force=True)
        return True

    def clear_history(self) -> int:
        with self._lock:
            count = len(self._data["history"])
            self._data["history"] = []
        self.save(force=True)
        return count

    # ---------------------------------------------------------- 阅读进度
    def progress(self, novel_id: int | str) -> dict[str, Any] | None:
        """这本书读到哪了。没读过就是 ``None``。"""
        key = _clean_text(novel_id)
        if not key:
            return None
        with self._lock:
            item = self._data["progress"].get(key)
            return dict(item) if isinstance(item, dict) else None

    def all_progress(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._data["progress"].values()
                    if isinstance(item, dict)]

    def set_progress(self, novel_id: int | str, chapter_id: int | str,
                     *, percent: float = 0.0,
                     meta: dict[str, Any] | None = None,
                     persist: bool = True) -> dict[str, Any] | None:
        """记进度：读到第几章、这一章读了多少（0..1）。

        只在真的变了的时候才写盘（``persist=True`` 且有变化）。返回存下
        来的那条；没变化就返回现有的那条。
        """
        nkey = _clean_text(novel_id)
        ckey = _clean_text(chapter_id)
        if not nkey or nkey == "None" or not ckey or ckey == "None":
            return None
        ratio = min(1.0, max(0.0, _float(percent)))
        with self._lock:
            old = self._data["progress"].get(nkey)
            old = dict(old) if isinstance(old, dict) else None
            entry: dict[str, Any] = {
                "novel_id": nkey,
                "chapter_id": ckey,
                "chapter_title": "",
                "chapter_index": 0,
                "percent": ratio,
                "updated": time.time(),
            }
            for field in ("title", "author", "cover", "chapter_title",
                          "chapter_index"):
                if meta and field in meta:
                    entry[field] = meta[field]
            if old is not None:
                # 换章节时把上一章的标题、序号带上——界面上「继续阅读」
                # 要显示章名，而滚动条只报得出比例。
                for field in ("title", "author", "cover"):
                    if not entry.get(field) and old.get(field):
                        entry[field] = old[field]
            changed = old is None or (
                _clean_text(old.get("chapter_id")) != ckey
                or abs(_float(old.get("percent")) - ratio) >= _PROGRESS_EPSILON
            )
            self._data["progress"][nkey] = entry
        if changed and persist:
            self.save(force=True)
        return dict(entry)

    def clear_progress(self, novel_id: int | str | None = None) -> int:
        """清进度。不给 id 就全清。返回清掉了多少条。"""
        with self._lock:
            if novel_id is None:
                count = len(self._data["progress"])
                self._data["progress"] = {}
            else:
                key = _clean_text(novel_id)
                count = 1 if self._data["progress"].pop(key, None) else 0
        if count:
            self.save(force=True)
        return count

    # ---------------------------------------------------------- 下载记录
    def downloads(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._data["downloads"].values()
                    if isinstance(item, dict)]

    def download(self, novel_id: int | str) -> dict[str, Any] | None:
        key = _clean_text(novel_id)
        if not key:
            return None
        with self._lock:
            item = self._data["downloads"].get(key)
            return dict(item) if isinstance(item, dict) else None

    def record_download(self, novel_id: int | str, path: str,
                        *, chapters: int = 0,
                        meta: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """记一本书下载到哪儿了。"""
        key = _clean_text(novel_id)
        if not key or key == "None":
            return None
        entry: dict[str, Any] = {
            "novel_id": key,
            "title": "",
            "author": "",
            "path": str(path or ""),
            "chapters": int(chapters or 0),
            "updated": time.time(),
        }
        for field in ("title", "author"):
            if meta and field in meta:
                entry[field] = meta[field]
        with self._lock:
            self._data["downloads"][key] = entry
            if len(self._data["downloads"]) > MAX_DOWNLOADS:
                # 多了就按时间砍掉最旧的。
                ordered = sorted(self._data["downloads"].items(),
                                 key=lambda pair: _float(pair[1].get("updated")),
                                 reverse=True)[:MAX_DOWNLOADS]
                self._data["downloads"] = dict(ordered)
        self.save(force=True)
        return dict(entry)

    def remove_download(self, novel_id: int | str) -> bool:
        key = _clean_text(novel_id)
        with self._lock:
            removed = self._data["downloads"].pop(key, None) is not None
        if removed:
            self.save(force=True)
        return removed

    # ---------------------------------------------------------- 备份用
    def exportable_state(self) -> dict[str, Any]:
        """给 ncmbk 用的那一份。进度和下载记录导出成列表。"""
        with self._lock:
            return {
                "favorites": [dict(item) for item in self._data["favorites"]],
                "history": [dict(item) for item in self._data["history"]],
                "progress": [dict(item) for item in self._data["progress"].values()
                             if isinstance(item, dict)],
                "downloads": [dict(item) for item in self._data["downloads"].values()
                              if isinstance(item, dict)],
            }

    def merge_favorites(self, entries: list[dict[str, Any]] | None) -> int:
        """从备份里合收藏。已有的跳过，不覆盖。"""
        added = 0
        with self._lock:
            have = {_clean_text(item.get("novel_id"))
                    for item in self._data["favorites"]}
            for raw in entries or []:
                if not isinstance(raw, dict):
                    continue
                key = _clean_text(raw.get("novel_id"))
                if not key or key in have:
                    continue
                have.add(key)
                entry = dict(raw)
                entry["novel_id"] = key
                self._data["favorites"].append(entry)
                added += 1
            self._data["favorites"] = sorted(
                self._data["favorites"],
                key=lambda item: _float(item.get("added")),
                reverse=True,
            )[:MAX_FAVORITES]
        if added:
            self.save(force=True)
        return added

    def merge_history(self, entries: list[dict[str, Any]] | None) -> int:
        """从备份里合阅读历史。同一本书保留时间更近的那一条。"""
        added = 0
        with self._lock:
            by_novel = {_clean_text(item.get("novel_id")): item
                        for item in self._data["history"]}
            for raw in entries or []:
                if not isinstance(raw, dict):
                    continue
                key = _clean_text(raw.get("novel_id"))
                if not key:
                    continue
                if key in by_novel:
                    old = by_novel[key]
                    if _float(raw.get("read_at")) > _float(old.get("read_at")):
                        by_novel[key] = dict(raw, novel_id=key)
                        added += 1
                    continue
                by_novel[key] = dict(raw, novel_id=key)
                added += 1
            self._data["history"] = sorted(
                by_novel.values(),
                key=lambda item: _float(item.get("read_at")),
                reverse=True,
            )[:MAX_HISTORY]
        if added:
            self.save(force=True)
        return added

    def merge_progress(self, entries: list[dict[str, Any]] | None) -> int:
        """从备份里合进度。同一本书保留时间更近的那一条。"""
        added = 0
        with self._lock:
            for raw in entries or []:
                if not isinstance(raw, dict):
                    continue
                key = _clean_text(raw.get("novel_id"))
                if not key or not _clean_text(raw.get("chapter_id")):
                    continue
                old = self._data["progress"].get(key)
                if isinstance(old, dict) and _float(raw.get("updated")) <= _float(
                        old.get("updated")):
                    continue
                self._data["progress"][key] = dict(raw, novel_id=key)
                added += 1
        if added:
            self.save(force=True)
        return added

    def merge_downloads(self, entries: list[dict[str, Any]] | None) -> int:
        """从备份里合下载记录。同一本书保留时间更近的那一条。"""
        added = 0
        with self._lock:
            for raw in entries or []:
                if not isinstance(raw, dict):
                    continue
                key = _clean_text(raw.get("novel_id"))
                if not key:
                    continue
                old = self._data["downloads"].get(key)
                if isinstance(old, dict) and _float(raw.get("updated")) <= _float(
                        old.get("updated")):
                    continue
                self._data["downloads"][key] = dict(raw, novel_id=key)
                added += 1
        if added:
            self.save(force=True)
        return added
