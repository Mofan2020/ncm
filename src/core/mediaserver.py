"""A loopback HTTP media server for the player.

The UI is an HTML page inside a webview while the audio lives somewhere else:
either in a signed NetEase CDN URL (which wants the desktop client's ``Referer``)
or in a local file (which the webview's opaque ``file://`` origin is not allowed
to read).  Both are served from here, so the ``<audio>`` element only ever sees
``http://127.0.0.1:<port>/m/<token>/...``:

* ``/m/<token>/online/<song_id>?q=<level>`` - resolve + proxy the CDN stream
* ``/m/<token>/file?p=<abs path>``         - a local file, restricted to the
  configured music folders (and the download folder)
* ``/m/<token>/art?p=<abs path>``          - cover art embedded in a local file
* ``/m/<token>/bg``                        - the user's background image
* ``/m/<token>/pixiv?u=<url>``             - a pixiv picture (``i.pximg.net``
  answers 403 without the site's ``Referer``)
* ``/m/<token>/health``                    - readiness probe

``Range`` requests are forwarded (online) or honoured directly (local), which is
what makes seeking work.  Everything binds to ``127.0.0.1`` only and every path
carries a random token, so no other process on the machine can use the server to
read arbitrary files.
"""
from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

import requests

#: pixiv 的三件套（图片主机白名单、站点 Referer、浏览器 UA）。放在客户端
#: 模块里是因为 API 层和这一层必须用同一份值：白名单只要有一边漏掉一个
#: 主机，表现就是一半的图片忽然 403。
from src.core.pixiv import PIXIV_IMG_HOSTS, PIXIV_REFERER, PIXIV_UA

__all__ = ["MediaServer", "get_media_server"]

#: How long a resolved CDN url is reused before it is asked for again.
URL_TTL = 600.0

#: Streaming chunk size (kept small so a seek aborts quickly).
CHUNK = 256 * 1024

#: Cover-art cache budget (bytes) and the biggest single image we keep.  The UI
#: only ever draws small thumbnails, so this stays deliberately small: the
#: player must not eat hundreds of megabytes on an 8 GB machine.
COVER_CACHE_BYTES = 12 * 1024 * 1024
MAX_COVER_ENTRY_BYTES = 4 * 1024 * 1024

#: How many resolved CDN urls we remember (they expire after :data:`URL_TTL`).
MAX_CACHED_URLS = 512

#: pixiv 的图片缓存单独一个目录：原图动辄十几 MB，和封面挤在同一份预算里
#: 会把真正要显示的封面挤掉；分开也方便「清封面」不动这些。
PIXIV_CACHE_DIRNAME = "pixiv-img"

#: 多大的 pixiv 图片值得落盘。缩略图、头像、regular 都在几百 KB 以内，
#: 而原图经常十几 MB —— 缓存它既占地方，又因为地址带尺寸段几乎不会命中。
MAX_PIXIV_CACHE_BYTES = 2 * 1024 * 1024

#: The wallpaper is served scaled to this many pixels on the long edge.
#: A 4K display is 3840; going bigger only costs memory.  The CSS applies
#: its own blur on top, which hides the difference.
BACKGROUND_DISPLAY_EDGE = 1920

#: JPEG quality for the display-sized wallpaper.  It is blurred and dimmed
#: on screen, so 80 is indistinguishable from 95 and a third of the bytes.
BACKGROUND_DISPLAY_QUALITY = 80

log = logging.getLogger("ncm.media")


class _CoverCache:
    """Tiny LRU-ish cache so scrolling a local list does not re-read files."""

    def __init__(self, budget: int = COVER_CACHE_BYTES) -> None:
        self._budget = budget
        self._items: dict[str, tuple[bytes, str]] = {}
        self._order: list[str] = []
        self._size = 0
        self._lock = threading.Lock()

    def get(self, key: str) -> tuple[bytes, str] | None:
        with self._lock:
            return self._items.get(key)

    def put(self, key: str, value: tuple[bytes, str]) -> None:
        with self._lock:
            if key in self._items:
                return
            size = len(value[0])
            if size > MAX_COVER_ENTRY_BYTES:
                return
            self._items[key] = value
            self._order.append(key)
            self._size += size
            while self._size > self._budget and self._order:
                oldest = self._order.pop(0)
                dropped = self._items.pop(oldest, None)
                if dropped:
                    self._size -= len(dropped[0])

    @property
    def count(self) -> int:
        """How many images are held (for the memory report)."""
        with self._lock:
            return len(self._items)

    @property
    def size(self) -> int:
        """Bytes of image data held."""
        with self._lock:
            return self._size


class _Handler(BaseHTTPRequestHandler):
    """Request handler bound to one :class:`MediaServer`."""

    server_version = "ncm-media/1.0"
    protocol_version = "HTTP/1.1"

    #: Injected by :meth:`MediaServer._make_server`.
    media: MediaServer

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        log.debug("%s - %s", self.address_string(), fmt % args)

    # ------------------------------------------------------------- dispatching
    def do_GET(self) -> None:
        self._dispatch(send_body=True)

    def do_HEAD(self) -> None:
        self._dispatch(send_body=False)

    def _dispatch(self, *, send_body: bool) -> None:
        parsed = urlparse(self.path)
        parts = [unquote(part) for part in parsed.path.split("/") if part]
        query = parse_qs(parsed.query)
        if len(parts) < 3 or parts[0] != "m" or parts[1] != self.media.token:
            self._error(404, "not found")
            return
        route = parts[2]
        try:
            if route == "health":
                self._plain(b"ok", "text/plain; charset=utf-8", send_body)
            elif route == "ui":
                # The webview loads the interface from here instead of a
                # file:// URL.  Windows refuses to open a file:// URL whose
                # path is not pure ASCII (a Chinese install path renders
                # WebView2's "file may have been deleted or moved" page), and
                # going through the loopback server sidesteps that whole class
                # of problem.  Only files inside the bundled asset directory
                # are reachable.
                self._ui(parts[3:], send_body)
            elif route == "online":
                song_id = parts[3] if len(parts) > 3 else ""
                self._online(song_id, query.get("q", ["standard"])[0], send_body)
            elif route == "file":
                self._local(query.get("p", [""])[0], send_body)
            elif route == "content":
                # A MediaStore entry on a phone: the song is not a file on
                # disk but a row in the system media library, reached
                # through its content:// uri.
                self._content(query.get("u", [""])[0], send_body)
            elif route == "art":
                self._art(query.get("p", [""])[0], send_body)
            elif route == "cover":
                # Remote cover proxy -- plain NetEase picUrl, served through
                # the loopback so the webview never has to talk to the CDN
                # and the bytes land in the persistent cache for next time.
                self._cover(query.get("u", [""])[0], query.get("ext", ["jpg"])[0],
                            send_body)
            elif route == "bili":
                # Bilibili CDN proxy.  The CDN answers 403 without a matching
                # Referer, and a signed stream url has to stay in the
                # backend, so the webview asks the loopback for the bytes.
                # ``alt`` repeats: the other hosts the same file is on.
                self._bili(query.get("u", [""])[0], query.get("alt", []), send_body)
            elif route == "yt":
                # YouTube 视频直链代理。googlevideo 的地址带签名、又按出口 IP
                # 绑定，交给后端流式转发；Range 照转，播放器拖动才正常。
                self._youtube(query.get("u", [""])[0], send_body)
            elif route == "bl":
                # B站直播 CDN 代理：改写 m3u8 里的分片地址，页面的 <video>
                # 只和本机回环说话，Referer 由后端补。
                self._bili_live(query.get("u", [""])[0], send_body)
            elif route == "bgm":
                # Bangumi picture proxy.  The covers live on ``lain.bangumi.lat``
                # (or the matching host of another mirror).  They never change
                # under the same url, so they go through the same cover cache
                # the NetEase and Bilibili pictures use.
                self._bgm(query.get("u", [""])[0], send_body)
            elif route == "bgm-media":
                # Bangumi resource stream.  The resource sites the user
                # configures hand out direct links; some of them only serve
                # the file to a request that carries the site's own Referer,
                # and the webview cannot set one.  The loopback does it.
                # Range is forwarded -- the player asks for the first chunk
                # and then for the rest.
                # ``ref`` 是规则里写的 Referer。站点要求的是详情页的
                # Referer，不是播放地址自己的域，所以不能就地推。
                self._bgm_media(query.get("u", [""])[0], send_body,
                                query.get("ref", [""])[0])
            elif route == "pixiv":
                # Pixiv 图片代理。``i.pximg.net`` 对不带
                # ``Referer: https://www.pixiv.net/`` 的请求一律 403，而
                # ``<img>`` 设不了请求头 —— 这是整个 pixiv 页面能不能显示
                # 图片的唯一通道，所以主机白名单必须在这一层。
                self._pixiv(query.get("u", [""])[0], send_body)
            elif route == "link":
                # A second SkyCMedia process (usually Windows starting us for
                # a skycmedia:// link) hands the URL to the instance that is
                # already open through this loopback route.
                link = query.get("url", [""])[0]
                handler = self.media._link_handler
                if handler is not None and link:
                    threading.Thread(target=handler, args=(link,), daemon=True).start()
                    self._plain(b"ok", "text/plain; charset=utf-8", send_body)
                else:
                    self._error(404, "no link handler")
            elif route == "xy":
                # Offline XueYuan files: plugin pages and assets, downloaded
                # library items.  Only files under the xueyuan directory are
                # reachable.
                self._xy(parts[3:], send_body)
            elif route == "bg":
                self._background(send_body)
            else:
                self._error(404, "unknown route")
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:  # pragma: no cover - never kill the server
            log.warning("media request %s failed: %s", self.path, exc)
            self._error(500, "internal error")

    # ----------------------------------------------------------- small helpers
    def _error(self, code: int, message: str) -> None:
        body = message.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            self.close_connection = True

    def _plain(self, body: bytes, content_type: str, send_body: bool) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def _send_headers(self, status: int, content_type: str, length: int | None,
                      extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if length is not None:
            self.send_header("Content-Length", str(length))
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Access-Control-Allow-Origin", "*")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def _range_for(self, size: int) -> tuple[int, int] | None:
        """Parse the ``Range`` header; ``None`` means "the whole thing"."""
        header = self.headers.get("Range")
        if not header or not header.startswith("bytes="):
            return None
        spec = header[len("bytes="):].split(",")[0].strip()
        start_text, _, end_text = spec.partition("-")
        try:
            if not start_text:                      # bytes=-500 -> last 500 bytes
                length = int(end_text)
                if length <= 0:
                    return None
                start = max(0, size - length)
                return start, size - 1
            start = int(start_text)
            end = int(end_text) if end_text else size - 1
        except ValueError:
            return None
        if start >= size:
            return (-1, -1)                          # signals 416
        return start, min(end, size - 1)

    def _stream_file(self, path: Path, content_type: str, send_body: bool) -> None:
        try:
            size = path.stat().st_size
        except OSError:
            self._error(404, "file missing")
            return
        window = self._range_for(size)
        if window == (-1, -1):
            self._error(416, "range not satisfiable")
            return
        start, end = window if window else (0, max(0, size - 1))
        length = max(0, end - start + 1)
        status = 206 if window else 200
        extra = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
        if window:
            extra["Content-Range"] = f"bytes {start}-{end}/{size}"
        self._send_headers(status, content_type, length, extra)
        if not send_body or length == 0:
            return
        remaining = length
        try:
            with open(path, "rb") as handle:
                handle.seek(start)
                while remaining > 0:
                    chunk = handle.read(min(CHUNK, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    # ------------------------------------------------------------------ routes
    def _ui(self, parts: list[str], send_body: bool) -> None:
        """Serve one of the bundled interface files."""
        path = self.media.resolve_ui_asset(parts)
        if path is None:
            self._error(404, "not found")
            return
        self._stream_file(path, _content_type_for(path), send_body)

    def _local(self, raw_path: str, send_body: bool) -> None:
        path = self.media.resolve_local(raw_path)
        if path is None:
            self._error(403, "path not allowed")
            return
        self._stream_file(path, _content_type_for(path), send_body)

    def _xy(self, parts: list[str], send_body: bool) -> None:
        """Serve an offline XueYuan file (plugin page, asset, library item)."""
        path = self.media.resolve_xueyuan_asset(parts)
        if path is None:
            self._error(404, "not found")
            return
        content_type = _content_type_for(path)
        if path.suffix.lower() in (".html", ".htm"):
            content_type = "text/html; charset=utf-8"
        self._stream_file(path, content_type, send_body)

    def _art(self, raw_path: str, send_body: bool) -> None:
        path = self.media.resolve_local(raw_path)
        if path is None:
            self._error(403, "path not allowed")
            return
        cover = self.media.cover_for(path)
        if cover is None:
            self._error(404, "no cover")
            return
        data, mime = cover
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def _content(self, uri: str, send_body: bool) -> None:
        """Stream a song the phone keeps in its media library.

        The song is not a file: it is a row in MediaStore, reached
        through a ``content://`` uri.  Only the audio collection is
        allowed -- a uri that points anywhere else would turn the
        loopback server into a reader for the whole file system.
        """
        if not self.media.is_media_uri(uri):
            self._error(403, "uri not allowed")
            return
        try:
            size, mime = self.media.content_size_and_type(uri)
        except Exception as exc:
            log.warning("cannot open the media entry: %s", exc)
            self._error(404, "no such media")
            return
        if size is None:
            self._error(404, "no such media")
            return
        extra = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
        self._send_headers(200, mime or "audio/mpeg", int(size), extra)
        if not send_body:
            return
        try:
            stream = self.media.open_content(uri)
        except Exception as exc:
            log.warning("cannot stream the media entry: %s", exc)
            return
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(CHUNK)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _cover(self, url: str, ext: str, send_body: bool) -> None:
        # Remote cover proxy.  The persistent cache keeps a copy on disk so
        # scrolling through a long list of albums does not slam the CDN.
        if not url or not url.startswith(("http://", "https://")):
            self._error(400, "bad url")
            return
        safe_ext = _safe_cover_ext(ext)
        cached = self.media.cached_cover(url, safe_ext)
        if cached is not None:
            data, mime = cached
            self._send_cover_bytes(data, mime, send_body)
            return
        try:
            response = self.media.fetch_cover(url)
        except requests.exceptions.RequestException as exc:
            log.debug("cover fetch failed for %s: %s", url, exc)
            self._error(502, "upstream error")
            return
        if response.status_code != 200 or not response.content:
            response.close()
            self._error(response.status_code, "upstream refused")
            return
        data = response.content
        mime = response.headers.get("content-type", "image/jpeg")
        response.close()
        # Persist for next time.  Failure to write must not break the
        # response we are about to send to the webview.
        self.media.write_cover_cache(url, data, mime)
        self._send_cover_bytes(data, mime, send_body)

    def _bili(self, url: str, alts: list[str] | None, send_body: bool) -> None:
        """Stream a file from the Bilibili CDN.

        The CDN refuses requests that do not come from the site, so the
        request carries the site's ``Referer`` and the signed-in cookie.
        ``Range`` is forwarded because the video player asks for the
        initialisation segment first and then for the rest of the file.

        ``alts`` are the other hosts the same stream is offered on
        (``backupUrl``): B站 hands out ``*.mcdn.bilivideo.cn:8082`` nodes that
        regularly accept the connection and then never send a byte, and a
        video served from one of those looks like a player that hangs.  The
        first host that actually answers with data wins, and the winner is
        remembered for the rest of the file so the following range requests
        do not probe the dead node again.

        **图片（封面、头像）走磁盘缓存**：它们和网易云的封面一个待遇。
        收藏夹、动态、合集这些页面一次要几十张图，每次都从 CDN 重下
        一遍，翻个页面就是几十个请求。缓存命中直接回本地字节。
        媒体流（视频/音频）不缓存——它们带 Range、几百兆，缓存下来
        既占地方又会把带签名的地址钉死。
        """
        candidates: list[str] = []
        for raw in [url] + list(alts or []):
            if raw and raw not in candidates and _is_bili_url(raw):
                candidates.append(raw)
        if not candidates:
            self._error(403, "url not allowed")
            return
        if not self.headers.get("Range") and _is_bili_image_url(url):
            self._bili_image(url, candidates, send_body)
            return
        key = _bili_stream_key(candidates[0])
        candidates = self.media.bili_failover_order(key, candidates[:MAX_BILI_CANDIDATES])

        headers = dict(_BILI_HEADERS)
        cookie = self.media.bili_cookie
        if cookie:
            headers["Cookie"] = cookie
        range_header = self.headers.get("Range")
        if range_header:
            headers["Range"] = range_header

        response = None
        first_chunk = b""
        chosen = ""
        refused = 502
        for candidate in candidates:
            try:
                attempt = self.media.session.get(candidate, headers=headers,
                                                 stream=True, timeout=BILI_TIMEOUT)
            except (requests.exceptions.RequestException, OSError) as exc:
                log.info("bilibili host unreachable (%s): %s", _host_of(candidate), exc)
                continue
            if attempt.status_code not in (200, 206):
                refused = attempt.status_code
                attempt.close()
                log.info("bilibili host refused (%s): http %s",
                         _host_of(candidate), attempt.status_code)
                continue
            if send_body:
                # A host that connects and then sends nothing is the failure
                # mode this loop exists for: find it here, before answering.
                try:
                    first_chunk = next(attempt.iter_content(CHUNK), b"")
                except (requests.exceptions.RequestException, OSError) as exc:
                    attempt.close()
                    log.info("bilibili host stalled (%s): %s", _host_of(candidate), exc)
                    continue
                if not first_chunk:
                    attempt.close()
                    log.info("bilibili host sent nothing (%s)", _host_of(candidate))
                    continue
            response = attempt
            chosen = candidate
            break

        if response is None:
            log.warning("bilibili upstream error: no host answered (%s)",
                        ", ".join(_host_of(item) for item in candidates))
            self._error(refused if refused != 502 else 502, "upstream error")
            return
        if chosen != candidates[0]:
            log.info("bilibili failover: %s -> %s", _host_of(candidates[0]), _host_of(chosen))
        self.media.remember_bili_host(key, chosen)

        length = response.headers.get("content-length")
        extra = {"Accept-Ranges": response.headers.get("accept-ranges", "bytes"),
                 "Cache-Control": "no-store"}
        content_range = response.headers.get("content-range")
        if content_range:
            extra["Content-Range"] = content_range
        path = Path(urlparse(url).path)
        content_type = _content_type_for(path)
        if content_type == "application/octet-stream":
            # 有些资源没有扩展名（二维码图片就是），用上游给的头。
            upstream = response.headers.get("content-type")
            if upstream:
                content_type = upstream.split(";")[0].strip()
        self._send_headers(response.status_code, content_type,
                           int(length) if length and length.isdigit() else None, extra)
        if not send_body:
            response.close()
            return
        try:
            if first_chunk:
                self.wfile.write(first_chunk)
            for chunk in response.iter_content(CHUNK):
                if chunk:
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, requests.exceptions.RequestException):
            self.close_connection = True
        finally:
            response.close()

    def _bili_image(self, url: str, candidates: list[str], send_body: bool) -> None:
        """Serve a Bilibili picture, from the disk cache when possible.

        The pictures (covers, avatars) live on ``*.hdslb.com``.  They never
        change under the same url, so they are worth keeping: a favourites
        page shows dozens of them and re-downloading each one on every
        visit is both slow and rude to the CDN.

        The bytes are stored under the same cover cache the NetEase
        pictures use, keyed by the url, so "clear the covers" in the
        settings clears these too.
        """
        ext = _bili_image_ext(url)
        cached = self.media.cached_cover(url, ext)
        if cached is not None:
            data, mime = cached
            self._send_cover_bytes(data, mime, send_body)
            return

        headers = dict(_BILI_HEADERS)
        cookie = self.media.bili_cookie
        if cookie:
            headers["Cookie"] = cookie
        response = None
        for candidate in candidates:
            try:
                attempt = self.media.session.get(candidate, headers=headers,
                                                 timeout=(10, 20))
            except (requests.exceptions.RequestException, OSError) as exc:
                log.info("bilibili image unreachable (%s): %s",
                         _host_of(candidate), exc)
                continue
            if attempt.status_code == 200 and attempt.content:
                response = attempt
                break
            attempt.close()
        if response is None:
            self._error(502, "upstream error")
            return
        try:
            data = response.content
            mime = response.headers.get("content-type", f"image/{ext}").split(";")[0]
        finally:
            response.close()
        if not data:
            self._error(502, "upstream refused")
            return
        # Persist for next time.  A failure here must not break the answer
        # we are about to send.
        self.media.write_cover_cache(url, data, mime)
        self._send_cover_bytes(data, mime, send_body)

    def _bgm(self, url: str, send_body: bool) -> None:
        """Serve a Bangumi picture, from the disk cache when possible.

        The covers live on the image host of whichever mirror is in use
        (``lain.bangumi.lat`` for the mirror that ships as the default).
        A cover never changes under the same url, so it is worth keeping:
        a search shows dozens of them and re-downloading each one on every
        visit is both slow and rude to the host.
        """
        url = str(url or "").strip()
        if not url.startswith(("http://", "https://")):
            self._error(400, "bad url")
            return
        ext = _bgm_image_ext(url)
        cached = self.media.cached_cover(url, ext)
        if cached is not None:
            data, mime = cached
            self._send_cover_bytes(data, mime, send_body)
            return

        try:
            response = self.media.session.get(
                url, headers=_BGM_HEADERS, timeout=(10, 20))
        except (requests.exceptions.RequestException, OSError) as exc:
            log.info("bangumi image unreachable (%s): %s", _host_of(url), exc)
            self._error(502, "upstream error")
            return
        try:
            if response.status_code != 200 or not response.content:
                self._error(502, "upstream error")
                return
            data = response.content
            mime = response.headers.get(
                "content-type", f"image/{ext}").split(";")[0]
        finally:
            response.close()
        if not data:
            self._error(502, "upstream refused")
            return
        # Persist for next time.  A failure here must not break the answer
        # we are about to send.
        self.media.write_cover_cache(url, data, mime)
        self._send_cover_bytes(data, mime, send_body)

    def _bgm_media(self, url: str, send_body: bool, referer: str = "") -> None:
        """Stream a file from a Bangumi resource site.

        The resource sites are the user's own configuration, so there is no
        host list to check the url against.  Two things are still needed:

        * the **Referer** of the site itself -- a fair number of them answer
          403 to a request that does not come from their own pages, and the
          webview cannot set a Referer for a cross-origin media element;
        * the **Range** header, because the player asks for the beginning of
          the file and then for the rest.

        The stream is not cached: it is hundreds of megabytes and the urls
        are signed.
        """
        url = str(url or "").strip()
        if not url.startswith(("http://", "https://")):
            self._error(400, "bad url")
            return
        referer = str(referer or "").strip()
        if not referer.startswith(("http://", "https://")):
            # 规则没给才退回播放地址自己的域。
            try:
                parsed = urlparse(url)
                referer = f"{parsed.scheme}://{parsed.netloc}/"
            except ValueError:
                referer = ""
        headers = {
            "User-Agent": _UA,
            "Accept": "*/*",
        }
        if referer:
            headers["Referer"] = referer
        range_header = self.headers.get("Range")
        if range_header:
            headers["Range"] = range_header

        if self._bgm_media_via_curl(url, headers, send_body):
            return

        try:
            response = self.media.session.get(
                url, headers=headers, stream=True, timeout=BILI_TIMEOUT,
                verify=self.media.bgm_verify,
            )
        except (requests.exceptions.RequestException, OSError) as exc:
            log.info("bangumi resource unreachable (%s): %s", _host_of(url), exc)
            self._error(502, "upstream error")
            return
        try:
            if response.status_code not in (200, 206):
                self._error(502, f"upstream said {response.status_code}")
                return
            total = response.headers.get("content-length")
            content_type = response.headers.get(
                "content-type", "application/octet-stream").split(";")[0]
            extra = {
                "Accept-Ranges": response.headers.get("accept-ranges", "bytes"),
                "Cache-Control": "no-store",
            }
            content_range = response.headers.get("content-range")
            if content_range:
                extra["Content-Range"] = content_range
            if total:
                extra["Content-Length"] = total
            self.send_response(response.status_code)
            self.send_header("Content-Type", content_type)
            for name, value in extra.items():
                self.send_header(name, value)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            if not send_body:
                return
            for chunk in response.iter_content(CHUNK):
                if not chunk:
                    continue
                self.wfile.write(chunk)
        finally:
            response.close()

    def _wait_curl_headers(self, proc: subprocess.Popen, header_path: str,
                           send_body: bool) -> tuple[int, dict[str, str]]:
        """等 curl 把响应头写完，返回 ``(状态码, 头)``。"""
        deadline = time.monotonic() + 30.0
        while True:
            try:
                raw = Path(header_path).read_text(encoding="iso-8859-1", errors="replace")
            except OSError:
                raw = ""
            status = 0
            headers: dict[str, str] = {}
            complete = False
            for line in raw.replace("\r\n", "\n").split("\n"):
                if line.startswith("HTTP/"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        status = int(parts[1])
                        headers = {}
                        complete = False
                    continue
                if not line.strip():
                    if status:
                        complete = True
                    continue
                if ":" in line:
                    key, _, value = line.partition(":")
                    headers[key.strip().lower()] = value.strip()
            if status and (complete or not send_body or proc.poll() is not None):
                return status, headers
            if time.monotonic() > deadline or proc.poll() is not None:
                return status, headers
            time.sleep(0.02)

    def _bgm_media_via_curl(self, url: str, headers: dict[str, str],
                            send_body: bool) -> bool:
        """DoH / SNI 欺骗开着时，用 curl 转发媒体流。

        返回 True 表示已经处理完（写了响应或错误响应）；False 表示没开
        这些选项或本机没有合适的 curl，调用方照旧走 requests。
        """
        net = self.media.bgm_network
        ech_on = bool(net.get("ech_enabled"))
        doh_on = bool(net.get("doh_enabled"))
        sni = str(net.get("sni_spoof") or "").strip()
        if not (ech_on or doh_on or sni):
            return False

        from src.core import ech

        required: list[str] = []
        if ech_on:
            required.append("--ech")
        if doh_on:
            required.append("--doh-url")
        if sni:
            required.append("--connect-to")
        curl_path, detail = ech.find_curl(
            str(net.get("ech_curl") or ""), tuple(required))
        if not curl_path:
            log.info("bangumi stream falls back to requests: %s", detail)
            return False

        doh_url = ""
        if doh_on:
            doh_url = str(net.get("doh_url") or "").strip() or ech.DEFAULT_DOH_URL
        request_url, request_headers, connect_to, verify = ech.prepare_curl_request(
            url, headers, verify=self.media.bgm_verify, sni_spoof=sni)

        header_file = tempfile.NamedTemporaryFile(prefix="skycm-stream-", delete=False)
        header_path = header_file.name
        header_file.close()
        command = [curl_path]
        if ech_on:
            command.append("--ech")
        if doh_url:
            command.extend(["--doh-url", doh_url])
            if not verify:
                command.append("--doh-insecure")
        if connect_to:
            command.extend(["--connect-to", connect_to])
        command.extend([
            "--silent", "--show-error", "--location",
            "--connect-timeout", "20",
            "--dump-header", header_path,
            "--output", "-",
        ])
        for key, value in request_headers.items():
            command.extend(["--header", f"{key}: {value}"])
        if not verify:
            command.append("--insecure")
        if not send_body:
            command.append("--head")
        command.append(request_url)

        try:
            proc = subprocess.Popen(  # noqa: S603 - 参数是拼出来的，没有 shell
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except OSError as exc:
            try:
                os.unlink(header_path)
            except OSError:
                pass
            log.info("bangumi curl unavailable (%s): %s", _host_of(url), exc)
            return False

        handled = True
        try:
            status, response_headers = self._wait_curl_headers(proc, header_path, send_body)
            if status not in (200, 206):
                stderr = b""
                try:
                    if proc.poll() is None:
                        proc.terminate()
                    _, stderr = proc.communicate(timeout=2)
                except (OSError, subprocess.SubprocessError):
                    pass
                log.info("bangumi curl upstream failed (%s): status=%s error=%s",
                         _host_of(url), status, stderr[:200])
                self._error(502, "upstream error")
                return handled
            content_type = (response_headers.get("content-type")
                            or "application/octet-stream").split(";")[0].strip()
            extra = {
                "Accept-Ranges": response_headers.get("accept-ranges", "bytes"),
                "Cache-Control": "no-store",
            }
            if response_headers.get("content-range"):
                extra["Content-Range"] = response_headers["content-range"]
            total = response_headers.get("content-length")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            for name, value in extra.items():
                self.send_header(name, value)
            if total:
                self.send_header("Content-Length", total)
            else:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            if not send_body:
                return handled
            if proc.stdout is not None:
                while True:
                    chunk = proc.stdout.read(CHUNK)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            return handled
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return True
        finally:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            except OSError:
                pass
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
            try:
                os.unlink(header_path)
            except OSError:
                pass

    def _youtube(self, url: str, send_body: bool) -> None:
        """Stream a YouTube googlevideo url through the loopback server."""
        if not _is_youtube_media_url(url):
            self._error(403, "url not allowed")
            return
        headers = dict(_YOUTUBE_HEADERS)
        range_header = self.headers.get("Range")
        if range_header:
            headers["Range"] = range_header
        try:
            response = self.media.session.get(
                url, headers=headers, stream=True, timeout=(6, 20))
        except (requests.exceptions.RequestException, OSError) as exc:
            log.warning("youtube media unreachable (%s): %s", _host_of(url), exc)
            self._error(502, "upstream error")
            return
        try:
            status = response.status_code
            if status not in (200, 206):
                log.info("youtube media refused HTTP %s", status)
                self._error(502, "upstream refused")
                return
            extra = {
                "Accept-Ranges": response.headers.get("accept-ranges", "bytes"),
                "Cache-Control": "no-store",
            }
            content_range = response.headers.get("content-range")
            if content_range:
                extra["Content-Range"] = content_range
            total = response.headers.get("content-length")
            content_type = response.headers.get(
                "content-type", "video/mp4").split(";")[0].strip()
            self._send_headers(
                status, content_type or "video/mp4",
                int(total) if total and total.isdigit() else None, extra)
            if not send_body:
                return
            for chunk in response.iter_content(CHUNK):
                if chunk:
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        finally:
            response.close()

    def _bili_live(self, url: str, send_body: bool) -> None:
        """Proxy a Bilibili live stream, rewriting HLS playlists.

        The CDN checks ``Referer: https://live.bilibili.com``; the webview
        cannot set it on ``<video>``.  HLS playlists point at relative
        segments, so every URI (variants, segments, EXT-X-MAP) is rewritten
        to a loopback ``/bl`` URL; segments stream straight through.
        """
        if not _is_bili_live_url(url):
            self._error(403, "url not allowed")
            return
        headers = dict(_LIVE_HEADERS)
        range_header = self.headers.get("Range")
        if range_header:
            headers["Range"] = range_header
        session = self.media.session
        bili_cookie = self.media.bili_cookie
        if bili_cookie:
            headers["Cookie"] = bili_cookie
        try:
            response = session.get(url, headers=headers, stream=True, timeout=(6, 20))
        except (requests.exceptions.RequestException, OSError) as exc:
            log.warning("bilibili live unreachable (%s): %s", _host_of(url), exc)
            self._error(502, "upstream error")
            return
        try:
            if response.status_code not in (200, 206):
                log.info("bilibili live refused (%s): http %s",
                         _host_of(url), response.status_code)
                self._error(502, "upstream error")
                return
            content_type = (response.headers.get("content-type") or "").split(";")[0].strip()
            path_lower = urlparse(url).path.lower()
            is_playlist = ("mpegurl" in content_type.lower()
                           or path_lower.endswith(".m3u8"))
            if is_playlist:
                raw = b"".join(response.iter_content(64 * 1024))
                text = raw.decode("utf-8", errors="replace")
                out_lines: list[str] = []
                for line in text.splitlines():
                    stripped = line.strip()
                    if not stripped:
                        out_lines.append(line)
                        continue
                    if stripped.startswith("#"):
                        out_lines.append(_rewrite_hls_attributes(line, url, self.media))
                    else:
                        absolute = urljoin(url, stripped)
                        proxied = self.media.url_for_live(absolute)
                        out_lines.append(proxied or stripped)
                body = ("\n".join(out_lines) + "\n").encode("utf-8")
                self._send_headers(200, "application/vnd.apple.mpegurl", len(body), {
                    "Cache-Control": "no-store",
                })
                if send_body:
                    self.wfile.write(body)
                return
            total = response.headers.get("content-length")
            content_type = content_type or _content_type_for(Path(urlparse(url).path))
            extra = {
                "Accept-Ranges": response.headers.get("accept-ranges", "bytes"),
                "Cache-Control": "no-store",
            }
            content_range = response.headers.get("content-range")
            if content_range:
                extra["Content-Range"] = content_range
            self._send_headers(
                response.status_code, content_type or "application/octet-stream",
                int(total) if total and total.isdigit() else None, extra)
            if not send_body:
                return
            for chunk in response.iter_content(CHUNK):
                if chunk:
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, requests.exceptions.RequestException):
            self.close_connection = True
        finally:
            response.close()

    def _pixiv(self, url: str, send_body: bool) -> None:
        """Serve a pixiv picture.

        ``i.pximg.net`` answers 403 to every request that does not carry
        ``Referer: https://www.pixiv.net/``, and an ``<img>`` inside the
        webview cannot set one -- so the bytes come through here.

        Two kinds of picture arrive on this route and they want opposite
        treatment:

        * **缩略图、头像、regular**（一百 KB 上下）：收藏夹、关注动态、搜索
          结果一页就是几十张，同一个 url 会反复出现，所以小于
          :data:`MAX_PIXIV_CACHE_BYTES` 的落进 ``cache/pixiv-img/``。命中
          时一个上游请求都不发。
        * **原图**（十几 MB）：只转发不缓存。缓存它既占地方，地址里又带着
          尺寸段，下次换一个尺寸就是另一个键 —— 说白了永远不命中。

        ``Range`` 照转：图片查看器会先要好一段来试，206 和
        ``Content-Range`` 必须原样回去。
        """
        url = str(url or "").strip()
        if not _is_pixiv_img_url(url):
            # 白名单在这里，不在调用方：能拼出这条 url 的还有网页里的 JS。
            self._error(403, "url not allowed")
            return
        cached = self.media.cached_pixiv_image(url)
        if cached is not None:
            data, mime = cached
            self._send_cover_bytes(data, mime, send_body)
            return

        headers = dict(_PIXIV_HEADERS)
        range_header = self.headers.get("Range")
        if range_header:
            headers["Range"] = range_header

        try:
            response = self.media.session.get(
                url, headers=headers, stream=True, timeout=(10, 20))
        except (requests.exceptions.RequestException, OSError) as exc:
            # 连不上是常事（图床在境外），必须是 502 而不是把异常冒给
            # handler：那个兜底分支会写一条 500，前端只会看到「内部错误」。
            log.warning("pixiv image unreachable (%s): %s", _host_of(url), exc)
            self._error(502, "upstream error")
            return
        try:
            if response.status_code not in (200, 206):
                # 日志只写主机和状态码。图片地址里带着搜索词、画师和作品
                # id，整条 URL 写进日志等于把用户在看什么记下来了。
                log.warning("pixiv image refused (%s): http %s",
                            _host_of(url), response.status_code)
                self._error(502, "upstream error")
                return
            length = response.headers.get("content-length")
            size = int(length) if length and length.isdigit() else None
            content_type = (response.headers.get("content-type") or "")
            content_type = content_type.split(";")[0].strip()
            if not content_type or content_type == "application/octet-stream":
                content_type = _content_type_for(Path(urlparse(url).path))
            extra = {"Accept-Ranges": response.headers.get("accept-ranges", "bytes"),
                     # pixiv 的图片地址带尺寸和作品 id，内容不会变。
                     "Cache-Control": "public, max-age=604800"}
            content_range = response.headers.get("content-range")
            if content_range:
                extra["Content-Range"] = content_range

            if not send_body:
                self._send_headers(response.status_code, content_type, size, extra)
                return
            # 只有「整张都在手上而且不大」的图值得落盘：Range 的回答是半个
            # 文件，存下去就是一张残缺的图；没有 content-length 就无从判断
            # 大小，宁可每次都去拿。
            if (response.status_code == 200 and not range_header
                    and size is not None and size <= MAX_PIXIV_CACHE_BYTES):
                data = response.content
                if not data:
                    log.warning("pixiv image empty (%s)", _host_of(url))
                    self._error(502, "upstream error")
                    return
                # 写缓存失败不能拖累这次回答 —— 字节已经在手上了。
                self.media.write_pixiv_image(url, data)
                self._send_cover_bytes(data, content_type, send_body)
                return
            self._send_headers(response.status_code, content_type, size, extra)
            try:
                for chunk in response.iter_content(CHUNK):
                    if chunk:
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
        finally:
            response.close()

    def _background(self, send_body: bool) -> None:
        """Serve the wallpaper, downscaled to what the UI can actually show.

        The stored wallpaper is up to 3840 px wide.  The window is at most
        that many pixels across, but the browser **decodes the image at its
        full size** before CSS scales it down: a 3600x2400 JPEG becomes
        ~34 MB of RGBA pixels in the WebView's memory, on top of the blurred
        copy the compositor has to keep.

        So the server scales it once, on disk, next to the original, and
        serves the smaller file.  The full-resolution original stays on disk
        (it is the user's file) and the scaled copy is regenerated whenever
        the original changes.
        """
        path = self.media.background_path()
        if path is None or not path.is_file():
            self._error(404, "no background")
            return
        scaled = self.media.scaled_background(path)
        if scaled is not None:
            path = scaled
        self._stream_file(path, _content_type_for(path), send_body)

    def _send_cover_bytes(self, data: bytes, mime: str, send_body: bool) -> None:
        self.send_response(200)
        self.send_header("Content-Type", mime or "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        # Covers do not change between launches; the browser is allowed to
        # keep its own copy for a week.
        self.send_header("Cache-Control", "public, max-age=604800")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def _online(self, song_id: str, quality: str, send_body: bool) -> None:
        if not song_id:
            self._error(400, "missing song id")
            return
        # When the bytes for this song/quality are already on disk we can
        # short-circuit the CDN entirely.  Saving the upstream round-trip
        # is the whole point.
        cached = self.media.cached_audio_path(song_id, quality)
        if cached is not None:
            self._stream_file(cached, _content_type_for(cached), send_body)
            return
        upstream = self.media.resolve_online(song_id, quality)
        if not upstream:
            self._error(404, "no playable url")
            return
        self._proxy(upstream, send_body, retry=song_id, quality=quality,
                    cache_song_id=song_id)

    def _proxy(self, url: str, send_body: bool, *, retry: str | None = None,
               quality: str = "standard", cache_song_id: str | None = None,
               cache_ext: str | None = None) -> None:
        headers = dict(_CDN_HEADERS)
        range_header = self.headers.get("Range")
        if range_header:
            headers["Range"] = range_header
        try:
            response = self.media.session.get(url, headers=headers, stream=True,
                                              timeout=(10, 30))
        except requests.exceptions.RequestException as exc:
            log.warning("upstream error for %s: %s", url, exc)
            self._error(502, "upstream error")
            return

        # An expired signed url answers 403/410: refresh it once and retry.
        if response.status_code in (403, 410) and retry:
            response.close()
            fresh = self.media.resolve_online(retry, quality, force=True)
            if fresh and fresh != url:
                self._proxy(fresh, send_body, quality=quality,
                            cache_song_id=cache_song_id, cache_ext=cache_ext)
                return

        if response.status_code not in (200, 206):
            response.close()
            self._error(response.status_code, "upstream refused")
            return

        length = response.headers.get("content-length")
        # Cache only complete (non-Range) responses so the disk copy is always
        # the whole song -- otherwise seek/play-from-middle would write a
        # truncated file that the next request serves as a corrupt song.
        cacheable = (cache_song_id and not range_header
                     and response.status_code == 200)
        extra = {"Accept-Ranges": response.headers.get("accept-ranges", "bytes"),
                 "Cache-Control": "no-store"}
        content_range = response.headers.get("content-range")
        if content_range:
            extra["Content-Range"] = content_range
        self._send_headers(response.status_code, _content_type_for(Path(url)),
                           int(length) if length and length.isdigit() else None, extra)
        if not send_body:
            response.close()
            return
        try:
            if cacheable:
                # Stream the bytes to disk *while* they go to the wire.
                #
                # The obvious implementation -- accumulate the whole song in
                # a bytearray and hand it to the cache writer afterwards --
                # costs the song's full size in RAM twice (the buffer and
                # the bytes() copy of it).  A 30 MB FLAC peaks at 60 MB, and
                # on a phone that is enough for the system to kill the app:
                # the player dies mid-song instead of playing it.  Writing
                # the chunks to the cache file as they arrive keeps the
                # memory flat and the latency the same.
                ext = cache_ext or _ext_from_url(url)
                writer = self.media.audio_cache_writer(
                    cache_song_id or "", quality, ext)
                written = 0
                try:
                    for chunk in response.iter_content(CHUNK):
                        if not chunk:
                            continue
                        self.wfile.write(chunk)
                        if writer is not None:
                            writer.write(chunk)
                        written += len(chunk)
                finally:
                    if writer is not None:
                        # An aborted stream leaves a partial file behind;
                        # it must not be served as if it were the song.
                        writer.close(complete=written >= 1024)
            else:
                for chunk in response.iter_content(CHUNK):
                    if chunk:
                        self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        finally:
            response.close()


_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
       "(KHTML, like Gecko) Version/16.6 Safari/605.1.15")

#: NetEase's CDN refuses requests that do not look like they come from the
#: site: some covers answer 403 or 502 without a Referer.  Both the audio
#: proxy and the cover proxy need these.
_CDN_HEADERS = {
    "User-Agent": _UA,
    "Referer": "https://music.163.com/",
    "Accept": "*/*",
}

#: NetEase serves the same picture from several hosts.
_PICTURE_HOSTS = ("p1.music.126.net", "p2.music.126.net", "p3.music.126.net")

#: The Bilibili CDN refuses requests without a matching ``Referer``.
_BILI_HEADERS = {
    "User-Agent": _UA,
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
    "Accept": "*/*",
}

#: Bangumi's picture host does not need a Referer, but it does want a
#: browser-ish User-Agent -- the default requests one gets a 403.
_BGM_HEADERS = {
    "User-Agent": _UA,
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    "Referer": "https://bangumi.lat/",
}

#: pixiv's image CDN is the strictest of the lot: the Referer **is** the
#: access check, and the UA has to look like a browser.  ``Accept-Language``
#: rides along because the CDN has answered differently for a bare request.
_PIXIV_HEADERS = {
    "User-Agent": PIXIV_UA,
    "Referer": PIXIV_REFERER,
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8",
}

#: How long one CDN host gets: connect, then each read.  A host that cannot
#: produce 256 kB in ten seconds is a host whose video would not play anyway,
#: so the proxy moves on to the next one instead of waiting it out.
BILI_TIMEOUT = (6, 10)

#: Hosts tried for one stream.  More than three is never useful: the answer
#: carries one primary and at most a couple of backups.
MAX_BILI_CANDIDATES = 3


def _host_of(url: str) -> str:
    """The host part of ``url``, for the log."""
    try:
        return urlparse(str(url or "")).netloc or "?"
    except ValueError:
        return "?"


def _bili_stream_key(url: str) -> str:
    """Identify the stream a URL points at, ignoring host and signature.

    The same file is offered on several hosts with the same path; that path is
    what the failover memory is keyed on, so the second range request of a
    video goes straight to the host that answered the first one.
    """
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return str(url or "")
    return parsed.path or str(url or "")

#: Hosts the Bilibili proxy is allowed to fetch from.  Anything else would
#: turn the loopback server into an open proxy for the whole internet.
#:
#: ``.mountaintoys.cn`` is the CDN B站 hands out for the single-file
#: (muxed) streams lately -- it is where most of the ``fnval=1`` answers
#: point.  Without it the proxy answers 403 and **no** video plays on macOS,
#: because that platform has no ``MediaSource`` and can only use the muxed
#: stream.  The other entries are the picture and the DASH hosts.
_BILI_HOST_SUFFIXES = (
    ".hdslb.com",
    ".bilivideo.com",
    ".bilivideo.cn",
    ".biliapi.net",
    ".bilibili.com",
    ".mountaintoys.cn",
)


def _is_youtube_media_url(url: str) -> bool:
    """Only googlevideo's signed media hosts; never an open proxy."""
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host == "googlevideo.com" or host.endswith(".googlevideo.com")


_YOUTUBE_HEADERS = {
    "User-Agent": _UA,
    "Accept": "*/*",
}

_LIVE_HEADERS = {
    "User-Agent": _UA,
    "Referer": "https://live.bilibili.com/",
    "Origin": "https://live.bilibili.com",
    "Accept": "*/*",
}


def _is_bili_live_url(url: str) -> bool:
    """Whether a live CDN url is one of Bilibili's own media hosts."""
    if _is_bili_url(url):
        return True
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host.endswith(".live-play.acgvideo.com") or host.endswith(".acgvideo.com")


def _rewrite_hls_attributes(line: str, base_url: str, media: Any) -> str:
    """Rewrite ``URI="..."`` attributes in an HLS tag (EXT-X-MAP/KEY/MEDIA)."""
    def replace(match: Any) -> str:
        target = match.group(1)
        absolute = urljoin(base_url, target)
        proxied = media.url_for_live(absolute)
        return f'URI="{proxied or target}"'
    return re.sub(r'URI="([^"]+)"', replace, line)


def _is_bili_url(url: str) -> bool:
    """Whether ``url`` points at the Bilibili CDN."""
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return any(host == suffix[1:] or host.endswith(suffix)
               for suffix in _BILI_HOST_SUFFIXES)


#: The picture suffixes B站 serves its covers and avatars with.
_BILI_IMAGE_EXTS = ("jpg", "jpeg", "png", "webp", "gif", "bmp")

#: Same set for the Bangumi picture host.
_BGM_IMAGE_EXTS = ("jpg", "jpeg", "png", "webp", "gif", "bmp")


def _bgm_image_ext(url: str) -> str:
    """The picture suffix of a Bangumi url, ``jpg`` when it has none."""
    try:
        path = urlparse(str(url or "")).path
    except ValueError:
        return "jpg"
    name = path.rsplit("/", 1)[-1].lower()
    if "." in name:
        candidate = name.rsplit(".", 1)[-1]
        if candidate in _BGM_IMAGE_EXTS:
            return "jpg" if candidate == "jpeg" else candidate
    return "jpg"


def _bili_image_ext(url: str) -> str:
    """The picture suffix of a Bilibili url, ``jpg`` when it has none.

    B站's avatar urls have no suffix at all (``/bfs/face/xxx.jpg`` usually
    does, but the ``/bfs/garb/`` ones do not), so the fallback matters.
    """
    try:
        path = urlparse(str(url or "")).path
    except ValueError:
        return "jpg"
    name = path.rsplit("/", 1)[-1].lower()
    if "." in name:
        candidate = name.rsplit(".", 1)[-1]
        if candidate in _BILI_IMAGE_EXTS:
            return "jpg" if candidate == "jpeg" else candidate
    return "jpg"


def _is_bili_image_url(url: str) -> bool:
    """Whether a Bilibili url points at a picture rather than a media file.

    The host decides: the covers and the avatars live on ``*.hdslb.com``,
    while the streams live on ``*.bilivideo.com``.  Judging by the host
    and not by the suffix keeps a stream that happens to end in ``.jpg``
    out of the cache.
    """
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return host.endswith(".hdslb.com") or host == "hdslb.com"


#: The picture suffixes pixiv serves.  Its urls always carry one, but the
#: fallback keeps a query-only address from landing on ``bin``.
_PIXIV_IMAGE_EXTS = ("jpg", "jpeg", "png", "gif", "webp")


def _pixiv_image_ext(url: str) -> str:
    """The picture suffix of a pixiv url, ``jpg`` when it has none.

    Only used as the label of the cached file.  pixiv serves the type its
    url announces (``.png`` for a transparent work, ``.jpg`` otherwise) and
    an ``<img>`` sniffs the bytes anyway, so the suffix never decides how
    the picture is interpreted -- it just needs to be stable per url, so
    the cache hit looks for the same name the write used.
    """
    try:
        path = urlparse(str(url or "")).path
    except ValueError:
        return "jpg"
    name = path.rsplit("/", 1)[-1].lower()
    if "." in name:
        candidate = name.rsplit(".", 1)[-1]
        if candidate in _PIXIV_IMAGE_EXTS:
            return "jpg" if candidate == "jpeg" else candidate
    return "jpg"


def _is_pixiv_img_url(url: str) -> bool:
    """Whether ``url`` points at one of pixiv's image hosts.

    The comparison is on the **whole** hostname, never on a suffix:
    ``i.pximg.net.evil.com`` is a domain anyone can register, and an
    ``endswith`` check would hand it to this proxy -- which turns the
    loopback server into a fetcher for the entire internet.  ``hostname``
    is also what defeats ``https://i.pximg.net@evil.com/x.jpg``, where the
    thing before the ``@`` is userinfo and the real host is ``evil.com``.
    """
    try:
        parsed = urlparse(str(url or ""))
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    return host in PIXIV_IMG_HOSTS


def _cover_url_candidates(url: str) -> list[str]:
    """The picture URL, followed by the same path on the other hosts.

    One of the hosts can be unreachable from wherever the app runs, so a
    fetch that fails is retried against the others.  A URL that does not
    point at the picture CDN is left alone.
    """
    host = urlparse(url).hostname or ""
    if host not in _PICTURE_HOSTS:
        return [url]
    candidates = [url]
    for other in _PICTURE_HOSTS:
        if other == host:
            continue
        candidates.append(url.replace(f"//{host}", f"//{other}", 1))
    return candidates


def _content_type_for(path: Path) -> str:
    suffix = path.suffix.lower()
    known = {
        ".mp3": "audio/mpeg", ".flac": "audio/flac", ".m4a": "audio/mp4",
        ".aac": "audio/aac", ".wav": "audio/wav", ".ogg": "audio/ogg",
        ".oga": "audio/ogg", ".opus": "audio/ogg", ".ape": "audio/x-ape",
        ".wma": "audio/x-ms-wma", ".aiff": "audio/aiff", ".aif": "audio/aiff",
        ".alac": "audio/mp4", ".png": "image/png", ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
        ".bmp": "image/bmp", ".heic": "image/heic",
        ".mp4": "video/mp4", ".m4v": "video/mp4", ".m4s": "video/iso.segment",
        ".flv": "video/x-flv", ".mkv": "video/x-matroska", ".webm": "video/webm",
    }
    if suffix in known:
        return known[suffix]
    if suffix == ".js":
        # Windows' mimetypes registry can map .js to something odd; the webview
        # refuses to execute a script served with the wrong type.
        return "text/javascript; charset=utf-8"
    if suffix == ".css":
        return "text/css; charset=utf-8"
    if suffix in (".html", ".htm"):
        return "text/html; charset=utf-8"
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def _ext_from_url(url: str) -> str:
    """Best-effort guess of the file suffix for an upstream audio URL.

    The CDN signs URLs and may append query parameters that strip the real
    file suffix (``?auth=...`` etc.).  The picker below ignores the query
    string and falls back to ``mp3`` when nothing recognisable is there.
    """
    from urllib.parse import urlparse

    parsed = urlparse(url or "")
    suffix = Path(parsed.path).suffix.lower()
    if suffix.startswith("."):
        suffix = suffix[1:]
    if suffix in {"mp3", "flac", "m4a", "aac", "wav", "ogg", "oga", "opus",
                  "ape", "wma", "aiff", "alac"}:
        return suffix
    # Some upstream responses drop the suffix entirely when the CDN is happy
    # with a content-type; the typical NetEase case is mp3.
    return "mp3"


_COVER_EXTS = {"jpg", "png", "webp", "gif", "bmp", "heic", "jpeg"}


def _safe_cover_ext(ext: str) -> str:
    """Whitelist the cover file suffix; anything else becomes ``jpg``."""
    raw = (ext or "").lstrip(".").lower()
    if raw in _COVER_EXTS:
        return "jpg" if raw == "jpeg" else raw
    return "jpg"


class MediaServer:
    """Loopback media server shared by the whole app (singleton)."""

    _instance: MediaServer | None = None
    _lock = threading.Lock()

    def __new__(cls) -> MediaServer:
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        if getattr(self, "_initialized", False):
            return
        self._initialized = True
        self.token = secrets.token_urlsafe(16)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0
        self._roots: list[Path] = []
        self._ui_root: Path | None = None
        #: Offline XueYuan files (plugin bundles, downloaded library items).
        self._xueyuan_root: Path | None = None
        #: Called with a ``skycmedia://`` link forwarded by a second instance.
        self._link_handler: Callable[[str], None] | None = None
        self._url_cache: dict[tuple[str, str], tuple[str, float]] = {}
        self._cache_lock = threading.Lock()
        self._covers = _CoverCache()
        self._api_provider: Callable[[], Any] | None = None
        self._background_provider: Callable[[], Path | None] | None = None
        self._bili_cookie: str = ""
        #: 番剧资源站点用不用证书校验。默认校验——跳过校验是降低安全性，
        #: 只有用户在设置里明确开了才关。
        self._bgm_verify: bool = True
        #: 番剧资源流要不要走 curl 的 ECH / DoH / SNI 欺骗。都关时走 requests。
        self._bgm_network: dict[str, Any] = {
            "ech_enabled": False,
            "ech_curl": "",
            "doh_enabled": False,
            "doh_url": "",
            "sni_spoof": "",
        }
        #: stream key -> the host that last answered for it (failover memory).
        self._bili_hosts: dict[str, str] = {}
        self._bili_hosts_lock = threading.Lock()
        self.session = requests.Session()
        self._crossfade_duration: float = 0.0
        # Imported lazily so unit tests can monkey-patch the module before the
        # server is first touched.
        from src.core.cache import get_media_cache

        self._media_cache = get_media_cache()

    # ------------------------------------------------------------------ config
    def configure(self, *, api_provider: Callable[[], Any] | None = None,
                  background_provider: Callable[[], Path | None] | None = None,
                  allowed_roots: Iterable[str | Path] | None = None) -> None:
        if api_provider is not None:
            self._api_provider = api_provider
        if background_provider is not None:
            self._background_provider = background_provider
        if allowed_roots is not None:
            self.set_allowed_roots(allowed_roots)

    def set_allowed_roots(self, roots: Iterable[str | Path]) -> None:
        """File requests are only served from inside these directories."""
        resolved: list[Path] = []
        for root in roots:
            try:
                path = Path(root).expanduser().resolve()
            except OSError:
                continue
            if path.is_dir() and path not in resolved:
                resolved.append(path)
        self._roots = resolved

    @property
    def allowed_roots(self) -> list[Path]:
        return list(self._roots)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/m/{self.token}"

    # ----------------------------------------------------------------- lifecycle
    def start(self) -> str:
        """Bind the server (no-op when it already runs) and return its base url."""
        with self._lock:
            if self._server is None:
                handler = type("_BoundHandler", (_Handler,), {"media": self})
                self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
                self._server.daemon_threads = True
                self.port = int(self._server.server_address[1])
                self._thread = threading.Thread(target=self._server.serve_forever,
                                                name="ncm-media", daemon=True)
                self._thread.start()
                log.info("media server listening on %s", self.base_url)
            return self.base_url

    def stop(self) -> None:
        with self._lock:
            server, self._server = self._server, None
            thread, self._thread = self._thread, None
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception as exc:  # pragma: no cover
                log.debug("media server shutdown failed: %s", exc)
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)

    @property
    def running(self) -> bool:
        return self._server is not None

    # --------------------------------------------------------------------- urls
    def url_for_local(self, path: str | Path) -> str:
        return f"{self.base_url}/file?p={quote(str(path), safe='')}"

    def url_for_online(self, song_id: str, quality: str = "standard") -> str:
        return f"{self.base_url}/online/{quote(str(song_id), safe='')}?q={quote(quality)}"

    def url_for_cover(self, path: str | Path) -> str:
        return f"{self.base_url}/art?p={quote(str(path), safe='')}"

    def url_for_content(self, uri: str) -> str:
        """The media-server url for a song in the phone's media library."""
        return f"{self.base_url}/content?u={quote(str(uri), safe='')}"

    def is_media_uri(self, uri: str) -> bool:
        """Whether ``uri`` is an audio entry of the system media library.

        Only one collection is allowed: the external audio media store.
        A uri that points anywhere else -- a document, another app's
        provider, a file -- would turn this loopback server into a
        reader for the whole phone.
        """
        text = str(uri or "")
        prefix = "content://media/external/audio/media/"
        if not text.startswith(prefix):
            return False
        # The id is the row number in the collection: digits only.
        tail = text[len(prefix):]
        return bool(tail) and tail.isdigit()

    def content_size_and_type(self, uri: str) -> tuple[int | None, str]:
        """The size and the mime type of a media library entry.

        Returns ``(None, "")`` when the entry cannot be opened.
        """
        try:
            from jnius import autoclass

            Uri = autoclass("android.net.Uri")
            from android import activity

            resolver = activity.getActivity().getContentResolver()
            stream = resolver.openAssetFileDescriptor(Uri.parse(uri))
            if stream is None:
                return None, ""
            try:
                size = int(stream.getLength())
            finally:
                try:
                    stream.close()
                except Exception:
                    pass
            return (size if size >= 0 else None), "audio/mpeg"
        except Exception as exc:
            log.debug("cannot read the media entry %s: %s", uri, exc)
            return None, ""

    def open_content(self, uri: str) -> Any:
        """Open a media library entry for reading."""
        try:
            from jnius import autoclass

            Uri = autoclass("android.net.Uri")
            from android import activity

            resolver = activity.getActivity().getContentResolver()
            return resolver.openInputStream(Uri.parse(uri))
        except Exception as exc:
            log.debug("cannot open the media entry %s: %s", uri, exc)
            return None

    def url_for_remote_cover(self, url: str, ext: str = "jpg") -> str | None:
        """Proxy a remote NetEase cover URL through the loopback server.

        ``url`` is opaque to the player -- the only constraint is that it is
        safe to embed in a query string.  We do not let the webview talk to
        the CDN directly: a single signed CORS-tainted ``Referer`` mismatch
        is enough to fail every cross-origin ``<img>`` request, and going
        through 127.0.0.1 also gets the bytes into the on-disk cache.
        """
        if not url:
            return None
        safe_ext = _safe_cover_ext(ext)
        return f"{self.base_url}/cover?u={quote(url, safe='')}&ext={quote(safe_ext)}"

    def url_for_background(self) -> str:
        return f"{self.base_url}/bg"

    def url_for_bili(self, url: str, alts: list[str] | None = None) -> str | None:
        """Proxy a Bilibili CDN url through the loopback server.

        The video player in the webview may not talk to the CDN directly:
        the CDN checks the ``Referer``, the signed stream url has to stay in
        the backend, and the browser would refuse the cross-origin request.

        ``alts`` are the other hosts the same file is offered on; they ride
        along in the query so the proxy can fail over without the player
        knowing that one of B站's nodes is dead.
        """
        if not _is_bili_url(url):
            return None
        proxied = f"{self.base_url}/bili?u={quote(str(url), safe='')}"
        for alt in list(alts or [])[:MAX_BILI_CANDIDATES]:
            if not _is_bili_url(alt) or alt == url:
                continue
            proxied += f"&alt={quote(str(alt), safe='')}"
        return proxied

    def url_for_youtube(self, url: str) -> str | None:
        """Proxy a googlevideo url so the webview only talks to loopback."""
        if not _is_youtube_media_url(url):
            return None
        return f"{self.base_url}/yt?u={quote(str(url), safe='')}"

    def url_for_live(self, url: str) -> str | None:
        """Proxy a Bilibili live HLS URL (playlists get rewritten)."""
        if not _is_bili_live_url(url):
            return None
        return f"{self.base_url}/bl?u={quote(str(url), safe='')}"

    def url_for_pixiv(self, url: str) -> str | None:
        """Proxy a pixiv image url through the loopback server.

        ``i.pximg.net`` answers 403 unless the request carries the pixiv
        site's ``Referer``, and an ``<img>`` cannot set a header -- so the
        webview asks the loopback for the bytes.  A url on any other host
        answers ``None``: the caller then shows nothing instead of aiming
        the proxy at a stranger.
        """
        if not _is_pixiv_img_url(url):
            return None
        return f"{self.base_url}/pixiv?u={quote(str(url), safe='')}"

    def bili_failover_order(self, key: str, candidates: list[str]) -> list[str]:
        """Put the host that answered for ``key`` last time first."""
        with self._bili_hosts_lock:
            preferred = self._bili_hosts.get(key)
        if not preferred:
            return list(candidates)
        ordered = [item for item in candidates if item == preferred]
        ordered.extend(item for item in candidates if item != preferred)
        return ordered

    def remember_bili_host(self, key: str, url: str) -> None:
        """Remember which host actually served ``key``."""
        if not key or not url:
            return
        with self._bili_hosts_lock:
            if len(self._bili_hosts) > 200:
                self._bili_hosts.clear()
            self._bili_hosts[key] = url

    def set_bangumi_ssl_verify(self, verify: bool) -> None:
        """番剧资源流是否校验证书。跟设置里的 `skip_ssl_verify` 反着来。"""
        self._bgm_verify = bool(verify)

    @property
    def bgm_verify(self) -> bool:
        return self._bgm_verify

    def set_bangumi_network(self, *, ech_enabled: bool = False, ech_curl: str = "",
                            doh_enabled: bool = False, doh_url: str = "",
                            sni_spoof: str = "") -> None:
        """番剧资源流用不用 DoH / SNI 欺骗（ECH 也一并保留）。"""
        self._bgm_network = {
            "ech_enabled": bool(ech_enabled),
            "ech_curl": str(ech_curl or ""),
            "doh_enabled": bool(doh_enabled),
            "doh_url": str(doh_url or ""),
            "sni_spoof": str(sni_spoof or ""),
        }

    @property
    def bgm_network(self) -> dict[str, Any]:
        return dict(self._bgm_network)

    def set_bili_cookie(self, cookie: str) -> None:
        """Remember the Bilibili cookie used for CDN requests."""
        self._bili_cookie = str(cookie or "")

    @property
    def bili_cookie(self) -> str:
        return self._bili_cookie

    def url_for_health(self) -> str:
        return f"{self.base_url}/health"

    # ---------------------------------------------------------------- resolution
    def resolve_local(self, raw_path: str) -> Path | None:
        """Return the path when it lives under an allowed root, else ``None``."""
        if not raw_path:
            return None
        try:
            candidate = Path(raw_path).expanduser().resolve()
        except OSError:
            return None
        for root in self._roots:
            if candidate == root or root in candidate.parents:
                return candidate if candidate.is_file() else None
        return None

    def set_ui_root(self, root: str | Path | None) -> None:
        """Point the ``/ui`` route at the bundled interface directory."""
        if root is None:
            self._ui_root = None
            return
        try:
            resolved = Path(root).expanduser().resolve()
        except OSError:
            self._ui_root = None
            return
        self._ui_root = resolved if resolved.is_dir() else None

    @property
    def ui_root(self) -> Path | None:
        return self._ui_root

    def set_xueyuan_root(self, root: str | Path | None) -> None:
        """Point the ``/xy`` route at the offline XueYuan data directory."""
        if root is None:
            self._xueyuan_root = None
            return
        try:
            resolved = Path(root).expanduser().resolve()
        except OSError:
            self._xueyuan_root = None
            return
        self._xueyuan_root = resolved

    def resolve_xueyuan_asset(self, parts: list[str]) -> Path | None:
        """Resolve an offline XueYuan path; ``None`` if it escapes the root."""
        root = self._xueyuan_root
        if root is None or not root.exists():
            return None
        clean = [part for part in parts if part]
        if not clean or any(part == ".." or part.startswith("/") for part in clean):
            return None
        try:
            resolved = root.joinpath(*clean).resolve()
        except OSError:
            return None
        if resolved != root and root not in resolved.parents:
            return None
        return resolved if resolved.is_file() else None

    def set_link_handler(self, handler: Callable[[str], None] | None) -> None:
        self._link_handler = handler

    def ui_url(self, *parts: str, query: str = "") -> str:
        """Absolute URL for a bundled interface file.

        The paths are percent-encoded, so a non-ASCII install directory is
        fine -- that is the whole reason the interface is served over HTTP.
        """
        suffix = "/".join(quote(part, safe="") for part in parts)
        url = f"{self.base_url}/ui/{suffix}"
        return f"{url}?{query}" if query else url

    def resolve_ui_asset(self, parts: list[str]) -> Path | None:
        """Resolve a ``/ui`` path inside the bundled interface directory.

        Returns ``None`` for anything that escapes the root or is not a file.
        """
        if self._ui_root is None or not parts:
            return None
        # Reject traversal before touching the filesystem; the caller already
        # percent-decoded each segment, so ".." arrives as a literal part.
        if any(part in ("..", "") or part.startswith("/") for part in parts):
            return None
        candidate = self._ui_root.joinpath(*parts)
        try:
            resolved = candidate.resolve()
        except OSError:
            return None
        root = self._ui_root
        if resolved != root and root not in resolved.parents:
            return None
        return resolved if resolved.is_file() else None

    def cover_for(self, path: Path) -> tuple[bytes, str] | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        key = f"{path}:{stat.st_mtime_ns}"
        cached = self._covers.get(key)
        if cached is not None:
            return cached
        from src.core.localmusic import read_cover

        cover = read_cover(path)
        if cover is not None:
            self._covers.put(key, cover)
        return cover

    def background_path(self) -> Path | None:
        if self._background_provider is None:
            return None
        try:
            return self._background_provider()
        except Exception as exc:  # pragma: no cover - provider is ours
            log.debug("background provider failed: %s", exc)
            return None

    def scaled_background(self, source: Path) -> Path | None:
        """A display-sized copy of the wallpaper, or ``None`` to use the original.

        The browser decodes an image at its full pixel size no matter how
        small the CSS box is, so serving a 3600x2400 wallpaper costs the
        WebView ~34 MB of RGBA pixels -- plus the blurred copy the compositor
        keeps for the glass panels.  Scaling it down to the window size first
        removes most of that.

        The scaled copy is written next to the original as
        ``<name>.display.jpg`` and reused until the original changes.  The
        user's full-resolution file is never modified.
        """
        try:
            stat = source.stat()
        except OSError:
            return None
        from src.core.imaging import downscale_to_jpeg

        target = source.with_name(f"{source.stem}.display.jpg")
        try:
            # Reuse the scaled copy only while it matches the original.
            if target.is_file() and target.stat().st_mtime >= stat.st_mtime:
                return target
            if not downscale_to_jpeg(
                source,
                target,
                max_edge=BACKGROUND_DISPLAY_EDGE,
                quality=BACKGROUND_DISPLAY_QUALITY,
            ):
                return None
            return target
        except Exception as exc:
            log.info("cannot scale the wallpaper: %s", exc)
            return None

    def resolve_online(self, song_id: str, quality: str, *, force: bool = False) -> str | None:
        """Resolve (and briefly cache) the CDN url of an online track."""
        key = (str(song_id), str(quality or "standard"))
        now = time.time()
        if not force:
            with self._cache_lock:
                cached = self._url_cache.get(key)
            if cached and cached[1] > now:
                return cached[0]
        api = self._api_provider() if self._api_provider else None
        if api is None:
            return None
        try:
            info = api.get_song_url_info(str(song_id), quality or "standard")
        except Exception as exc:
            log.warning("cannot resolve %s: %s", song_id, exc)
            return None
        if not info or not info.get("url"):
            return None
        with self._cache_lock:
            self._url_cache[key] = (info["url"], now + URL_TTL)
            self._prune_urls(now)
        return info["url"]

    def _prune_urls(self, now: float) -> None:
        """Drop expired entries, then the oldest ones past the cap (called locked)."""
        expired = [key for key, value in self._url_cache.items() if value[1] <= now]
        for key in expired:
            self._url_cache.pop(key, None)
        overflow = len(self._url_cache) - MAX_CACHED_URLS
        if overflow > 0:
            for key in list(self._url_cache)[:overflow]:
                self._url_cache.pop(key, None)

    def forget_online(self, song_id: str | None = None) -> None:
        with self._cache_lock:
            if song_id is None:
                self._url_cache.clear()
                # Drop every cached audio file as well so a "forget all"
                # really returns to a clean slate.
                try:
                    self._media_cache.forget_audio(None)
                except Exception as exc:  # pragma: no cover - defensive
                    log.debug("audio cache clear failed: %s", exc)
            else:
                for key in [k for k in self._url_cache if k[0] == str(song_id)]:
                    self._url_cache.pop(key, None)
                # The on-disk audio cache is keyed by song id too, so a
                # "forget this one" must drop both -- otherwise the next
                # request would still find bytes on disk and never call
                # back into the resolver.
                try:
                    self._media_cache.forget_audio(song_id)
                except Exception as exc:  # pragma: no cover - defensive
                    log.debug("audio cache forget failed for %s: %s", song_id, exc)

    # ------------------------------------------------------------------ cache
    def cached_audio_path(self, song_id: str, quality: str,
                          ext: str = "mp3") -> Path | None:
        """Return the on-disk audio file when this song/quality is cached."""
        try:
            return self._media_cache.open_audio(song_id, quality, ext)
        except Exception as exc:  # pragma: no cover - defensive
            log.debug("cache lookup failed for %s/%s: %s", song_id, quality, exc)
            return None

    def write_audio_cache(self, song_id: str, quality: str, data: bytes,
                          ext: str = "mp3") -> Path | None:
        """Persist ``data`` to the cache so the next play is offline."""
        return self._media_cache.write_audio(song_id, quality, data, ext)

    def audio_cache_writer(self, song_id: str, quality: str,
                           ext: str = "mp3") -> Any:
        """Open a streaming writer for the audio cache.

        The caller writes the chunks as they arrive, so a song never has to
        fit in memory.  See :meth:`src.core.cache.MediaCache.audio_writer`.
        """
        try:
            return self._media_cache.audio_writer(song_id, quality, ext)
        except Exception as exc:  # pragma: no cover - defensive
            log.debug("audio cache writer failed for %s: %s", song_id, exc)
            return None

    def cached_cover(self, url: str, ext: str = "jpg") -> tuple[bytes, str] | None:
        """Return (bytes, mime) for a cached remote cover image, or ``None``."""
        return self._media_cache.open_cover(url, ext)

    def fetch_cover(self, url: str) -> Any:
        """Fetch a cover, trying the other picture hosts if this one fails.

        NetEase serves the same path from p1, p2 and p3, and one of them can
        be unreachable from wherever the app happens to run -- a read
        timeout on p2 while p1 answers instantly is not rare.  The cache
        key stays the original URL, so the fallback does not fragment it.
        """
        last: Exception | None = None
        for candidate in _cover_url_candidates(url):
            try:
                response = self.session.get(
                    candidate, headers=dict(_CDN_HEADERS), timeout=(10, 20))
            except requests.exceptions.RequestException as exc:
                last = exc
                continue
            if response.status_code == 200 and response.content:
                return response
            response.close()
            last = requests.exceptions.HTTPError(
                f"{candidate} answered {response.status_code}")
        raise last if last else requests.exceptions.RequestException(url)

    def write_cover_cache(self, url: str, data: bytes,
                          mime: str = "") -> Path | None:
        """Persist a remote cover image to the cache."""
        return self._media_cache.write_cover(url, data, mime)

    @property
    def pixiv_cache_dir(self) -> Path:
        """Where the proxied pixiv pictures live -- next to the other caches.

        Its own folder, not the cover one: an original is easily tens of
        megabytes and would push the covers the player actually draws out
        of their budget.
        """
        return self._media_cache.root / PIXIV_CACHE_DIRNAME

    def pixiv_cache_path(self, url: str) -> Path:
        """The file a pixiv url is cached as: the url's sha1 plus its suffix.

        Hashed and not the url itself: the address carries the artwork id,
        the size segment and percent-encoded pieces, which is both too long
        for a filename and full of separators.
        """
        digest = hashlib.sha1(str(url).encode("utf-8")).hexdigest()
        return self.pixiv_cache_dir / f"{digest}.{_pixiv_image_ext(url)}"

    def cached_pixiv_image(self, url: str) -> tuple[bytes, str] | None:
        """Return (bytes, mime) for a cached pixiv picture, or ``None``."""
        target = self.pixiv_cache_path(url)
        try:
            data = target.read_bytes()
        except OSError:
            return None
        if not data:
            return None
        return data, _content_type_for(target)

    def write_pixiv_image(self, url: str, data: bytes) -> Path | None:
        """Persist a proxied pixiv picture.

        Answers ``None`` rather than raising when the picture is too big or
        the disk refuses: the caller already has the bytes and is about to
        answer the webview with them, so a cache miss must not become a
        broken image.
        """
        if not data or len(data) > MAX_PIXIV_CACHE_BYTES:
            return None
        target = self.pixiv_cache_path(url)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_suffix(target.suffix + ".part")
            part.write_bytes(data)
            part.replace(target)
        except OSError as exc:
            log.debug("pixiv cache write failed (%s): %s", _host_of(url), exc)
            return None
        return target

    def cache_stats(self) -> dict[str, Any]:
        """Diagnostics for the settings/about page."""
        return self._media_cache.stats()

    def set_crossfade_duration(self, seconds: float) -> None:
        """Set the crossfade duration in seconds (0 = disabled)."""
        self._crossfade_duration = max(0.0, min(float(seconds or 0), 12.0))

    @property
    def crossfade_duration(self) -> float:
        return self._crossfade_duration

    def stats(self) -> dict[str, Any]:
        with self._cache_lock:
            cached_urls = len(self._url_cache)
        return {
            "running": self.running,
            "port": self.port,
            "allowed_roots": [str(root) for root in self._roots],
            "cached_urls": cached_urls,
            # Rough memory picture of the caches, handy when tuning the player.
            "cached_covers": self._covers.count,
            "cached_cover_bytes": self._covers.size,
            "pid": os.getpid(),
        }


def get_media_server() -> MediaServer:
    """Return the process-wide media server."""
    return MediaServer()
