"""番剧的弹幕。

**番剧自己不带弹幕，B 站有。** 一部番在 B 站上正片是有的，弹幕也在。所以
这里做的事是：拿番名去 B 站搜番剧，找到那一季，按集数对上，再读那一集的
弹幕。搜索走 :meth:`src.core.bilibili.BiliClient.search_pgc`（主站搜索只
回 UGC 稿件，搜番名会得到一堆二创），选集走
:meth:`~src.core.bilibili.BiliClient.bangumi_season`。

**oid 用的是 ep_id（番剧的 aid），不是 cid。** 弹幕接口对普通稿件收 cid，
对番剧收 ep_id。传错了接口不报错，只是安静地返回空——界面上就变成「这个
视频没有弹幕」，看着像没弹幕，其实是查错了地方。

**为什么不用 ``BiliDanmaku.danmaku()`` 直接查。** 它按 bvid 解析 cid，
那是普通稿件的路子。这里把 ``ep_id`` 当作标识传进去、``cid`` 位上放
``aid``，它就会用 aid 当 oid 去查——正好是番剧要的那个。

**读不到就说读不到。** B 站上未必有这一部的版权，弹幕自然也没有；搜索
也可能搜到别的作品去。这些都返回空结果和一句原因，不编一个假的弹幕出来。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

__all__ = ["BangumiDanmaku", "save_danmaku_file", "episode_number"]

log = logging.getLogger(__name__)

#: 从标题里认集数。认得出的几种写法：
#: 「第 3 集」「第3话」「03」「EP12」「12.5」。
_EP_PATTERNS = (
    re.compile(r"第\s*(\d+(?:\.\d+)?)\s*[话集話期]"),
    re.compile(r"(?:EP|Ep|ep)\s*(\d+(?:\.\d+)?)"),
    re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$"),
    re.compile(r"(\d+(?:\.\d+)?)\s*[话集話期]"),
)

#: 搜出来的番剧和用户给的番名差多少算「就是它」。完全一样最好。
_TITLE_EXACT = 100
_TITLE_CONTAINS = 60


def episode_number(text: Any) -> float | None:
    """从标题里认出集数。认不出来返回 ``None``。

    「第 3 集」和「03」都认成 3；「12.5 话」认成 12.5。
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    for pattern in _EP_PATTERNS:
        match = pattern.search(raw)
        if not match:
            continue
        for group in match.groups():
            if not group:
                continue
            try:
                value = float(group)
            except ValueError:
                continue
            return int(value) if value.is_integer() else value
    return None


def save_danmaku_file(items: list[dict[str, Any]], path: str | Path) -> str:
    """把弹幕存成 JSON。返回写出来的路径。

    存 JSON 而不是 ASS：JSON 里每条弹幕的时间、颜色、模式都在，程序能
    原样读回来；ASS 是给人放进播放器里的，转换规则各家不同。
    """
    target = Path(path)
    payload = {
        "format": "skycmedia-danmaku",
        "version": 1,
        "count": len(items or []),
        "items": list(items or []),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                      encoding="utf-8")
    return str(target)


class BangumiDanmaku:
    """按番名和集数找 B 站上的那一集，把弹幕读回来。"""

    def __init__(self, client: Any = None) -> None:
        self._client = client
        self._reader: Any = None

    # ------------------------------------------------------------------ 依赖
    @property
    def client(self) -> Any:
        if self._client is None:
            raise RuntimeError("没有 B 站客户端")
        return self._client

    @property
    def reader(self) -> Any:
        """弹幕读取器。跟着客户端走。"""
        if self._reader is None:
            from src.core.bili_danmaku import BiliDanmaku

            self._reader = BiliDanmaku(self.client)
        return self._reader

    # ------------------------------------------------------------------ 搜索
    def search_seasons(self, title: str) -> list[dict[str, Any]]:
        """按番名搜 B 站上的番剧。搜不到返回空列表。"""
        keyword = str(title or "").strip()
        if not keyword:
            return []
        try:
            results = self.client.search_pgc(keyword) or []
        except Exception as exc:  # noqa: BLE001 - 网络错误一律降级
            log.warning("bangumi 弹幕：搜番剧失败 %s: %s", keyword, exc)
            return []
        scored: list[tuple[int, dict[str, Any]]] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            name = str(item.get("title") or "")
            if not name:
                continue
            if name == keyword:
                score = _TITLE_EXACT
            elif keyword in name or name in keyword:
                score = _TITLE_CONTAINS
            else:
                score = 0
            scored.append((score, item))
        # 完全对上的排前面；同分按原顺序（B 站自己的排序）。
        scored.sort(key=lambda pair: -pair[0])
        return [item for _score, item in scored]

    def season_episodes(self, season_id: int | str) -> list[dict[str, Any]]:
        """一季的选集。拿不到返回空列表。"""
        try:
            payload = self.client.bangumi_season(str(season_id)) or {}
        except Exception as exc:  # noqa: BLE001
            log.warning("bangumi 弹幕：取选集失败 %s: %s", season_id, exc)
            return []
        episodes = payload.get("episodes")
        if not isinstance(episodes, list):
            return []
        return [item for item in episodes if isinstance(item, dict)]

    # ------------------------------------------------------------------ 对集
    @staticmethod
    def match_episode(episodes: list[dict[str, Any]], episode_text: str,
                      index: int = 0) -> tuple[dict[str, Any], str]:
        """在选集里找出对应的那一集。返回 ``(那一集, 对上的方式)``。

        先按集数对（「第 3 集」对「3」）。**集数认出来了却没有对上的，
        就当没对上**——拿别的集来顶比没有更糟，弹幕放错集比不放更难看。
        这样上层还能去看下一季（同一部番在 B 站上常常按季分开）。

        集数根本认不出来的时候才按序号兜底，而且要标出来是按顺序猜的，
        让界面能告诉用户。
        """
        target = episode_number(episode_text)
        if target is not None:
            for episode in episodes:
                for key in ("title", "long_title"):
                    if episode_number(episode.get(key)) == target:
                        return episode, "number"
            return {}, ""
        if 0 <= index < len(episodes):
            return episodes[index], "index"
        return {}, ""

    # ------------------------------------------------------------------ 读
    def danmaku(self, title: str, episode_text: str = "",
                index: int = 0) -> dict[str, Any]:
        """读一集的弹幕。

        返回 ``{"success", "items", "count", "season_id", "episode",
        "matched_by", "message"}``。找不到对应的番或者那一集时
        ``success`` 是假的，``message`` 说清楚为什么。
        """
        empty = {"success": False, "items": [], "count": 0, "season_id": 0,
                 "episode": {}, "matched_by": "", "message": ""}
        keyword = str(title or "").strip()
        if not keyword:
            return {**empty, "message": "不知道番名"}

        seasons = self.search_seasons(keyword)
        if not seasons:
            return {**empty, "message": "B 站上搜不到这部番"}

        last_error = ""
        for season in seasons[:3]:
            season_id = int(season.get("season_id") or 0)
            if not season_id:
                last_error = "这一部没有季 id"
                continue
            episodes = self.season_episodes(season_id)
            if not episodes:
                last_error = "取不到这一季的选集"
                continue
            episode, matched_by = self.match_episode(episodes, episode_text, index)
            if not episode:
                last_error = "这一季里对不上集数"
                continue
            aid = int(episode.get("aid") or episode.get("ep_id") or 0)
            ep_id = int(episode.get("ep_id") or episode.get("aid") or 0)
            if not aid:
                last_error = "这一集没有 id"
                continue
            result = self.reader.danmaku(str(ep_id), cid=aid)
            items = result.get("items") or []
            return {
                "success": bool(result.get("success")) or bool(items),
                "items": items,
                "count": len(items),
                "mask": result.get("mask") or {},
                "season_id": int(season_id or 0),
                "season_title": str(season.get("title") or ""),
                "episode": {
                    "ep_id": ep_id,
                    "aid": aid,
                    "cid": int(episode.get("cid") or 0),
                    "title": str(episode.get("title") or ""),
                    "long_title": str(episode.get("long_title") or ""),
                },
                "matched_by": matched_by,
                "message": str(result.get("message") or ""),
            }

        return {**empty, "message": last_error or "找不到对应的集数"}
