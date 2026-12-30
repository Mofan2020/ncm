"""Micro Xueyuan 的界面层：窗口、登录状态、离线库与同步。

主窗口点「Micro Xueyuan」会打开一个窗口：未配置或未登录时显示连接/登录页
（``xueyuan.html``），登录后直接进入星空学园站点。站点页面会注入服务器下发的
离线专用代码（CSS / JS / HTML），在站点自己的顶栏与侧栏里提供离线资料库；
离线时同一个窗口改载本地保存的专用代码页面。专用代码登录后自动下载，并定时
比对服务器版本，不是站点全量代码。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any
from urllib.parse import quote, urlparse

import requests

from src.core.xueyuan import (
    AUTH_ERROR_STATUSES,
    DEVICE_LABEL,
    OFFICIAL_SITE,
    XueYuanBundle,
    XueYuanClient,
    XueYuanError,
    XueYuanOffline,
    XueYuanStore,
    normalize_site_url,
    parse_login_text,
    remove_instance_file,
    write_instance_file,
)

__all__ = ["XueYuanBridge"]

log = logging.getLogger(__name__)

class XueYuanBridge:
    """``js_api`` for the Micro Xueyuan hub, the site window and plugin windows."""

    def __init__(self, gui: Any) -> None:
        self.gui = gui
        self.logger = logging.getLogger("ncm.xueyuan")
        self.store = XueYuanStore()
        self.client = XueYuanClient(self.store)
        self.offline = XueYuanOffline(self.store)
        self.bundle = XueYuanBundle(self.offline)
        if self.store.site_url:
            self.offline.reset_for_site(self.store.site_url)
        media = getattr(gui, "media", None)
        if media is not None:
            try:
                media.set_xueyuan_root(self.offline.root)
                media.set_link_handler(self._on_forwarded_link)
            except Exception as exc:  # noqa: BLE001 - server may not be up yet
                self.logger.debug("cannot hook xueyuan routes: %s", exc)
        self._hub_window: Any = None
        self._plugin_windows: dict[str, Any] = {}
        self._lock = threading.RLock()
        self._bundle_lock = threading.RLock()
        self._bundle_checked_at = 0.0
        self._stop = threading.Event()
        self._background_started = False

    # ---- internals --------------------------------------------------------

    def _webview(self) -> Any:
        return getattr(self.gui, "_webview_module", None)

    def _media(self) -> Any:
        return getattr(self.gui, "media", None)

    def _evaluate(self, window: Any, script: str) -> None:
        if window is None:
            return
        try:
            window.evaluate_js(script)
        except Exception:  # noqa: BLE001 - window may already be gone
            pass

    def _notify_hub(self, *, open_site: bool = False) -> None:
        script = (
            "(() => {"
            " if (window.SkycOffline && window.SkycOffline.refresh) window.SkycOffline.refresh();"
            " if (window.XueYuan && window.XueYuan.refresh) window.XueYuan.refresh();"
            "})();"
        )
        if open_site:
            script += " window.XueYuan && window.XueYuan.openSite && window.XueYuan.openSite(true);"
        self._evaluate(self._hub_window, script)

    def _forget_hub(self, window: Any) -> None:
        with self._lock:
            if self._hub_window is window:
                self._hub_window = None

    def _forget_plugin(self, plugin_id: str, window: Any) -> None:
        with self._lock:
            if self._plugin_windows.get(plugin_id) is window:
                self._plugin_windows.pop(plugin_id, None)

    @staticmethod
    def _restore_window(window: Any) -> bool:
        try:
            window.restore()
        except Exception:  # noqa: BLE001 - not every backend has restore
            pass
        try:
            window.show()
        except Exception:  # noqa: BLE001
            try:
                window.bring_to_front()
            except Exception:  # noqa: BLE001 - nothing else to try
                pass
        return True

    def _clear_auth(self) -> None:
        self.store.clear_auth()

    def _handle_error(self, exc: XueYuanError) -> dict[str, Any]:
        need_login = False
        if exc.status in AUTH_ERROR_STATUSES:
            self._clear_auth()
            need_login = True
            self._notify_hub()
        return {"success": False, "error": exc.message, "need_login": need_login}

    def _state_payload(self) -> dict[str, Any]:
        user = self.store.get("user") or {}
        return {
            "success": True,
            "configured": bool(self.store.site_url),
            "site_url": self.store.site_url,
            "official_url": OFFICIAL_SITE,
            "ignore_ssl": self.store.ignore_ssl,
            "logged_in": self.store.logged_in,
            "user": user,
            "token_expires_at": self.store.get("token_expires_at"),
            "device_label": DEVICE_LABEL,
            "pending": self.offline.pending_count(),
            "summary": self.offline.summary(),
            "last_sync_at": self.offline.get("last_sync_at"),
            "last_sync_error": self.offline.get("last_sync_error") or "",
            "has_hub": self._hub_window is not None,
            "bundle_installed": self.bundle.installed(),
            "bundle_version": self.bundle.version() if self.bundle.installed() else "",
        }

    def _apply_site(self, site: str, ignore_ssl: bool, *, clear_auth: bool | None = None) -> None:
        changed = site != self.store.site_url
        fields: dict[str, Any] = {"site_url": site, "ignore_ssl": bool(ignore_ssl)}
        if changed or clear_auth:
            for key in ("token", "token_expires_at", "user", "device_id"):
                fields[key] = None
            self.store.update(**fields)
            self.offline.reset_for_site(site)
            try:
                self.bundle.meta_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._bundle_checked_at = 0.0
            media = self._media()
            if media is not None:
                media.set_xueyuan_root(self.offline.root)
        else:
            self.store.update(**fields)

    # ---- background -------------------------------------------------------

    def start_background(self) -> None:
        """Hook the loopback routes, write the instance file, start auto-sync."""
        with self._lock:
            if self._background_started:
                return
            self._background_started = True
        media = self._media()
        if media is not None:
            try:
                media.set_xueyuan_root(self.offline.root)
                media.set_link_handler(self._on_forwarded_link)
                if getattr(media, "running", False):
                    write_instance_file(int(media.port), str(media.token))
            except Exception as exc:  # noqa: BLE001
                self.logger.debug("cannot publish the instance file: %s", exc)
        thread = threading.Thread(target=self._auto_sync_loop, daemon=True, name="xueyuan-sync")
        thread.start()

    def stop(self) -> None:
        self._stop.set()
        remove_instance_file()

    def _on_forwarded_link(self, url: str) -> None:
        try:
            self.handle_deep_link(url)
        except Exception as exc:  # noqa: BLE001 - never break the loopback thread
            self.logger.warning("forwarded xueyuan link failed: %s", exc)

    def _auto_sync_loop(self) -> None:
        # The first pass waits a little so the window is up and the network
        # stack is ready; after that it runs every minute while logged in.
        if self._stop.wait(4.0):
            return
        while not self._stop.is_set():
            try:
                if self.store.logged_in and self.store.site_url:
                    if self.offline.pending_count() > 0:
                        result = self.sync_now()
                        if result.get("success"):
                            self._notify_hub()
                    # 心跳：让网页端的「已登录的 SkyCMedia 客户端」能看到这台设备在线
                    try:
                        self.client.presence(self.store.token)
                    except XueYuanError as exc:
                        if exc.status in AUTH_ERROR_STATUSES:
                            self._handle_error(exc)
                    # 定时检查离线专用代码版本，不是最新就从站点拉新版
                    self._maybe_update_bundle()
            except Exception as exc:  # noqa: BLE001 - a failed tick is retried later
                self.logger.debug("auto sync tick failed: %s", exc)
            if self._stop.wait(60.0):
                return

    # ---- window control ---------------------------------------------------

    def open_window(self) -> dict[str, Any]:
        """Open (or bring back) the Micro Xueyuan hub window."""
        webview = self._webview()
        media = self._media()
        if webview is None or media is None:
            return {"success": False, "error": "窗口模块不可用"}
        with self._lock:
            if self._hub_window is not None:
                self._restore_window(self._hub_window)
                return {"success": True, "existing": True}
        url = media.ui_url("xueyuan.html")
        if not url:
            return {"success": False, "error": "本地界面服务还没有启动"}
        if self.store.ignore_ssl:
            try:
                webview.settings["IGNORE_SSL_ERRORS"] = True
            except Exception:  # noqa: BLE001 - older backends have no such switch
                pass
        try:
            window = webview.create_window(
                title="Micro Xueyuan",
                url=url,
                js_api=self,
                width=1180,
                height=800,
                min_size=(820, 560),
                resizable=True,
            )
        except Exception as exc:  # noqa: BLE001 - the UI must never see it
            self.logger.warning("could not open the xueyuan window: %s", exc)
            return {"success": False, "error": f"打开窗口失败：{exc}"}
        with self._lock:
            self._hub_window = window
        try:
            window.events.closed += lambda: self._forget_hub(window)
        except Exception:  # noqa: BLE001 - a missing event is not fatal
            pass
        threading.Thread(
            target=self._inject_loop, args=(window,), daemon=True, name="xueyuan-inject"
        ).start()
        return {"success": True}

    def site_enter_url(self) -> dict[str, Any]:
        """用设备凭据换一次性网页登录地址，给同一个窗口跳到学园。"""
        if not self.store.site_url:
            return {"success": False, "error": "请先设置站点地址", "need_setup": True}
        if not self.store.logged_in:
            return {"success": False, "error": "请先登录", "need_login": True}
        try:
            ticket = self.client.session_ticket(self.store.token)
        except XueYuanError as exc:
            return self._handle_error(exc)
        enter_url = str(ticket.get("enter_url") or "")
        if not enter_url:
            return {"success": False, "error": "站点没有返回登录地址"}
        if self.store.ignore_ssl:
            webview = self._webview()
            if webview is not None:
                try:
                    webview.settings["IGNORE_SSL_ERRORS"] = True
                except Exception:  # noqa: BLE001 - older backends have no such switch
                    pass
        host = urlparse(self.store.site_url).netloc or self.store.site_url
        return {"success": True, "url": enter_url, "host": host}

    # ---- offline dedicated bundle + injected offline UI --------------------

    BUNDLE_CHECK_SECONDS = 300

    def ensure_bundle(self, *, force: bool = False) -> dict[str, Any]:
        """检查服务器专用代码版本；本地缺失或版本不同就下载更新。"""
        if not self.store.logged_in or not self.store.site_url:
            return {"success": False, "error": "请先登录", "need_login": True}
        with self._bundle_lock:
            try:
                manifest = self.client.bundle_manifest(self.store.token)
            except XueYuanError as exc:
                # 专用代码下载失败不能反过来清掉刚登录拿到的凭据；失效由心跳/换票处理
                return {
                    "success": False, "error": exc.message,
                    "need_login": exc.status in AUTH_ERROR_STATUSES,
                }
            remote_hash = str(manifest.get("hash") or "")
            if not remote_hash:
                return {"success": False, "error": "站点没有返回专用代码版本"}
            if not force and self.bundle.installed() and self.bundle.hash_value() == remote_hash:
                self._bundle_checked_at = time.monotonic()
                return {
                    "success": True, "updated": False,
                    "version": self.bundle.version(), "hash": remote_hash,
                }
            try:
                payload = self.client.bundle(self.store.token)
            except XueYuanError as exc:
                return {
                    "success": False, "error": exc.message,
                    "need_login": exc.status in AUTH_ERROR_STATUSES,
                }
            if str(payload.get("hash") or "") != remote_hash:
                return {"success": False, "error": "下载的专用代码版本和清单对不上"}
            try:
                ok = self.bundle.install(payload)
            except Exception as exc:  # noqa: BLE001 - disk / bad payload
                return {"success": False, "error": f"保存专用代码失败：{exc}"}
            if not ok:
                return {"success": False, "error": "站点下发的专用代码不完整"}
            self._bundle_checked_at = time.monotonic()
            self._notify_hub()
            return {
                "success": True, "updated": True,
                "version": self.bundle.version(), "hash": remote_hash,
            }

    def _maybe_update_bundle(self, *, force: bool = False) -> dict[str, Any] | None:
        if not force and time.monotonic() - self._bundle_checked_at < self.BUNDLE_CHECK_SECONDS:
            return None
        self._bundle_checked_at = time.monotonic()
        try:
            return self.ensure_bundle(force=force)
        except Exception as exc:  # noqa: BLE001 - background check must not die
            self.logger.debug("bundle check failed: %s", exc)
            return None

    def bundle_status(self) -> dict[str, Any]:
        return {
            "success": True,
            "installed": self.bundle.installed(),
            "version": self.bundle.version(),
            "hash": self.bundle.hash_value(),
        }

    def offline_bundle_url(self) -> dict[str, Any]:
        if not self.bundle.installed():
            return {"success": False, "error": "本地还没有离线专用代码，请先联网登录一次"}
        media = self._media()
        if media is None:
            return {"success": False, "error": "本地界面服务还没有启动"}
        version = self.bundle.version() or "0"
        url = f"{media.base_url}/xy/bundle/index.html?v={quote(version, safe='')}"
        return {"success": True, "url": url, "mode": "offline", "version": version}

    def portal_target(self) -> dict[str, Any]:
        """打开 Micro Xueyuan 后要去哪里：在线先进站点，断网才用本地专用代码。"""
        if not self.store.site_url:
            return {"success": False, "error": "请先设置站点地址", "need_setup": True}
        if not self.store.logged_in:
            return {"success": False, "error": "请先登录", "need_login": True}
        # 先换票进站在线页面；不要每次开窗都同步等专用代码清单，那会把窗口拖慢好几秒
        site = self.site_enter_url()
        if site.get("success"):
            return {
                "success": True, "url": site["url"], "mode": "site",
                "host": site.get("host", ""),
            }
        # 登录失效就回登录页，不能拿旧离线页冒充已登录状态
        if site.get("need_login"):
            return site
        # 只有连不上站点时才回落到本地保存的专用代码；本地没有就拉一次
        if not self.bundle.installed():
            self._maybe_update_bundle(force=True)
        offline = self.offline_bundle_url()
        if offline.get("success"):
            offline["site_error"] = site.get("error") or ""
            return offline
        return site

    def navigate_portal(self) -> dict[str, Any]:
        """Resolve the portal target and start loading it in the hub window.

        Loading from Python does not wait for the JS API promise round-trip,
        so the window starts navigating as soon as the ticket is ready.
        """
        target = self.portal_target()
        if not target.get("success"):
            return target
        url = str(target.get("url") or "")
        with self._lock:
            window = self._hub_window
        loaded = bool(window is not None and url)
        if loaded:
            # Let the JS API promise resolve on the current page before the
            # window navigates away; otherwise pywebview logs a lost callback.
            threading.Timer(0.25, self._load_window, args=(window, url)).start()
        result = dict(target)
        result["navigating"] = loaded
        return result

    def _load_window(self, window: Any, url: str) -> bool:
        if window is None or not url:
            return False
        try:
            if hasattr(window, "load_url"):
                window.load_url(url)
                return True
        except Exception:  # noqa: BLE001 - fall back to JS navigation
            pass
        self._evaluate(window, "window.location.href = " + json.dumps(url) + ";")
        return True

    def open_site_page(self) -> dict[str, Any]:
        with self._lock:
            window = self._hub_window
        if window is None:
            self.open_window()
            with self._lock:
                window = self._hub_window
        site = self.site_enter_url()
        if not site.get("success"):
            return site
        self._load_window(window, str(site.get("url") or ""))
        return {"success": True, "url": site.get("url")}

    def open_offline_page(self) -> dict[str, Any]:
        with self._lock:
            window = self._hub_window
        if window is None:
            self.open_window()
            with self._lock:
                window = self._hub_window
        offline = self.offline_bundle_url()
        if not offline.get("success"):
            return offline
        self._load_window(window, str(offline.get("url") or ""))
        return offline

    def _inject_loop(self, window: Any) -> None:
        """站点页面加载完成后注入专用代码；页面跳转后自动重新注入。"""
        while not self._stop.is_set():
            with self._lock:
                if self._hub_window is not window:
                    return
            if not self.store.logged_in or not self.store.site_url:
                if self._stop.wait(1.5):
                    return
                continue
            try:
                raw = window.evaluate_js(
                    "JSON.stringify((function(){try{return {href:String(location.href||''),"
                    "injected:!!window.__skycOfflineInjected,"
                    "rail:!!document.querySelector('.rail-nav')};}"
                    "catch(e){return {href:'',injected:false,rail:false};}})())"
                )
                if isinstance(raw, str) and raw:
                    state = json.loads(raw)
                elif isinstance(raw, dict):
                    state = raw
                else:
                    state = {}
            except Exception:  # noqa: BLE001 - window may be mid-navigation
                state = {}
            href = str(state.get("href") or "")
            if href:
                try:
                    host = urlparse(href).netloc
                    site_host = urlparse(self.store.site_url).netloc
                except Exception:  # noqa: BLE001
                    host = site_host = ""
                if host and site_host and host == site_host and state.get("rail") and not state.get("injected"):
                    if not self.bundle.installed():
                        self._maybe_update_bundle()
                    if self.bundle.installed():
                        self._inject_bundle(window)
            if self._stop.wait(1.2):
                return

    def _inject_bundle(self, window: Any) -> bool:
        files = self.bundle.files()
        offline_js = files.get("offline.js") or ""
        inject_js = files.get("inject.js") or ""
        if not offline_js or not inject_js:
            return False
        css_json = json.dumps(files.get("offline.css") or "", ensure_ascii=False)
        script = (
            "(function(){"
            "if (window.__skycOfflineInjected) return;"
            "var style = document.getElementById('skyc-offline-style');"
            "if (!style) { style = document.createElement('style'); style.id = 'skyc-offline-style';"
            " document.head.appendChild(style); }"
            "style.textContent = " + css_json + ";"
            "window.__skycOfflineVendorBase = '/vendor/';"
            "try { (function(){" + offline_js + "\n})(); } catch (e) { console.error('skyc offline app', e); return; }"
            "try { (function(){" + inject_js + "\n})(); } catch (e) { console.error('skyc offline inject', e); }"
            "})();"
        )
        try:
            window.evaluate_js(script)
            return True
        except Exception as exc:  # noqa: BLE001 - page may be navigating
            self.logger.debug("offline bundle injection failed: %s", exc)
            return False

    def open_plugin_window(self, plugin_id: str, page: str = "") -> dict[str, Any]:
        plugin_id = str(plugin_id or "")
        entry = self.offline.plugin(plugin_id)
        if not entry:
            return {"success": False, "error": "这个插件还没有下载到本地"}
        path = self.offline.plugin_page_path(plugin_id, str(page or ""))
        if path is None:
            return {"success": False, "error": "插件没有可打开的页面"}
        webview = self._webview()
        media = self._media()
        if webview is None or media is None:
            return {"success": False, "error": "窗口模块不可用"}
        with self._lock:
            existing = self._plugin_windows.get(plugin_id)
            if existing is not None:
                self._restore_window(existing)
                return {"success": True, "existing": True}
        url = (
            f"{media.base_url}/xy/plugins/{quote(plugin_id, safe='')}"
            f"/pages/{quote(path.name, safe='')}"
        )
        try:
            window = webview.create_window(
                title=f"{entry.get('name') or plugin_id} · 离线",
                url=url,
                js_api=self,
                width=1220,
                height=860,
                min_size=(760, 520),
                resizable=True,
            )
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("could not open the offline plugin window: %s", exc)
            return {"success": False, "error": f"打开窗口失败：{exc}"}
        with self._lock:
            self._plugin_windows[plugin_id] = window
        try:
            window.events.closed += lambda: self._forget_plugin(plugin_id, window)
        except Exception:  # noqa: BLE001
            pass
        return {"success": True}

    def xueyuan_open_hub(self) -> dict[str, Any]:
        """Called by the floating button injected into the site window."""
        return self.open_window()

    def open_external_url(self, url: str) -> bool:
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            return False
        try:
            return bool(self.gui.open_external(url))
        except Exception:  # noqa: BLE001
            return False

    # ---- site setup -------------------------------------------------------

    def get_state(self) -> dict[str, Any]:
        return self._state_payload()

    def test_site(self, url: str, ignore_ssl: bool = False) -> dict[str, Any]:
        try:
            site = normalize_site_url(str(url or ""))
        except XueYuanError as exc:
            return {"success": False, "error": exc.message}
        try:
            response = requests.get(
                site + "/api/v1/version",
                timeout=10,
                verify=not bool(ignore_ssl),
                headers={"Accept": "application/json", "User-Agent": "SkyCMedia"},
            )
            payload = response.json()
        except requests.exceptions.SSLError:
            return {"success": False, "error": "SSL 证书校验失败。自签名证书需要勾选「忽略 SSL 问题（危险）」。"}
        except requests.exceptions.RequestException as exc:
            return {"success": False, "error": f"连不上站点：{exc}"}
        except ValueError:
            return {"success": False, "error": "站点返回的不是 JSON，地址可能不对"}
        if not response.ok or not isinstance(payload, dict) or "version" not in payload:
            return {"success": False, "error": "这个地址不是星空学园站点"}
        return {
            "success": True,
            "version": str(payload.get("version") or ""),
            "site": site,
            "message": f"连接成功 · 版本 {payload.get('version') or '未知'}",
        }

    def set_site(self, url: str, ignore_ssl: bool = False) -> dict[str, Any]:
        try:
            site = normalize_site_url(str(url or ""))
        except XueYuanError as exc:
            return {"success": False, "error": exc.message}
        try:
            self._apply_site(site, bool(ignore_ssl))
        except Exception as exc:  # noqa: BLE001 - disk errors
            return {"success": False, "error": f"保存失败：{exc}"}
        return self._state_payload()

    # ---- login ------------------------------------------------------------

    def login_with_secret(self, text: str) -> dict[str, Any]:
        try:
            site, code = parse_login_text(str(text or ""))
        except XueYuanError as exc:
            return {"success": False, "error": exc.message}
        if site and site != self.store.site_url:
            self._apply_site(site, self.store.ignore_ssl, clear_auth=True)
        if not self.store.site_url:
            return {"success": False, "error": "请先设置站点地址，或者粘贴带站点信息的登录串"}
        return self._complete_login(code, open_site=False)

    def _complete_login(self, code: str, *, open_site: bool = True) -> dict[str, Any]:
        try:
            exchanged = self.client.exchange_code(code)
        except XueYuanError as exc:
            return {"success": False, "error": exc.message}
        token = str(exchanged.get("token") or "")
        if not token:
            return {"success": False, "error": "站点没有返回登录凭据"}
        self.store.update(
            token=token,
            token_expires_at=exchanged.get("expires_at"),
            device_id=exchanged.get("device_id"),
            user=exchanged.get("user") or {},
        )
        # Pull the catalogue right away so the offline tab is not empty.
        try:
            self._refresh_overview_inner()
        except XueYuanError as exc:
            self.logger.info("overview refresh after login failed: %s", exc.message)
        # 登录完成后立刻请求最新专用代码；拿不到就继续用本地旧版，后台会再试
        try:
            self.ensure_bundle()
        except Exception as exc:  # noqa: BLE001 - never fail login on bundle download
            self.logger.info("bundle update after login failed: %s", exc)
        payload = self._state_payload()
        payload["open_site"] = bool(open_site)
        if open_site and self._hub_window is None:
            self.open_window()
        self._notify_hub(open_site=open_site)
        return payload

    def handle_deep_link(self, url: str) -> dict[str, Any]:
        """Entry point for ``skycmedia://xueyuan/login?...`` links."""
        try:
            site, code = parse_login_text(str(url or ""))
        except XueYuanError as exc:
            return {"success": False, "error": exc.message}
        if site and site != self.store.site_url:
            self._apply_site(site, self.store.ignore_ssl, clear_auth=True)
        if not self.store.site_url:
            return {"success": False, "error": "请先在 Micro Xueyuan 里设置站点地址"}
        result = self._complete_login(code, open_site=True)
        if not result.get("success"):
            # Still make sure the user sees the window when the link fails.
            self.open_window()
            self._notify_hub()
        return result

    def refresh_login(self) -> dict[str, Any]:
        if not self.store.logged_in:
            return {"success": False, "error": "还没有登录", "need_login": True}
        try:
            payload = self.client.me(self.store.token)
        except XueYuanError as exc:
            return self._handle_error(exc)
        if isinstance(payload.get("user"), dict):
            self.store.update(user=payload["user"])
        return self._state_payload()

    def logout(self) -> dict[str, Any]:
        token = self.store.token
        if token and self.store.site_url:
            try:
                self.client.logout(token)
            except XueYuanError:
                pass
        self._clear_auth()
        self._notify_hub()
        return self._state_payload()

    # ---- overview / offline ----------------------------------------------

    def _refresh_overview_inner(self) -> dict[str, Any]:
        if not self.store.logged_in:
            raise XueYuanError("还没有登录", 401)
        overview = self.client.overview(self.store.token)
        self.offline.apply_overview(overview, self.store.site_url)
        return overview

    def refresh_overview(self) -> dict[str, Any]:
        try:
            self._refresh_overview_inner()
        except XueYuanError as exc:
            return self._handle_error(exc)
        payload = self._state_payload()
        payload["offline"] = self.offline.state()
        return payload

    def get_offline_state(self) -> dict[str, Any]:
        payload = self._state_payload()
        payload["offline"] = self.offline.state()
        return payload

    def check_updates(self) -> dict[str, Any]:
        """Refresh the cloud catalogue and return the downloaded items that differ."""
        if not self.store.logged_in:
            return {"success": False, "error": "请先登录", "need_login": True,
                    "offline": self.offline.state()}
        try:
            self._refresh_overview_inner()
        except XueYuanError as exc:
            payload = self._handle_error(exc)
            payload["offline"] = self.offline.state()
            return payload
        payload = self._state_payload()
        payload["offline"] = self.offline.state()
        payload["updates"] = payload["offline"].get("updates") or []
        return payload

    def get_course(self, slug: str) -> dict[str, Any]:
        entry = self.offline.course(str(slug or ""))
        if not entry:
            return {"success": False, "error": "这门课程还没有下载到本地"}
        return {"success": True, "course": entry.get("course") or {}, "chapters": entry.get("chapters") or []}

    def get_bank(self, bank_id: Any) -> dict[str, Any]:
        entry = self.offline.bank(str(bank_id or ""))
        if not entry:
            return {"success": False, "error": "这个题库还没有下载到本地"}
        return {"success": True, "bank": entry.get("bank") or {}, "questions": entry.get("questions") or []}

    def download(self, kind: str, key: Any) -> dict[str, Any]:
        if not self.store.logged_in:
            return {"success": False, "error": "请先登录", "need_login": True}
        kind = str(kind or "")
        key = str(key or "")
        token = self.store.token
        try:
            if kind == "course":
                payload = self.client.course(token, key)
                saved = self.offline.save_course(payload)
            elif kind == "bank":
                payload = self.client.bank(token, key)
                saved = self.offline.save_bank(payload)
            elif kind == "library":
                catalog = self.offline.catalog().get("library") or []
                meta = next((item for item in catalog if str(item.get("id")) == key), None)
                if meta is None:
                    return {"success": False, "error": "目录里找不到这份资料，先刷新目录"}
                data = self.client.library_file(token, key)
                saved = self.offline.save_library(meta, data)
            elif kind == "plugin":
                payload = self.client.plugin_bundle(token, key)
                saved = self.offline.save_plugin(payload)
            else:
                return {"success": False, "error": "不支持的下载类型"}
        except XueYuanError as exc:
            return self._handle_error(exc)
        return {"success": True, "item": saved, "state": self._state_payload()}

    def remove_download(self, kind: str, key: Any) -> dict[str, Any]:
        removed = self.offline.remove_download(str(kind or ""), str(key or ""))
        return {"success": removed, "state": self._state_payload()}

    def open_library_item(self, item_id: Any) -> dict[str, Any]:
        entry = self.offline.library(str(item_id or ""))
        path = self.offline.library_file_path(str(item_id or ""))
        media = self._media()
        if entry is None or path is None or media is None:
            return {"success": False, "error": "这份资料还没有下载到本地"}
        rel = str(entry.get("path") or "")
        url = f"{media.base_url}/xy/" + "/".join(quote(part, safe="") for part in rel.split("/"))
        opened = False
        try:
            opened = bool(self.gui.open_external(url))
        except Exception:  # noqa: BLE001
            opened = False
        if not opened:
            return {"success": False, "error": f"没打开成，文件在本地：{path}"}
        return {"success": True}

    # ---- offline actions --------------------------------------------------

    def save_progress(
        self,
        lesson_id: Any,
        status: str = "",
        progress_pct: Any = 0,
        last_position: Any = 0,
        time_spent_sec: Any = 0,
    ) -> dict[str, Any]:
        try:
            entry = self.offline.set_progress(
                int(lesson_id),
                {
                    "status": status,
                    "progress_pct": progress_pct,
                    "last_position": last_position,
                    "time_spent_sec": time_spent_sec,
                },
            )
        except (TypeError, ValueError):
            return {"success": False, "error": "进度参数不对"}
        return {"success": True, "progress": entry, "state": self._state_payload()}

    def save_note(self, key: str, value: Any) -> dict[str, Any]:
        try:
            note = self.offline.save_note(str(key or ""), value)
        except XueYuanError as exc:
            return {"success": False, "error": exc.message}
        return {"success": True, "note": note, "state": self._state_payload()}

    def todo_create(self, fields: dict[str, Any]) -> dict[str, Any]:
        item = self.offline.todo_create(fields if isinstance(fields, dict) else {})
        return {"success": True, "item": item, "state": self._state_payload()}

    def todo_update(self, item_id: Any, fields: dict[str, Any]) -> dict[str, Any]:
        item = self.offline.todo_update(item_id, fields if isinstance(fields, dict) else {})
        if item is None:
            return {"success": False, "error": "找不到这条待办"}
        return {"success": True, "item": item, "state": self._state_payload()}

    def todo_toggle(self, item_id: Any, done: Any = None) -> dict[str, Any]:
        flag = None if done is None else bool(done)
        item = self.offline.todo_toggle(item_id, flag)
        if item is None:
            return {"success": False, "error": "找不到这条待办"}
        return {"success": True, "item": item, "state": self._state_payload()}

    def todo_delete(self, item_id: Any) -> dict[str, Any]:
        removed = self.offline.todo_delete(item_id)
        return {"success": removed, "state": self._state_payload()}

    def todo_list_create(self, name: str, color: str = "blue") -> dict[str, Any]:
        entry = self.offline.todo_list_create(str(name or ""), str(color or "blue"))
        return {"success": True, "list": entry, "state": self._state_payload()}

    def todo_list_delete(self, list_id: Any) -> dict[str, Any]:
        removed = self.offline.todo_list_delete(list_id)
        return {"success": removed, "state": self._state_payload()}

    def checkin(self) -> dict[str, Any]:
        result = self.offline.checkin()
        return {"success": True, "already": result.get("already"), "checkin": result.get("status"), "state": self._state_payload()}

    def submit_practice(self, question_ids: Any, answers: Any, duration_sec: Any = 0) -> dict[str, Any]:
        try:
            ids = [int(q) for q in (question_ids or [])]
            sec = max(0, int(duration_sec or 0))
        except (TypeError, ValueError):
            return {"success": False, "error": "练习参数不对"}
        if not ids:
            return {"success": False, "error": "没有题目"}
        try:
            entry = self.offline.submit_practice(ids, answers if isinstance(answers, dict) else {}, sec)
        except XueYuanError as exc:
            return {"success": False, "error": exc.message}
        return {"success": True, "result": entry, "state": self._state_payload()}

    def submit_game(self, game: str, score: Any, duration_sec: Any = 0, detail: Any = None) -> dict[str, Any]:
        try:
            sc = int(score or 0)
            sec = max(0, int(duration_sec or 0))
        except (TypeError, ValueError):
            return {"success": False, "error": "游戏参数不对"}
        entry = self.offline.submit_game(str(game or "crossword"), sc, sec, detail if isinstance(detail, dict) else {})
        return {"success": True, "result": entry, "state": self._state_payload()}

    def sync_now(self) -> dict[str, Any]:
        if not self.store.logged_in:
            return {"success": False, "error": "请先登录", "need_login": True}
        summary = self.offline.sync(self.client, self.store.token)
        if summary.get("auth_failed"):
            self._clear_auth()
            self._notify_hub()
            return {"success": False, "error": "登录状态已失效，请重新登录", "need_login": True}
        if summary.get("failed", 0) == 0:
            try:
                self._refresh_overview_inner()
            except XueYuanError as exc:
                if exc.status in AUTH_ERROR_STATUSES:
                    return self._handle_error(exc)
        payload = self._state_payload()
        payload["result"] = summary
        payload["offline"] = self.offline.state()
        return payload

    def xueyuan_plugin_offline_api(self, plugin_id: str, action: str, method: str = "GET", body: Any = None) -> dict[str, Any]:
        try:
            return self.offline.plugin_offline_api(plugin_id, action, method, body)
        except Exception as exc:  # noqa: BLE001 - never break the plugin page
            self.logger.debug("offline plugin api failed: %s", exc)
            return {"ok": False, "error": str(exc)}
