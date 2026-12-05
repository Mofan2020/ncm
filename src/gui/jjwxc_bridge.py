"""晋江桥接层：把 src.core.jjwxc 的能力暴露给前端。"""
from __future__ import annotations

from typing import Any

from src.core import jjwxc
from src.core.jjwxc_download import JjwxcDownloadQueue
from src.core.jjwxc_store import JjwxcStore

__all__ = ["JjwxcBridge"]


class JjwxcBridge:
    """给 GuiBridge 用的薄封装。"""

    def __init__(self, store: JjwxcStore | None = None) -> None:
        self.store = store or JjwxcStore()
        self.client = jjwxc.JjwxcClient()
        # 下载队列：一本书就是几十上百个章节请求，串着下，界面上看得见
        # 「下到第几章」，也能中途停掉。
        self.download_queue = JjwxcDownloadQueue(self.client)
        self.download_queue.set_finish_callback(self._on_download_finished)

    def _on_download_finished(self, task: dict[str, Any]) -> None:
        """一本书下完了：把下载记录写进本地库。"""
        self.store.record_download(
            str(task.get("novel_id") or ""),
            str(task.get("path") or ""),
            chapters=int(task.get("chapters") or 0),
            meta={"title": str(task.get("title") or ""),
                  "author": str(task.get("author") or "")})

    # ---------------------------------------------------------- 搜索
    def search(self, keyword: str, page: int = 1,
               filters: dict[str, Any] | None = None) -> dict[str, Any]:
        """搜索小说。

        filters 里是 ``fw`` / ``yc`` / ``xx`` / ``mainview`` / ``sd`` /
        ``lx`` / ``isfinish`` / ``sortType`` / ``bq``（标签 id）。
        """
        if not keyword or not keyword.strip():
            return {"results": [], "page": page, "total_pages": 0,
                    "has_more": False, "keyword": keyword, "filters": {}}
        return jjwxc.search_novels(keyword.strip(), page=page,
                                   filters=filters or {})

    def filters(self) -> dict[str, Any]:
        """筛选条件的选项表。界面上的下拉框从这里生成。

        每一项都带一个 ``key``（翻译键），英文界面用它显示英文的选项名；
        没有对应翻译时界面上退回 ``label``（中文）。
        """
        return {
            key: {
                "label": spec["label"],
                "label_key": f"jjwxc.filter_label.{key}",
                "default": spec["default"],
                "options": [
                    {
                        "value": value,
                        "label": label,
                        "key": f"jjwxc.filter.{key}.{value}",
                    }
                    for value, label in spec["options"]
                ],
            }
            for key, spec in jjwxc.SEARCH_FILTERS.items()
        }

    def tags(self) -> dict[str, Any]:
        """标签清单（``bq`` 筛选用）。"""
        return {"tags": jjwxc.get_tags()}

    # ---------------------------------------------------------- 书籍详情
    def detail(self, novel_id: int | str) -> dict[str, Any]:
        """书籍详情（含章节列表，VIP 章节带 is_vip 标记）。"""
        return jjwxc.get_novel_detail(novel_id)

    # ---------------------------------------------------------- 章节列表
    def chapters(self, novel_id: int | str) -> list[dict[str, Any]]:
        """只拿章节列表（走缓存）。"""
        return jjwxc.get_chapter_list(novel_id)

    # ---------------------------------------------------------- 章节正文
    def chapter(self, novel_id: int | str, chapter_id: int | str) -> dict[str, Any]:
        """章节正文。VIP 章节返回 is_vip=True、正文为空。"""
        return jjwxc.get_chapter_content(novel_id, chapter_id)

    # ---------------------------------------------------------- 封面
    def cover(self, novel_id: int | str) -> str:
        return jjwxc.get_cover_url(novel_id)

    # ---------------------------------------------------------- 收藏
    def favorite_list(self) -> list[dict[str, Any]]:
        return self.store.favorites()

    def is_favorite(self, novel_id: int | str) -> bool:
        return self.store.is_favorite(novel_id)

    def set_favorite(self, novel_id: int | str, favorite: bool,
                     meta: dict[str, Any] | None = None) -> bool:
        return self.store.set_favorite(novel_id, favorite, meta)

    # ---------------------------------------------------------- 阅读历史
    def history_list(self) -> list[dict[str, Any]]:
        return self.store.history()

    def record_reading(self, novel_id: int | str, chapter_id: int | str,
                       meta: dict[str, Any] | None = None) -> bool:
        return self.store.record_reading(novel_id, chapter_id, meta)

    def clear_history(self) -> int:
        return self.store.clear_history()

    # ---------------------------------------------------------- 阅读进度
    def progress(self, novel_id: int | str) -> dict[str, Any] | None:
        return self.store.progress(novel_id)

    def all_progress(self) -> list[dict[str, Any]]:
        return self.store.all_progress()

    def set_progress(self, novel_id: int | str, chapter_id: int | str,
                     *, percent: float = 0.0,
                     meta: dict[str, Any] | None = None,
                     persist: bool = True) -> dict[str, Any] | None:
        return self.store.set_progress(novel_id, chapter_id,
                                       percent=percent, meta=meta, persist=persist)

    # ---------------------------------------------------------- 下载记录
    def downloads(self) -> list[dict[str, Any]]:
        return self.store.downloads()

    def record_download(self, novel_id: int | str, path: str,
                        *, chapters: int = 0,
                        meta: dict[str, Any] | None = None) -> dict[str, Any] | None:
        return self.store.record_download(novel_id, path, chapters=chapters, meta=meta)

    def remove_download(self, novel_id: int | str) -> bool:
        return self.store.remove_download(novel_id)

    # ---------------------------------------------------------- 导出状态（备份用）
    def exportable_state(self) -> dict[str, Any]:
        return self.store.exportable_state()
