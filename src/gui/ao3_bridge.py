"""AO3 的界面桥：搜索、作品、章节正文、本地收藏、镜像清单。

AO3 不登录：没有账号收藏，收藏只写本机的 ``ao3.json``（:class:`Ao3Store`）。
镜像清单来自设置（``settings.ao3.mirrors``），为空时用 :mod:`src.core.ao3`
里的默认清单（官方站 + 官方备用域 + 三个第三方镜像）。
"""
from __future__ import annotations

import logging
from typing import Any

from src.core.ao3 import DEFAULT_MIRRORS, Ao3Client
from src.core.ao3_store import Ao3Store

log = logging.getLogger(__name__)

__all__ = ["Ao3Bridge", "clean_mirrors", "MAX_MIRRORS"]

MAX_MIRRORS = 20


def clean_mirrors(values: Any) -> list[str]:
    """把用户填的镜像地址收成一份干净的清单（去重、补协议、限长）。"""
    if isinstance(values, str):
        raw = values.replace("\r", "\n").split("\n")
    elif isinstance(values, list | tuple | set):
        raw = list(values)
    else:
        raw = []
    out: list[str] = []
    for item in raw:
        text = str(item or "").strip().strip('"').strip("'").rstrip("/")
        if not text:
            continue
        if "://" not in text:
            text = "https://" + text
        if not text.startswith(("http://", "https://")):
            continue
        if len(text) > 200 or any(ch in text for ch in " \t"):
            continue
        if text not in out:
            out.append(text)
        if len(out) >= MAX_MIRRORS:
            break
    return out


class Ao3Bridge:
    """把 Ao3Client / Ao3Store 整理成前端用的 JSON 结构。"""

    def __init__(self, client: Ao3Client | None = None,
                 store: Ao3Store | None = None,
                 mirrors: list[str] | None = None) -> None:
        self.store = store or Ao3Store()
        initial = clean_mirrors(mirrors) if mirrors else []
        self.client = client or Ao3Client(mirrors=initial or None)

    # ---------------------------------------------------------------- 搜索
    def search(self, keyword: str, page: int = 1, fandom: str = "",
               sort: str = "") -> dict[str, Any]:
        result = self.client.search(str(keyword or "").strip(), page=page,
                                    fandom=str(fandom or "").strip(),
                                    sort=str(sort or "").strip())
        self._mark_favorites(result)
        return result

    def browse(self, fandom: str, page: int = 1, sort: str = "") -> dict[str, Any]:
        """不搜索，直接看某个分区下的作品（默认最新更新）。"""
        tag = str(fandom or "").strip()
        if not tag:
            return {"success": False, "results": [], "has_more": False,
                    "error": "分区不能为空", "mirror": ""}
        result = self.client.browse(tag, page=page, sort=str(sort or "updated"))
        self._mark_favorites(result)
        return result

    def _mark_favorites(self, result: dict[str, Any]) -> None:
        for item in result.get("results") or []:
            if isinstance(item, dict) and item.get("id"):
                item["favorite"] = self.store.is_favorite(item["id"])

    def work(self, work_id: str) -> dict[str, Any]:
        result = self.client.work(str(work_id or "").strip())
        if result.get("success"):
            result["favorite"] = self.store.is_favorite(result.get("id") or work_id)
        return result

    def chapter(self, work_id: str, chapter_id: str = "") -> dict[str, Any]:
        return self.client.chapter(str(work_id or "").strip(),
                                   str(chapter_id or "").strip() or None)

    # ---------------------------------------------------------------- 收藏
    def favorites(self) -> dict[str, Any]:
        items = self.store.favorites()
        return {"success": True, "items": items, "count": len(items)}

    def fandoms(self) -> dict[str, Any]:
        items = self.store.fandoms()
        return {"success": True, "items": items, "count": len(items)}

    def set_fandom_favorite(self, fandom: str, favorite: bool = True) -> dict[str, Any]:
        name = str(fandom or "").strip()
        if not name:
            return {"success": False, "error": "缺少分区名称",
                    "favorite": False, "count": len(self.store.fandoms())}
        ok = self.store.set_favorite_fandom(name, bool(favorite))
        if not ok:
            return {"success": False, "error": "分区收藏保存失败",
                    "favorite": self.store.is_favorite_fandom(name),
                    "count": len(self.store.fandoms())}
        return {
            "success": True,
            "favorite": self.store.is_favorite_fandom(name),
            "count": len(self.store.fandoms()),
        }

    def set_favorite(self, work_id: str, favorite: bool = True,
                     meta: dict[str, Any] | None = None) -> dict[str, Any]:
        wid = str(work_id or "").strip()
        if not wid.isdigit():
            return {"success": False, "error": "缺少作品编号"}
        ok = self.store.set_favorite(wid, bool(favorite), meta=meta)
        if not ok:
            return {"success": False, "error": "收藏保存失败",
                    "favorite": self.store.is_favorite(wid)}
        return {
            "success": True,
            "favorite": self.store.is_favorite(wid),
            "count": len(self.store.favorites()),
        }

    def export_json(self) -> dict[str, Any]:
        """收藏导出成一份独立 JSON 的内容（写文件由 GuiBridge 做）。"""
        return {
            "success": True,
            "data": {
                "format": "skycmedia-ao3-favorites",
                "version": 1,
                "favorites": self.store.favorites(),
                "fandoms": self.store.fandoms(),
            },
            "filename": "SkycMedia-ao3-favorites.json",
        }

    def import_json(self, payload: Any) -> dict[str, Any]:
        if isinstance(payload, dict):
            rows = payload.get("favorites")
            if rows is None and payload.get("format") in (
                    None, "skycmedia-ao3-favorites"):
                rows = payload.get("items")
            if not isinstance(rows, list):
                return {"success": False, "error": "文件里没有 AO3 收藏列表",
                        "added": 0, "count": len(self.store.favorites())}
            added = self.store.merge_favorites(rows)
            fandom_rows = payload.get("fandoms")
            fandom_added = self.store.merge_fandoms(
                fandom_rows if isinstance(fandom_rows, list) else [])
            return {"success": True, "added": added,
                    "fandoms_added": fandom_added,
                    "count": len(self.store.favorites())}
        return {"success": False, "error": "文件格式不正确", "added": 0,
                "count": len(self.store.favorites())}

    # ---------------------------------------------------------------- 镜像
    def mirrors(self) -> dict[str, Any]:
        return {
            "success": True,
            "mirrors": list(self.client.mirrors),
            "defaults": list(DEFAULT_MIRRORS),
        }

    def set_mirrors(self, mirrors: Any) -> dict[str, Any]:
        """设成用户给的清单；清空表示回到默认清单。返回实际生效的列表。"""
        wanted = clean_mirrors(mirrors)
        self.client.mirrors = wanted or list(DEFAULT_MIRRORS)
        return {
            "success": True,
            "mirrors": list(self.client.mirrors),
            "custom": bool(wanted),
            "defaults": list(DEFAULT_MIRRORS),
        }
