"""播放地址这条链上的几处坑，每一处都钉住。

这些坑有一个共同点：**症状跟原因离得很远**。

* 令牌当地址：页面上给的是 ``1071_0bc33…`` 这种不透明的令牌，
  当成地址交出去，播放器去请求一个必然 404 的东西，而真正的地址
  从来没被找过。
* 线路表没取：``player_aaaa.url`` 是令牌，要过 ``playerconfig.js``
  里的线路模板才成地址。先看页面、看到「有东西」就返回的话，线路表
  永远不会被取。
* 只探「静态拿到的地址」：有的站点把解析页写在剧集页的 iframe 上，
  静态解析看不见 iframe，只有探针能看见。
* 一层不够：剧集页 -> 播放页 -> 解析页 -> 媒体文件，差一层就断了。
"""
from __future__ import annotations

import re

import pytest

from src.core import bangumi_source
from src.core.bangumi_source import (
    Stream, _looks_like_address, _mac_line_template, find_mac_player,
    is_player_page, resolve_streams,
)
from src.core.bangumi_webview import _JS_WATCH


# --------------------------------------------------------------- the token

def test_a_token_is_not_an_address() -> None:
    """令牌长得像乱码，不是地址。"""
    assert not _looks_like_address("1071_0bc33madsaaaaaafwptwarus7wyehhnqaoka")
    assert not _looks_like_address("Doki-4915745f5fd9901efc11acb064987bff3")
    assert _looks_like_address("https://cdn.example.test/a.m3u8")
    assert _looks_like_address("//cdn.example.test/a.m3u8")
    assert _looks_like_address("/bgmplay/a-5-1.html")


def test_a_token_without_a_line_table_is_not_handed_out_as_an_address() -> None:
    """没有线路表，令牌就变不成地址——这时候要空手回来，不能编一个。"""
    html = ('<script>var player_aaaa={"flag":"play","encrypt":0,'
            '"url":"1071_0bc33madsaaaaaafwptwarus7wyehhnqaoka","from":"vxdev"}'
            '</script>')
    assert find_mac_player(html, "https://x.test/play/1.html") == []


def test_the_line_table_makes_the_token_into_an_address() -> None:
    """有线路表的时候，令牌加上模板就是地址。"""
    html = ('<script>var player_aaaa={"flag":"play","encrypt":0,'
            '"url":"1071_0bc33madsaaaaaafwptwarus7wyehhnqaoka","from":"vxdev"}'
            '</script>')
    config = ('MacPlayerConfig.player_list={"vxdev":{"show":"dev","des":"",'
              '"ps":"0","parse":"https://yun.example.test/yunbox/?type=vxdev&vid="}}')
    streams = find_mac_player(html, "https://x.test/play/1.html", config_html=config)
    assert len(streams) == 1
    assert streams[0].url == (
        "https://yun.example.test/yunbox/?type=vxdev&vid="
        "1071_0bc33madsaaaaaafwptwarus7wyehhnqaoka")


def test_the_line_table_is_found_in_the_page_itself() -> None:
    """线路表有时候就在页面里。"""
    html = ('MacPlayerConfig.player_list={"YDY":{"parse":"https://p.test/?url="}}')
    assert _mac_line_template(html, "YDY") == "https://p.test/?url="
    assert _mac_line_template(html, "nope") == ""


# ---------------------------------------------------------- the page order

class _FakeFetcher:
    """Serves two pages: the episode page and the line table."""

    def __init__(self, episode_html: str, config_html: str = "") -> None:
        self.episode_html = episode_html
        self.config_html = config_html
        self.requested: list[str] = []

    def get(self, url: str, *, referer: str = "", use_mirror: bool = False) -> str:
        self.requested.append(url)
        if "playerconfig" in url:
            return self.config_html
        return self.episode_html


def test_the_line_table_is_fetched_even_when_the_page_already_has_something() -> None:
    """页面看着有东西的时候也要去取线路表。

    早先的写法是「页面上找到东西就返回」，于是令牌被当成了地址，
    线路表永远没被取过。
    """
    episode = ('<script src="/static/js/playerconfig.js"></script>'
               '<script>var player_aaaa={"encrypt":0,"from":"YDY",'
               '"url":"token-abc"}</script>')
    config = ('MacPlayerConfig.player_list={"YDY":{"parse":"https://p.test/?url="}}')
    fetcher = _FakeFetcher(episode, config)

    from src.core.bangumi_rules import Rule

    rule = Rule(name="t", base_url="https://x.test/", referer="https://x.test/")
    streams = resolve_streams(rule, "https://x.test/play/1.html",
                              fetcher)  # type: ignore[arg-type]

    assert any("playerconfig" in url for url in fetcher.requested), (
        "线路表没有被取")
    assert streams, "没有解析出地址"
    assert streams[0].url.startswith("https://p.test/?url=")


def test_a_token_page_without_a_line_table_gives_nothing() -> None:
    """取不到线路表的时候就是取不到，不编地址。"""
    episode = ('<script>var player_aaaa={"encrypt":0,"from":"YDY",'
               '"url":"token-abc"}</script>')
    fetcher = _FakeFetcher(episode, "")

    from src.core.bangumi_rules import Rule

    rule = Rule(name="t", base_url="https://x.test/", referer="https://x.test/")
    assert resolve_streams(rule, "https://x.test/play/1.html",
                            fetcher) == []  # type: ignore[arg-type]


# ------------------------------------------------------------ the probe

def test_the_probe_does_not_report_a_token() -> None:
    """令牌不是地址，报出去只会让人去请求一个 404。"""
    assert "player_aaaa" in _JS_WATCH
    # 报之前要过一道「像不像地址」的检查。
    assert re.search(r"/\^https\?:\\/\\//i\.test\(text\)", _JS_WATCH), (
        "探针没有过滤非地址的值")


def test_the_probe_makes_a_relative_address_absolute() -> None:
    """播放器给的可能是相对地址，播放器要的是能直接用的地址。"""
    assert "absolute" in _JS_WATCH
    assert "new URL(url, window.location.href)" in _JS_WATCH


def test_a_player_page_is_not_a_media_file() -> None:
    """``.html`` 结尾的是播放页，要再追一层。"""
    assert is_player_page("https://x.test/play/7817_1_1.html")
    assert is_player_page("https://x.test/yunbox/?type=vxdev&vid=abc")
    assert not is_player_page("https://x.test/live/index.m3u8")
    assert not is_player_page("https://x.test/video.mp4")


def test_a_stream_says_which_kind_it_is() -> None:
    """kind 用来告诉界面这是 HLS 还是普通文件。"""
    from src.gui.bangumi_bridge import BangumiBridge

    assert BangumiBridge._kind_of("https://x.test/a.m3u8") == "hls"
    assert BangumiBridge._kind_of("https://x.test/a.mp4?sign=1") == "file"
    assert BangumiBridge._kind_of("https://x.test/a.ts") == "hls"


def test_the_probe_follows_more_than_one_layer() -> None:
    """一层不够：剧集页 -> 播放页 -> 解析页 -> 媒体文件。"""
    from src.gui.bangumi_bridge import BangumiBridge

    assert BangumiBridge.MAX_PLAYER_DEPTH >= 3


def test_the_episode_page_is_probed_even_when_nothing_was_found_statically() -> None:
    """静态一条都没有的时候，剧集页也要探。

    有的站点把解析页写在剧集页的 iframe 上，静态解析看不见 iframe。
    早先的写法在这里直接返回了，探针根本没跑。
    """
    from src.gui.bangumi_bridge import BangumiBridge

    source = (ROOT_SOURCE := __import__("pathlib").Path(
        __file__).resolve().parents[1] / "src/gui/bangumi_bridge.py").read_text(
            encoding="utf-8")
    assert "page=url" in source, "剧集页没有传给探针"
    assert "if not pending and not page:" in source, (
        "静态没结果的时候还是提前返回了，剧集页没被探")
    assert BangumiBridge is not None and ROOT_SOURCE
