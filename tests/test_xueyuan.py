"""Micro Xueyuan：站点地址、登录串、离线库、同步队列和界面接线。"""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

import pytest

from src.core.xueyuan import (
    OFFICIAL_SITE,
    XueYuanBundle,
    XueYuanClient,
    XueYuanError,
    XueYuanOffline,
    XueYuanStore,
    build_deep_link,
    build_secret,
    grade_question,
    normalize_site_url,
    parse_login_text,
)

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "src" / "gui" / "assets"
PLUGIN_ID = "xueyuan.plugin.skyc8266.sketchpad"


@pytest.fixture()
def store(isolated_home):
    from src.config import get_settings

    return XueYuanStore(get_settings().config_path.parent / "xueyuan.json")


@pytest.fixture()
def offline(store):
    return XueYuanOffline(store)


class FakeSyncClient:
    def __init__(self, fail_types=None):
        self.calls = []
        self.fail_types = set(fail_types or [])
        self.next_id = 100
        self.todo_ids = {}
        self.list_ids = {}

    def sync(self, token, ops):
        self.calls.append(ops)
        results = []
        for op in ops:
            if op["type"] in self.fail_types:
                results.append({"id": op["op_id"], "ok": False, "error": "network"})
                continue
            data = {}
            if op["type"] == "todo_create":
                self.next_id += 1
                self.todo_ids[str(op.get("local_id"))] = self.next_id
                data = {"item": {"id": self.next_id, "title": op.get("title"), "is_done": False}}
            elif op["type"] == "todo_list_create":
                self.next_id += 1
                self.list_ids[str(op.get("local_id"))] = self.next_id
                data = {"list": {"id": self.next_id, "name": op.get("name")}}
            elif op["type"] in ("todo_toggle", "todo_update", "todo_delete"):
                if op.get("id") not in self.todo_ids.values():
                    results.append({"id": op["op_id"], "ok": False, "error": "这条待办不存在"})
                    continue
            elif op["type"] == "practice":
                data = {"record_id": 9}
            results.append({"id": op["op_id"], "ok": True, "data": data})
        return {"ok": True, "results": results}


# ---- 站点地址与登录串 -------------------------------------------------------


def test_site_url_normalization():
    assert normalize_site_url("xueyuan.skyc8266.uk") == "https://xueyuan.skyc8266.uk"
    assert normalize_site_url("https://xueyuan.skyc8266.uk/") == "https://xueyuan.skyc8266.uk"
    assert normalize_site_url(" http://127.0.0.1:8123 ") == "http://127.0.0.1:8123"
    assert normalize_site_url("https://example.test/sub/") == "https://example.test/sub"
    assert OFFICIAL_SITE == "https://xueyuan.skyc8266.uk"
    for bad in ("", "   ", "https://", "not-a-domain"):
        with pytest.raises(XueYuanError):
            normalize_site_url(bad)


def test_login_text_roundtrip():
    secret = build_secret("https://xueyuan.skyc8266.uk", "abc123")
    assert secret.startswith("xysky1.")
    assert parse_login_text(secret) == ("https://xueyuan.skyc8266.uk", "abc123")

    link = build_deep_link("https://xueyuan.skyc8266.uk", "abc123")
    assert link.startswith("skycmedia://xueyuan/login?code=abc123")
    assert parse_login_text(link) == ("https://xueyuan.skyc8266.uk", "abc123")

    assert parse_login_text("deadbeef" * 6) == (None, "deadbeef" * 6)
    with pytest.raises(XueYuanError):
        parse_login_text("")
    with pytest.raises(XueYuanError):
        parse_login_text("xysky1.broken")


# ---- 离线判分 ---------------------------------------------------------------


def _q(question_id=1, qtype="single", **extra):
    base = {"id": question_id, "type": qtype, "score": 5, "options": [], "blanks": [], "analysis_md": "解析"}
    base.update(extra)
    return base


def test_grading_single_and_multiple():
    single = _q(options=[{"label": "A", "is_correct": False}, {"label": "B", "is_correct": True}])
    assert grade_question(single, "B")["correct"] is True
    assert grade_question(single, "A")["correct"] is False
    assert grade_question(single, "")["correct"] is False

    multiple = _q(qtype="multiple", options=[
        {"label": "A", "is_correct": True}, {"label": "B", "is_correct": False}, {"label": "C", "is_correct": True},
    ])
    assert grade_question(multiple, ["C", "A"])["correct"] is True
    assert grade_question(multiple, ["A"])["correct"] is False


def test_grading_judge_and_fill():
    judge = _q(qtype="judge", options=[{"label": "对", "is_correct": True}])
    assert grade_question(judge, "true")["correct"] is True
    assert grade_question(judge, "错误")["correct"] is False
    no_key = _q(qtype="judge")
    assert grade_question(no_key, "true")["correct"] is None

    fill = _q(qtype="fill", blanks=[{"index": 0, "answer": "2", "accepted": ["二"]}])
    assert grade_question(fill, {"0": "2"})["correct"] is True
    assert grade_question(fill, {"0": "二"})["correct"] is True
    assert grade_question(fill, {"0": "3"})["correct"] is False

    short = _q(qtype="short")
    assert grade_question(short, "自己的话")["correct"] is None


# ---- 离线库、插件与同步 -----------------------------------------------------


def test_offline_download_and_overview(offline, store, tmp_path):
    site = "https://xueyuan.test"
    offline.reset_for_site(site)
    offline.apply_overview({
        "user": {"id": 7, "username": "star"},
        "generated_at": "2026-12-25T10:00:00+08:00",
        "courses": [{"slug": "math-8", "title": "数学"}],
        "banks": [{"id": 2, "title": "题库"}],
        "library": [{"id": 3, "title": "讲义", "filename": "讲义.pdf", "size_bytes": 4}],
        "plugins": [{"id": PLUGIN_ID, "name": "几何画板"}],
        "game": {"size": 15, "min_words": 3, "words": [{"word": "apple", "clue": "苹果"}], "pairs": []},
        "notes": [{"key": "n1", "value": "server", "updated_at": "2026-12-25"}],
        "todos": {"lists": [], "items": [{"id": 1, "title": "作业", "is_done": False}]},
        "checkin": {"checked_in": True, "streak": 2, "total_days": 5},
    }, site)

    offline.save_course({"course": {"slug": "math-8", "title": "数学"}, "chapters": [{"title": "一章", "lessons": [{"id": 1}]}]})
    offline.save_bank({"bank": {"id": 2, "title": "题库"}, "questions": [_q(11, options=[{"label": "A", "is_correct": True}])]})
    offline.save_library({"id": 3, "title": "讲义", "filename": "讲义.pdf"}, b"data")
    assert offline.library_file_path("3") is not None
    assert offline.library_file_path("3").read_bytes() == b"data"

    state = offline.state()
    assert state["downloaded"]["courses"][0]["slug"] == "math-8"
    assert state["downloaded"]["banks"][0]["question_count"] == 1
    assert state["downloaded"]["library"][0]["filename"] == "讲义.pdf"
    assert state["notes"][0]["value"] == "server"
    assert state["checkin"]["streak"] == 2

    assert offline.remove_download("course", "math-8") is True
    assert offline.course("math-8") is None
    assert offline.remove_download("library", "3") is True
    assert offline.library_file_path("3") is None


def test_offline_update_check_flags_changed_downloads(offline):
    site = "https://xueyuan.test"
    offline.reset_for_site(site)
    overview = {
        "user": {"id": 7},
        "generated_at": "2026-12-30T10:00:00+08:00",
        "courses": [{"slug": "math-8", "title": "数学", "updated_at": "2026-12-30", "revision": "r1"}],
        "banks": [{"id": 2, "title": "题库", "updated_at": "2026-12-30", "revision": "b1"}],
        "library": [{"id": 3, "title": "讲义", "filename": "讲义.pdf", "size_bytes": 4,
                     "updated_at": "2026-12-30", "revision": "l1"}],
        "plugins": [{"id": PLUGIN_ID, "name": "几何画板", "version": "1.0", "revision": "p1",
                     "entry": {"label": "几何画板", "page": "index"}}],
        "game": {"words": [], "pairs": []},
        "notes": [], "todos": {"lists": [], "items": []}, "checkin": {},
    }
    offline.apply_overview(overview, site)
    offline.save_course({"course": {"slug": "math-8", "title": "数学"}, "chapters": [],
                         "revision": "r1"})
    offline.save_bank({"bank": {"id": 2, "title": "题库"}, "questions": [], "revision": "b1"})
    offline.save_library({"id": 3, "title": "讲义", "filename": "讲义.pdf", "revision": "l1"}, b"data")
    offline.save_plugin({
        "plugin": {"id": PLUGIN_ID, "name": "几何画板", "version": "1.0"},
        "pages": [{"name": "index", "html": "<div>board</div>"},
                  {"name": "board", "html": "<div>board</div>"}],
        "entry": {"label": "几何画板", "page": "index"},
        "revision": "p1", "styles": [], "files": [],
    })
    state = offline.state()
    assert state["updates"] == []
    plugin = state["downloaded"]["plugins"][0]
    assert plugin["entry"] == {"label": "几何画板", "page": "index"}
    assert plugin["revision"] == "p1"

    overview["courses"][0].update({"title": "数学 新版", "revision": "r2"})
    offline.apply_overview(overview, site)
    updates = offline.state()["updates"]
    assert len(updates) == 1
    assert updates[0]["kind"] == "course" and updates[0]["key"] == "math-8"
    assert updates[0]["cloud_revision"] == "r2"
    # The local copy is untouched until the user chooses to update.
    assert offline.course("math-8")["course"]["title"] == "数学"

    offline.save_course({"course": {"slug": "math-8", "title": "数学 新版"}, "chapters": [],
                         "revision": "r2"})
    assert offline.state()["updates"] == []


def test_offline_legacy_download_is_flagged_for_first_revision(offline):
    site = "https://xueyuan.test"
    offline.reset_for_site(site)
    offline.apply_overview({
        "user": {"id": 1},
        "banks": [{"id": 2, "title": "题库", "revision": "b1"}],
        "courses": [], "library": [], "plugins": [],
        "game": {"words": [], "pairs": []}, "notes": [],
        "todos": {"lists": [], "items": []}, "checkin": {},
    }, site)
    offline.save_bank({"bank": {"id": 2, "title": "题库"}, "questions": []})
    updates = offline.state()["updates"]
    assert len(updates) == 1 and updates[0]["kind"] == "bank"
    assert updates[0]["local_revision"] == ""


def test_plugin_bundle_is_rewritten_for_offline(offline):
    offline.reset_for_site("https://xueyuan.test")
    html = (
        '<div id="board"></div>'
        f'<script src="/plugin-asset?plugin={PLUGIN_ID}&amp;path=assets%2Fjs%2Fapp.js&amp;v=9"></script>'
        f'<script type="importmap">{{"imports":{{"three":"/plugin-asset?plugin={PLUGIN_ID}&path=assets%2Fvendor%2Fthree.js&v=1"}}}}</script>'
    )
    bundle = {
        "plugin": {"id": PLUGIN_ID, "name": "几何画板", "version": "1.1.1", "description": "画板"},
        "pages": [{"name": "index", "path": "/", "layout": "focus", "html": html}],
        "styles": ["assets/style.css"],
        "files": [
            {"path": "assets/js/app.js", "b64": base64.b64encode(b"console.log('board')").decode()},
            {"path": "assets/style.css", "b64": base64.b64encode(b".board{}").decode()},
            {"path": "assets/vendor/three.js", "b64": base64.b64encode(b"export const THREE = {};").decode()},
        ],
    }
    saved = offline.save_plugin(bundle)
    assert saved["id"] == PLUGIN_ID

    page_path = offline.plugin_page_path(PLUGIN_ID, "index")
    assert page_path is not None and page_path.is_file()
    page = page_path.read_text(encoding="utf-8")
    assert "../assets/js/app.js" in page
    assert "../assets/vendor/three.js" in page
    assert "/plugin-asset" not in page
    assert "../assets/style.css" in page
    assert "window.SK_CONFIG" in page and "offline: true" in page
    assert "xueyuan_plugin_offline_api" in page

    requests = []
    assert offline.plugin_offline_api(PLUGIN_ID, "/save", "POST", {"title": "第一张", "content": '{"doc":1}'})["ok"]
    saved_id = list(offline.plugin_offline_api(PLUGIN_ID, "/list", "GET", None)["items"])[0]["id"]
    requests.append(saved_id)
    loaded = offline.plugin_offline_api(PLUGIN_ID, f"/load?item={saved_id}", "GET", None)
    assert loaded["ok"] and loaded["kind"] == "json"
    assert json.loads(loaded["item"]["content"])["doc"] == 1
    assert offline.plugin_offline_api(PLUGIN_ID, f"/api/library/items/{saved_id}", "DELETE", None)["ok"]
    assert offline.plugin_offline_api(PLUGIN_ID, "/list", "GET", None)["items"] == []
    assert offline.plugin_offline_api(PLUGIN_ID, "/unknown", "GET", None)["ok"] is False


def test_offline_actions_are_queued_and_synced(offline):
    offline.reset_for_site("https://xueyuan.test")
    offline.apply_overview({"user": {"id": 7}, "notes": [], "todos": {"lists": [], "items": []}, "checkin": {}}, "https://xueyuan.test")
    offline.save_bank({
        "bank": {"id": 2, "title": "题库"},
        "questions": [
            _q(11, options=[{"label": "A", "is_correct": True}, {"label": "B", "is_correct": False}]),
            _q(12, qtype="judge", options=[{"label": "错", "is_correct": True}]),
        ],
    })
    offline.set_progress(1, {"status": "reading", "progress_pct": 10, "time_spent_sec": 5})
    entry = offline.set_progress(1, {"status": "completed", "progress_pct": 100, "time_spent_sec": 25})
    assert entry["status"] == "completed" and entry["time_spent_sec"] == 30
    offline.save_note("错题", "这是一条笔记")
    list_entry = offline.todo_list_create("作业", "blue")
    todo = offline.todo_create({"title": "写数学", "list_id": list_entry["id"], "priority": 1})
    offline.todo_toggle(todo["id"], True)
    assert offline.checkin()["already"] is False
    practice = offline.submit_practice([11, 12], {"11": ["A"], "12": "false"}, 20)
    assert practice["correct_count"] == 2 and practice["total_score"] == 10
    offline.submit_game("crossword", 3, 40, {"total": 5})

    queue = offline.queue()
    types = [op["type"] for op in queue]
    assert types[:3] == ["progress", "progress", "user_data"]
    assert "todo_list_create" in types and "todo_create" in types and "todo_toggle" in types
    assert types.count("checkin") == 1 and "practice" in types and "game_result" in types

    client = FakeSyncClient()
    summary = offline.sync(client, "xysk_test")
    assert summary["failed"] == 0 and summary["auth_failed"] is False
    assert summary["ok"] == len(queue) and offline.pending_count() == 0
    assert any(op["type"] == "todo_toggle" and isinstance(op.get("id"), str) and op["id"].startswith("tmp-") for op in client.calls[0]) is False
    sent_ops = [op for call in client.calls for op in call]
    toggle = next(op for op in sent_ops if op["type"] == "todo_toggle")
    assert isinstance(toggle["id"], int) and toggle["id"] >= 100
    todos = offline.todos()
    assert any(isinstance(it["id"], int) and it["id"] >= 100 for it in todos["items"])
    assert all(isinstance(it["id"], int) and it["id"] < 100 or isinstance(it["id"], int) for it in todos["lists"])
    assert not any(str(it["list_id"]).startswith("tmp-") for it in todos["items"])
    history = offline.state()["practice_history"]
    assert history[-1]["synced"] is True and history[-1]["record_id"] == 9


def test_failed_operations_stay_in_the_queue(offline):
    offline.reset_for_site("https://xueyuan.test")
    offline.apply_overview({"user": {"id": 1}, "notes": [], "todos": {"lists": [], "items": []}, "checkin": {}}, "https://xueyuan.test")
    offline.save_note("k", "v")
    offline.todo_create({"title": "x"})
    client = FakeSyncClient(fail_types={"user_data"})
    summary = offline.sync(client, "xysk_test")
    assert summary["failed"] == 1 and summary["ok"] == 1
    remaining = offline.queue()
    assert len(remaining) == 1 and remaining[0]["type"] == "user_data"
    assert remaining[0]["error"] == "network"


# ---- Bridge / 窗口 ----------------------------------------------------------


class FakeMedia:
    def __init__(self):
        self.root = None
        self.link_handler = None
        self.base_url = "http://127.0.0.1:1/m/tok"

    def set_xueyuan_root(self, root):
        self.root = root

    def set_link_handler(self, handler):
        self.link_handler = handler

    def ui_url(self, *parts, query=""):
        return "http://127.0.0.1:1/m/tok/ui/" + "/".join(parts)


class FakeWindow:
    def __init__(self):
        self.events = type("E", (), {"closed": type("C", (), {"__iadd__": lambda s, f: s})()})()
        self.evaluated = []
        self.destroyed = False

    def evaluate_js(self, script):
        self.evaluated.append(script)

    def restore(self):
        pass

    def show(self):
        pass

    def destroy(self):
        self.destroyed = True


class FakeWebview:
    def __init__(self):
        self.settings = {}
        self.created = []

    def create_window(self, **kwargs):
        window = FakeWindow()
        self.created.append(kwargs)
        return window


class FakeGui:
    def __init__(self):
        self.media = FakeMedia()
        self._webview_module = FakeWebview()
        self.opened = []

    def open_external(self, url):
        self.opened.append(url)
        return True


def _bridge(isolated_home, monkeypatch):
    from src.gui.xueyuan_bridge import XueYuanBridge

    gui = FakeGui()
    bridge = XueYuanBridge(gui)
    return bridge, gui


def test_bridge_setup_and_login_flow(isolated_home, monkeypatch):
    bridge, gui = _bridge(isolated_home, monkeypatch)
    state = bridge.get_state()
    assert state["configured"] is False and state["logged_in"] is False

    bad = bridge.set_site("not a url", False)
    assert bad["success"] is False

    saved = bridge.set_site("xueyuan.skyc8266.uk", False)
    assert saved["configured"] is True and saved["site_url"] == OFFICIAL_SITE

    # 未登录时请求学院页面地址：要求先登录
    res = bridge.site_enter_url()
    assert res["success"] is False and res["need_login"] is True

    monkeypatch.setattr(bridge.client, "exchange_code", lambda code: {
        "token": "xysk_token", "expires_at": "2099-01-01T00:00:00+08:00", "device_id": 3,
        "user": {"id": 1, "username": "star", "nickname": "星"},
    })
    monkeypatch.setattr(bridge.client, "overview", lambda token: {
        "user": {"id": 1, "username": "star", "nickname": "星"}, "courses": [], "banks": [], "library": [], "plugins": [],
        "game": {"size": 15, "min_words": 3, "words": [], "pairs": []}, "notes": [], "todos": {"lists": [], "items": []}, "checkin": {},
    })
    login = bridge.login_with_secret(build_secret(OFFICIAL_SITE, "code123"))
    assert login["success"] is True and login["logged_in"] is True
    assert login["user"]["username"] == "star"

    monkeypatch.setattr(bridge.client, "session_ticket", lambda token: {"enter_url": "https://xueyuan.skyc8266.uk/skycmedia/enter?ticket=t"})
    site = bridge.site_enter_url()
    assert site["success"] is True
    assert site["url"].endswith("ticket=t")
    assert site["host"] == "xueyuan.skyc8266.uk"
    # 学院页面嵌在 hub 窗口里，不再另开站点窗口
    assert gui._webview_module.created == []

    # hub 窗口
    hub = bridge.open_window()
    assert hub["success"] is True
    assert gui._webview_module.created[-1]["title"] == "Micro Xueyuan"
    again = bridge.open_window()
    assert again.get("existing") is True
    assert len(gui._webview_module.created) == 1


def test_bridge_handle_deep_link_and_ssl_setting(isolated_home, monkeypatch):
    bridge, gui = _bridge(isolated_home, monkeypatch)
    bridge.set_site("https://xueyuan.test", True)

    exchanges = []
    monkeypatch.setattr(bridge.client, "exchange_code", lambda code: exchanges.append(code) or {
        "token": "xysk_token", "expires_at": "2099-01-01T00:00:00+08:00", "device_id": 2, "user": {"id": 2},
    })
    monkeypatch.setattr(bridge.client, "overview", lambda token: {
        "user": {"id": 2}, "courses": [], "banks": [], "library": [], "plugins": [],
        "game": {"words": [], "pairs": []}, "notes": [], "todos": {"lists": [], "items": []}, "checkin": {},
    })
    monkeypatch.setattr(bridge.client, "session_ticket", lambda token: {"enter_url": "https://xueyuan.test/skycmedia/enter?ticket=x"})
    result = bridge.handle_deep_link(build_deep_link("https://xueyuan.test", "abc"))
    assert result["success"] is True and result["logged_in"] is True
    assert exchanges == ["abc"]
    assert result["open_site"] is True
    # 深链接登录后自动打开 hub 窗口，学院页在其中加载
    assert gui._webview_module.created[-1]["title"] == "Micro Xueyuan"
    assert gui._webview_module.settings.get("IGNORE_SSL_ERRORS") is True


def test_bridge_plugin_offline_api_and_sync_contract(isolated_home, monkeypatch):
    bridge, gui = _bridge(isolated_home, monkeypatch)
    bridge.set_site("xueyuan.test", False)
    monkeypatch.setattr(bridge.client, "exchange_code", lambda code: {
        "token": "xysk_t", "expires_at": "2099-01-01T00:00:00+08:00", "device_id": 1, "user": {"id": 1},
    })
    monkeypatch.setattr(bridge.client, "overview", lambda token: {
        "user": {"id": 1}, "courses": [], "banks": [], "library": [], "plugins": [],
        "game": {"words": [], "pairs": []}, "notes": [], "todos": {"lists": [], "items": []}, "checkin": {},
    })
    bridge.login_with_secret(build_secret("https://xueyuan.test", "c"))
    saved = bridge.offline.save_plugin({
        "plugin": {"id": PLUGIN_ID, "name": "几何画板", "version": "1"},
        "pages": [{"name": "index", "html": "<div>board</div>"}],
        "styles": [], "files": [{"path": "assets/js/app.js", "b64": base64.b64encode(b"1").decode()}],
    })
    assert saved["id"] == PLUGIN_ID
    page = bridge.open_plugin_window(PLUGIN_ID)
    assert page["success"] is True
    assert "/m/tok/xy/plugins/" in gui._webview_module.created[-1]["url"]

    api_result = bridge.xueyuan_plugin_offline_api(PLUGIN_ID, "/list", "GET", None)
    assert api_result["ok"] is True

    monkeypatch.setattr(bridge.client, "sync", lambda token, ops: {"ok": True, "results": [{"id": ops[0]["op_id"], "ok": True, "data": {}}]})
    bridge.save_note("离线笔记", "内容")
    result = bridge.sync_now()
    assert result["success"] is True and result["pending"] == 0


def test_bridge_check_updates_refreshes_catalog(isolated_home, monkeypatch):
    bridge, gui = _bridge(isolated_home, monkeypatch)
    bridge.set_site("xueyuan.test", False)
    overview = {
        "user": {"id": 1}, "courses": [{"slug": "math-8", "title": "数学", "revision": "r1"}],
        "banks": [], "library": [], "plugins": [],
        "game": {"words": [], "pairs": []}, "notes": [],
        "todos": {"lists": [], "items": []}, "checkin": {},
    }
    monkeypatch.setattr(bridge.client, "exchange_code", lambda code: {
        "token": "xysk_t", "expires_at": "2099-01-01T00:00:00+08:00", "device_id": 1, "user": {"id": 1},
    })
    monkeypatch.setattr(bridge.client, "overview", lambda token: overview)
    bridge.login_with_secret(build_secret("https://xueyuan.test", "c"))
    bridge.offline.save_course({"course": {"slug": "math-8", "title": "数学"},
                                "chapters": [], "revision": "r1"})
    assert bridge.check_updates()["updates"] == []

    overview["courses"][0]["revision"] = "r2"
    result = bridge.check_updates()
    assert result["success"] is True
    assert result["updates"][0]["kind"] == "course" and result["updates"][0]["key"] == "math-8"
    assert result["offline"]["updates"][0]["cloud_revision"] == "r2"

    # Unauthenticated check reports need_login instead of pretending it was checked.
    bridge.store.clear_auth()
    denied = bridge.check_updates()
    assert denied["success"] is False and denied["need_login"] is True


def test_media_server_resolves_xueyuan_files_safely(isolated_home):
    from src.core.mediaserver import MediaServer

    server = MediaServer()
    root = isolated_home / "xueyuan"
    (root / "library" / "1").mkdir(parents=True)
    (root / "library" / "1" / "a.txt").write_text("ok", encoding="utf-8")
    server.set_xueyuan_root(root)
    assert server.resolve_xueyuan_asset(["library", "1", "a.txt"]) == (root / "library" / "1" / "a.txt").resolve()
    assert server.resolve_xueyuan_asset(["library", "..", "..", "xueyuan.json"]) is None
    assert server.resolve_xueyuan_asset(["missing.txt"]) is None
    server.set_xueyuan_root(None)
    assert server.resolve_xueyuan_asset(["library", "1", "a.txt"]) is None


# ---- 界面接线 ---------------------------------------------------------------


def test_home_entry_and_hub_files_are_wired():
    html = (ASSETS / "index.html").read_text(encoding="utf-8")
    app_js = (ASSETS / "app.js").read_text(encoding="utf-8")
    assert 'id="home-entry-xueyuan"' in html
    assert 'data-entry="xueyuan"' in html
    assert "entry === 'xueyuan'" in app_js
    assert "open_xueyuan_window" in app_js

    hub_html = (ASSETS / "xueyuan.html").read_text(encoding="utf-8")
    hub_js = (ASSETS / "xueyuan.js").read_text(encoding="utf-8")
    assert 'src="xueyuan.js"' in hub_html
    assert "Micro Xueyuan" in hub_js
    assert 'id="xy-content"' in hub_html and 'id="xy-status"' in hub_html
    # 旧版离线资料库页面已经从客户端 hub 移除，只保留连接/登录/跳转
    assert 'id="xy-nav"' not in hub_html
    assert 'vendor/markdown-it.min.js' not in hub_html
    assert 'function viewCourses' not in hub_js
    assert 'navigate_portal' in hub_js


def test_hub_js_only_calls_bridge_methods_that_exist():
    from src.gui.xueyuan_bridge import XueYuanBridge

    hub_js = (ASSETS / "xueyuan.js").read_text(encoding="utf-8")
    methods = set(re.findall(r"call\('([a-z_]+)'", hub_js))
    assert methods, "hub 脚本里应该能扫到桥接方法调用"
    missing = sorted(name for name in methods if not hasattr(XueYuanBridge, name))
    assert missing == [], f"xueyuan.js 调用了不存在的桥接方法: {missing}"


def test_i18n_keys_for_the_new_entry_exist_in_both_languages():
    for name in ("zh_cn", "en_us"):
        data = json.loads((ROOT / "src" / "i18n" / f"{name}.json").read_text(encoding="utf-8"))
        assert data["xueyuan"]["title"] == "Micro Xueyuan"
        assert data["xueyuan"]["open_failed"]
        assert data["home"]["entry_xueyuan_desc"]


def test_xueyuan_client_parses_api_errors(monkeypatch, store):
    store.update(site_url="https://xueyuan.test")

    class FakeResponse:
        ok = False
        status_code = 401
        content = b""

        def json(self):
            return {"ok": False, "error": "设备凭据无效"}

    monkeypatch.setattr("src.core.xueyuan.requests.request", lambda *a, **k: FakeResponse())
    client = XueYuanClient(store)
    with pytest.raises(XueYuanError) as info:
        client.me("xysk_bad")
    assert info.value.status == 401 and "设备凭据无效" in info.value.message


def test_client_presence_hits_presence_endpoint(monkeypatch, store):
    from src.core.xueyuan import XueYuanClient

    store.update(site_url="https://xueyuan.test", token="xysk_t")
    seen = {}

    class Resp:
        ok = True
        status_code = 200
        content = b""

        def json(self):
            return {"ok": True, "online": True}

    def fake(method, url, **kwargs):
        seen["method"] = method
        seen["url"] = url
        seen["headers"] = kwargs.get("headers")
        return Resp()

    monkeypatch.setattr("src.core.xueyuan.requests.request", fake)
    out = XueYuanClient(store).presence("xysk_t")
    assert out["online"] is True
    assert seen["method"] == "GET"
    assert seen["url"] == "https://xueyuan.test/api/skycmedia/v1/presence"
    assert seen["headers"]["Authorization"] == "Bearer xysk_t"


def _bundle_payload(files=None):
    base = {name: ("/* " + name + " */\n") for name in XueYuanBundle.REQUIRED_FILES}
    if files:
        base.update(files)
    return {
        "version": "v-test",
        "hash": XueYuanBundle.compute_hash(base),
        "files": base,
    }


def test_bundle_install_verifies_hash_and_writes_files(store):
    bundle = XueYuanBundle(XueYuanOffline(store))
    payload = _bundle_payload({"offline.js": "window.SkycOffline = {};\n"})
    assert bundle.install(payload) is True
    assert bundle.installed() is True
    assert bundle.version() == "v-test"
    assert bundle.hash_value() == payload["hash"]
    assert (bundle.root / "offline.js").read_text(encoding="utf-8") == "window.SkycOffline = {};\n"
    bad = _bundle_payload({"offline.js": "tampered"})
    bad["hash"] = "0" * 64
    with pytest.raises(ValueError):
        bundle.install(bad)
    assert (bundle.root / "offline.js").read_text(encoding="utf-8") == "window.SkycOffline = {};\n"


def test_bridge_ensure_bundle_downloads_only_when_version_differs(isolated_home, monkeypatch):
    bridge, gui = _bridge(isolated_home, monkeypatch)
    bridge.set_site("https://xueyuan.test", False)
    bridge.store.update(token="xysk_t", user={"id": 1}, token_expires_at="2099-01-01T00:00:00+08:00")
    payload = _bundle_payload()
    manifest = {"version": "v-test", "hash": payload["hash"], "files": []}
    calls = {"manifest": 0, "bundle": 0}

    def fake_manifest(token):
        calls["manifest"] += 1
        return manifest

    def fake_bundle(token):
        calls["bundle"] += 1
        return payload

    monkeypatch.setattr(bridge.client, "bundle_manifest", fake_manifest)
    monkeypatch.setattr(bridge.client, "bundle", fake_bundle)
    first = bridge.ensure_bundle()
    assert first["success"] is True and first["updated"] is True
    assert bridge.bundle.installed() is True
    assert calls == {"manifest": 1, "bundle": 1}
    second = bridge.ensure_bundle()
    assert second["success"] is True and second["updated"] is False
    assert calls["bundle"] == 1


def test_portal_target_falls_back_to_local_bundle_offline(isolated_home, monkeypatch):
    bridge, gui = _bridge(isolated_home, monkeypatch)
    bridge.set_site("https://xueyuan.test", False)
    bridge.store.update(token="xysk_t", user={"id": 1}, token_expires_at="2099-01-01T00:00:00+08:00")
    assert bridge.bundle.install(_bundle_payload()) is True

    def offline(*args, **kwargs):
        raise XueYuanError("连不上站点", 0)

    monkeypatch.setattr(bridge.client, "bundle_manifest", offline)
    monkeypatch.setattr(bridge.client, "session_ticket", offline)
    out = bridge.portal_target()
    assert out["success"] is True and out["mode"] == "offline"
    assert "/xy/bundle/index.html?v=v-test" in out["url"]

    monkeypatch.setattr(
        bridge.client, "session_ticket",
        lambda token: {"enter_url": "https://xueyuan.test/skycmedia/enter?ticket=t"},
    )
    online = bridge.portal_target()
    assert online["success"] is True and online["mode"] == "site"
    assert online["url"].endswith("ticket=t")


def test_inject_bundle_embeds_offline_js_and_css(isolated_home, monkeypatch):
    bridge, gui = _bridge(isolated_home, monkeypatch)
    assert bridge.bundle.install(_bundle_payload({
        "offline.css": ".skyc-offline-root { color: red; }",
        "offline.js": "window.SkycOffline = { mount: function () {} };",
        "inject.js": "window.__skycOfflineInjected = true;",
    })) is True
    window = FakeWindow()
    assert bridge._inject_bundle(window) is True
    script = window.evaluated[-1]
    assert "skyc-offline-style" in script
    assert ".skyc-offline-root { color: red; }" in script
    assert "window.SkycOffline = { mount: function () {} };" in script
    assert "window.__skycOfflineInjected = true;" in script
    assert "window.__skycOfflineVendorBase = '/vendor/'" in script


def test_ensure_bundle_auth_error_keeps_fresh_login(isolated_home, monkeypatch):
    bridge, gui = _bridge(isolated_home, monkeypatch)
    bridge.set_site("https://xueyuan.test", False)
    bridge.store.update(token="xysk_t", user={"id": 1}, token_expires_at="2099-01-01T00:00:00+08:00")

    def denied(token):
        raise XueYuanError("设备凭据无效", 401)

    monkeypatch.setattr(bridge.client, "bundle_manifest", denied)
    out = bridge.ensure_bundle()
    assert out["success"] is False and out["need_login"] is True
    assert bridge.store.token == "xysk_t"


def test_portal_target_does_not_show_offline_page_after_auth_error(isolated_home, monkeypatch):
    bridge, gui = _bridge(isolated_home, monkeypatch)
    bridge.set_site("https://xueyuan.test", False)
    bridge.store.update(token="xysk_t", user={"id": 1}, token_expires_at="2099-01-01T00:00:00+08:00")
    assert bridge.bundle.install(_bundle_payload()) is True
    monkeypatch.setattr(bridge, "_media", lambda: FakeMedia())
    monkeypatch.setattr(
        bridge.client, "session_ticket",
        lambda token: (_ for _ in ()).throw(XueYuanError("设备凭据无效", 401)),
    )
    out = bridge.portal_target()
    assert out["success"] is False and out["need_login"] is True
    assert out.get("mode") != "offline"
