"""YouTube 本地收藏（``youtube.json``）。

YouTube 不登录：没有账号、没有云端收藏、没有点赞/评论/订阅。用户点的收藏
只写本机这份 JSON；备份的时候一起进 ``.ncmbk`` 的 ``youtube`` 一节。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

__all__ = ["YouTubeStore", "MAX_FAVORITES"]

log = logging.getLogger(__name__)

MAX_FAVORITES = 1000


def _text(value: Any, limit: int = 0) -> str:
    text = str(value or "").strip()
    return text[:limit] if limit else text


def _int(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


class YouTubeStore:
    """本地 YouTube 收藏。"""

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self._lock = threading.RLock()
        self._path = Path(path) if path else self.default_path()
        self._favorites: list[dict[str, Any]] = []
        self._load()

    @staticmethod
    def default_path() -> Path:
        """Next to the settings file, so the app's own config directory holds it."""
        try:
            from src.config.settings import get_settings
            return get_settings().config_path.with_name("youtube.json")
        except Exception:  # noqa: BLE001 - fall back to the plain config dir
            base = Path.home() / "Library" / "Application Support" / "NeteaseMusicDownloader"
            if not base.exists():
                base = Path.home() / ".config" / "NeteaseMusicDownloader"
            return base / "youtube.json"

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> None:
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            log.warning("读 YouTube 本地数据失败 %s: %s", self._path, exc)
            return
        try:
            data = json.loads(raw)
        except (ValueError, TypeError) as exc:
            log.warning("YouTube 本地数据不是合法 JSON %s: %s", self._path, exc)
            return
        rows = data.get("favorites") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return
        clean: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows:
            item = self._normalize(row)
            if item and item["id"] not in seen:
                seen.add(item["id"])
                clean.append(item)
        self._favorites = clean[:MAX_FAVORITES]

    def save(self) -> None:
        with self._lock:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                payload = json.dumps({
                    "favorites": self._favorites,
                }, ensure_ascii=False, indent=2)
                tmp = self._path.with_suffix(self._path.suffix + ".tmp")
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, self._path)
            except OSError as exc:
                log.warning("写 YouTube 本地数据失败 %s: %s", self._path, exc)

    @staticmethod
    def _normalize(row: Any) -> dict[str, Any] | None:
        if not isinstance(row, dict):
            return None
        video_id = _text(row.get("id") or row.get("video_id"))
        if not video_id:
            return None
        return {
            "id": video_id,
            "title": _text(row.get("title"), 200),
            "author": _text(row.get("author"), 120),
            "duration": max(0, _int(row.get("duration"))),
            "thumbnail": _text(row.get("thumbnail")),
            "description": _text(row.get("description"), 2000),
            "added": row.get("added") if isinstance(row.get("added"), int | float) else time.time(),
        }

    def favorites(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._favorites]

    def is_favorite(self, video_id: str) -> bool:
        key = _text(video_id)
        if not key:
            return False
        with self._lock:
            return any(item.get("id") == key for item in self._favorites)

    def set_favorite(self, video_id: str, favorite: bool,
                     meta: dict[str, Any] | None = None) -> bool:
        key = _text(video_id)
        if not key:
            return False
        with self._lock:
            index = next((i for i, item in enumerate(self._favorites)
                          if item.get("id") == key), -1)
            if not favorite:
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
                    # 满了就不再加：让用户先删，不悄悄丢掉最老的。
                    return False
                self._favorites.insert(0, item)
            self.save()
            return True

    # ------------------------------------------------------------- backup
    def exportable_state(self) -> dict[str, Any]:
        return {"favorites": self.favorites()}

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
