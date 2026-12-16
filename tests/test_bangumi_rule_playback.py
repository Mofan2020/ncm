"""从番组计划条目直接播：按名字搜规则 → 选集 → 取播放地址。"""
from __future__ import annotations

import types

from src.gui.bangumi_bridge import (
    BangumiBridge,
    _chapter_number,
    _pick_rule_chapter,
    _pick_rule_hit,
)


def _hit(name: str, url: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(name=name, url=url, to_dict=lambda: {"name": name, "url": url})


def _chapter(group: str, title: str, url: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(group=group, title=title, url=url,
                                 to_dict=lambda: {"group": group, "title": title, "url": url})


def test_title_match_prefers_the_exact_name():
    hits = [_hit("葬送的芙莉莲 第二季", "https://site/2"), _hit("葬送的芙莉莲", "https://site/1")]
    chosen = _pick_rule_hit(hits, ["葬送的芙莉莲"])
    assert chosen.url == "https://site/1"


def test_chapter_number_reads_chinese_numbering():
    assert _chapter_number("第 3 集") == 3
    assert _chapter_number("第12话") == 12
    assert _chapter_number("SP") is None


def test_chapter_pick_uses_the_first_road_and_the_episode_number():
    chapters = [
        _chapter("线路 1", "第1集", "https://site/1-1"),
        _chapter("线路 1", "第2集", "https://site/1-2"),
        _chapter("线路 2", "第1集", "https://site/2-1"),
        _chapter("线路 2", "第2集", "https://site/2-2"),
    ]
    chosen = _pick_rule_chapter(chapters, number=2, index=1)
    assert chosen.url == "https://site/1-2"


def test_chapter_pick_returns_none_when_episode_is_missing():
    chapters = [_chapter("线路 1", "第1集", "https://site/1")]
    assert _pick_rule_chapter(chapters, number=9) is None


def test_resolve_episode_source_tries_the_next_title_and_returns_streams(monkeypatch):
    bridge = BangumiBridge()
    rule = types.SimpleNamespace(name="demo-rule", usable=True)
    monkeypatch.setattr(bridge, "_load_rule", lambda **kwargs: rule)
    monkeypatch.setattr(bridge, "_source_fetcher", lambda: object())

    seen_terms: list[str] = []
    hits = [_hit("葬送的芙莉莲", "https://site/anime/1")]

    def fake_search(rule_arg, term, fetcher):
        seen_terms.append(term)
        return hits if term == "葬送的芙莉莲" else []

    chapters = [
        _chapter("线路 1", "第1集", "https://site/play/1"),
        _chapter("线路 1", "第2集", "https://site/play/2"),
    ]
    import src.core.bangumi_source as bs
    monkeypatch.setattr(bs, "search", fake_search)
    monkeypatch.setattr(bs, "chapters", lambda rule_arg, url, fetcher: chapters)

    calls: list[tuple[str, str, str]] = []

    def fake_streams(url, rule_name="", repo=""):
        calls.append((url, rule_name, repo))
        return {"success": True, "items": [{"url": "https://cdn/x.m3u8",
                                            "play_url": "http://127.0.0.1/bgm-media?u=x"}]}

    monkeypatch.setattr(bridge, "rule_streams", fake_streams)

    result = bridge.resolve_episode_source(
        ["Frieren", "葬送的芙莉莲"], episode="", number=2, index=1)
    assert result["success"] is True
    assert seen_terms == ["Frieren", "葬送的芙莉莲"]
    assert result["keyword"] == "葬送的芙莉莲"
    assert result["hit"]["url"] == "https://site/anime/1"
    assert result["chapter"]["url"] == "https://site/play/2"
    assert calls == [("https://site/play/2", "demo-rule", "")]
    assert result["items"][0]["play_url"].endswith("u=x")


def test_resolve_episode_source_reports_no_hits(monkeypatch):
    bridge = BangumiBridge()
    rule = types.SimpleNamespace(name="demo-rule", usable=True)
    monkeypatch.setattr(bridge, "_load_rule", lambda **kwargs: rule)
    monkeypatch.setattr(bridge, "_source_fetcher", lambda: object())
    import src.core.bangumi_source as bs

    monkeypatch.setattr(bs, "search", lambda rule_arg, term, fetcher: [])
    result = bridge.resolve_episode_source(["没有这部番"], number=1)
    assert result["success"] is False
    assert result["error_key"] == "bangumi.source_no_hits"


def test_resolve_episode_source_reports_missing_episode(monkeypatch):
    bridge = BangumiBridge()
    rule = types.SimpleNamespace(name="demo-rule", usable=True)
    monkeypatch.setattr(bridge, "_load_rule", lambda **kwargs: rule)
    monkeypatch.setattr(bridge, "_source_fetcher", lambda: object())
    import src.core.bangumi_source as bs

    monkeypatch.setattr(bs, "search", lambda rule_arg, term, fetcher: [_hit("某番", "https://site/a")])
    monkeypatch.setattr(bs, "chapters", lambda rule_arg, url, fetcher: [
        _chapter("线路 1", "第1集", "https://site/p/1")])
    result = bridge.resolve_episode_source(["某番"], number=9)
    assert result["success"] is False
    assert result["error_key"] == "bangumi.source_no_episode"
