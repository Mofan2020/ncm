#!/usr/bin/env python3
"""SkycMedia - desktop entry point.

Launches the pywebview window that hosts ``src/gui/assets`` and wires it to the
Python bridge.  Works from source (``python3 main.py``) and from the frozen
PyInstaller builds produced by ``main.spec``.
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
import threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import get_settings  # noqa: E402
from src.resources import (  # noqa: E402
    bundle_root,
    ensure_resources,
    is_frozen,
    resource_path,
)
from src.version import APP_DISPLAY_NAME, __version__  # noqa: E402

__all__ = ["main"]

MIN_SIZE = (780, 560)
DEFAULT_SIZE = (1080, 720)
#: Below this the interface cannot be worked with at all.  It is the floor
#: the window size falls back to when the screen itself is tiny.
FLOOR_SIZE = (360, 300)


def _configure_logging(debug: bool) -> None:
    """Log to ``<config dir>/ncm.log``; echo to stderr in debug mode."""
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)

    settings = get_settings()
    try:
        log_path = settings.config_path.parent / "ncm.log"
        handler: logging.Handler = logging.handlers.RotatingFileHandler(
            log_path, maxBytes=512 * 1024, backupCount=2, encoding="utf-8"
        )
        handler.setLevel(logging.DEBUG if debug else logging.WARNING)
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
        root.addHandler(handler)
    except OSError as exc:  # pragma: no cover - unwritable config dir
        print(f"warning: cannot write log file: {exc}", file=sys.stderr)

    if debug:
        stream = logging.StreamHandler()
        stream.setLevel(logging.DEBUG)
        stream.setFormatter(logging.Formatter("%(levelname)-7s %(name)s: %(message)s"))
        root.addHandler(stream)


def _primary_screen() -> tuple[int, int, int, int] | None:
    """The primary screen's size and origin, in window units.

    pywebview reports the screen in the same units it uses for the window --
    on Windows the process is per-monitor DPI aware, so both are logical
    pixels -- which is what makes comparing the two meaningful.
    """
    try:
        import webview  # imported lazily so --version works without a GUI

        screen = (webview.screens or [None])[0]
        if screen is None:
            return None
        return (int(screen.width), int(screen.height),
                int(getattr(screen, "x", 0) or 0), int(getattr(screen, "y", 0) or 0))
    except Exception as exc:  # pragma: no cover - headless / exotic backends
        logging.getLogger("ncm").debug("cannot query screens: %s", exc)
        return None


def _fit_to_screen(width: int, height: int, screen: tuple[int, int]) -> tuple[int, int]:
    """Clamp a window size to what the screen can actually show.

    The screen wins over MIN_SIZE.  A window that does not fit is cut off by
    the screen, and the parts hanging over the edge cannot be reached, so on
    a small or high-DPI display the window has to end up *smaller* than the
    preference rather than bigger.
    """
    screen_w, screen_h = screen
    max_w = max(FLOOR_SIZE[0], int(screen_w * 0.92))
    # Less than the full height: the window frame and the taskbar both eat
    # into the area the interface can use.
    max_h = max(FLOOR_SIZE[1], int(screen_h * 0.86))
    return (max(FLOOR_SIZE[0], min(int(width), max_w)),
            max(FLOOR_SIZE[1], min(int(height), max_h)))


def _window_min_size(screen: tuple[int, int, int, int] | None) -> tuple[int, int]:
    """The smallest window worth showing, limited by what the screen allows."""
    min_w, min_h = MIN_SIZE
    if screen is not None:
        min_w = min(min_w, max(FLOOR_SIZE[0], int(screen[0] * 0.92)))
        min_h = min(min_h, max(FLOOR_SIZE[1], int(screen[1] * 0.86)))
    return (min_w, min_h)


def _initial_geometry(width: int, height: int,
                      screen: tuple[int, int, int, int] | None = None
                      ) -> tuple[int, int, int | None, int | None]:
    """Clamp the stored window size to the current screen and centre it."""
    if screen is None:
        screen = _primary_screen()
    if screen is None:
        return width, height, None, None
    screen_w, screen_h, screen_x, screen_y = screen
    width, height = _fit_to_screen(width, height, (screen_w, screen_h))
    x = screen_x + max(0, (screen_w - width) // 2)
    y = screen_y + max(0, (screen_h - height) // 3)
    return width, height, x, y


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="SkycMedia",
        description=f"{APP_DISPLAY_NAME} / 网易云音乐 + B站 第三方客户端",
    )
    parser.add_argument("--debug", action="store_true", help="verbose logging and dev tools")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--self-test", action="store_true", dest="self_test",
                        help="check bundled assets and exit (used by CI builds)")
    parser.add_argument("--report", metavar="PATH", default=None,
                        help="write the --self-test report to PATH (frozen builds have no stdout)")
    parser.add_argument("--frame-dump", metavar="PNG", dest="frame_dump", default=None,
                        help="play a Bilibili video and write the current frame to PNG (opens a window)")
    parser.add_argument("--bvid", metavar="BVID", default="BV1Baxj61ESa",
                        help="the video --frame-dump plays (default: %(default)s)")
    parser.add_argument("open_url", nargs="?", default=None, help=argparse.SUPPRESS)
    return parser.parse_args(argv)


# Draws the video into a canvas and hands the image back as a data URL.  The
# DOM cannot tell a black picture from a working one: "readyState 4" and "the
# decoder produced a frame" both read fine while the screen shows nothing.
_FRAME_DUMP_JS = """
(() => {
    const v = document.getElementById('bili-video');
    if (!v) return {error: 'no video element'};
    const info = {
        readyState: v.readyState,
        currentTime: Math.round((v.currentTime || 0) * 100) / 100,
        videoWidth: v.videoWidth, videoHeight: v.videoHeight,
        paused: v.paused,
        errorCode: v.error ? v.error.code : null,
        srcKind: (v.src || '').slice(0, 14)
    };
    if (!v.videoWidth) return info;
    const c = document.createElement('canvas');
    c.width = Math.min(v.videoWidth, 640);
    c.height = Math.round(c.width * v.videoHeight / v.videoWidth);
    const ctx = c.getContext('2d');
    try { ctx.drawImage(v, 0, 0, c.width, c.height); }
    catch (e) { info.error = 'draw: ' + e; return info; }
    try { info.png = c.toDataURL('image/png'); }
    catch (e) { info.error = 'toDataURL: ' + e; }
    return info;
})()
"""


def _frame_dump(report_path: str, bvid: str) -> int:
    """Play a video in a real window and write the current frame to a PNG.

    Deliberately not part of the headless self test: it opens a window, so it
    can only be run by hand.  It exists because a packaged build can behave
    differently from the same code run from source, and the only way to tell
    the two apart is to look at the picture the packaged build produced.
    """
    import base64
    import threading
    import time

    try:
        import webview
    except ImportError:
        print("pywebview is not installed", file=sys.stderr)
        return 1

    from src.gui.bridge import GuiBridge

    bridge = GuiBridge()
    bridge.set_webview_module(webview)
    media = bridge.media
    try:
        media.start()
    except Exception as exc:  # pragma: no cover - port exhaustion
        print(f"the media server could not start: {exc}", file=sys.stderr)
        return 1
    html_path = resource_path("src", "gui", "assets", "index.html")
    media.set_ui_root(html_path.parent)
    ui_url = media.ui_url("index.html")
    if not ui_url:
        print("the media server has no address", file=sys.stderr)
        return 1

    window = webview.create_window("SkycMedia", url=ui_url, js_api=bridge,
                                   width=900, height=640)
    bridge._window = window
    bridge.set_window(window)
    result: dict = {}

    def _worker() -> None:
        try:
            time.sleep(18)  # let the interface boot
            window.evaluate_js(
                f"window.openBiliPlayer({{bvid: {bvid!r}, name: 'dump'}});"
                f"window.loadBiliStreams({bvid!r}, 0);")
            time.sleep(14)
            info = window.evaluate_js(_FRAME_DUMP_JS) or {}
            png = info.pop("png", None)
            if png and "," in png:
                data = base64.b64decode(png.split(",", 1)[1])
                with open(report_path, "wb") as handle:
                    handle.write(data)
                info["png_bytes"] = len(data)
            else:
                info["png_bytes"] = 0
            result.update(info)
        except Exception as exc:  # noqa: BLE001 - report instead of crashing
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                window.destroy()
            except Exception:
                pass

    threading.Thread(target=_worker, daemon=True).start()
    webview.start()
    lines = [f"frame dump {bvid}"]
    for key, value in result.items():
        lines.append(f"  {key}: {value}")
    text = "\n".join(lines)
    print(text)
    with open(report_path + ".txt", "w", encoding="utf-8") as handle:
        handle.write(text + "\n")
    return 0 if result.get("png_bytes") else 1


def _self_test(report_path: str | None = None) -> int:
    """Verify a frozen build can find its assets and its dependencies work.

    Deliberately headless: this is the smoke test CI runs against the packaged
    binary on Windows and macOS, where a GUI window cannot be opened.

    It must never raise: a windowed build with an unhandled exception pops a
    modal dialog and hangs an unattended runner forever (observed on Windows).
    """
    try:
        return _run_self_test(report_path)
    except BaseException as exc:  # pragma: no cover - guard against CI hangs
        _emit_report([("self-test crashed", False, f"{type(exc).__name__}: {exc}")],
                     report_path)
        return 1


def _run_self_test(report_path: str | None = None) -> int:
    checks: list[tuple[str, bool, str]] = []

    # Exercise the Windows unpack path here too, so CI proves the archive is
    # usable rather than merely present.  No-op everywhere else.
    unpacked = ensure_resources()
    checks.append(("resource unpack", True, str(unpacked) if unpacked
                   else "not used on this build"))

    assets = resource_path("src", "gui", "assets")
    index_path = assets / "index.html"
    missing = [name for name in ("index.html", "app.js", "style.css")
               if not (assets / name).exists()]
    checks.append(("ui assets", not missing, str(assets) if not missing
                   else f"missing: {', '.join(missing)}"))

    # Existence is not loadability.  Assert the URL handed to the webview is a
    # well-formed file URI whose query survives parsing -- the failure mode this
    # guards is "the file is on disk but the browser cannot load its URL", which
    # a file-existence check passes straight through.
    try:
        from urllib.parse import urlsplit

        probe = urlsplit(f"{index_path.as_uri()}?theme=dark&mode=dark&lang=zh_cn")
        url_ok = (probe.scheme == "file"
                  and probe.path.replace("\\", "/").endswith("index.html")
                  and probe.query == "theme=dark&mode=dark&lang=zh_cn")
        url_detail = f"scheme={probe.scheme} query={probe.query or '-'}"
    except Exception as exc:  # pragma: no cover - defensive
        url_ok, url_detail = False, f"{type(exc).__name__}: {exc}"
    checks.append(("ui url", url_ok, url_detail))

    from src.i18n import get_i18n

    i18n = get_i18n()
    languages = i18n.available_languages
    catalogue = i18n.get_flat_translations("zh_cn")
    checks.append(("translations", len(languages) >= 2 and len(catalogue) > 100,
                   f"{len(catalogue)} strings, {', '.join(sorted(languages))}"))

    from src.core.crypto import eapi_body, sign_eapi

    params = sign_eapi("/api/test", {"a": 1})
    checks.append(("eapi signing", len(params) > 64 and params == params.upper(),
                   f"{len(params)} hex chars"))
    checks.append(("eapi body", set(eapi_body("/api/test", {})) == {"params"}, "params key"))

    from src.core.downloader import MAX_CONCURRENT

    checks.append(("downloader", MAX_CONCURRENT == 3, f"max_concurrent={MAX_CONCURRENT}"))

    # 打包版必须能自己找到 ffmpeg：YouTube 只给分轨视频，缺了它下载会直接失败。
    try:
        from src.core.youtube_download import find_ffmpeg

        ffmpeg_path = find_ffmpeg()
        checks.append(("ffmpeg", bool(ffmpeg_path) and Path(ffmpeg_path).is_file(),
                       ffmpeg_path or "not found"))
    except Exception as exc:  # pragma: no cover - defensive
        checks.append(("ffmpeg", False, f"{type(exc).__name__}: {exc}"))

    # 打包版要自带一份 yt-dlp：用户可以不升级应用，单独更新外面的可执行文件，
    # 但没更新过的时候 YouTube 下载必须开箱可用。
    try:
        from yt_dlp import version as yt_version

        bundled = str(getattr(yt_version, "__version__", "") or "")
        checks.append(("yt-dlp bundled", bool(bundled), bundled or "missing version"))
    except Exception as exc:  # pragma: no cover - defensive
        checks.append(("yt-dlp bundled", False, f"{type(exc).__name__}: {exc}"))

    # 番剧规则用 lxml，那是原生扩展，PyInstaller 对它的收集不完全。
    # 这两个模块是在方法里懒导入的，所以导入 GuiBridge 并不会把它们带进来——
    # 打包版可能"文件都在却导不进来"，而界面上只会显示"模块不可用"。
    # 编译一条真实的 XPath，确认 libxml2 那层也在。
    try:
        from lxml import etree

        from src.core import bangumi_rules, bangumi_source

        etree.XPath("//div[contains(@class,'x')]")
        probe_rule = bangumi_rules.Rule(name="probe", search_url="u", search_list="//a")
        stream_ok = bool(bangumi_source.find_streams(
            '<video src="https://e.com/a.mp4"></video>', "https://e.com/"))
        rules_ok = probe_rule.usable and stream_ok
        rules_detail = f"lxml {'.'.join(str(part) for part in etree.LXML_VERSION[:3])}"
    except Exception as exc:  # pragma: no cover - 打包坏了才走到
        rules_ok, rules_detail = False, f"{type(exc).__name__}: {exc}"
    checks.append(("bangumi rules", rules_ok, rules_detail))

    from src.config import get_settings

    settings = get_settings()
    checks.append(("settings", settings.download.max_concurrent <= MAX_CONCURRENT,
                   str(settings.config_path)))

    from src.gui.bridge import GuiBridge

    bridge = GuiBridge()
    strings = bridge.get_translations()
    checks.append(("bridge api", len(strings) > 100, f"{len(strings)} strings"))

    from src.core.library import get_library

    library = get_library()
    checks.append(("library store", library.path.name == "library.json",
                   str(library.path)))

    from src.core.localmusic import guess_from_filename

    artist, title = guess_from_filename("01 - Artist - Title")
    checks.append(("local scanner", (artist, title) == ("Artist", "Title"),
                   f"{artist} / {title} (tags read on demand)"))

    from src.core.lyrics import build_timed_lyrics

    timed = build_timed_lyrics("[00:01.50]line one\n[00:02.00]line two")
    checks.append(("timed lyrics", len(timed) == 2 and timed[0]["time"] == 1500,
                   f"{len(timed)} lines, first at {timed[0]['time'] if timed else '-'} ms"))

    from src.core.mediaserver import MediaServer

    server = MediaServer()
    base_url = ""
    healthy = False
    ui_ok = False
    ui_url = None
    ui_detail = "not checked"
    try:
        import requests

        base_url = server.start()
        response = requests.get(server.url_for_health(), timeout=5)
        healthy = response.status_code == 200 and response.text.strip() == "ok"

        # The webview loads the interface over this server, so prove the route
        # really serves index.html -- not just that the file exists on disk.
        server.set_ui_root(assets)
        ui_url = server.ui_url("index.html", query="theme=dark&mode=dark&lang=zh_cn")
        page = requests.get(ui_url, timeout=5)
        ui_ok = (page.status_code == 200
                 and "text/html" in page.headers.get("Content-Type", "")
                 and len(page.content) > 10_000)
        ui_detail = (f"{page.status_code} {page.headers.get('Content-Type', '-')} "
                     f"{len(page.content)}B, ascii_url={ui_url.isascii()}")
        if not ui_url.isascii():
            ui_ok = False
            ui_detail += " (url is not ASCII - webview may refuse it)"
    except Exception as exc:  # pragma: no cover - port/permission problems
        base_url = f"error: {type(exc).__name__}: {exc}"
    finally:
        server.stop()
    checks.append(("media server", healthy, base_url or "did not start"))
    checks.append(("ui over http", ui_ok, ui_detail))

    # Leave behind the same diagnostics file the real startup writes, so CI can
    # assert on the URL that would actually be handed to the webview.
    if ui_ok:
        try:
            _write_load_diagnostics(report_path, ui_url, index_path)
        except Exception:  # pragma: no cover - diagnostics are best effort
            pass

    try:
        import webview

        backend = getattr(webview, "__version__", "?")
        gui_ok = hasattr(webview, "create_window") and hasattr(webview, "start")
        screens = len(getattr(webview, "screens", []) or [])
        detail = f"pywebview {backend}, {screens} screen(s)"
    except Exception as exc:  # pragma: no cover - depends on the platform
        gui_ok, detail = False, f"{type(exc).__name__}: {exc}"
    checks.append(("pywebview", gui_ok, detail))

    try:
        from qrcode import QRCode

        from src.core.png import render_matrix

        code = QRCode(box_size=4, border=1)
        code.add_data("self-test")
        code.make(fit=True)
        # Prove the real code path, not merely that the package imports: the
        # QR code is drawn by src/core/png.py, which is what replaced Pillow.
        png = render_matrix(code.get_matrix(), 4)
        qr_ok = png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 100
        checks.append(("qrcode", qr_ok, f"{len(png)}B png, no imaging library"))
    except Exception as exc:  # pragma: no cover
        checks.append(("qrcode", False, f"{type(exc).__name__}: {exc}"))

    # The wallpaper is resized by the platform's own tool.  Exercise the one
    # this build will really call, so a Windows runner proves the PowerShell
    # route and a macOS runner proves sips -- neither is covered by running
    # the sources on the other OS.
    try:
        import tempfile

        from src.core import imaging
        from src.core.png import render_matrix as render_probe

        if not imaging.has_backend():
            checks.append(("image scaling", True, "no platform image tool - originals are kept"))
        else:
            with tempfile.TemporaryDirectory() as folder:
                probe = Path(folder)
                source = probe / "probe.png"
                target = probe / "probe.jpg"
                source.write_bytes(render_probe([[True, False], [False, True]], 32))
                scaled = imaging.downscale_to_jpeg(
                    source, target, max_edge=32, quality=80)
                checks.append(("image scaling", scaled,
                               f"{target.stat().st_size}B jpeg" if scaled
                               else "the platform tool failed"))
    except Exception as exc:  # pragma: no cover - depends on the platform
        checks.append(("image scaling", False, f"{type(exc).__name__}: {exc}"))

    failed = [name for name, passed, _ in checks if not passed]
    _emit_report(checks, report_path)
    return 0 if not failed else 1


def _emit_report(checks: list[tuple[str, bool, str]], report_path: str | None) -> None:
    """Print the report and write it to ``report_path`` -- never raise.

    A windowed (``console=False``) build has ``sys.stdout is None`` and its
    console defaults to a legacy code page (the app name is Chinese), so both
    the print and the write have to be fully guarded.
    """
    import platform

    lines = [f"{APP_DISPLAY_NAME} {__version__} self-test",
             f"python {platform.python_version()} on {platform.system()} {platform.machine()}",
             f"frozen: {bool(getattr(sys, 'frozen', False))}",
             ""]
    lines += [f"[{'PASS' if passed else 'FAIL'}] {name}: {detail}" for name, passed, detail in checks]
    failed = [name for name, passed, _ in checks if not passed]
    lines += ["", f"result: {'OK' if not failed else 'FAILED (' + ', '.join(failed) + ')'}"]
    report = "\n".join(lines)

    if report_path:
        try:
            Path(report_path).write_text(report + "\n", encoding="utf-8")
        except OSError:
            pass
    try:
        for stream in (sys.stdout, sys.stderr):
            if stream is None:
                continue
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
        if sys.stdout is not None:
            print(report, flush=True)
    except BaseException:
        pass


def _diagnostics_dir() -> Path:
    """Where the startup report goes.

    Not next to the executable: inside an app bundle that is inside the
    bundle itself, and a file added there invalidates the code signature --
    ``codesign --verify`` starts failing and macOS can refuse to start the
    app.  The directory the settings live in is writable and outside the
    bundle.
    """
    try:
        from src.config import get_settings

        return Path(get_settings().config_path).parent
    except Exception:  # pragma: no cover - the settings are not readable yet
        return Path.home()


def _write_load_diagnostics(report_path: str | None, ui_url: str | None,
                            html_path: Path, error: str | None = None) -> None:
    """Write what the webview was actually asked to load, plus the real error.

    When the window shows an error page instead of the app, the only useful
    information is the URL the webview ended up on and WebView2's own error
    string.  Neither reaches a ``console=False`` build's stdout, so they are
    written to a file the user can open.
    """
    import json
    import platform
    import traceback

    exe_dir = Path(sys.executable).resolve().parent if is_frozen() else Path.cwd()
    if report_path:
        target = Path(report_path)
    elif is_frozen():
        target = _diagnostics_dir() / "ncm-startup.log"
    else:
        target = exe_dir / "ncm-startup.log"

    info: dict[str, object] = {
        "time": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "version": __version__,
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
        "frozen": is_frozen(),
        "sys_executable": sys.executable,
        "_MEIPASS": getattr(sys, "_MEIPASS", None),
        "exe_dir": str(exe_dir),
        "html_path": str(html_path),
        "html_exists": html_path.is_file(),
        "html_size": html_path.stat().st_size if html_path.is_file() else None,
        "ui_url": ui_url,
        "resource_root": str(bundle_root()),
    }
    assets = html_path.parent
    if assets.is_dir():
        info["assets"] = {p.name: p.stat().st_size
                          for p in sorted(assets.iterdir()) if p.is_file()}
    if error:
        info["error"] = error
        info["traceback"] = traceback.format_exc()

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(info, ensure_ascii=False, indent=2),
                          encoding="utf-8")
    except OSError:
        pass

    # If the webview did load, ask it what happened.  This must never raise:
    # an unhandled exception in a windowed build pops a modal error dialog.
    try:
        window = _active_window()
        if window is not None:
            probe = (
                "JSON.stringify({href: location.href, title: document.title,"
                " body: (document.body ? document.body.innerText : '')"
                ".slice(0, 400)})"
            )
            result = window.evaluate_js(probe)
            if result:
                try:
                    info["page"] = json.loads(result)
                except (TypeError, ValueError):
                    info["page"] = str(result)
            target.write_text(json.dumps(info, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    except Exception:  # pragma: no cover - diagnostics must never break startup
        pass


def _active_window():
    """The pywebview window, once one exists."""
    try:
        import webview

        return webview.active_window()
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    settings = get_settings()
    if args.debug:
        settings.debug = True
    _configure_logging(settings.debug)
    log = logging.getLogger("ncm")

    if args.self_test:
        return _self_test(args.report)

    if args.frame_dump:
        return _frame_dump(args.frame_dump, args.bvid)

    # ``skycmedia://`` 链接可能来自刚被系统拉起的第二个进程：先看有没有已经
    # 开着的实例，有就把它转过去，自己退出，不抢用户已经开着的窗口。
    open_url = str(args.open_url or "").strip()
    if open_url.lower().startswith("skycmedia://"):
        from src.core.xueyuan import forward_to_running_instance

        if forward_to_running_instance(open_url):
            return 0
    else:
        open_url = ""

    try:
        import webview
    except ImportError:
        print(
            "pywebview is not installed.\n"
            "  pip install -r requirements.txt",
            file=sys.stderr,
        )
        return 1

    # Re-encode a wallpaper that was stored before the downscale existed.  It
    # is a no-op for everyone else, and it runs before the media server starts
    # so the first paint already serves the smaller file.
    try:
        settings.migrate_background_image()
    except Exception as exc:  # pragma: no cover - defensive
        log.info("wallpaper migration failed: %s", exc)

    # Unpack the asset archive on Windows before anything resolves a resource
    # path.  No-op on macOS and from source, so the macOS startup path is
    # unchanged.
    unpacked = ensure_resources()
    if unpacked is not None:
        log.info("resources: %s", unpacked)

    html_path = resource_path("src", "gui", "assets", "index.html")
    if not html_path.exists():
        print(f"error: UI assets are missing ({html_path})", file=sys.stderr)
        return 1

    from src.gui.bridge import GuiBridge
    from src.gui.theme import (
        apply_native_theme,
        effective_theme,
        normalize_theme,
        window_background_color,
    )

    bridge = GuiBridge()
    # Inject webview module for desktop lyrics window creation
    bridge.set_webview_module(webview)
    screen = _primary_screen()
    width, height, x, y = _initial_geometry(
        settings.ui.window_width or DEFAULT_SIZE[0],
        settings.ui.window_height or DEFAULT_SIZE[1],
        screen=screen,
    )

    # The player streams through a loopback HTTP server (see src/core/mediaserver):
    # it is the only way a webview may read local files and the only way we can
    # control the Referer the CDN sees.  A failure here disables playback but
    # must never stop the downloader from working.
    media = bridge.media
    media.configure(api_provider=lambda: bridge.api,
                    background_provider=settings.background_path)
    try:
        media.start()
        bridge.refresh_allowed_roots()
    except Exception as exc:  # pragma: no cover - port exhaustion / firewall
        log.warning("the media server could not start (%s); playback is disabled", exc)
    log.info("media server: %s", media.stats())

    # Micro Xueyuan：Windows 上把 skycmedia:// 写进 HKCU；后台线程做自动同步；
    # 实例文件让第二个进程/iOS 转发可以找到已经开着的那一份。
    try:
        from src.core.xueyuan import register_url_scheme_windows

        register_url_scheme_windows()
        bridge.xueyuan.start_background()
    except Exception as exc:  # noqa: BLE001 - 集成失败不影响主功能
        log.info("xueyuan background start failed: %s", exc)

    # The theme and language travel in the URL so the very first paint is
    # already correct (no white flash when the app opens in dark mode).
    theme_mode = normalize_theme(settings.ui.theme)
    ui_query = (f"theme={effective_theme(theme_mode)}"
                f"&mode={theme_mode}&lang={settings.ui.language}")

    # Serve the interface over the loopback server rather than from a file://
    # URL.  Windows cannot open a file:// URL whose path is not pure ASCII --
    # with a Chinese install directory WebView2 renders its "file may have been
    # deleted or moved" page instead of the app.  An http:// URL on 127.0.0.1
    # sidesteps that entirely, and the server is already running for playback.
    ui_url = None
    if media.running:
        media.set_ui_root(html_path.parent)
        ui_url = media.ui_url("index.html", query=ui_query)
        if ui_url:
            log.info("loading the interface from %s", ui_url)
    if ui_url is None:
        # Fallback for the (unreachable in practice) case where the server
        # could not bind: a file:// URL still works on an ASCII path.
        ui_url = f"{html_path.as_uri()}?{ui_query}"
        log.warning("falling back to a file:// url: %s", ui_url)

    # Record what we are about to ask for, before anything can go wrong.
    _write_load_diagnostics(args.report, ui_url, html_path)

    window = webview.create_window(
        title=APP_DISPLAY_NAME,
        url=ui_url,
        js_api=bridge,
        width=width,
        height=height,
        x=x,
        y=y,
        min_size=_window_min_size(screen),
        resizable=True,
        text_select=True,
        background_color=window_background_color(theme_mode),
    )
    bridge.set_window(window)
    bridge.apply_theme = lambda mode: apply_native_theme(window, mode)

    def _sync_native_theme() -> None:
        apply_native_theme(window, settings.ui.theme)

    def _record_loaded_page() -> None:
        """Once loaded, capture what the webview actually shows.

        If the window is an error page this is where its real text and URL land
        in ncm-startup.log, which is the only way to tell an ERR_FILE_NOT_FOUND
        apart from, say, a JS crash.
        """
        _write_load_diagnostics(args.report, ui_url, html_path)

    window.events.loaded += _sync_native_theme
    window.events.loaded += _record_loaded_page

    def _remember_geometry() -> None:
        try:
            if settings.ui.remember_window_size and window.width and window.height:
                settings.update_ui(window_width=int(window.width),
                                   window_height=int(window.height))
        except Exception as exc:  # pragma: no cover - window may be gone
            log.debug("cannot persist window size: %s", exc)

    window.events.closed += _remember_geometry

    def _shutdown() -> None:
        _remember_geometry()
        try:
            bridge.xueyuan.stop()
        except Exception:  # noqa: BLE001 - best effort
            pass
        try:
            media.stop()
        except Exception as exc:  # pragma: no cover - best effort
            log.debug("media server shutdown failed: %s", exc)

    window.events.closed += _shutdown

    # Micro Xueyuan：从命令行带进来的链接、以及 macOS 通过 Apple Event 送来的
    # 链接（应用已经在跑的时候点网页上的「打开 SkyCMedia」会走这条）。
    def _dispatch_xueyuan_url(link: str) -> None:
        try:
            bridge.handle_xueyuan_url(link)
        except Exception as exc:  # noqa: BLE001
            log.exception("xueyuan link failed: %s", exc)

    if open_url:
        threading.Timer(1.2, lambda: _dispatch_xueyuan_url(open_url)).start()
    try:
        from src.core.xueyuan import install_macos_url_handler

        install_macos_url_handler(
            lambda link: threading.Thread(
                target=_dispatch_xueyuan_url, args=(link,), daemon=True
            ).start()
        )
    except Exception as exc:  # noqa: BLE001 - 非 macOS 或没有 PyObjC
        log.debug("no macOS url handler: %s", exc)

    log.info("starting %s %s (pywebview %s)", APP_DISPLAY_NAME, __version__,
             getattr(webview, "__version__", "?"))

    try:
        webview.start(debug=settings.debug)
    except Exception as exc:  # pragma: no cover - backend/runtime missing
        log.exception("pywebview failed to start")
        _write_load_diagnostics(args.report, ui_url, html_path,
                                error=f"{type(exc).__name__}: {exc}")
        print(
            f"error: could not open the application window: {exc}\n"
            "  Windows: install the Microsoft Edge WebView2 runtime "
            "(https://developer.microsoft.com/microsoft-edge/webview2/)\n"
            "  Linux: install pywebview's GUI extras (pygobject or qt)",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
