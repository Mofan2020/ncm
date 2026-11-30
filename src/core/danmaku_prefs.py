"""弹幕个性化：按用户设置筛选、合并、限量。

这一层是纯函数：拿到一条弹幕列表和一份设置，出去的还是一条弹幕列表。
放在 Python 端而不是前端，原因有两个：

* 主窗口和播放器窗口各画一次弹幕，过滤规则写在两处 JS 里早晚会对不上；
* 规则要有单元测试，JS 的测试要另外搭一套。

设置本身在 ``src.config.settings.BiliSettings`` 里，这里只认一份纯字典，
免得这个模块跟配置类绑在一起。

屏蔽词按「子串包含」匹配，大小写不敏感；屏蔽用户按 ``uid_hash`` 精确匹配。
B 站给的是哈希不是 uid，用户看到的是弹幕列表，所以屏蔽用户这一项只能
从弹幕条目上取哈希来填。
"""
from __future__ import annotations

import re
from typing import Any

__all__ = [
    "DANMAKU_MODES",
    "apply_preferences",
    "merge_duplicates",
    "mode_name",
]

#: 弹幕模式：数字 -> 名字。名字跟前端用的一致。
DANMAKU_MODES: dict[int, str] = {
    1: "scroll",
    2: "advanced",
    3: "special",
    4: "bottom",
    5: "top",
    6: "reverse",
    7: "advanced",
    8: "code",
    9: "bas",
}

#: 「显示区域」里的三个位置跟模式的对应。滚动是 1，顶部 5，底部 4。
_AREA_MODES: dict[str, set[int]] = {
    "scroll": {1, 6},
    "top": {5},
    "bottom": {4},
}

#: 「合并模式」的三个档位。
_MERGE_MODES = ("none", "same_text", "same_user")


def mode_name(mode: int) -> str:
    """一个模式号叫什么。"""
    return DANMAKU_MODES.get(int(mode or 0), "scroll")


def _as_int(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _as_float(value: Any, fallback: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _text_list(value: Any) -> list[str]:
    """把一串词洗成干净的列表：去空白、丢空项、去重。"""
    if isinstance(value, str):
        items: list[Any] = [value]
    elif isinstance(value, list | tuple | set):
        items = list(value)
    else:
        items = []
    out: list[str] = []
    for item in items:
        word = str(item or "").strip()
        if word and word not in out:
            out.append(word)
    return out


def _int_list(value: Any) -> list[int]:
    """一串整数（颜色）。"""
    if isinstance(value, list | tuple | set):
        items = list(value)
    else:
        items = []
    out: list[int] = []
    for item in items:
        number = _as_int(item, -1)
        if number >= 0 and number not in out:
            out.append(number)
    return out


def merge_duplicates(items: list[dict], mode: str = "none") -> list[dict]:
    """按合并模式把重复的弹幕并成一条。

    * ``none``：不动。
    * ``same_text``：文字一样就并成一条，``merged`` 记它出现了几次。
    * ``same_user``：同一个用户（``uid_hash``）的弹幕并成一条。

    并出来的那条保留最早的时间，后面那些丢掉。
    """
    mode = str(mode or "none")
    if mode not in _MERGE_MODES or mode == "none" or not items:
        return list(items)

    if mode == "same_text":
        key_of = lambda item: str(item.get("text") or "")  # noqa: E731
    else:
        key_of = lambda item: str(item.get("uid_hash") or "")  # noqa: E731

    order: list[str] = []
    grouped: dict[str, dict] = {}
    for item in items:
        key = key_of(item)
        if key not in grouped:
            grouped[key] = dict(item)
            grouped[key]["merged"] = 1
            order.append(key)
            continue
        head = grouped[key]
        head["merged"] = int(head.get("merged") or 1) + 1
    return [grouped[key] for key in order]


def _blocked_by_word(text: str, words: list[str]) -> bool:
    """文字里含屏蔽词吗。"""
    if not words:
        return False
    lowered = str(text or "").lower()
    return any(word.lower() in lowered for word in words)


def apply_preferences(items: list[dict], prefs: dict | None) -> list[dict]:
    """按用户的弹幕设置过滤一条弹幕列表。

    ``prefs`` 认识的键（都是可选的，缺了就当没设）：

    * ``areas``：只保留这些位置的弹幕（``scroll`` / ``top`` / ``bottom``）。
      空 = 全留。
    * ``size_min`` / ``size_max``：字号区间，闭区间。0 或缺省 = 不限。
    * ``colors``：只保留这些颜色（十进制整数，和弹幕里的 ``color`` 一样）。
      空 = 全留。
    * ``blocked_words``：屏蔽词，文字里含了就丢掉。
    * ``blocked_users``：屏蔽用户，按 ``uid_hash`` 匹配。
    * ``merge``：合并模式，见 :func:`merge_duplicates`。
    * ``max_count``：最多留多少条。0 或缺省 = 不限。
    * ``density``：每秒最多显示几条。0 或缺省 = 不限。

    顺序不变，过滤完再合并再限量。
    """
    prefs = dict(prefs or {})
    result = list(items or [])
    if not result:
        return []

    areas = [str(area) for area in (prefs.get("areas") or [])]
    wanted_modes: set[int] = set()
    for area in areas:
        wanted_modes |= _AREA_MODES.get(area, set())
    if wanted_modes:
        result = [item for item in result
                  if _as_int(item.get("mode"), 0) in wanted_modes]

    size_min = _as_int(prefs.get("size_min"), 0)
    size_max = _as_int(prefs.get("size_max"), 0)
    if size_min > 0:
        result = [item for item in result
                  if _as_int(item.get("size"), 0) >= size_min]
    if size_max > 0:
        result = [item for item in result
                  if _as_int(item.get("size"), 0) <= size_max]

    colors = _int_list(prefs.get("colors"))
    if colors:
        result = [item for item in result
                  if _as_int(item.get("color"), 0) in colors]

    words = _text_list(prefs.get("blocked_words"))
    if words:
        result = [item for item in result
                  if not _blocked_by_word(str(item.get("text") or ""), words)]

    users = _text_list(prefs.get("blocked_users"))
    if users:
        blocked = {user.lower() for user in users}
        result = [item for item in result
                  if str(item.get("uid_hash") or "").lower() not in blocked]

    result = merge_duplicates(result, str(prefs.get("merge") or "none"))

    density = _as_int(prefs.get("density"), 0)
    if density > 0:
        result = _limit_density(result, density)

    max_count = _as_int(prefs.get("max_count"), 0)
    if max_count > 0:
        result = result[:max_count]

    return result


def _limit_density(items: list[dict], per_second: int) -> list[dict]:
    """每秒最多留 ``per_second`` 条。

    按弹幕自己的时间戳分桶，一个桶里超出的丢掉。B 站的弹幕时间戳是
    毫秒，分桶用整秒。
    """
    buckets: dict[int, int] = {}
    out: list[dict] = []
    for item in items:
        second = int(_as_float(item.get("time"), 0.0))
        count = buckets.get(second, 0)
        if count >= per_second:
            continue
        buckets[second] = count + 1
        out.append(item)
    return out


def compile_pattern(words: list[str]) -> list[re.Pattern]:
    """把屏蔽词编成正则（带边界），给要按词过滤的场合用。"""
    out: list[re.Pattern] = []
    for word in words:
        try:
            out.append(re.compile(re.escape(word), re.IGNORECASE))
        except re.error:
            continue
    return out
