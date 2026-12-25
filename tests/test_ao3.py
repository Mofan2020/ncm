"""AO3 只读客户端与本地收藏的离线测试。

所有请求都打在假 session 上，不碰真实镜像或 AO3：测试不该因为一串请求
把本机出口 IP 带进风控，也不该依赖某个镜像今天还活着。HTML 样本按 AO3
列表页 / 作品页 / 章节页的真实结构精简后内嵌在这里。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from src.core import ao3 as ao3_module
from src.core.ao3 import (
    Ao3Client,
    leading_zero_bits,
    leading_zero_bits_hex,
    parse_challenge,
    parse_chapter,
    parse_search,
    solve_pow,
)
from src.core.ao3_store import MAX_FAVORITES, Ao3Store

# ---------------------------------------------------------------- fixtures


SEARCH_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head><title>Works | Archive of Our Own</title></head>
<body>
<ol class="work index group">
<li id="work_86916276" class="work blurb group work-86916276 user-1001" role="article">
  <div class="header module">
    <h4 class="heading">
      <a href="/works/86916276">雪落无声</a>
      by <a rel="author" href="/users/qingning/pseuds/qingning">青柠</a>
    </h4>
    <h5 class="fandoms heading">
      <span class="landmark">Fandoms:</span>
      <a class="tag" href="/tags/%E5%8E%9F%E5%88%9B">原创 / 中国文学</a>
    </h5>
    <ul class="required-tags">
      <li><a class="help symbol question modal" href="#"><span class="rating-teen" title="Teen And Up Audiences">Teen And Up Audiences</span></a></li>
      <li><a class="help symbol question modal" href="#"><span class="warning-no" title="No Archive Warnings Apply">No Archive Warnings Apply</span></a></li>
      <li><a class="help symbol question modal" href="#"><span class="category-gen" title="Gen">Gen</span></a></li>
      <li><a class="help symbol question modal" href="#"><span class="complete-yes" title="Complete Work">Complete Work</span></a></li>
    </ul>
    <ul class="tags commas">
      <li class="relationships"><a class="tag" href="/tags/A%2FB">A/B</a></li>
      <li class="characters"><a class="tag" href="/tags/%E7%94%B2">甲</a></li>
      <li class="freeforms"><a class="tag" href="/tags/%E6%A0%A1%E5%9B%AD">校园</a></li>
      <li class="freeforms"><a class="tag" href="/tags/%E6%97%A5%E5%B8%B8">日常</a></li>
    </ul>
  </div>
  <div class="summary module">
    <blockquote class="summary">
      <p>第一段摘要。</p>
      <p>第二段摘要。</p>
    </blockquote>
  </div>
  <div class="footer module">
    <p class="datetime">Updated: <time datetime="2026-12-20T08:00:00Z">2026-12-20</time></p>
    <dl class="stats">
      <dt class="language">Language:</dt><dd class="language">English</dd>
      <dt class="words">Words:</dt><dd class="words">12,345</dd>
      <dt class="chapters">Chapters:</dt><dd class="chapters">3/3</dd>
      <dt class="comments">Comments:</dt><dd class="comments">3</dd>
      <dt class="kudos">Kudos:</dt><dd class="kudos">456</dd>
      <dt class="hits">Hits:</dt><dd class="hits">7,890</dd>
      <dt class="bookmarks">Bookmarks:</dt><dd class="bookmarks">12</dd>
    </dl>
  </div>
</li>
<li id="work_86916277" class="work blurb group work-86916277 user-1002" role="article">
  <div class="header module">
    <h4 class="heading"><a href="/works/86916277">未完的长夜</a> by <a rel="author" href="/users/hanshan">寒山</a></h4>
    <h5 class="fandoms heading"><a class="tag" href="/tags/%E5%8E%9F%E5%88%9B">原创 / 中国文学</a></h5>
    <ul class="required-tags">
      <li><span class="rating-mature" title="Mature">Mature</span></li>
      <li><span class="warning-choosenotto" title="Choose Not To Use Archive Warnings">Choose Not To Use Archive Warnings</span></li>
      <li><span class="complete-no" title="Work in Progress">Work in Progress</span></li>
    </ul>
    <ul class="tags commas">
      <li class="freeforms"><a class="tag" href="/tags/%E6%82%AC%E7%96%91">悬疑</a></li>
    </ul>
  </div>
  <div class="summary module"><blockquote class="summary"><p>还没有写完。</p></blockquote></div>
  <div class="footer module">
    <p class="datetime">Updated: <time datetime="2026-12-21T09:30:00Z">2026-12-21</time></p>
    <dl class="stats">
      <dt class="language">Language:</dt><dd class="language">中文</dd>
      <dt class="words">Words:</dt><dd class="words">800</dd>
      <dt class="chapters">Chapters:</dt><dd class="chapters">1/5</dd>
      <dt class="kudos">Kudos:</dt><dd class="kudos">10</dd>
      <dt class="hits">Hits:</dt><dd class="hits">500</dd>
      <dt class="bookmarks">Bookmarks:</dt><dd class="bookmarks">0</dd>
    </dl>
  </div>
</li>
</ol>
<ol class="pagination">
  <li class="previous"><a href="/works/search?page=1">Previous</a></li>
  <li class="next"><a href="/works/search?page=3">Next</a></li>
</ol>
</body>
</html>
"""

WORK_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head><title>雪落无声 - Works | Archive of Our Own</title></head>
<body>
<div id="main" class="works-show region">
<div id="workskin">
  <div class="preface group">
    <h2 class="title heading">雪落无声</h2>
    <h3 class="byline heading">
      by <a rel="author" href="/users/qingning/pseuds/qingning">青柠</a>,
      <a rel="author" href="/users/hanshan/pseuds/hanshan">寒山</a>
    </h3>
    <div class="summary module" role="complementary">
      <h3 class="heading">Summary:</h3>
      <blockquote class="userstuff">
        <p>一场雪，两个人。</p>
        <p>以及没说出口的话。</p>
      </blockquote>
    </div>
    <div class="notes module" role="complementary">
      <h3 class="heading">Notes:</h3>
      <blockquote class="userstuff">
        <p>作者有话说：谢谢阅读。</p>
      </blockquote>
    </div>
  </div>
  <div class="wrapper">
    <dl class="work meta group">
      <dt class="rating tags">Rating:</dt>
      <dd class="rating tags"><ul class="commas"><li><a class="tag" href="/tags/Teen">Teen And Up Audiences</a></li></ul></dd>
      <dt class="warning tags">Archive Warning:</dt>
      <dd class="warning tags"><ul class="commas"><li><a class="tag" href="/tags/No-Warnings">No Archive Warnings Apply</a></li></ul></dd>
      <dt class="category tags">Category:</dt>
      <dd class="category tags"><ul class="commas"><li><a class="tag" href="/tags/Gen">Gen</a></li></ul></dd>
      <dt class="fandom tags">Fandom:</dt>
      <dd class="fandom tags"><ul class="commas"><li><a class="tag" href="/tags/Yuanchuang">原创 / 中国文学</a></li></ul></dd>
      <dt class="relationship tags">Relationship:</dt>
      <dd class="relationship tags"><ul class="commas"><li><a class="tag" href="/tags/A-B">A/B</a></li></ul></dd>
      <dt class="character tags">Character:</dt>
      <dd class="character tags"><ul class="commas"><li><a class="tag" href="/tags/Jia">甲</a></li></ul></dd>
      <dt class="freeform tags">Additional Tags:</dt>
      <dd class="freeform tags"><ul class="commas">
        <li><a class="tag" href="/tags/Campus">校园</a></li>
        <li><a class="tag" href="/tags/Slice">日常</a></li>
      </ul></dd>
      <dt class="language">Language:</dt>
      <dd class="language">English</dd>
    </dl>
    <dl class="stats">
      <dt class="published">Published:</dt><dd class="published">2025-01-02</dd>
      <dt class="status">Updated:</dt><dd class="status">2026-12-20</dd>
      <dt class="words">Words:</dt><dd class="words">12,345</dd>
      <dt class="chapters">Chapters:</dt><dd class="chapters">3/3</dd>
      <dt class="comments">Comments:</dt><dd class="comments">4</dd>
      <dt class="kudos">Kudos:</dt><dd class="kudos">456</dd>
      <dt class="bookmarks">Bookmarks:</dt><dd class="bookmarks">12</dd>
      <dt class="hits">Hits:</dt><dd class="hits">7,890</dd>
    </dl>
  </div>
  <div id="chapters" class="chapters module">
    <div class="chapter" id="chapter-9001">
      <div class="chapter preface group">
        <h3 class="title">第一章 初雪</h3>
      </div>
      <div class="userstuff module" role="article">
        <p>雪落下来的时候，街上很安静。</p>
        <p>她站在路灯下等他。</p>
      </div>
    </div>
  </div>
  <div id="feedback" class="feedback module">
    <form action="/works/86916276" method="get">
      <select id="selected_id" name="selected_id">
        <option value="9001" selected="selected">1. 初雪</option>
        <option value="9002">2. 深夜</option>
        <option value="9003">3. 归途</option>
      </select>
    </form>
  </div>
</div>
</div>
</body>
</html>
"""

CHAPTER_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head><title>雪落无声 - Chapter 2 - Archive of Our Own</title></head>
<body>
<div id="chapters" class="chapters module">
  <div class="chapter" id="chapter-9002">
    <div class="chapter preface group">
      <h3 class="title">第二章 深夜</h3>
      <div class="notes module">
        <h3 class="heading">Notes:</h3>
        <blockquote class="userstuff"><p>作者有话说，不该混进正文。</p></blockquote>
      </div>
    </div>
    <div class="userstuff module" role="article">
      <p>第一段 &amp; 实体 &#8212; &lt;tag&gt;。</p>
      <p>第二段<br/>换行后 &nbsp; 空格。</p>
    </div>
  </div>
</div>
</body>
</html>
"""

TOKEN = "p0|p1|7|p3|12|p5|p6|p7|p8|p9|FIXEDSALT.rest|tail"
CHALLENGE_HTML = f"""<!DOCTYPE html>
<html>
<head>
  <title>安全检查中…… | DokiNet</title>
  <script type="text/javascript">
    var TOKEN="{TOKEN}";
    var TRACE="trace-abc";
    var VERIFY="/__pin_uam/verify";
  </script>
</head>
<body>安全检查中，请稍候。</body>
</html>
"""

BOT_PAGE = (
    "The bot servers are currently overloaded, please try again later. "
    "You are seeing this page because our systems think you may be a robot. "
    "If you are not a robot, this could be due to using a VPN or proxy."
)

# ---------------------------------------------------------------- fakes


class FakeResponse:
    def __init__(self, text: str = "", status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code


class FakeCookies:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def set(self, name: str, value: str) -> None:
        self.store[name] = value

    def get(self, name: str, default: Any = None) -> Any:
        return self.store.get(name, default)


class FakeSession:
    """Scripted transport: records every call, delegates to ``handler``."""

    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.headers: dict[str, str] = {}
        self.cookies = FakeCookies()
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, timeout: Any = None) -> FakeResponse:
        self.calls.append({"method": "GET", "url": url, "timeout": timeout})
        return self.handler(self, "GET", url, None)

    def post(self, url: str, json: Any = None, timeout: Any = None) -> FakeResponse:
        self.calls.append({
            "method": "POST", "url": url, "json": json, "timeout": timeout,
        })
        return self.handler(self, "POST", url, json)


def _path(url: str) -> str:
    parsed = urlparse(url)
    return parsed.path + (("?" + parsed.query) if parsed.query else "")


def _client(handler: Any, mirrors: list[str] | None = None,
            **kwargs: Any) -> tuple[Ao3Client, FakeSession]:
    session = FakeSession(handler)
    kwargs.setdefault("min_interval", 0)
    client = Ao3Client(mirrors or ["https://mirror-a.test"], session=session, **kwargs)
    return client, session


# ---------------------------------------------------------------- search


def test_search_parses_list_html_and_query() -> None:
    def handler(session: FakeSession, method: str, url: str, payload: Any) -> FakeResponse:
        assert method == "GET"
        return FakeResponse(SEARCH_HTML)

    client, _ = _client(handler)
    out = client.search("雪落", page=2, sort="kudos_count")
    assert out["success"] is True
    assert out["error"] == ""
    assert out["mirror"] == "https://mirror-a.test"
    assert out["has_more"] is True
    rows = out["results"]
    assert len(rows) == 2

    first = rows[0]
    assert first["id"] == 86916276
    assert first["title"] == "雪落无声"
    assert first["author"] == "青柠"
    assert first["fandoms"] == ["原创 / 中国文学"]
    assert first["tags"] == ["A/B", "甲", "校园", "日常"]
    assert first["rating"] == "Teen And Up Audiences"
    assert first["warnings"] == ["No Archive Warnings Apply"]
    assert first["status"] == "Complete Work"
    assert first["language"] == "English"
    assert first["updated"] == "2026-12-20"
    assert first["summary"] == "第一段摘要。\n\n第二段摘要。"
    assert first["words"] == 12345
    assert first["kudos"] == 456
    assert first["hits"] == 7890
    assert first["bookmarks"] == 12
    assert first["chapters"] == "3/3"

    second = rows[1]
    assert second["id"] == 86916277
    assert second["title"] == "未完的长夜"
    assert second["author"] == "寒山"
    assert second["rating"] == "Mature"
    assert second["warnings"] == ["Choose Not To Use Archive Warnings"]
    assert second["status"] == "Work in Progress"
    assert second["language"] == "中文"
    assert second["summary"] == "还没有写完。"
    assert second["chapters"] == "1/5"
    assert second["words"] == 800
    assert second["hits"] == 500

    url = client._session.calls[0]["url"]  # noqa: SLF001
    query = parse_qs(urlparse(url).query)
    assert query["work_search[query]"] == ["雪落"]
    assert query["work_search[sort_column]"] == ["kudos_count"]
    assert query["page"] == ["2"]
    assert urlparse(url).path == "/works/search"


def test_search_with_fandom_filter_adds_fandom_names() -> None:
    client, _ = _client(lambda *args: FakeResponse(SEARCH_HTML))
    out = client.search("", page=1, fandom="鸣潮 | Wuthering Waves (Video Game)")
    assert out["success"] is True
    url = client._session.calls[0]["url"]  # noqa: SLF001
    query = parse_qs(urlparse(url).query)
    assert query["work_search[fandom_names]"] == ["鸣潮 | Wuthering Waves (Video Game)"]
    assert urlparse(url).path == "/works/search"


def test_browse_fandom_hits_tag_works_sorted_latest() -> None:
    client, _ = _client(lambda *args: FakeResponse(SEARCH_HTML))
    out = client.browse("原神 | Genshin Impact (Video Game)", page=2, sort="updated")
    assert out["success"] is True
    assert len(out["results"]) == 2
    url = client._session.calls[0]["url"]  # noqa: SLF001
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert unquote(parsed.path) == "/tags/原神 | Genshin Impact (Video Game)/works"
    assert query["work_search[sort_column]"] == ["revised_at"]
    assert query["work_search[sort_direction]"] == ["desc"]
    assert query["page"] == ["2"]


def test_browse_fandom_falls_back_to_search_when_tag_404() -> None:
    calls: list[str] = []

    def handler(session: FakeSession, method: str, url: str, payload: Any) -> FakeResponse:
        calls.append(url)
        if "/tags/" in url:
            return FakeResponse("not found", 404)
        return FakeResponse(SEARCH_HTML)

    client, _ = _client(handler)
    out = client.browse("原神", page=1)
    assert out["success"] is True
    assert len(calls) == 2
    fallback = urlparse(calls[1])
    assert fallback.path == "/works/search"
    assert parse_qs(fallback.query)["work_search[fandom_names]"] == ["原神"]


def test_search_has_more_false_without_next_link() -> None:
    html = SEARCH_HTML.replace('class="next"', 'class="only-previous"')
    parsed = parse_search(html)
    assert parsed["has_more"] is False
    assert len(parsed["results"]) == 2


# ---------------------------------------------------------------- work detail


def test_work_parses_detail_and_chapter_list() -> None:
    def handler(session: FakeSession, method: str, url: str, payload: Any) -> FakeResponse:
        assert method == "GET"
        return FakeResponse(WORK_HTML)

    client, session = _client(handler)
    out = client.work(86916276)
    assert out["success"] is True
    assert out["error"] == ""
    assert out["id"] == 86916276
    assert out["title"] == "雪落无声"
    assert out["author"] == "青柠, 寒山"
    assert out["authors"] == ["青柠", "寒山"]
    assert out["summary"] == "一场雪，两个人。\n\n以及没说出口的话。"
    assert out["notes"] == "作者有话说：谢谢阅读。"
    tags = out["tags"]
    assert tags["rating"] == "Teen And Up Audiences"
    assert tags["warnings"] == ["No Archive Warnings Apply"]
    assert tags["relationships"] == ["A/B"]
    assert tags["characters"] == ["甲"]
    assert tags["freeform"] == ["校园", "日常"]
    assert tags["fandoms"] == ["原创 / 中国文学"]
    assert out["language"] == "English"
    assert out["words"] == 12345
    assert out["chapters_total"] == 3
    assert out["kudos"] == 456
    assert out["hits"] == 7890
    assert out["bookmarks"] == 12
    assert out["published"] == "2025-01-02"
    assert out["updated"] == "2026-12-20"
    assert out["chapter_list"] == [
        {"id": 9001, "title": "初雪", "index": 1},
        {"id": 9002, "title": "深夜", "index": 2},
        {"id": 9003, "title": "归途", "index": 3},
    ]
    assert _path(session.calls[0]["url"]) == "/works/86916276?view_adult=true"


def test_work_rejects_bad_id_without_request() -> None:
    client, session = _client(lambda *args: pytest.fail("不该发请求"))
    out = client.work("not-a-number")
    assert out["success"] is False
    assert out["error"] == "作品 ID 无效"
    assert session.calls == []


# ---------------------------------------------------------------- chapter


def test_chapter_parses_text_title_and_entities() -> None:
    def handler(session: FakeSession, method: str, url: str, payload: Any) -> FakeResponse:
        assert method == "GET"
        return FakeResponse(CHAPTER_HTML)

    client, session = _client(handler)
    out = client.chapter(86916276, 9002)
    assert out["success"] is True
    assert out["title"] == "第二章 深夜"
    assert out["text"] == "第一段 & 实体 — <tag>。\n\n第二段\n换行后 空格。"
    assert "作者有话说" not in out["text"]
    assert _path(session.calls[0]["url"]) == "/works/86916276/chapters/9002?view_adult=true"


def test_chapter_without_id_uses_first_chapter_of_work_page() -> None:
    def handler(session: FakeSession, method: str, url: str, payload: Any) -> FakeResponse:
        return FakeResponse(WORK_HTML)

    client, session = _client(handler)
    out = client.chapter(86916276)
    assert out["success"] is True
    assert out["title"] == "第一章 初雪"
    assert out["text"] == "雪落下来的时候，街上很安静。\n\n她站在路灯下等他。"
    assert _path(session.calls[0]["url"]) == "/works/86916276?view_adult=true"


def test_chapter_rejects_bad_ids() -> None:
    client, session = _client(lambda *args: pytest.fail("不该发请求"))
    bad_work = client.chapter("xxx")
    assert bad_work["success"] is False
    assert bad_work["error"] == "作品 ID 无效"
    bad_chapter = client.chapter(86916276, "abc")
    assert bad_chapter["success"] is False
    assert bad_chapter["error"] == "章节 ID 无效"
    assert session.calls == []


ANNOUNCEMENT = (
    "AO3 is now up! No data has been deleted. Some features have been "
    "temporarily disabled to allow us to bring the site back earlier than "
    "the four-week mark."
)


def _banner_html(inner: str) -> str:
    """整页壳子：页头挂着全站公告（里面也有 div.userstuff），正文在中间。"""
    return (
        "<!DOCTYPE html><html><body>"
        "<header><div class=\"alert announcement group\" id=\"admin-banner\">"
        "<div class=\"userstuff\"><p>" + ANNOUNCEMENT + "</p></div></div></header>"
        "<div id=\"main\">" + inner + "</div></body></html>"
    )


def test_site_announcement_is_never_taken_as_chapter_text() -> None:
    html = _banner_html(WORK_HTML.replace("<!DOCTYPE html>", "")
                        .replace("<html lang=\"zh-CN\">", "")
                        .replace("<head><title>雪落无声 - Archive of Our Own</title></head>", "")
                        .replace("<body>", "").replace("</body>", "")
                        .replace("</html>", ""))
    out = parse_chapter(html)
    assert "AO3 is now up" not in out["text"]
    assert out["text"] == "雪落下来的时候，街上很安静。\n\n她站在路灯下等他。"
    assert out["title"] == "第一章 初雪"


def test_chapter_page_without_work_content_does_not_fall_back_to_the_banner() -> None:
    """登录墙/受限页：没有章节区域，只有页头公告时应该报找不到正文。"""
    html = _banner_html("<p>This work is only visible to logged-in users.</p>")
    with pytest.raises(ValueError, match="未找到章节正文"):
        parse_chapter(html)


def test_work_page_with_only_a_preface_does_not_return_the_banner() -> None:
    """有 #workskin 但没有 div.userstuff 正文时，不能退到页头的 userstuff。"""
    inner = (
        "<div id=\"workskin\"><div class=\"preface group\">"
        "<h2 class=\"title heading\">标题</h2>"
        "<div class=\"summary module\"><blockquote class=\"userstuff\">"
        "<p>摘要不该当正文。</p></blockquote></div></div></div>"
    )
    html = _banner_html(inner)
    with pytest.raises(ValueError, match="未找到章节正文"):
        parse_chapter(html)


def test_chapter_picks_body_inside_chapters_not_an_earlier_userstuff() -> None:
    inner = (
        "<div id=\"workskin\">"
        "<div class=\"summary module\"><div class=\"userstuff module\">"
        "<p>作品摘要</p></div></div>"
        "<div id=\"chapters\"><div class=\"chapter\" id=\"chapter-1\">"
        "<div class=\"userstuff module\" role=\"article\">"
        "<p>真正的正文。</p></div></div></div></div>"
    )
    out = parse_chapter(_banner_html(inner))
    assert out["text"] == "真正的正文。"


def test_client_chapter_reports_missing_body_instead_of_the_banner() -> None:
    html = _banner_html("<p>This work is only visible to logged-in users.</p>")
    client, _ = _client(lambda *args: FakeResponse(html))
    out = client.chapter(86916276, 9002)
    assert out["success"] is False
    assert "未找到章节正文" in out["error"]
    assert "AO3 is now up" not in out["error"]


# ---------------------------------------------------------------- mirrors


def test_429_falls_back_and_remembers_working_mirror() -> None:
    calls: list[tuple[str, str]] = []

    def handler(session: FakeSession, method: str, url: str, payload: Any) -> FakeResponse:
        host = urlparse(url).netloc
        calls.append((host, _path(url)))
        if host == "mirror-a.test":
            return FakeResponse(json.dumps({"ok": False, "retry_after_ms": 1500}), 429)
        return FakeResponse(SEARCH_HTML)

    client = Ao3Client(
        ["https://mirror-a.test", "https://mirror-b.test"],
        session=FakeSession(handler), min_interval=0,
    )
    path = "/works/search?work_search%5Bquery%5D=x"
    client._fetch(path)  # noqa: SLF001
    out = client.search("x")
    assert out["success"] is True
    assert out["mirror"] == "https://mirror-b.test"
    assert out["results"][0]["id"] == 86916276
    assert client.last_error == ""
    # 第一次 a 失败换 b；第二次直接先试上次成功的 b，不再打 a。
    search_path = "/works/search?work_search%5Bquery%5D=x"
    assert calls == [
        ("mirror-a.test", path),
        ("mirror-b.test", path),
        ("mirror-b.test", search_path),
    ]


def test_all_mirrors_fail_reports_each_reason() -> None:
    def handler(session: FakeSession, method: str, url: str, payload: Any) -> FakeResponse:
        if "mirror-a.test" in url:
            return FakeResponse('{"ok":false,"error":"rate limited","retry_after_ms":1500}', 429)
        return FakeResponse(BOT_PAGE, 200)

    client, session = _client(
        handler, mirrors=["https://mirror-a.test", "https://mirror-b.test"],
    )
    out = client.search("雪")
    assert out["success"] is False
    assert out["results"] == []
    assert out["has_more"] is False
    assert out["mirror"] == ""
    error = out["error"]
    assert "mirror-a.test" in error and "429" in error and "1500" in error
    assert "mirror-b.test" in error and "机器人" in error
    assert client.last_error == error
    assert [urlparse(call["url"]).netloc for call in session.calls] == [
        "mirror-a.test", "mirror-b.test",
    ]


def test_network_error_falls_back_to_next_mirror() -> None:
    def handler(session: FakeSession, method: str, url: str, payload: Any) -> FakeResponse:
        if "mirror-a.test" in url:
            raise ConnectionError("connection reset by peer")
        return FakeResponse(WORK_HTML)

    client, _ = _client(
        handler, mirrors=["https://mirror-a.test", "https://mirror-b.test"],
    )
    out = client.work(86916276)
    assert out["success"] is True
    assert out["mirror"] == "https://mirror-b.test"
    assert out["title"] == "雪落无声"


# ---------------------------------------------------------------- DokiNet PoW


def test_leading_zero_bits_rules() -> None:
    assert leading_zero_bits_hex("0f") == 4
    assert leading_zero_bits_hex("1f") == 3
    assert leading_zero_bits_hex("2f") == 2
    assert leading_zero_bits_hex("7f") == 1
    assert leading_zero_bits_hex("8f") == 0
    assert leading_zero_bits_hex("0001") == 15
    assert leading_zero_bits(b"\x00\x00\x80") == 16
    assert leading_zero_bits(b"\x00\x20") == 10


def test_parse_challenge_and_solve_pow() -> None:
    challenge = parse_challenge(CHALLENGE_HTML)
    assert challenge == {
        "token": TOKEN,
        "trace": "trace-abc",
        "verify": "/__pin_uam/verify",
        "wait_ms": 7,
        "bits": 12,
        "salt": "FIXEDSALT",
    }
    nonce = solve_pow("FIXEDSALT", 12)
    assert nonce.isdigit()
    digest = hashlib.sha256(f"FIXEDSALT:{nonce}".encode()).digest()
    assert leading_zero_bits(digest) >= 12
    hexdigest = hashlib.sha256(f"FIXEDSALT:{nonce}".encode()).hexdigest()
    assert leading_zero_bits_hex(hexdigest) >= 12
    assert parse_challenge("<html><body>没有脚本</body></html>") is None


def test_dokinet_challenge_is_solved_once_and_cookie_reused(monkeypatch: Any) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(ao3_module, "_sleep", lambda seconds: sleeps.append(seconds))
    posted: list[dict[str, Any]] = []

    def handler(session: FakeSession, method: str, url: str, payload: Any) -> FakeResponse:
        if method == "GET":
            if session.cookies.get("pin_uam_pass") == "ok":
                return FakeResponse(SEARCH_HTML)
            return FakeResponse(CHALLENGE_HTML)
        assert url == "https://mirror-a.test/__pin_uam/verify"
        posted.append(payload)
        assert payload["token"] == TOKEN
        assert payload["trace"] == "trace-abc"
        assert payload["solution"] == solve_pow("FIXEDSALT", 12)
        digest = hashlib.sha256(
            f"FIXEDSALT:{payload['solution']}".encode()
        ).hexdigest()
        assert leading_zero_bits_hex(digest) >= 12
        session.cookies.set("pin_uam_pass", "ok")
        return FakeResponse('{"ok":true}', 200)

    client, session = _client(handler)
    out = client.search("雪落")
    assert out["success"] is True
    assert [call["method"] for call in session.calls] == ["GET", "POST", "GET"]
    assert len(posted) == 1
    assert sleeps == [pytest.approx(0.007)]

    # 同一个 session 里 cookie 已存在：第二次直接拿内容，不再解 PoW。
    again = client.search("雪落")
    assert again["success"] is True
    assert [call["method"] for call in session.calls] == ["GET", "POST", "GET", "GET"]
    assert sleeps == [pytest.approx(0.007)]


def test_dokinet_expired_verify_refetches_challenge(monkeypatch: Any) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(ao3_module, "_sleep", lambda seconds: sleeps.append(seconds))
    verify_calls = 0

    def handler(session: FakeSession, method: str, url: str, payload: Any) -> FakeResponse:
        nonlocal verify_calls
        if method == "GET":
            if session.cookies.get("pin_uam_pass") == "ok":
                return FakeResponse(SEARCH_HTML)
            return FakeResponse(CHALLENGE_HTML)
        verify_calls += 1
        if verify_calls == 1:
            return FakeResponse('{"ok":false,"error":"expired"}', 409)
        session.cookies.set("pin_uam_pass", "ok")
        return FakeResponse('{"ok":true}', 200)

    client, session = _client(handler)
    out = client.search("雪落")
    assert out["success"] is True
    assert verify_calls == 2
    assert [call["method"] for call in session.calls] == [
        "GET", "POST", "GET", "POST", "GET",
    ]
    assert sleeps == [pytest.approx(0.007), pytest.approx(0.007)]


# ---------------------------------------------------------------- store


def test_favorite_round_trip_and_reload(tmp_path: Any) -> None:
    path = tmp_path / "ao3.json"
    store = Ao3Store(path)
    assert store.path == path
    assert store.is_favorite(86916276) is False
    meta = {
        "title": "雪落无声",
        "author": "青柠",
        "fandoms": ["原创 / 中国文学"],
        "tags": ["A/B", "甲", "校园"],
        "rating": "Teen And Up Audiences",
        "warnings": ["No Archive Warnings Apply"],
        "summary": "一场雪，两个人。",
        "language": "English",
        "words": 12345,
        "chapters": 3,
        "kudos": 456,
        "hits": 7890,
        "bookmarks": 12,
        "updated": "2026-12-20",
    }
    assert store.set_favorite(86916276, True, meta) is True
    assert store.is_favorite(86916276) is True
    assert store.is_favorite("86916276") is True
    entry = store.favorites()[0]
    assert entry["id"] == "86916276"
    assert entry["title"] == "雪落无声"
    assert entry["fandoms"] == ["原创 / 中国文学"]
    assert entry["chapters"] == 3
    assert entry["words"] == 12345
    assert isinstance(entry["added"], float)

    again = Ao3Store(path)
    assert again.is_favorite(86916276) is True
    assert again.favorites()[0]["tags"] == ["A/B", "甲", "校园"]

    assert again.set_favorite(86916276, False) is True
    assert again.is_favorite(86916276) is False
    assert Ao3Store(path).favorites() == []


def test_favorite_updates_keeps_added_time_and_rejects_bad_id(tmp_path: Any) -> None:
    store = Ao3Store(tmp_path / "ao3.json")
    assert store.set_favorite("", True) is False
    assert store.set_favorite("abc", True) is False
    assert store.set_favorite(None, True) is False
    assert store.set_favorite(-1, True) is False
    assert store.set_favorite(1, True, {"title": "旧标题", "added": 100.5}) is True
    assert store.set_favorite(1, True, {"title": "新标题", "added": 999.0}) is True
    favorites = store.favorites()
    assert len(favorites) == 1
    assert favorites[0]["title"] == "新标题"
    assert favorites[0]["added"] == 100.5


def test_favorites_capped_at_1000_and_merge(tmp_path: Any) -> None:
    path = tmp_path / "ao3.json"
    rows = [
        {"id": str(index), "title": f"作品 {index}"}
        for index in range(MAX_FAVORITES + 5)
    ]
    path.write_text(json.dumps({"favorites": rows}, ensure_ascii=False), encoding="utf-8")
    store = Ao3Store(path)
    assert len(store.favorites()) == MAX_FAVORITES
    assert MAX_FAVORITES == 1000
    assert store.set_favorite("999999", True, {"title": "满了"}) is False
    assert store.is_favorite("999999") is False

    fresh = Ao3Store(tmp_path / "fresh.json")
    added = fresh.merge_favorites([
        {"id": 11, "title": "甲", "fandoms": ["F"]},
        {"work_id": "12", "title": "乙", "tags": "x, y, x"},
        {"id": "11", "title": "重复"},
        {"id": "bad", "title": "坏行"},
        "not-a-dict",
    ])
    assert added == 2
    assert [row["id"] for row in fresh.favorites()] == ["11", "12"]
    assert fresh.favorites()[1]["tags"] == ["x", "y"]
    assert fresh.merge_favorites([{"id": "11"}]) == 0
    state = fresh.exportable_state()
    assert state == {"favorites": fresh.favorites(), "fandoms": []}
    assert Ao3Store(tmp_path / "fresh.json").exportable_state() == state
