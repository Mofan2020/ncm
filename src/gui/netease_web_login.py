"""网易云官方网页登录窗口。

手机验证码登录被网易云的风控挡住时（``-462`` 要求交互验证、``8821`` 直接让
换登录方式），把登录交给网易云自己的网页：在独立窗口里打开官网登录页，用户
用手机号、验证码或扫码登完，程序从 webview 的 cookie store 里等 ``MUSIC_U``
出现，交给 :class:`~src.auth.login.LoginManager` 校验并保存。

窗口**不注入 js_api**：页面是网易云的，把整个后端的调用面交给一个外部网页
是错的。cookie 的读法见 :mod:`src.core.webview_cookies`；读操作放在带超时的
子线程里（``get_cookies()`` 在主线程不应答时会永远不返回），关窗判断只认
``events.closed``（窗口刚建出来时 ``native`` 本来就是 ``None``）。
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from src.core.webview_cookies import cookie_string_from_webview

log = logging.getLogger(__name__)

__all__ = ["NETEASE_WEB_LOGIN_URL", "NeteaseWebLogin"]

#: 官方网页的登录入口（手机号、验证码、扫码都在这页上）。
NETEASE_WEB_LOGIN_URL = "https://music.163.com/#/login"

#: 读 cookie 的上限：主线程没应答时不能把监视线程也搭进去。
COOKIE_READ_TIMEOUT = 6.0
COOKIE_POLL_SECONDS = 1.5
LOGIN_TIMEOUT_SECONDS = 600.0

#: 只收这几个 cookie（与第三方客户端用的导入名单一致），MUSIC_U 排第一。
_WANTED_COOKIES = ("MUSIC_U", "__csrf", "NMTID", "MUSIC_A")


class NeteaseWebLogin:
    """网页登录窗口的开关与监视线程。"""

    def __init__(self, login_manager: Any = None,
                 on_event: Callable[[str, Any], None] | None = None) -> None:
        self._login_manager = login_manager
        self._on_event = on_event
        self._lock = threading.RLock()
        self._state = "idle"        # idle|waiting|ok|failed|cancelled
        self._message = ""
        self._window: Any = None
        self._thread: threading.Thread | None = None
        self._cookie_reader: threading.Thread | None = None
        self._cancel = threading.Event()

    @property
    def login_manager(self) -> Any:
        if self._login_manager is None:
            from src.auth import get_login_manager

            self._login_manager = get_login_manager()
        return self._login_manager

    # ------------------------------------------------------------ 打开窗口
    def login_open(self, webview: Any = None) -> dict[str, Any]:
        if webview is None or not hasattr(webview, "create_window"):
            return {"success": False, "state": self._state,
                    "message": "当前环境开不了登录窗口（缺少 webview）。"}
        if self._thread is not None and self._thread.is_alive():
            # 已经有一个在等：把窗口拉到前面，别再开第二个。
            window = self._window
            if window is not None:
                try:
                    window.restore()
                    window.on_top = True
                except Exception:  # noqa: BLE001 - the window may be gone
                    pass
            return {"success": True, "state": "waiting", "message": ""}
        try:
            window = webview.create_window(
                title="网易云音乐",
                url=NETEASE_WEB_LOGIN_URL,
                width=520,
                height=760,
                min_size=(420, 560),
                resizable=True,
            )
        except Exception as exc:  # noqa: BLE001 - the UI must never see it
            log.warning("cannot open the NetEase web login window: %s", exc)
            self._finish("failed", str(exc))
            return {"success": False, "state": "failed", "message": str(exc)}

        with self._lock:
            self._window = window
            self._state = "waiting"
            self._message = ""
            self._cancel.clear()
            self._thread = threading.Thread(
                target=self._watch, args=(window,),
                name="netease-web-login", daemon=True,
            )
            self._thread.start()
        return {"success": True, "state": "waiting", "message": ""}

    def _watch(self, window: Any) -> None:
        """盯着登录窗口，直到 cookie 里有了能用的会话。"""
        deadline = time.monotonic() + LOGIN_TIMEOUT_SECONDS
        last_cookie = ""
        closed = threading.Event()
        try:
            window.events.closed += lambda: closed.set()
        except Exception:  # noqa: BLE001 - older/newer pywebview differ
            log.debug("netease web login: this webview has no closed event", exc_info=True)

        while (not self._cancel.is_set() and not closed.is_set()
               and not self._window_gone(window)):
            if time.monotonic() > deadline:
                self._finish("failed", "登录窗口开了十分钟还没登完，已关闭。")
                self._close_window()
                return
            time.sleep(COOKIE_POLL_SECONDS)
            cookie = self._read_window_cookie(window)
            if not cookie or "MUSIC_U=" not in cookie or cookie == last_cookie:
                continue
            last_cookie = cookie
            if self._adopt(cookie):
                self._finish("ok", "")
                self._close_window()
                return
            # 有 cookie 但账号接口还没认账（多半是刚登完还没跳转完），继续等。
            log.info("netease web login: cookie seen, account not readable yet")

        if self._cancel.is_set():
            self._finish("cancelled", "")
            return
        # 用户自己把窗口关了：关窗之前登没登成，再看一眼。
        self._final_check(window, last_cookie)

    def _final_check(self, window: Any, last_cookie: str) -> None:
        cookie = self._read_window_cookie(window) or last_cookie
        if cookie and "MUSIC_U=" in cookie and self._adopt(cookie):
            self._finish("ok", "")
            return
        self._finish("cancelled", "")

    def _adopt(self, cookie: str) -> bool:
        """把网页会话交给 LoginManager 校验；失败安静返回 False。"""
        try:
            return bool(self.login_manager.adopt_web_cookie(cookie))
        except Exception as exc:  # noqa: BLE001 - a failed check must not kill the watcher
            log.warning("netease web login: adopting the cookie failed: %s", exc)
            return False

    @staticmethod
    def _window_gone(window: Any) -> bool:
        """窗口还活着吗。

        ``native`` 是 ``None`` 不代表窗口没了：刚建出来的窗口原生对象还没挂
        上去。只有「有原生对象但已经没了」才算关掉。
        """
        try:
            native = getattr(window, "native", None)
            if native is None:
                return False
            return not bool(native)
        except Exception:  # noqa: BLE001
            return False

    def _read_window_cookie(self, window: Any) -> str:
        """从 webview 自己的 cookie store 里读（带超时、单飞）。"""
        if self._cookie_reader is not None and self._cookie_reader.is_alive():
            return ""
        slot: dict[str, Any] = {}

        def grab() -> None:
            try:
                slot["cookies"] = window.get_cookies()
            except Exception as exc:  # noqa: BLE001 - a platform quirk, keep waiting
                slot["error"] = exc

        reader = threading.Thread(target=grab, name="netease-cookie-read", daemon=True)
        self._cookie_reader = reader
        reader.start()
        reader.join(COOKIE_READ_TIMEOUT)
        if reader.is_alive():
            log.warning(
                "reading cookies from the NetEase login window did not answer within %.0fs",
                COOKIE_READ_TIMEOUT)
            return ""
        if "error" in slot:
            log.debug("cannot read cookies from the NetEase login window: %s", slot["error"])
            return ""
        return cookie_string_from_webview(
            slot.get("cookies") or [], _WANTED_COOKIES,
            domain_part="music.163.com", primary="MUSIC_U")

    def _finish(self, state: str, message: str) -> None:
        with self._lock:
            self._state = state
            self._message = message
        if self._on_event is not None:
            try:
                self._on_event("state", self.login_status())
            except Exception:  # noqa: BLE001 - a listener must not break the flow
                log.debug("netease web login listener failed", exc_info=True)
        log.info("netease web login %s%s", state, f" ({message})" if message else "")

    def _close_window(self) -> None:
        window = self._window
        self._window = None
        if window is None:
            return
        try:
            window.destroy()
        except Exception:  # noqa: BLE001 - already gone
            pass

    # ------------------------------------------------------------ 前端轮询
    def login_status(self) -> dict[str, Any]:
        return {
            "state": self._state,
            "message": self._message,
            "logged_in": self._state == "ok",
        }

    def login_cancel(self) -> dict[str, Any]:
        self._cancel.set()
        self._finish("cancelled", "")
        self._close_window()
        return self.login_status()
