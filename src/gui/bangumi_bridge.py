"""Translation layer between the Bangumi client and the desktop frontend.

Same job as :mod:`src.gui.bilibili_bridge`: every method answers with
``{"success": True, ...}`` or ``{"success": False, "error_key": ...}`` so
:mod:`src.gui.bridge` never has to know how Bangumi works.

Two things are special about Bangumi here:

* **There is no account.**  Nothing in this module logs in, sends a cookie
  or writes to a server.  The favourites and the watch history live in
  :class:`src.core.bangumi_store.BangumiStore`, on this machine only.
* **Nothing is fetched eagerly.**  The subject list, the episode list and
  the mirrors are all asked for when the user opens them, never in advance.

The resource links are **not** crawled here.  They are rendered from the
templates the user configured in the settings, which is a pure string
operation -- no request leaves the machine for it.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from src.core.bangumi import (
    BANGUMI_UA,
    BangumiClient,
    render_resource_links,
)
from src.core.bangumi_download import BangumiDownloader, BangumiDownloadQueue
from src.core.bangumi_store import BangumiCache, BangumiStore

__all__ = ["BangumiBridge"]

log = logging.getLogger(__name__)

#: 标题归一化时抹掉的符号。只留下文字、数字和字母，用来比较两个名字像不像。
_TITLE_PUNCT = re.compile(r"[\s·・:：,，.。!！?？\-_—~～()（）\[\]【】《》<>“”\"'、/\\]+")


def _title_key(text: str) -> str:
    return _TITLE_PUNCT.sub("", str(text or "").lower())


def _pick_rule_hit(hits: list[Any], terms: list[str]) -> Any:
    """从搜索结果里挑最像的那一条：完全同名 > 包含 > 第一条。"""
    keys = [key for key in (_title_key(term) for term in terms) if key]
    best = hits[0]
    best_score = 9
    for hit in hits:
        name = _title_key(getattr(hit, "name", ""))
        score = 2
        if keys:
            if name and name in keys:
                score = 0
            elif any(name and key and (name in key or key in name) for key in keys):
                score = 1
        if score < best_score:
            best, best_score = hit, score
            if score == 0:
                break
    return best


def _chapter_number(title: str) -> int | None:
    """从「第 3 集」「03话」里取集数。取不到返回 None。"""
    match = re.search(r"第\s*(\d+)\s*[集话話期]", title)
    if match:
        return int(match.group(1))
    match = re.search(r"(?<!\d)(\d{1,4})(?!\d)", title)
    return int(match.group(1)) if match else None


def _pick_rule_chapter(chapters: list[Any], *, episode: str = "",
                       number: int = 0, index: int = 0) -> Any | None:
    """在剧集列表里找要播的那一集。

    多条线路时只用第一条线路（大多数站点第一条就是主线路），否则
    同一集会在列表里出现两次，按序号取就会取到另一条线路。
    """
    if not chapters:
        return None
    first_group = chapters[0].group
    group = [item for item in chapters if item.group == first_group]
    if not group:
        return chapters[0]

    label = str(episode or "").strip()
    if label:
        if label.isdigit() and not number:
            number = int(label)
        elif not label.isdigit():
            key = _title_key(label)
            for item in group:
                title_key = _title_key(item.title)
                if key and title_key and (key == title_key or key in title_key
                                          or title_key in key):
                    return item

    want = int(number or 0)
    if want > 0:
        for item in group:
            if _chapter_number(item.title) == want:
                return item
        if 1 <= want <= len(group):
            return group[want - 1]
        return None

    pos = int(index or 0)
    if 0 <= pos < len(group):
        return group[pos]
    return None


class BangumiBridge:
    """Everything the frontend may ask Bangumi for."""

    def __init__(
        self,
        client: BangumiClient | None = None,
        store: BangumiStore | None = None,
        cache: BangumiCache | None = None,
        bili_client: Any = None,
    ) -> None:
        self._client = client
        self._store = store
        self._cache = cache
        self._bili_client = bili_client
        self._danmaku: Any = None
        self._downloader: BangumiDownloader | None = None
        self._queue: BangumiDownloadQueue | None = None
        self._settings: Any = None
        #: webview 模块。播放页要用它跑 JS 才有真地址。
        self._webview_module: Any = None

    # ------------------------------------------------------------- wiring
    def set_settings(self, settings: Any) -> None:
        """Hand the settings over so the client can follow the config."""
        self._settings = settings
        self._sync_media_bangumi()

    def _sync_media_bangumi(self) -> None:
        """把番剧的证书校验和网络绕行开关推给媒体服务器。"""
        cfg = self._cfg()
        try:
            from src.core.mediaserver import get_media_server

            media = get_media_server()
            media.set_bangumi_ssl_verify(
                not bool(getattr(cfg, "skip_ssl_verify", False)))
            media.set_bangumi_network(
                ech_enabled=bool(getattr(cfg, "ech_enabled", False)),
                ech_curl=str(getattr(cfg, "ech_curl", "") or ""),
                doh_enabled=bool(getattr(cfg, "doh_enabled", False)),
                doh_url=str(getattr(cfg, "doh_url", "") or ""),
                sni_spoof=(str(getattr(cfg, "sni_spoof", "") or "")
                           if bool(getattr(cfg, "sni_spoof_enabled", False)) else ""),
            )
        except Exception:  # noqa: BLE001 - 服务器还没起也没关系
            pass

    def set_webview(self, webview_module: Any) -> None:
        """把 webview 模块交过来。

        有些站点的播放地址是页面的 JS 算出来的，纯 Python 拿不到；要在
        webview 里跑一遍那个页面才有。没有 webview 时播放地址就停在
        播放页那一层。
        """
        self._webview_module = webview_module

    def set_bilibili(self, client: Any) -> None:
        """Hand over the Bilibili client.

        番剧的弹幕在 B 站上，映射（番名 → 季 → 集）要用它的搜索和选集接口。
        """
        self._bili_client = client
        self._danmaku = None

    def reload(self) -> None:
        """Throw away the client and the downloader.

        The host, the request interval and the download directory all come
        from the settings, so after the user changes them the old objects
        would keep using the old values.
        """
        self._client = None
        self._downloader = None
        self._queue = None

    def _cfg(self) -> Any:
        if self._settings is not None:
            return getattr(self._settings, "bangumi", None)
        try:
            from src.config.settings import get_settings

            return getattr(get_settings(), "bangumi", None)
        except Exception:  # noqa: BLE001 - 没有设置就按默认来
            return None

    @property
    def store(self) -> BangumiStore:
        if self._store is None:
            self._store = BangumiStore()
        return self._store

    @property
    def cache(self) -> BangumiCache:
        if self._cache is None:
            self._cache = BangumiCache()
        return self._cache

    @property
    def client(self) -> BangumiClient:
        if self._client is None:
            cfg = self._cfg()
            host = str(getattr(cfg, "api_host", "") or "api.bangumi.lat")
            interval = float(getattr(cfg, "request_interval", 1.0) or 1.0)
            verify = not bool(getattr(cfg, "skip_ssl_verify", False))
            self._client = BangumiClient(
                f"https://{host}", min_interval=interval, verify=verify,
                ech_enabled=bool(getattr(cfg, "ech_enabled", False)),
                ech_curl=str(getattr(cfg, "ech_curl", "") or ""),
                doh_enabled=bool(getattr(cfg, "doh_enabled", False)),
                doh_url=str(getattr(cfg, "doh_url", "") or ""),
                sni_spoof_enabled=bool(getattr(cfg, "sni_spoof_enabled", False)),
                sni_spoof=str(getattr(cfg, "sni_spoof", "") or ""))
        return self._client

    @property
    def danmaku(self) -> Any:
        """弹幕那一头。没接 B 站客户端时是空的。"""
        if self._danmaku is None:
            if self._bili_client is None:
                return None
            from src.core.bangumi_danmaku import BangumiDanmaku

            self._danmaku = BangumiDanmaku(self._bili_client)
        return self._danmaku

    @property
    def downloader(self) -> BangumiDownloader:
        """下载器。目录跟着设置走，所以设置改了之后要重建。"""
        if self._downloader is None:
            cfg = self._cfg()
            directory = str(getattr(cfg, "download_dir", "") or "").strip()
            self._downloader = BangumiDownloader(directory or None)
        return self._downloader

    @property
    def queue(self) -> BangumiDownloadQueue:
        """下载队列。跟着下载器走——换了目录，队列也换。"""
        if self._queue is None:
            self._queue = BangumiDownloadQueue(self.downloader)
        return self._queue

    def _resource_sites(self) -> list[dict[str, Any]]:
        cfg = self._cfg()
        sites = getattr(cfg, "resource_sites", None)
        if isinstance(sites, list) and sites:
            return sites
        from src.core.bangumi import DEFAULT_RESOURCE_SITES

        return list(DEFAULT_RESOURCE_SITES)

    # -------------------------------------------------------------- 搜索
    def search(self, keyword: str, *, limit: int = 20,
               subject_type: int = 2) -> dict[str, Any]:
        """搜条目。结果缓存 10 分钟。"""
        keyword = str(keyword or "").strip()
        if not keyword:
            return {"success": True, "items": [], "keyword": keyword}
        key = f"{keyword}|{int(subject_type)}|{int(limit)}"

        def produce() -> list[dict[str, Any]]:
            return self.client.search(keyword, subject_type=subject_type,
                                      limit=limit)

        items = self.cache.remember("search", key, produce) or []
        return {"success": True, "keyword": keyword, "items": items}

    # -------------------------------------------------------------- 详情
    def subject(self, subject_id: int | str, *,
                refresh: bool = False) -> dict[str, Any]:
        """条目详情。缓存 1 小时，``refresh=True`` 绕过缓存。"""
        sid = str(subject_id or "").strip()
        if not sid:
            return {"success": False, "error_key": "bangumi.error.no_subject"}
        if refresh:
            self.cache.discard("subject", sid)

        def produce() -> dict[str, Any] | None:
            return self.client.subject(sid)

        data = self.cache.remember("subject", sid, produce)
        if not data:
            return {"success": False, "error_key": "bangumi.error.not_found"}
        data = dict(data)
        data["favorite"] = self.store.is_favorite(sid)
        data["history"] = self.store.history_for(sid)
        return {"success": True, "subject": data}

    # -------------------------------------------------------------- 选集
    def episodes(self, subject_id: int | str, *,
                 episode_type: int | None = None,
                 refresh: bool = False) -> dict[str, Any]:
        """章节列表。缓存 1 小时。

        ``episode_type``：0=正片，1=片头，2=片尾，3=OVA，4=特别篇。
        """
        sid = str(subject_id or "").strip()
        if not sid:
            return {"success": False, "error_key": "bangumi.error.no_subject"}
        tkey = "all" if episode_type is None else str(int(episode_type))
        ckey = f"{sid}|{tkey}"
        if refresh:
            self.cache.discard("episodes", ckey)

        def produce() -> list[dict[str, Any]]:
            return self.client.episodes(sid, episode_type=episode_type)

        items = self.cache.remember("episodes", ckey, produce) or []
        history = self.store.history_for(sid)
        return {
            "success": True,
            "subject_id": sid,
            "episodes": items,
            "history": history,
        }

    # ------------------------------------------------------ 资源站链接
    def resource_links(self, subject_id: int | str, *,
                       episode_id: int | str | None = None) -> dict[str, Any]:
        """按用户配的模板生成下载链接。

        这一步**不请求任何站点**——只是把 ``{keyword}`` 之类的占位符填上。
        真正的抓取是下载那一步的事。
        """
        sid = str(subject_id or "").strip()
        if not sid:
            return {"success": False, "error_key": "bangumi.error.no_subject"}

        def produce() -> dict[str, Any] | None:
            return self.client.subject(sid)

        subject = self.cache.remember("subject", sid, produce) or {}
        episode: dict[str, Any] = {}
        if episode_id not in (None, ""):
            eps = self.cache.remember(
                "episodes", f"{sid}|all",
                lambda: self.client.episodes(sid)) or []
            for item in eps:
                if str(item.get("id")) == str(episode_id):
                    episode = item
                    break

        links = render_resource_links(
            self._resource_sites(), subject=subject, episode=episode)
        return {
            "success": True,
            "subject_id": sid,
            "links": links,
            "episode": episode,
        }

    # ------------------------------------------------------ 本地收藏
    def favorites(self) -> dict[str, Any]:
        """本地收藏。"""
        items = self.store.favorites()
        return {"success": True, "items": items, "count": len(items)}

    def set_favorite(self, subject_id: int | str, favorite: bool,
                     meta: dict[str, Any] | None = None) -> dict[str, Any]:
        """收藏 / 取消收藏。**只写本地。**"""
        sid = str(subject_id or "").strip()
        if not sid:
            return {"success": False, "error_key": "bangumi.error.no_subject"}
        if favorite and not meta:
            # 收藏时顺手记下名字和封面，列表里就不用再查一次。
            cached = self.cache.get("subject", sid)
            if isinstance(cached, dict):
                meta = {
                    "name": cached.get("name") or "",
                    "name_cn": cached.get("name_cn") or "",
                    "cover": (cached.get("images") or {}).get("common") or "",
                    "total_episodes": cached.get("total_episodes"),
                }
        state = self.store.set_favorite(sid, bool(favorite), meta)
        return {"success": True, "subject_id": sid, "favorite": state}

    def toggle_favorite(self, subject_id: int | str,
                        meta: dict[str, Any] | None = None) -> dict[str, Any]:
        sid = str(subject_id or "").strip()
        if not sid:
            return {"success": False, "error_key": "bangumi.error.no_subject"}
        return self.set_favorite(sid, not self.store.is_favorite(sid), meta)

    # ------------------------------------------------------ 本地观看历史
    def history(self) -> dict[str, Any]:
        """本地观看历史。"""
        items = self.store.history()
        return {"success": True, "items": items, "count": len(items)}

    def record_history(self, subject_id: int | str, episode_id: int | str,
                       meta: dict[str, Any] | None = None) -> dict[str, Any]:
        """记一条观看历史。**只写本地。**"""
        sid = str(subject_id or "").strip()
        eid = str(episode_id or "").strip()
        if not sid or not eid:
            return {"success": False, "error_key": "bangumi.error.no_subject"}
        if not meta:
            eps = self.cache.remember(
                "episodes", f"{sid}|all",
                lambda: self.client.episodes(sid)) or []
            subject = self.cache.remember(
                "subject", sid, lambda: self.client.subject(sid)) or {}
            for item in eps:
                if str(item.get("id")) == eid:
                    meta = {
                        "ep": item.get("ep") or item.get("sort") or 0,
                        "name": item.get("name") or "",
                        "name_cn": item.get("name_cn") or "",
                        "cover": (subject.get("images") or {}).get("common") or "",
                    }
                    break
        ok = self.store.record_episode(sid, eid, meta)
        return {"success": ok, "subject_id": sid, "episode_id": eid}

    def clear_history(self) -> dict[str, Any]:
        """清空观看历史。收藏不动。"""
        count = self.store.clear_history()
        return {"success": True, "removed": count}

    # ------------------------------------------------------------ 镜像
    def mirrors(self, *, refresh: bool = False) -> dict[str, Any]:
        """镜像清单。

        顺序即默认顺序，第一个就是当前用的。用户可以自己加、可以调顺序。
        """
        cfg = self._cfg()
        configured = getattr(cfg, "mirrors", None)
        if isinstance(configured, list) and configured:
            if not refresh:
                return {"success": True, "mirrors": configured,
                        "source": "settings"}

        key = "all"
        if refresh:
            self.cache.discard("mirrors", key)

        def produce() -> list[dict[str, Any]]:
            fetched = BangumiClient.fetch_mirrors(
                verify=not bool(getattr(cfg, "skip_ssl_verify", False)),
                ech_enabled=bool(getattr(cfg, "ech_enabled", False)),
                ech_curl=str(getattr(cfg, "ech_curl", "") or ""))
            return fetched or BangumiClient.built_in_mirrors()

        mirrors = self.cache.remember("mirrors", key, produce) or []
        return {"success": True, "mirrors": mirrors, "source": "remote"}

    def built_in_mirrors(self) -> dict[str, Any]:
        """内置镜像清单。"""
        return {"success": True, "mirrors": BangumiClient.built_in_mirrors()}

    def current_host(self) -> dict[str, Any]:
        """当前用的 API 主机。"""
        cfg = self._cfg()
        return {
            "success": True,
            "api_host": str(getattr(cfg, "api_host", "") or "api.bangumi.lat"),
            "web_host": str(getattr(cfg, "web_host", "") or "bangumi.lat"),
            "user_agent": BANGUMI_UA,
        }

    # -------------------------------------------------------------- 下载
    def download_dir(self) -> dict[str, Any]:
        """下载落在哪儿。"""
        return {"success": True, "path": str(self.downloader.download_dir)}

    def download_url(self, url: str, filename: str = "") -> dict[str, Any]:
        """把一个资源链接存成文件。

        链接来自用户配的资源站模板——那些站点给出直链的时候，这个就能把
        文件拉下来。给的是网页链接的话，存下来的会是那页 HTML。
        """
        result = self.downloader.save_url(url, filename)
        if result.get("success"):
            return {"success": True, "path": result.get("path"),
                    "size": result.get("size", 0), "url": url}
        return {"success": False, "url": url, "reason": result.get("error", ""),
                "error_key": "bangumi.error.download_failed"}

    def cancel_download(self) -> dict[str, Any]:
        """取消正在下的那个。"""
        self.downloader.cancel()
        return {"success": True}

    def export_subject_text(self, subject_id: int | str,
                            filename: str = "") -> dict[str, Any]:
        """把条目资料和章节表导出成 txt。离线可用，不发请求以外的事。"""
        sid = str(subject_id or "").strip()
        if not sid:
            return {"success": False, "error_key": "bangumi.error.no_subject"}

        def produce() -> dict[str, Any] | None:
            return self.client.subject(sid)

        subject = self.cache.remember("subject", sid, produce) or {}
        if not subject:
            return {"success": False, "error_key": "bangumi.error.not_found"}
        episodes = self.cache.remember(
            "episodes", f"{sid}|all", lambda: self.client.episodes(sid)) or []
        result = self.downloader.export_subject_text(
            subject, episodes, filename=filename)
        if result.get("success"):
            return {"success": True, "path": result.get("path"),
                    "size": result.get("size", 0)}
        return {"success": False, "reason": result.get("error", ""),
                "error_key": "bangumi.error.download_failed"}

    # ------------------------------------------------------------ 批量下载
    def enqueue_download(self, urls: list[dict[str, Any]],
                         *, start: bool = True) -> dict[str, Any]:
        """把一批资源链接放进下载队列。

        每个元素是 ``{"url": ..., "filename": ..., "label": ...}``，还可以带
        ``"danmaku"``（这一集的弹幕，下完跟着片子一起落盘）。
        队列一次只下一个——资源站是第三方站点，不能轰炸。
        """
        items = urls if isinstance(urls, list) else []
        added = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            danmaku = item.get("danmaku")
            result = self.queue.enqueue(
                str(item.get("url") or ""),
                str(item.get("filename") or ""),
                str(item.get("label") or ""),
                danmaku if isinstance(danmaku, list) else None)
            if result.get("success"):
                added += 1
        if start and added:
            self.queue.start()
        return {"success": True, "added": added, "skipped": len(items) - added}

    # -------------------------------------------------------------- 弹幕
    def episode_danmaku(self, title: str, episode: str = "",
                        index: int = 0) -> dict[str, Any]:
        """一集的弹幕。

        番剧的弹幕在 B 站上，所以这里按番名去 B 站找那一季，再按集数对上。
        找不到就是找不到——``success`` 为假，``message`` 说原因。
        """
        helper = self.danmaku
        if helper is None:
            return {"success": False, "items": [], "count": 0,
                    "message": "没有接上 B 站，取不了弹幕"}
        try:
            return helper.danmaku(title, episode, index)
        except Exception as exc:  # noqa: BLE001 - 网络错误一律降级
            log.warning("bangumi 弹幕失败: %s", exc)
            return {"success": False, "items": [], "count": 0, "message": str(exc)}

    def enqueue_source_episodes(
        self,
        episodes: list[dict[str, Any]],
        *,
        rule_name: str = "",
        repo: str = "",
        title: str = "",
        with_danmaku: bool = True,
        start: bool = True,
    ) -> dict[str, Any]:
        """把选中的几集放进下载队列（规则播放源那一栏的多选）。

        每个元素是 ``{"url": 剧集页, "title": 集名, "index": 第几集}``。
        每一集都要先去找播放地址，所以这一步会发不少请求——慢是慢，但
        队列一次只下一个，不会轰炸那些站点。

        ``with_danmaku`` 开着时顺手把 B 站上的弹幕也拉下来，弹幕取不到
        不影响视频下载。
        """
        from src.core.bangumi_download import build_episode_filename
        from src.core.bangumi_rules import RuleError
        from src.core.bangumi_source import FetchError, resolve_streams

        items = episodes if isinstance(episodes, list) else []
        if not items:
            return {"success": True, "added": 0, "skipped": 0, "failed": 0,
                    "problems": []}

        cfg = self._cfg()
        patterns = list(getattr(cfg, "stream_patterns", []) or []) if cfg else []

        try:
            rule = self._load_rule(rule_name=rule_name, repo=repo)
        except RuleError as exc:
            return {"success": False, "error_key": "bangumi.rule_unusable",
                    "detail": str(exc)}

        fetcher = self._source_fetcher()
        added = 0
        failed = 0
        problems: list[str] = []
        danmaku_hits = 0

        for position, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            page_url = str(item.get("url") or "").strip()
            if not page_url:
                failed += 1
                continue
            episode_title = str(item.get("title") or "").strip()
            try:
                index = int(item.get("index", position))
            except (TypeError, ValueError):
                index = position
            try:
                streams = resolve_streams(rule, page_url, fetcher,
                                          patterns=patterns or None)
                # 地址是播放页时（``.html``），真地址在页面的 JS 里，
                # 要在 webview 里跑一遍才有。
                streams = self._follow_player_pages(
                    streams, rule.referer or rule.base_url or "")
            except FetchError as exc:
                failed += 1
                problems.append(f"{episode_title or page_url}: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001
                failed += 1
                problems.append(f"{episode_title or page_url}: {exc}")
                continue
            if not streams:
                failed += 1
                problems.append(f"{episode_title or page_url}: 找不到播放地址")
                continue

            stream = streams[0]
            filename = build_episode_filename(title, episode_title,
                                              _extension_of(stream.url))
            danmaku: list[dict[str, Any]] = []
            if with_danmaku and title:
                result = self.episode_danmaku(title, episode_title, index)
                items_found = result.get("items") or []
                if items_found:
                    danmaku = items_found
                    danmaku_hits += 1
            queued = self.queue.enqueue(stream.url, filename,
                                        episode_title or page_url, danmaku)
            if queued.get("success"):
                added += 1
            else:
                failed += 1
                problems.append(f"{episode_title or page_url}: 入队失败")

        if start and added:
            self.queue.start()
        return {
            "success": True,
            "added": added,
            "failed": failed,
            "skipped": len(items) - added - failed,
            "danmaku": danmaku_hits,
            "problems": problems[:10],
        }

    def download_queue_status(self) -> dict[str, Any]:
        """队列的状态。"""
        return self.queue.status()

    def clear_download_queue(self) -> dict[str, Any]:
        """清掉已经结束的任务。"""
        return {"success": True, "removed": self.queue.clear()}

    def cancel_download_queue(self) -> dict[str, Any]:
        """停掉整个队列：不再取新任务，当前那个也取消。"""
        return {"success": True, "cancelled": self.queue.cancel()}


    # ------------------------------------------------- 番剧规则播放（Kazumi）

    def _rule_cache_root(self):
        """规则缓存放在配置目录下，跟账号数据分开。"""
        from pathlib import Path

        from src.config.settings import Settings

        return Path(Settings._config_dir()) / "bangumi_rules"

    def _source_fetcher(self, *, override: dict | None = None):
        """按设置造一个取页器。

        跳过校验、自动镜像、请求间隔都从设置读；``override`` 给单次调用覆盖
        （界面上改完设置还没保存就点试用的场景）。
        """
        from src.core.bangumi_source import Fetcher

        cfg = self._cfg()
        override = override or {}

        def pick(name: str, default):
            if name in override and override[name] is not None:
                return override[name]
            value = getattr(cfg, name, default) if cfg is not None else default
            return default if value is None else value

        return Fetcher(
            skip_ssl_verify=bool(pick("skip_ssl_verify", False)),
            auto_mirror=bool(pick("auto_mirror", False)),
            interval=float(pick("request_interval", 0.0) or 0.0),
            ech_enabled=bool(pick("ech_enabled", False)),
            ech_curl=str(pick("ech_curl", "") or ""),
            doh_enabled=bool(pick("doh_enabled", False)),
            doh_url=str(pick("doh_url", "") or ""),
            sni_spoof_enabled=bool(pick("sni_spoof_enabled", False)),
            sni_spoof=str(pick("sni_spoof", "") or ""),
        )

    def _rule_library(self, *, override: dict | None = None):
        from src.core.bangumi_rules import RuleCache, RuleLibrary

        cfg = self._cfg()
        repos = list(getattr(cfg, "rule_repos", []) or []) if cfg is not None else []
        return RuleLibrary(RuleCache(self._rule_cache_root()), self._source_fetcher(override=override), repos)

    def _repo_urls(self) -> list[str]:
        """配置里的规则仓库，一个一个归一化。"""
        from src.core.bangumi_rules import KAZUMI_RULES_REPO, normalise_repo_url

        cfg = self._cfg()
        repos = list(getattr(cfg, "rule_repos", []) or []) if cfg is not None else []
        repos = repos or [KAZUMI_RULES_REPO]
        urls: list[str] = []
        for item in repos:
            url = normalise_repo_url(str(item or "").strip())
            if url and url not in urls:
                urls.append(url)
        return urls or [KAZUMI_RULES_REPO]

    def _active_repo(self, repo: str = "") -> str:
        from src.core.bangumi_rules import KAZUMI_RULES_REPO, normalise_repo_url

        chosen = normalise_repo_url(repo)
        if chosen:
            return chosen
        cfg = self._cfg()
        repos = list(getattr(cfg, "rule_repos", []) or []) if cfg is not None else []
        return normalise_repo_url(repos[0]) if repos else KAZUMI_RULES_REPO

    def _active_rule_name(self, name: str = "") -> str:
        if name:
            return str(name).strip()
        cfg = self._cfg()
        return str(getattr(cfg, "active_rule", "") or "").strip() if cfg is not None else ""

    def _load_rule(self, *, rule_name: str = "", repo: str = "", override: dict | None = None):
        from src.core.bangumi_rules import RuleError

        repo_url = self._active_repo(repo)
        name = self._active_rule_name(rule_name)
        if not name:
            raise RuleError("没有选规则：先去「播放源」里挑一条")
        return self._rule_library(override=override).load_rule(repo_url, name)

    # ------------------------------------------------------------------ 设置

    def source_settings(self) -> dict[str, Any]:
        """规则播放相关的设置，给界面回显。"""
        from src.core.bangumi_rules import KAZUMI_RULES_REPO

        cfg = self._cfg()
        if cfg is None:
            return {"success": False, "error_key": "error.unknown"}
        repos = list(getattr(cfg, "rule_repos", []) or []) or [KAZUMI_RULES_REPO]
        ech_enabled = bool(getattr(cfg, "ech_enabled", False))
        ech_curl = str(getattr(cfg, "ech_curl", "") or "")
        return {
            "success": True,
            "enabled": bool(getattr(cfg, "source_enabled", False)),
            "repos": repos,
            "active_rule": str(getattr(cfg, "active_rule", "") or ""),
            "auto_mirror": bool(getattr(cfg, "auto_mirror", False)),
            "skip_ssl_verify": bool(getattr(cfg, "skip_ssl_verify", False)),
            "stream_patterns": list(getattr(cfg, "stream_patterns", []) or []),
            "default_repo": KAZUMI_RULES_REPO,
            "ech_enabled": ech_enabled,
            "ech_curl": ech_curl,
            "doh_enabled": bool(getattr(cfg, "doh_enabled", False)),
            "doh_url": str(getattr(cfg, "doh_url", "") or ""),
            "sni_spoof_enabled": bool(getattr(cfg, "sni_spoof_enabled", False)),
            "sni_spoof": str(getattr(cfg, "sni_spoof", "") or ""),
            "ech": self.ech_status(),
        }

    def ech_status(self) -> dict[str, Any]:
        """ECH / DoH / SNI 欺骗现在能不能用。"""
        from src.core import ech

        cfg = self._cfg()
        status = ech.ech_status(
            enabled=bool(getattr(cfg, "ech_enabled", False)),
            curl_path=str(getattr(cfg, "ech_curl", "") or ""),
            doh_enabled=bool(getattr(cfg, "doh_enabled", False)),
            doh_url=str(getattr(cfg, "doh_url", "") or ""),
            sni_spoof=(str(getattr(cfg, "sni_spoof", "") or "")
                       if bool(getattr(cfg, "sni_spoof_enabled", False)) else ""),
        )
        return status.to_dict()

    def save_source_settings(self, values: dict | None = None) -> dict[str, Any]:
        """存规则播放的设置。

        只认这里列出的键——界面传什么就写什么的话，一个拼错的键会静默写进
        YAML，下次读出来还在。
        """
        values = values or {}
        if self._settings is None:
            return {"success": False, "error_key": "error.unknown"}

        allowed = {"source_enabled", "auto_mirror", "skip_ssl_verify",
                   "active_rule", "rule_repos", "ech_enabled", "ech_curl",
                   "doh_enabled", "doh_url", "sni_spoof_enabled", "sni_spoof"}
        applied: dict[str, Any] = {}
        for key in allowed:
            if key not in values:
                continue
            applied[key] = values[key]

        try:
            self._settings.update_bangumi(**applied)
        except Exception as exc:  # noqa: BLE001 - 保存失败要说出来
            log.warning("bangumi source settings not saved: %s", exc)
            return {"success": False, "error_key": "error.unknown"}

        # 主机名、请求间隔、传输层开关都在 client 建的时候读走，改完要重来一次。
        self._client = None
        # 证书校验与传输层开关同时要作用到媒体服务器那头
        self._sync_media_bangumi()

        return self.source_settings()

    # ------------------------------------------------------------------ 规则

    def list_rules(self, repo: str = "", refresh: bool = False) -> dict[str, Any]:
        """列出仓库里的规则。

        ``refresh`` 为真时忽略缓存重新拉。拉失败但磁盘上有旧的就用旧的，
        并且告诉界面这是旧的——比显示"没有规则"强。
        """
        from src.core.bangumi_rules import RuleError

        repos = self._repo_urls()
        if repo:
            repos = [self._active_repo(repo)]
        library = self._rule_library()
        items: list[dict[str, Any]] = []
        sources: list[str] = []
        errors: list[dict[str, str]] = []
        for repo_url in repos:
            try:
                if refresh:
                    # 让缓存过期：写一个空索引不划算，直接清掉这个仓库的索引文件
                    try:
                        path = library.cache._path(repo_url, "index")
                        path.unlink()
                    except OSError:
                        pass
                part, source = library.list_rules(repo_url)
            except RuleError as exc:
                errors.append({"repo": repo_url, "detail": str(exc)})
                continue
            except Exception as exc:  # noqa: BLE001
                errors.append({"repo": repo_url, "detail": str(exc)})
                continue
            for entry in part:
                entry = dict(entry)
                # 记住这条规则是哪个仓库来的：查章节和播放地址时要用。
                entry["repo"] = repo_url
                items.append(entry)
            sources.append(source)

        return {
            "success": True,
            "repo": repos[0] if len(repos) == 1 else "",
            "repos": repos,
            "items": items,
            "source": "、".join(sources),
            "count": len(items),
            "errors": errors,
        }

    def rule_detail(self, name: str, repo: str = "") -> dict[str, Any]:
        """一条规则的详情，含每个 XPath 能不能编译。"""
        from src.core.bangumi_rules import RuleError

        try:
            rule = self._load_rule(rule_name=name, repo=repo)
        except RuleError as exc:
            return {"success": False, "error_key": "error.unknown", "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error_key": "error.network", "detail": str(exc)}

        return {
            "success": True,
            "rule": rule.to_dict(),
            "usable": rule.usable,
            "problems": rule.problems,
        }

    # ------------------------------------------------------------------ 搜索

    def rule_search(self, keyword: str, rule_name: str = "", repo: str = "") -> dict[str, Any]:
        """按规则搜番。"""
        from src.core.bangumi_rules import RuleError
        from src.core.bangumi_source import FetchError, search

        keyword = str(keyword or "").strip()
        if not keyword:
            return {"success": False, "error_key": "bangumi.rule_keyword_empty"}

        try:
            rule = self._load_rule(rule_name=rule_name, repo=repo)
            hits = search(rule, keyword, self._source_fetcher())
        except RuleError as exc:
            return {"success": False, "error_key": "bangumi.rule_unusable", "detail": str(exc)}
        except FetchError as exc:
            return {"success": False, "error_key": "error.network", "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error_key": "error.network", "detail": str(exc)}

        return {
            "success": True,
            "rule": rule.name,
            "keyword": keyword,
            "items": [hit.to_dict() for hit in hits],
        }

    def rule_chapters(self, url: str, rule_name: str = "", repo: str = "") -> dict[str, Any]:
        """取一部番的线路和剧集。"""
        from src.core.bangumi_rules import RuleError
        from src.core.bangumi_source import FetchError, chapters

        url = str(url or "").strip()
        if not url:
            return {"success": False, "error_key": "error.unknown"}

        try:
            rule = self._load_rule(rule_name=rule_name, repo=repo)
            items = chapters(rule, url, self._source_fetcher())
        except RuleError as exc:
            return {"success": False, "error_key": "bangumi.rule_unusable", "detail": str(exc)}
        except FetchError as exc:
            return {"success": False, "error_key": "error.network", "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error_key": "error.network", "detail": str(exc)}

        return {
            "success": True,
            "rule": rule.name,
            "items": [item.to_dict() for item in items],
            "count": len(items),
        }

    def _follow_player_pages(self, streams: list[Any], referer: str,
                             *, page: str = "") -> list[Any]:
        """把「播放页」换成真正的媒体地址。

        有些站点给的地址是一个 ``.html`` 页面，真地址是页面的 JS 算出来
        的。静态拿不到，就在 webview 里跑一遍那个页面——webview 有 JS，
        它自己会跳到媒体文件。

        追不到就保留原来的播放页：那是事实，不是错误。
        """
        from src.core.bangumi_source import Stream, is_player_page

        pending = [s for s in streams if is_player_page(getattr(s, "url", ""))]
        # 静态一条都没有的时候**不能**直接返回：那种站点的地址就写在
        # 剧集页的 iframe 上，静态解析看不见 iframe，只有探针能看见。
        if not pending and not page:
            return streams
        if self._webview_module is None:
            # 没有 webview 就追不了：地址是 JS 算的，纯 Python 拿不到。
            return streams

        from src.core.bangumi_webview import WebviewProbe

        # 一个探针管所有集：每集开一个窗口太重（批量下载有二三十集）。
        probe = WebviewProbe(self._webview_module)
        out: list[Any] = []

        # 剧集页本身也要探一遍。解析页常常就写在剧集页的 iframe 上，
        # 静态解析看不见 iframe——只探「静态拿到的地址」的话，剧集页上
        # 那条真正能走的路就被漏掉了。
        if page:
            try:
                probe.reset()
                found = probe.resolve(page, referer=referer)
            except Exception as exc:  # noqa: BLE001 - 探不到就靠静态的
                self.logger.warning("cannot probe the episode page %s: %s", page, exc)
                found = []
            for item in found:
                # 只追播放器上挂着的地址。扫全文找到的那些多半是页面里
                # 无关的链接（广告、导航），追它们只会浪费一个窗口。
                if self._HOW_RANK.get(item.get("how", ""), 9) > 2:
                    continue
                # 剧集页上探到的多半还是播放页，接着追。
                out.append(self._follow_one(
                    probe,
                    Stream(url=item["url"], kind="page", source="webview"),
                    referer,
                ))

        for stream in streams:
            out.append(self._follow_one(probe, stream, referer))

        # 拿到了媒体地址就只留媒体地址。追不动的时候留下的那些播放页
        # 是噪音：页面里随便一个链接也会被扫出来，跟着追一圈只会更乱。
        # 一个媒体地址都没有的时候才把它们交出去——那是「确实只追到
        # 这一层」的事实。
        media = [item for item in out
                 if not is_player_page(getattr(item, "url", ""))]
        return media or out

    #: 播放页最多追几层。一层是「剧集页 -> 播放页」，两层是
    #: 「剧集页 -> 播放页 -> 解析页」。更多的层数没见着，但留个上限，
    #: 免得站点自己绕圈把程序拖死。
    MAX_PLAYER_DEPTH = 4

    #: 候选地址的优先次序。播放器标签上的地址最可信，扫全文找到的
    #: 最不可信——页面上随便一个插在广告里的 mp4 也会被扫出来。
    _HOW_RANK = {
        "location": 0,        # 页面跳到哪儿了
        "video": 1,          # <video src>
        "video-data": 1,
        "iframe": 1,         # 苹果 CMS 的本地播放器把地址写在 iframe 上
        "player_aaaa": 2,
        "MacPlayer.PlayUrl": 2,
        "MacPlayer.Parse": 2,
    }

    @staticmethod
    def _kind_of(url: str) -> str:
        """地址是 HLS 还是普通文件。"""
        text = str(url or "").split("?", 1)[0].split("#", 1)[0].lower()
        if text.endswith((".m3u8", ".m4s", ".ts")):
            return "hls"
        return "file"

    def _follow_one(self, probe: Any, stream: Any, referer: str) -> Any:
        """把一个播放页追到媒体地址。追不到就还是原来那个地址。

        一层不够：有的站点先给一个播放页，那一页里又是另一个播放页
        （解析页），真地址在最后一层。所以这里一层一层追，直到拿到
        媒体文件，或者追不动了为止。

        每一层都用两套办法：页面自己写着的地址（苹果 CMS 的
        ``player_aaaa`` 加上线路表）和页面里 JS 算出来的地址（探针）。
        两套都试，谁先给出媒体文件就用谁。
        """
        from src.core.bangumi_source import (
            Stream,
            is_player_page,
            resolve_streams_at,
        )

        current = stream
        for _ in range(self.MAX_PLAYER_DEPTH):
            url = getattr(current, "url", "")
            if not is_player_page(url):
                break

            candidates: list[dict[str, str]] = []

            # 1) 静态：这一页自己写着地址。
            try:
                for item in resolve_streams_at(url, self._source_fetcher(),
                                               referer=referer):
                    candidates.append({"url": item.url, "how": "static"})
            except Exception as exc:  # noqa: BLE001 - 取不到就靠探针
                self.logger.debug("cannot read the player page %s: %s", url, exc)

            # 2) 探针：页面里的 JS 算出来的地址。
            try:
                # 每一页是不同的一集：上一次的地址不算数。
                probe.reset()
                found = probe.resolve(url, referer=referer)
            except Exception as exc:  # noqa: BLE001 - 追不到就留着原地址
                self.logger.warning("cannot follow the player page %s: %s", url, exc)
                found = []
            candidates.extend(found)

            candidates.sort(key=lambda item: self._HOW_RANK.get(item.get("how", ""), 9))

            media = [item for item in candidates
                     if not is_player_page(item.get("url", ""))]
            if media:
                current = Stream(url=media[0]["url"],
                                 kind=self._kind_of(media[0]["url"]),
                                 source="webview")
                break
            pages = [item for item in candidates
                     if is_player_page(item.get("url", ""))]
            if not pages:
                break
            nxt = str(pages[0].get("url") or "")
            # 页面跳到自己那儿去了：再追就是死循环。
            if not nxt or nxt == url:
                break
            current = Stream(url=nxt, kind="page", source="webview")
        return current

    def rule_streams(self, url: str, rule_name: str = "", repo: str = "") -> dict[str, Any]:
        """从剧集页找播放地址，并给出可以直接给 <video> 用的本地代理地址。

        找到 0 条是正常结果（这站点的地址在 JS 里拼的），返回空列表而不是错误。
        """

        from src.core.bangumi_rules import RuleError
        from src.core.bangumi_source import FetchError, resolve_streams

        url = str(url or "").strip()
        if not url:
            return {"success": False, "error_key": "error.unknown"}

        cfg = self._cfg()
        patterns = list(getattr(cfg, "stream_patterns", []) or []) if cfg is not None else []

        try:
            rule = self._load_rule(rule_name=rule_name, repo=repo)
            streams = resolve_streams(rule, url, self._source_fetcher(), patterns=patterns or None)
        except RuleError as exc:
            return {"success": False, "error_key": "bangumi.rule_unusable", "detail": str(exc)}
        except FetchError as exc:
            return {"success": False, "error_key": "error.network", "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error_key": "error.network", "detail": str(exc)}

        referer = rule.referer or rule.base_url or ""
        # 静态拿到的地址可能只是播放页：页面里的 JS 跑完才有真地址。
        # 那种就开一个看不见的 webview 跑一遍，把地址取回来。
        streams = self._follow_player_pages(streams, referer, page=url)
        items = []
        for stream in streams:
            item = stream.to_dict()
            # 走本地代理：站点要的是详情页 Referer，webview 设不了。
            item["play_url"] = self._bgm_proxy_url(stream.url, referer)
            items.append(item)

        return {
            "success": True,
            "rule": rule.name,
            "items": items,
            "count": len(items),
            "referer": referer,
            "page": url,
        }

    def resolve_episode_source(self, titles: list[str] | str, *, episode: str = "",
                               number: int = 0, index: int = 0,
                               rule_name: str = "", repo: str = "") -> dict[str, Any]:
        """从番组计划的条目直接播：按名字搜规则 → 选集 → 取播放地址。

        界面只给番名（中文名、原名、罗马字）和要播的那一集，剩下都在这里
        做。搜不到、选集对不上、找不到地址分别给不同的 error_key，
        界面才能告诉用户是哪一步断的。
        """
        from src.core.bangumi_rules import RuleError
        from src.core.bangumi_source import FetchError, chapters, search

        terms: list[str] = []
        source_titles = [titles] if isinstance(titles, str) else list(titles or [])
        for item in source_titles:
            term = str(item or "").strip()
            if term and term not in terms:
                terms.append(term)
        if not terms:
            return {"success": False, "error_key": "bangumi.rule_keyword_empty"}

        try:
            rule = self._load_rule(rule_name=rule_name, repo=repo)
        except RuleError as exc:
            return {"success": False, "error_key": "bangumi.rule_unusable",
                    "detail": str(exc)}

        fetcher = self._source_fetcher()
        hits: list[Any] = []
        keyword = terms[0]
        try:
            for term in terms:
                hits = search(rule, term, fetcher)
                if hits:
                    keyword = term
                    break
        except FetchError as exc:
            return {"success": False, "error_key": "error.network", "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error_key": "error.network", "detail": str(exc)}
        if not hits:
            return {"success": False, "error_key": "bangumi.source_no_hits"}

        hit = _pick_rule_hit(hits, terms)
        try:
            items = chapters(rule, hit.url, fetcher)
        except FetchError as exc:
            return {"success": False, "error_key": "error.network", "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error_key": "error.network", "detail": str(exc)}
        if not items:
            return {"success": False, "error_key": "bangumi.source_no_chapters"}

        chosen = _pick_rule_chapter(items, episode=episode, number=number, index=index)
        if chosen is None:
            return {"success": False, "error_key": "bangumi.source_no_episode"}

        result = self.rule_streams(chosen.url, rule_name=rule.name, repo=repo)
        if result.get("success"):
            result["keyword"] = keyword
            result["hit"] = hit.to_dict()
            result["chapter"] = chosen.to_dict()
            result["episode"] = str(episode or "")
        return result

    def _bgm_proxy_url(self, url: str, referer: str = "") -> str:
        from urllib.parse import quote

        try:
            from src.core.mediaserver import get_media_server

            base = get_media_server().base_url
        except Exception:  # noqa: BLE001 - 服务器没起就退原始地址
            return url
        suffix = f"?u={quote(url, safe='')}"
        if referer:
            suffix += f"&ref={quote(referer, safe='')}"
        return f"{base}/bgm-media{suffix}"


def _extension_of(url: str) -> str:
    """从播放地址猜一个扩展名。猜不出来就用 ``.mp4``。

    m3u8 是切片列表，存下来的是一堆片段而不是一个能播的文件——所以
    带 ``.m3u8`` 的地址统一按 ``.mp4`` 命名（存下来的多半是站点给的
    直链），别给用户一个看着能点、其实打不开的文件名。
    """
    path = str(url or "").split("?")[0].split("#")[0]
    name = path.rsplit("/", 1)[-1]
    if "." in name:
        ext = name.rsplit(".", 1)[-1].strip().lower()
        if ext.isalnum() and 1 < len(ext) <= 5 and ext not in ("m3u8", "m3u"):
            return f".{ext}"
    return ".mp4"
