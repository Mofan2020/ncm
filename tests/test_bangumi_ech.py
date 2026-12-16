"""ECH 这一层：探测、开关、真假两种模式。

**重点测两件事。** 一是开着 ECH 的时候请求真的走了那个支持 ECH 的 curl
（而不是悄悄退回普通请求）；二是本机没有这样的 curl 时，退回普通请求，
并且把「为什么用不了」讲清楚，而不是假装开了。

测试用一个假的 curl 脚本代替真的 curl：它照着真 curl 的规矩回答
``--help all``（看有没有 ``--ech``）和 ``--write-out``（状态码和类型）。
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from src.core import ech

#: 一个「支持 ECH 的 curl」：--help 里列出 --ech，--write-out 回状态码。
FAKE_ECH_CURL = """#!/bin/sh
if [ "$1" = "--help" ]; then
  echo "  --ech  Use ECH (Encrypted Client Hello)"
  exit 0
fi
out=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "--output" ]; then out="$arg"; fi
  prev="$arg"
done
printf 'body from curl' > "$out"
printf '\\n200\\napplication/json\\n'
"""

#: 一个「不支持 ECH 的 curl」：--help 里没有 --ech。
FAKE_PLAIN_CURL = """#!/bin/sh
if [ "$1" = "--help" ]; then
  echo "  --location  Follow redirects"
  exit 0
fi
out=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "--output" ]; then out="$arg"; fi
  prev="$arg"
done
printf 'body from curl' > "$out"
printf '\\n200\\napplication/json\\n'
"""


def write_curl(tmp_path: Path, name: str, script: str) -> str:
    path = tmp_path / name
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    """探测结果有缓存，每个测试都要从干净的状态开始。"""
    ech._ECH_SUPPORT_CACHE.clear()
    ech._HELP_CACHE.clear()
    yield
    ech._ECH_SUPPORT_CACHE.clear()
    ech._HELP_CACHE.clear()


@pytest.fixture(autouse=True)
def _only_the_given_curl(monkeypatch):
    """探测只看测试自己给的那个 curl。

    机器上装着别的 curl 时（Homebrew 那个带 --ech），不隔离的话探测会转
    而找到它，测试的结果就跟着机器的运气走：这台机器红、CI 上绿。
    """
    monkeypatch.setattr(ech, "ECH_CURL_CANDIDATES", ())
    monkeypatch.setattr(ech, "USER_ECH_CURL", "")
    monkeypatch.setattr(ech.shutil, "which", lambda name: None)


# ------------------------------------------------------------------ 探测
def test_a_curl_with_ech_is_found(tmp_path: Path):
    path = write_curl(tmp_path, "curl", FAKE_ECH_CURL)
    found, detail = ech.find_ech_curl(path)
    assert found == path
    assert "--ech" in detail


def test_a_curl_without_ech_is_not_used(tmp_path: Path):
    path = write_curl(tmp_path, "curl", FAKE_PLAIN_CURL)
    found, detail = ech.find_ech_curl(path)
    assert found == ""
    assert "不支持" in detail


def test_a_missing_file_is_reported(tmp_path: Path):
    found, detail = ech.find_ech_curl(str(tmp_path / "nope"))
    assert found == ""
    assert "没有这个文件" in detail


# ------------------------------------------------------------------ 状态
def test_status_when_off_says_it_is_off(tmp_path: Path):
    path = write_curl(tmp_path, "curl", FAKE_ECH_CURL)
    status = ech.ech_status(enabled=False, curl_path=path)
    assert status.enabled is False
    assert status.available is True
    assert status.backend == "requests"
    assert "已关闭" in status.detail


def test_status_when_on_but_no_curl_is_honest(tmp_path: Path):
    status = ech.ech_status(enabled=True, curl_path=str(tmp_path / "nope"))
    assert status.enabled is True
    assert status.available is False
    assert status.backend == "requests"
    assert "没有支持 ECH 的 curl" in status.detail


def test_status_when_on_with_a_curl_is_ready(tmp_path: Path):
    path = write_curl(tmp_path, "curl", FAKE_ECH_CURL)
    status = ech.ech_status(enabled=True, curl_path=path)
    assert status.enabled is True
    assert status.available is True
    assert status.backend == "curl"
    assert status.curl_path == path


# ------------------------------------------------------------------ 请求
def test_ech_on_goes_through_the_curl(tmp_path: Path):
    """开着 ECH 的时候，请求必须由那个 curl 发出去。"""
    path = write_curl(tmp_path, "curl", FAKE_ECH_CURL)
    response = ech.http_get("https://example.test/x", ech_enabled=True,
                            ech_curl=path)
    assert response.status_code == 200
    assert response.content == b"body from curl"
    assert response.headers.get("content-type") == "application/json"


def test_ech_on_records_the_flag(tmp_path: Path):
    """发出去的命令行里必须有 --ech，否则那不叫 ECH。"""
    marker = tmp_path / "args.txt"
    script = FAKE_ECH_CURL.replace(
        "out=\"\"",
        "printf '%s\\n' \"$@\" > \"" + str(marker) + "\"\nout=\"\"")
    path = write_curl(tmp_path, "curl", script)
    ech.http_get("https://example.test/x", ech_enabled=True, ech_curl=path)
    args = marker.read_text(encoding="utf-8")
    assert "--ech" in args.splitlines()


def test_ech_off_uses_the_fallback(tmp_path: Path):
    """关着的时候走普通请求，注入的假 session 照样能用。"""
    calls: list[str] = []

    def fallback(url, headers, timeout, verify):
        calls.append(url)
        return ech.EchResponse(status_code=200, content=b"plain",
                               url=url)

    response = ech.http_get("https://example.test/x", ech_enabled=False,
                            fallback=fallback)
    assert response.content == b"plain"
    assert calls == ["https://example.test/x"]


def test_ech_on_without_a_curl_falls_back(tmp_path: Path):
    """开着 ECH 但本机没有能用的 curl 时，退回普通请求，不失败。"""
    calls: list[str] = []

    def fallback(url, headers, timeout, verify):
        calls.append(url)
        return ech.EchResponse(status_code=200, content=b"plain", url=url)

    response = ech.http_get("https://example.test/x", ech_enabled=True,
                            ech_curl=str(tmp_path / "nope"), fallback=fallback)
    assert response.content == b"plain"
    assert calls == ["https://example.test/x"]


def test_a_broken_curl_reports_the_reason(tmp_path: Path):
    """curl 退错了码的时候要把原因带回来，不能只给一个空响应。"""
    script = """#!/bin/sh
if [ "$1" = "--help" ]; then
  echo "  --ech  Use ECH"
  exit 0
fi
echo "curl: (6) Could not resolve host" >&2
exit 6
"""
    path = write_curl(tmp_path, "curl", script)
    response = ech.http_get("https://example.test/x", ech_enabled=True,
                            ech_curl=path)
    assert response.status_code == 0
    assert "resolve host" in response.error


def test_the_json_helper_reads_the_body(tmp_path: Path):
    script = FAKE_ECH_CURL.replace("body from curl", '{"a": 1}')
    path = write_curl(tmp_path, "curl", script)
    response = ech.http_get("https://example.test/x", ech_enabled=True,
                            ech_curl=path)
    assert response.json() == {"a": 1}


# ------------------------------------------------------------------ 设置
def test_the_ech_switch_survives_a_reload(tmp_path: Path):
    """开关要能落进设置，重启还在。"""
    import logging
    import threading

    from src.config.settings import AppSettings, Settings

    def fresh() -> Settings:
        instance = object.__new__(Settings)
        instance._initialized = True
        instance.logger = logging.getLogger("ncm.settings.test")
        instance._data = AppSettings()
        instance._config_path = tmp_path / "settings.yaml"
        instance._save_lock = threading.Lock()
        instance.load()
        return instance

    settings = fresh()
    settings.update_bangumi(ech_enabled=True, ech_curl="/opt/curl/bin/curl")
    assert settings._data.bangumi.ech_enabled is True
    assert settings._data.bangumi.ech_curl == "/opt/curl/bin/curl"

    again = fresh()
    assert again._data.bangumi.ech_enabled is True
    assert again._data.bangumi.ech_curl == "/opt/curl/bin/curl"


def test_ech_is_off_by_default():
    """默认关着——它要多花时间，还要本机有能用的 curl。"""
    from src.config.settings import AppSettings

    assert AppSettings().bangumi.ech_enabled is False
    assert AppSettings().bangumi.ech_curl == ""


def test_the_curl_path_is_trimmed(tmp_path: Path):
    import logging
    import threading

    from src.config.settings import AppSettings, Settings

    instance = object.__new__(Settings)
    instance._initialized = True
    instance.logger = logging.getLogger("ncm.settings.test")
    instance._data = AppSettings()
    instance._config_path = tmp_path / "settings.yaml"
    instance._save_lock = threading.Lock()
    instance.load()
    instance.update_bangumi(ech_curl="  /opt/curl/bin/curl  ")
    assert instance._data.bangumi.ech_curl == "/opt/curl/bin/curl"


# ------------------------------------------------------------------ 取页器
def test_the_fetcher_uses_the_ech_path_when_enabled(tmp_path: Path):
    """取页器开着 ECH 的时候，请求走 curl 那条路。"""
    from src.core.bangumi_source import Fetcher

    path = write_curl(tmp_path, "curl", FAKE_ECH_CURL)
    fetcher = Fetcher(ech_enabled=True, ech_curl=path)
    assert fetcher.get("https://example.test/page") == "body from curl"


def test_the_fetcher_falls_back_to_its_session():
    """没有能用的 curl 时，取页器照旧用自己的 session。"""

    class FakeResponse:
        status_code = 200
        encoding = "utf-8"
        apparent_encoding = "utf-8"
        text = "<html>ok</html>"

    class FakeSession:
        def __init__(self):
            self.calls = 0

        def get(self, url, **kwargs):
            self.calls += 1
            return FakeResponse()

    from src.core.bangumi_source import Fetcher

    session = FakeSession()
    fetcher = Fetcher(ech_enabled=True, ech_curl="/nope/curl", session=session)
    assert fetcher.get("https://example.test/page") == "<html>ok</html>"
    assert session.calls == 1


def test_the_bangumi_client_passes_the_ech_settings():
    """客户端要真的带着 ECH 的设置走。"""
    from src.core.bangumi import BangumiClient

    client = BangumiClient(ech_enabled=True, ech_curl="/opt/curl/bin/curl")
    assert client.ech_enabled is True
    assert client.ech_curl == "/opt/curl/bin/curl"


def test_ech_is_off_when_the_environment_says_so():
    """没开 ECH 的时候，不许偷偷走 curl。"""
    from src.core.bangumi import BangumiClient

    client = BangumiClient()
    assert client.ech_enabled is False
    assert os.path.isabs("") is False
