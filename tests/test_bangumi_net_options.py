"""DoH 与 SNI 欺骗：跟 ECH 共用 curl 那条路。

假 curl 跟 test_bangumi_ech.py 里的一样，只是 ``--help`` 里多列了
``--doh-url`` 和 ``--connect-to``，并且把收到的参数写进文件，方便断言
命令行里真的有那几个开关。
"""
from __future__ import annotations

import logging
import stat
import threading
from pathlib import Path

import pytest

from src.core import ech

FAKE_NET_CURL = """#!/bin/sh
if [ "$1" = "--help" ]; then
  echo "  --ech  Use ECH (Encrypted Client Hello)"
  echo "  --doh-url URL  Resolve host names over DoH"
  echo "  --connect-to HOST1:PORT1:HOST2:PORT2  Connect to another host"
  exit 0
fi
printf '%s\\n' "$@" > "__ARGS__"
out=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "--output" ]; then out="$arg"; fi
  prev="$arg"
done
printf 'body from curl' > "$out"
printf '\\n200\\napplication/json\\n'
"""


def write_curl(tmp_path: Path, script: str) -> str:
    path = tmp_path / "curl"
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


def net_curl(tmp_path: Path) -> tuple[str, list[str]]:
    args_file = tmp_path / "args.txt"
    script = FAKE_NET_CURL.replace("__ARGS__", str(args_file))
    return write_curl(tmp_path, script), []


@pytest.fixture(autouse=True)
def _clean_probe_caches():
    ech._ECH_SUPPORT_CACHE.clear()
    ech._HELP_CACHE.clear()
    yield
    ech._ECH_SUPPORT_CACHE.clear()
    ech._HELP_CACHE.clear()


@pytest.fixture(autouse=True)
def _only_the_given_curl(monkeypatch):
    monkeypatch.setattr(ech, "ECH_CURL_CANDIDATES", ())
    monkeypatch.setattr(ech, "USER_ECH_CURL", "")
    monkeypatch.setattr(ech.shutil, "which", lambda name: None)


def test_doh_on_goes_through_curl_with_the_doh_url(tmp_path: Path):
    path, _ = net_curl(tmp_path)
    response = ech.http_get("https://example.test/x", doh_enabled=True,
                            doh_url="https://doh.example/dns-query",
                            ech_curl=path)
    assert response.status_code == 200
    args = (tmp_path / "args.txt").read_text(encoding="utf-8").splitlines()
    assert "--doh-url" in args
    assert args[args.index("--doh-url") + 1] == "https://doh.example/dns-query"
    assert "--ech" not in args


def test_doh_on_without_a_curl_falls_back(tmp_path: Path):
    calls: list[str] = []

    def fallback(url, headers, timeout, verify):
        calls.append(url)
        return ech.EchResponse(status_code=200, content=b"plain", url=url)

    response = ech.http_get("https://example.test/x", doh_enabled=True,
                            ech_curl=str(tmp_path / "nope"), fallback=fallback)
    assert response.content == b"plain"
    assert calls == ["https://example.test/x"]


def test_sni_spoof_rewrites_the_url_and_connects_to_the_real_host(tmp_path: Path):
    path, _ = net_curl(tmp_path)
    response = ech.http_get("https://api.bangumi.lat/v0/subjects/1?a=1",
                            sni_spoof="www.bing.com", ech_curl=path)
    assert response.status_code == 200
    args = (tmp_path / "args.txt").read_text(encoding="utf-8").splitlines()
    assert "--connect-to" in args
    assert args[args.index("--connect-to") + 1] == (
        "www.bing.com:443:api.bangumi.lat:443")
    assert "Host: api.bangumi.lat" in args
    assert "--insecure" in args
    assert "--ech" not in args
    # 最后一行是 curl 要请求的地址，主机名已经换成伪装的那个。
    assert args[-1] == "https://www.bing.com/v0/subjects/1?a=1"


def test_sni_spoof_does_not_touch_plain_http(tmp_path: Path):
    path, _ = net_curl(tmp_path)
    ech.http_get("http://example.test/x", sni_spoof="www.bing.com", ech_curl=path)
    args = (tmp_path / "args.txt").read_text(encoding="utf-8").splitlines()
    assert "--connect-to" not in args
    assert args[-1] == "http://example.test/x"


def test_post_body_still_passes_the_url(tmp_path: Path):
    """带 JSON 体的请求以前漏了 URL，curl 会报一条没有链接的错误。"""
    path, _ = net_curl(tmp_path)
    response = ech.http_get("https://example.test/api", json_body={"a": 1},
                            ech_enabled=True, ech_curl=path,
                            doh_enabled=True,
                            doh_url="https://doh.example/dns-query")
    assert response.status_code == 200
    args = (tmp_path / "args.txt").read_text(encoding="utf-8").splitlines()
    assert "--data-binary" in args
    assert args[-1] == "https://example.test/api"


def test_status_covers_doh_and_sni(tmp_path: Path):
    path, _ = net_curl(tmp_path)
    status = ech.ech_status(enabled=False, curl_path=path,
                            doh_enabled=True, doh_url="https://doh.example/q",
                            sni_spoof="www.bing.com")
    assert status.enabled is True
    assert status.available is True
    assert status.backend == "curl"
    assert status.doh_enabled is True
    assert status.sni_spoof == "www.bing.com"
    assert "DoH" in status.detail and "SNI" in status.detail


def test_status_says_unavailable_when_the_curl_lacks_doh(tmp_path: Path):
    path = write_curl(tmp_path, """#!/bin/sh
if [ "$1" = "--help" ]; then
  echo "  --ech  Use ECH"
  exit 0
fi
out=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "--output" ]; then out="$arg"; fi
  prev="$arg"
done
printf 'body' > "$out"
printf '\\n200\\ntext/plain\\n'
""")
    status = ech.ech_status(enabled=False, curl_path=path, doh_enabled=True)
    assert status.enabled is True
    assert status.available is False
    assert status.backend == "requests"
    assert "没有可用的 curl" in status.detail


def test_doh_and_sni_settings_survive_a_reload(tmp_path: Path):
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
    settings.update_bangumi(
        doh_enabled=True,
        doh_url="  https://dns.example/q  ",
        sni_spoof_enabled=True,
        sni_spoof="https://WWW.Bing.com/abc",
    )
    assert settings._data.bangumi.doh_enabled is True
    assert settings._data.bangumi.doh_url == "https://dns.example/q"
    assert settings._data.bangumi.sni_spoof == "www.bing.com"

    again = fresh()
    assert again._data.bangumi.doh_enabled is True
    assert again._data.bangumi.doh_url == "https://dns.example/q"
    assert again._data.bangumi.sni_spoof_enabled is True
    assert again._data.bangumi.sni_spoof == "www.bing.com"


def test_bad_doh_and_sni_values_are_dropped(tmp_path: Path):
    from src.config.settings import AppSettings, Settings

    instance = object.__new__(Settings)
    instance._initialized = True
    instance.logger = logging.getLogger("ncm.settings.test")
    instance._data = AppSettings()
    instance._config_path = tmp_path / "settings.yaml"
    instance._save_lock = threading.Lock()
    instance.load()
    instance.update_bangumi(doh_url="ftp://dns.example/q", sni_spoof="bad host")
    assert instance._data.bangumi.doh_url == ""
    assert instance._data.bangumi.sni_spoof == ""
