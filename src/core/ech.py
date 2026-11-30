"""ECH（Encrypted Client Hello）传输层。

**为什么需要它。** SNI 墙认的是 ClientHello 里明文的那一段服务器名。
把这一段加密（ECH）之后，墙看到的只是一个中转域名，正要访问的站点名
不在这条连接的明文里。规则仓库（``raw.githubusercontent.com``）和各个
镜像站在某些网络下正是这么被挡住的。

**为什么不是一个纯 Python 的实现。** ECH 发生在 TLS 握手的最前面：
ClientHello 要先被加密，才能发出去。标准库的 :mod:`ssl` 不给这个口子，
Python 生态里也没有把 ECH 暴露出来的 TLS 绑定。真正能发 ECH 的，是
**用 BoringSSL 或 OpenSSL 4 以上的 TLS 库编出来的 curl**——curl 8.16 起
在 ``configure.ac`` 里会检查 ``SSL_set1_ech_config_list``，有就把
``USE_ECH`` 打开（Homebrew 的 curl 8.23 依赖 ``openssl@4``，正好满足）。

所以这里做的是**传输层的切换**：开着 ECH 就把请求交给一个支持 ECH 的
curl 去做，关着就走 :mod:`requests`。两条路返回同一个形状，调用方不用
知道底下换没换。

**找不到能用的 curl 就如实说。** macOS 自带的 ``/usr/bin/curl`` 用的是
SecureTransport，没有 ECH；本机没装 Homebrew 的 curl 时，这个开关打开
也等于没开——所以 :func:`ech_status` 会把「为什么用不了」讲清楚，而不是
假装开了。

**这里解析 curl 的 ``--help`` 输出，只是为了判断它认不认 ``--ech`` 这个
选项**，不是拿它的输出来当数据用——请求本身仍然是 curl 自己发的完整
HTTP 响应。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "EchResponse",
    "EchStatus",
    "ech_status",
    "find_ech_curl",
    "http_get",
]

log = logging.getLogger(__name__)

#: 找 curl 的顺序。Homebrew 的 curl 是 keg-only 的，不在 ``PATH`` 里，
#: 所以要按前缀去找；系统自带的那个排在最后（它没有 ECH）。
ECH_CURL_CANDIDATES: tuple[str, ...] = (
    "/opt/homebrew/opt/curl/bin/curl",
    "/usr/local/opt/curl/bin/curl",
    "/opt/homebrew/bin/curl",
    "/usr/local/bin/curl",
    "/usr/bin/curl",
    "/bin/curl",
)

#: 自编的那个带 ECH 的 curl 装在这里。它不在 ``PATH`` 里，免得盖掉系统
#: 那个不带 ECH 的；程序按这条路径找，用户也可以在设置里指到别处。
USER_ECH_CURL = "~/Applications/curl-ech/bin/curl"

#: curl 的 ``--ech`` 需要 HTTPS 记录里的 ECHConfigList，所以要能查
#: HTTPS 类型的 DNS 记录。系统 curl 走的是系统解析器，查不到就退回去。
ECH_DEFAULT_TIMEOUT = 20.0

#: 探测结果缓存：``{路径: 是否支持 --ech}``。
_ECH_SUPPORT_CACHE: dict[str, bool] = {}


class EchError(RuntimeError):
    """ECH 这条路走不通。"""


@dataclass
class EchResponse:
    """一个 HTTP 响应。两条路（curl / requests）都归一成这个形状。"""

    status_code: int = 0
    content: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    url: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    @property
    def text(self) -> str:
        charset = "utf-8"
        content_type = self.headers.get("content-type", "")
        if "charset=" in content_type.lower():
            charset = content_type.lower().split("charset=", 1)[1].split(";")[0].strip() or "utf-8"
        try:
            return self.content.decode(charset, errors="replace")
        except LookupError:
            return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)


@dataclass
class EchStatus:
    """ECH 现在的状态。给界面回显用。"""

    enabled: bool = False
    available: bool = False
    backend: str = "requests"
    curl_path: str = ""
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "available": bool(self.available),
            "backend": self.backend,
            "curl_path": self.curl_path,
            "detail": self.detail,
        }


def _curl_supports_ech(path: str) -> bool:
    """这个 curl 认不认 ``--ech``。

    只跑一次 ``--help all`` 看选项表里有没有它——这是能力探测，不是拿
    命令输出当数据源。探测过了就缓存起来，别每次请求都跑一遍。
    """
    if path in _ECH_SUPPORT_CACHE:
        return _ECH_SUPPORT_CACHE[path]
    supported = False
    try:
        result = subprocess.run(  # noqa: S603 - 路径是固定候选或用户自己填的
            [path, "--help", "all"],
            capture_output=True,
            timeout=15,
            check=False,
        )
        text = (result.stdout or b"").decode("utf-8", errors="replace")
        supported = "--ech" in text
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("ech probe failed for %s: %s", path, exc)
        supported = False
    _ECH_SUPPORT_CACHE[path] = supported
    return supported


def find_ech_curl(preferred: str = "") -> tuple[str, str]:
    """找一个支持 ECH 的 curl。返回 ``(路径, 说明)``，路径为空就是没有。"""
    tried: list[str] = []
    candidates: list[str] = []
    if preferred:
        candidates.append(os.path.expanduser(str(preferred).strip()))
    candidates.append(os.path.expanduser(USER_ECH_CURL))
    candidates.extend(ECH_CURL_CANDIDATES)

    found_in_path = shutil.which("curl")
    if found_in_path:
        candidates.append(found_in_path)

    seen: set[str] = set()
    for path in candidates:
        if not path or path in seen:
            continue
        seen.add(path)
        if not os.path.isfile(path) or not os.access(path, os.X_OK):
            tried.append(f"{path}（没有这个文件）")
            continue
        if _curl_supports_ech(path):
            return path, f"{path} 支持 --ech"
        tried.append(f"{path}（不支持 --ech）")

    return "", "；".join(tried[:4]) or "本机没有 curl"


def ech_status(enabled: bool = False, curl_path: str = "") -> EchStatus:
    """现在的 ECH 状态。开着但没有能用的 curl 时，``available`` 是假的。"""
    enabled = bool(enabled)
    path, detail = find_ech_curl(curl_path)
    if not enabled:
        return EchStatus(enabled=False, available=bool(path),
                         backend="requests", curl_path=path,
                         detail=f"已关闭。{detail}" if path else detail)
    if not path:
        return EchStatus(enabled=True, available=False, backend="requests",
                         curl_path="", detail=f"开着，但没有支持 ECH 的 curl：{detail}")
    return EchStatus(enabled=True, available=True, backend="curl",
                     curl_path=path, detail=f"用 {path} 发 ECH 请求")


def _requests_get(url: str, *, headers: dict[str, str], timeout: float,
                  verify: bool) -> EchResponse:
    """普通的那条路。"""
    import requests

    try:
        response = requests.get(url, headers=headers, timeout=timeout,
                                 verify=verify)
    except Exception as exc:  # noqa: BLE001 - 网络错误一律降级
        log.warning("bangumi 请求失败 %s: %s", url, exc)
        return EchResponse(status_code=0, url=url, error=str(exc))
    return EchResponse(
        status_code=int(getattr(response, "status_code", 0) or 0),
        content=bytes(getattr(response, "content", b"") or b""),
        headers={str(k).lower(): str(v) for k, v in
                 (getattr(response, "headers", {}) or {}).items()},
        url=url,
    )


def _curl_request(url: str, *, headers: dict[str, str], timeout: float,
                  verify: bool, curl_path: str,
                  json_body: Any = None) -> EchResponse:
    """用支持 ECH 的 curl 发一个请求。

    响应体落到临时文件，状态码和类型从 ``--write-out`` 拿——这样不必把
    整个响应塞进命令行参数（URL 里的特殊字符会出事），也不用自己解析
    分块编码。
    """
    body_file = tempfile.NamedTemporaryFile(prefix="skycm-ech-", suffix=".bin",
                                            delete=False)
    body_path = body_file.name
    body_file.close()

    command = [
        curl_path,
        "--ech",
        "--silent",
        "--show-error",
        "--location",
        "--compressed",
        "--max-time", str(int(max(1.0, timeout))),
        "--write-out", "\n%{http_code}\n%{content_type}",
        "--output", body_path,
    ]
    for key, value in (headers or {}).items():
        command.extend(["--header", f"{key}: {value}"])
    if not verify:
        command.append("--insecure")
    if json_body is not None:
        payload = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        command.extend(["--header", "Content-Type: application/json"])
        command.extend(["--data-binary", "@-"])
        try:
            result = subprocess.run(  # noqa: S603 - 参数是拼出来的，没有 shell
                command,
                input=payload,
                capture_output=True,
                timeout=max(5.0, timeout) + 10.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            _unlink(body_path)
            log.warning("ECH 请求失败 %s: %s", url, exc)
            return EchResponse(status_code=0, url=url, error=str(exc))
    else:
        command.append(url)
        try:
            result = subprocess.run(  # noqa: S603 - 参数是拼出来的，没有 shell
                command,
                capture_output=True,
                timeout=max(5.0, timeout) + 10.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            _unlink(body_path)
            log.warning("ECH 请求失败 %s: %s", url, exc)
            return EchResponse(status_code=0, url=url, error=str(exc))

    try:
        content = b""
        try:
            with open(body_path, "rb") as handle:
                content = handle.read()
        except OSError:
            content = b""
        info = (result.stdout or b"").decode("utf-8", errors="replace").splitlines()
        status = 0
        content_type = ""
        for line in reversed(info):
            line = line.strip()
            if not line:
                continue
            if line.isdigit() and not status:
                status = int(line)
                continue
            if not content_type and "/" in line:
                content_type = line
                continue
        if not status:
            stderr = (result.stderr or b"").decode("utf-8", errors="replace").strip()
            log.warning("ECH 请求失败 %s: %s", url, stderr or result.returncode)
            return EchResponse(status_code=0, url=url, error=stderr or "curl 没有回状态码")
        headers_out = {"content-type": content_type} if content_type else {}
        return EchResponse(status_code=status, content=content,
                           headers=headers_out, url=url)
    finally:
        _unlink(body_path)


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = ECH_DEFAULT_TIMEOUT,
    verify: bool = True,
    ech_enabled: bool = False,
    ech_curl: str = "",
    json_body: Any = None,
    fallback: Any = None,
) -> EchResponse:
    """发一个请求。

    ``ech_enabled`` 关着，或者本机没有支持 ECH 的 curl，就走
    :mod:`requests`（或者 ``fallback`` 给的那个）；开着且有能用的 curl，
    就走 ECH 那条路。两种情况返回同一个形状。

    ``fallback`` 是给测试用的：它接 ``(url, headers, timeout, verify)``，
    返回同样的 :class:`EchResponse`。有了它，注入的假 session 在两条路上
    都还能用。
    """
    url = str(url or "").strip()
    if not url:
        return EchResponse(status_code=0, error="空的地址")
    request_headers = dict(headers or {})

    if ech_enabled:
        path, detail = find_ech_curl(ech_curl)
        if path:
            return _curl_request(url, headers=request_headers, timeout=timeout,
                                 verify=verify, curl_path=path,
                                 json_body=json_body)
        log.warning("ECH 开着但没有可用的 curl：%s", detail)

    if fallback is not None:
        try:
            return fallback(url, request_headers, timeout, verify)
        except Exception as exc:  # noqa: BLE001 - 网络错误一律降级
            log.warning("bangumi 请求失败 %s: %s", url, exc)
            return EchResponse(status_code=0, url=url, error=str(exc))

    if json_body is not None:
        return _requests_post(url, headers=request_headers, timeout=timeout,
                              verify=verify, json_body=json_body)
    return _requests_get(url, headers=request_headers, timeout=timeout,
                         verify=verify)


def _requests_post(url: str, *, headers: dict[str, str], timeout: float,
                   verify: bool, json_body: Any) -> EchResponse:
    """普通的那条路，POST。"""
    import requests

    try:
        response = requests.post(url, headers=headers, json=json_body,
                                  timeout=timeout, verify=verify)
    except Exception as exc:  # noqa: BLE001 - 网络错误一律降级
        log.warning("bangumi 请求失败 %s: %s", url, exc)
        return EchResponse(status_code=0, url=url, error=str(exc))
    return EchResponse(
        status_code=int(getattr(response, "status_code", 0) or 0),
        content=bytes(getattr(response, "content", b"") or b""),
        headers={str(k).lower(): str(v) for k, v in
                 (getattr(response, "headers", {}) or {}).items()},
        url=url,
    )
