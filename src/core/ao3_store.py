"""AO3 本地收藏（``ao3.json``）。

AO3 不登录：没有账号收藏，用户点的收藏只写本机这份 JSON，位置跟
``settings.yaml`` 同一个配置目录，备份时通过 ``exportable_state()`` 一起带走。
写法照 ``YouTubeStore``：原子替换、去重、上限 1000 条、满了不悄悄丢最老的。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

__all__ = ["Ao3Store", "MAX_FAVORITES"]

log = logging.getLogger(__name__)

MAX_FAVORITES = 1000
MAX_FANDOMS = 200


def _text(value: Any, limit: int = 0) -> str:
    text = str(value or "").strip()
    return text[:limit] if limit else text


def _int(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _work_id(value: Any) -> str:
    """AO3 作品 ID 是纯数字；空、None、乱写的都拒掉。"""
    text = str(value).strip() if value is not None else ""
    return text if text.isdigit() else ""


def _text_list(value: Any, limit: int = 60) -> list[str]:
    if isinstance(value, str):
        raw = value.split(",")
    elif isinstance(value, list | tuple | set):
        raw = list(value)
    else:
        raw = []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = _text(item, 160)
        if text and text not in seen:
            seen.add(text)
            out.append(text)
            if len(out) >= limit:
                break
    return out


def _chapters(value: Any) -> int | str:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    text = _text(value, 20)
    if text.isdigit():
        return int(text)
    return text


class Ao3Store:
    """本机 AO3 收藏。"""

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self._lock = threading.RLock()
        self._path = Path(path) if path else self.default_path()
        self._favorites: list[dict[str, Any]] = []
        self._fandoms: list[dict[str, Any]] = []
        self._load()

    @staticmethod
    def default_path() -> Path:
        """跟 settings.yaml 放同一个配置目录。"""
        try:
            from src.config.settings import get_settings
            return get_settings().config_path.with_name("ao3.json")
        except Exception:  # noqa: BLE001 - 退回默认配置目录
            base = Path.home() / "Library" / "Application Support" / "NeteaseMusicDownloader"
            if not base.exists():
                base = Path.home() / ".config" / "NeteaseMusicDownloader"
            return base / "ao3.json"

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> None:
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            log.warning("读 AO3 本地数据失败 %s: %s", self._path, exc)
            return
        try:
            data = json.loads(raw)
        except (ValueError, TypeError) as exc:
            log.warning("AO3 本地数据不是合法 JSON %s: %s", self._path, exc)
            return
        if not isinstance(data, dict):
            return
        rows = data.get("favorites")
        if isinstance(rows, list):
            clean: list[dict[str, Any]] = []
            seen: set[str] = set()
            for row in rows:
                item = self._normalize(row)
                if item and item["id"] not in seen:
                    seen.add(item["id"])
                    clean.append(item)
            self._favorites = clean[:MAX_FAVORITES]
        fandom_rows = data.get("fandoms")
        if isinstance(fandom_rows, list):
            clean_fandoms: list[dict[str, Any]] = []
            seen_names: set[str] = set()
            for row in fandom_rows:
                item = self._normalize_fandom(row)
                if item and item["name"].casefold() not in seen_names:
                    seen_names.add(item["name"].casefold())
                    clean_fandoms.append(item)
            self._fandoms = clean_fandoms[:MAX_FANDOMS]

    def save(self) -> None:
        with self._lock:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                payload = json.dumps({
                    "favorites": self._favorites,
                    "fandoms": self._fandoms,
                }, ensure_ascii=False, indent=2)
                tmp = self._path.with_suffix(self._path.suffix + ".tmp")
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, self._path)
            except OSError as exc:
                log.warning("写 AO3 本地数据失败 %s: %s", self._path, exc)

    @staticmethod
    def _normalize(row: Any) -> dict[str, Any] | None:
        if not isinstance(row, dict):
            return None
        work_id = _work_id(row.get("id") if row.get("id") is not None else row.get("work_id"))
        if not work_id:
            return None
        added = row.get("added")
        return {
            "id": work_id,
            "title": _text(row.get("title"), 300),
            "author": _text(row.get("author"), 200),
            "fandoms": _text_list(row.get("fandoms"), 30),
            "tags": _text_list(row.get("tags"), 80),
            "rating": _text(row.get("rating"), 80),
            "warnings": _text_list(row.get("warnings"), 20),
            "summary": _text(row.get("summary"), 4000),
            "language": _text(row.get("language"), 60),
            "words": max(0, _int(row.get("words"))),
            "chapters": _chapters(
                row.get("chapters") if row.get("chapters") is not None
                else row.get("chapters_total")
            ),
            "kudos": max(0, _int(row.get("kudos"))),
            "hits": max(0, _int(row.get("hits"))),
            "bookmarks": max(0, _int(row.get("bookmarks"))),
            "updated": _text(row.get("updated"), 60),
            "added": added if isinstance(added, int | float) and not isinstance(added, bool)
            else time.time(),
        }

    def favorites(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._favorites]

    def is_favorite(self, work_id: Any) -> bool:
        key = _work_id(work_id)
        if not key:
            return False
        with self._lock:
            return any(item.get("id") == key for item in self._favorites)

    def set_favorite(self, work_id: Any, flag: bool,
                     meta: dict[str, Any] | None = None) -> bool:
        key = _work_id(work_id)
        if not key:
            return False
        with self._lock:
            index = next((i for i, item in enumerate(self._favorites)
                          if item.get("id") == key), -1)
            if not flag:
                if index >= 0:
                    self._favorites.pop(index)
                    self.save()
                return not self.is_favorite(key)
            source = dict(meta or {})
            source["id"] = key
            item = self._normalize(source)
            if item is None:
                return False
            if index >= 0:
                item["added"] = self._favorites[index].get("added", item["added"])
                self._favorites[index] = item
            else:
                if len(self._favorites) >= MAX_FAVORITES:
                    # 满了就不再加：让用户先删，不悄悄丢最老的。
                    return False
                self._favorites.insert(0, item)
            self.save()
            return True

    # ------------------------------------------------------- 分区（fandom）收藏
    @staticmethod
    def _normalize_fandom(row: Any) -> dict[str, Any] | None:
        if isinstance(row, str):
            name = _text(row, 300)
            added = time.time()
        elif isinstance(row, dict):
            name = _text(row.get("name"), 300)
            raw_added = row.get("added")
            added = raw_added if isinstance(raw_added, int | float) and not isinstance(raw_added, bool) else time.time()
        else:
            return None
        if not name:
            return None
        return {"name": name, "added": added}

    def fandoms(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._fandoms]

    def is_favorite_fandom(self, fandom: Any) -> bool:
        name = _text(fandom, 300).casefold()
        if not name:
            return False
        with self._lock:
            return any(str(item.get("name") or "").casefold() == name for item in self._fandoms)

    def set_favorite_fandom(self, fandom: Any, flag: bool) -> bool:
        name = _text(fandom, 300)
        if not name:
            return False
        with self._lock:
            index = next((i for i, item in enumerate(self._fandoms)
                          if str(item.get("name") or "").casefold() == name.casefold()), -1)
            if not flag:
                if index >= 0:
                    self._fandoms.pop(index)
                    self.save()
                return not self.is_favorite_fandom(name)
            if index >= 0:
                return True
            if len(self._fandoms) >= MAX_FANDOMS:
                return False
            self._fandoms.insert(0, {"name": name, "added": time.time()})
            self.save()
            return True

    def merge_fandoms(self, entries: list[Any] | None) -> int:
        added = 0
        with self._lock:
            existing = {str(item.get("name") or "").casefold() for item in self._fandoms}
            for row in entries or []:
                item = self._normalize_fandom(row)
                if not item or item["name"].casefold() in existing:
                    continue
                if len(self._fandoms) >= MAX_FANDOMS:
                    break
                self._fandoms.append(item)
                existing.add(item["name"].casefold())
                added += 1
            if added:
                self.save()
        return added

    # ------------------------------------------------------------- backup
    def exportable_state(self) -> dict[str, Any]:
        return {"favorites": self.favorites(), "fandoms": self.fandoms()}

    def merge_favorites(self, entries: list[dict[str, Any]] | None) -> int:
        added = 0
        with self._lock:
            existing = {item.get("id") for item in self._favorites}
            for row in entries or []:
                item = self._normalize(row)
                if not item or item["id"] in existing:
                    continue
                if len(self._favorites) >= MAX_FAVORITES:
                    break
                self._favorites.append(item)
                existing.add(item["id"])
                added += 1
            if added:
                self.save()
        return added
