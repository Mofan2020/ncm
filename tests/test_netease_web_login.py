"""网易云官方网页登录窗口：cookie 解析、登录落地、关窗、取消、复用窗口。

登录页是网易云自己的页面，单元测试碰不到真的登录成功，所以这里钉的是窗口这
一层：cookie 从 ``SimpleCookie`` 里读得出来、登完后窗口自己关、用户自己关窗
也算登录、监视线程不会把 ``native is None`` 当成关窗。
"""
from __future__ import annotations

import threading
import time
from http.cookies import SimpleCookie

import pytest

from src.core.webview_cookies import cookie_string_from_webview
from src.gui import netease_web_login as web_mod
from src.gui.netease_web_login import NETEASE_WEB_LOGIN_URL, NeteaseWebLogin

WANTED = ("MUSIC_U", "__csrf", "NMTID", "MUSIC_A")
GOOD_COOKIE = "MUSIC_U=abc; __csrf=xyz"


class _Event:
    """够用的 ``window.events.closed``。"""

    def __init__(self) -> None:
        self._handlers: list = []

    def __iadd__(self, handler):  # noqa: ANN001, ANN204
        self._handlers.append(handler)
        return self

    def fire(self) -> None:
        for handler in list(self._handlers):
            handler()


class _Events:
    def __init__(self) -> None:
        self.closed = _Event()


class _FakeWindow:
    """一扇假窗口。``cookies`` 可以中途换，模拟「用户登完了」。"""

    def __init__(self, cookies: str = "", native=None) -> None:  # noqa: ANN001
        self.cookies = cookies
        self.native = native
        self.events = _Events()
        self.destroyed = False

    def get_cookies(self):
        if not self.cookies:
            return []
        return [{"name": part.split("=", 1)[0], "value": part.split("=", 1)[1],
                 "domain": ".music.163.com"}
                for part in self.cookies.split("; ") if "=" in part]

    def destroy(self) -> None:
        self.destroyed = True


class _FakeManager:
    def __init__(self, accept: bool = True) -> None:
        self.accept = accept
        self.cookies: list[str] = []

    def adopt_web_cookie(self, cookie: str) -> bool:
        self.cookies.append(cookie)
        return self.accept


@pytest.fixture(autouse=True)
def fast_poll(monkeypatch):
    monkeypatch.setattr(web_mod, "COOKIE_POLL_SECONDS", 0.01)
    monkeypatch.setattr(web_mod, "COOKIE_READ_TIMEOUT", 2.0)


# ---------------------------------------------------------------- cookie 解析

def test_a_real_simple_cookie_is_read_and_whitelisted():
    """pywebview 给的是 SimpleCookie，不是字典——按字典读会一个都拿不到。"""
    jars = []
    for name, value, domain in [
        ("MUSIC_U", "u1", ".music.163.com"),
        ("__csrf", "c1", ".music.163.com"),
        ("NMTID", "n1", ".music.163.com"),
        ("MUSIC_A", "a1", ".music.163.com"),
        ("_ga", "tracker", ".music.163.com"),
        ("OTHER", "x", ".example.com"),
    ]:
        jar = SimpleCookie()
        jar[name] = value
        jar[name]["domain"] = domain
        jars.append(jar)

    cookie = cookie_string_from_webview(jars, WANTED, "music.163.com", "MUSIC_U")

    assert cookie.split("; ")[0] == "MUSIC_U=u1"
    assert "NMTID=n1" in cookie
    assert "__csrf=c1" in cookie
    assert "MUSIC_A=a1" in cookie
    assert "_ga" not in cookie
    assert "OTHER" not in cookie
    assert cookie_string_from_webview([], WANTED, "music.163.com", "MUSIC_U") == ""


# ------------------------------------------------------------------- 窗口

def test_a_window_without_a_native_object_is_not_a_closed_window():
    assert NeteaseWebLogin._window_gone(_FakeWindow(native=None)) is False
    assert NeteaseWebLogin._window_gone(_FakeWindow(native=object())) is False


def test_it_closes_the_window_by_itself_after_the_login_lands():
    manager = _FakeManager()
    web = NeteaseWebLogin(manager)
    window = _FakeWindow()
    web._window = window

    thread = threading.Thread(target=web._watch, args=(window,), daemon=True)
    thread.start()
    time.sleep(0.05)
    window.cookies = GOOD_COOKIE
    thread.join(3)

    assert not thread.is_alive()
    assert window.destroyed is True
    assert web.login_status()["state"] == "ok"
    assert manager.cookies == ["MUSIC_U=abc; __csrf=xyz"]


def test_closing_the_window_by_hand_still_counts_as_signed_in():
    manager = _FakeManager()
    web = NeteaseWebLogin(manager)
    window = _FakeWindow(cookies=GOOD_COOKIE)

    web._final_check(window, "")

    assert web.login_status()["state"] == "ok"
    assert manager.cookies


def test_that_last_look_falls_back_to_what_the_loop_already_saw():
    manager = _FakeManager()
    web = NeteaseWebLogin(manager)
    web._final_check(_FakeWindow(cookies=""), GOOD_COOKIE)
    assert web.login_status()["state"] == "ok"


def test_the_close_event_stops_the_watcher_and_stays_cancelled():
    web = NeteaseWebLogin(_FakeManager())
    window = _FakeWindow(cookies="")
    thread = threading.Thread(target=web._watch, args=(window,), daemon=True)
    thread.start()
    time.sleep(0.05)
    window.events.closed.fire()
    thread.join(3)
    assert not thread.is_alive()
    assert web.login_status()["state"] == "cancelled"
    assert window.destroyed is False


def test_a_rejected_cookie_does_not_turn_into_a_success():
    manager = _FakeManager(accept=False)
    web = NeteaseWebLogin(manager)
    window = _FakeWindow(cookies=GOOD_COOKIE)
    thread = threading.Thread(target=web._watch, args=(window,), daemon=True)
    thread.start()
    time.sleep(0.05)
    window.events.closed.fire()
    thread.join(3)
    assert web.login_status()["state"] == "cancelled"
    assert manager.cookies, "the watcher should have tried the cookie at least once"


def test_login_open_uses_the_official_login_page_and_reuses_the_window():
    class _Webview:
        def __init__(self) -> None:
            self.created = 0
            self.kwargs = None

        def create_window(self, **kwargs):  # noqa: ANN003, ANN201
            self.created += 1
            self.kwargs = kwargs
            return _FakeWindow()

    view = _Webview()
    web = NeteaseWebLogin(_FakeManager())
    first = web.login_open(webview=view)
    assert first["success"] is True
    assert view.kwargs["url"] == NETEASE_WEB_LOGIN_URL
    second = web.login_open(webview=view)
    assert second["state"] == "waiting"
    assert view.created == 1
    web.login_cancel()
    assert web.login_status()["state"] == "cancelled"


def test_login_open_without_a_webview_reports_failure():
    web = NeteaseWebLogin(_FakeManager())
    result = web.login_open(webview=None)
    assert result["success"] is False
