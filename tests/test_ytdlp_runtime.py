"""独立更新的 yt-dlp 运行时：不联网、不碰用户配置目录。"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

from src.core import ytdlp_runtime
from src.core.ytdlp_runtime import YtDlpRuntime


def _release(version: str = "2099.01.01") -> dict:
    return {
        "version": version,
        "asset_name": ytdlp_runtime._asset_name(),
        "asset_url": "https://example.test/yt-dlp.bin",
        "size": 250_000,
        "sums_url": "https://example.test/SHA2-256SUMS",
    }


def test_bundled_ytdlp_is_always_available(tmp_path):
    runtime = YtDlpRuntime(tmp_path / "ytdlp")
    status = runtime.status()
    assert status["bundled_version"]
    assert status["active"] == "bundled"
    assert status["managed_version"] == ""
    assert status["managed_path"] == ""
    assert runtime.resolve() is None


def test_release_lookup_picks_the_platform_asset_and_checksum(tmp_path, monkeypatch):
    runtime = YtDlpRuntime(tmp_path / "ytdlp")
    asset_name = ytdlp_runtime._asset_name()
    payload = {
        "tag_name": "2099.01.01",
        "assets": [
            {"name": asset_name, "browser_download_url": "https://example.test/bin", "size": 123},
            {"name": "SHA2-256SUMS", "browser_download_url": "https://example.test/sums"},
            {"name": "unrelated", "browser_download_url": "https://example.test/x"},
        ],
    }

    class FakeResponse:
        def __init__(self, *, data=None, text=""):
            self._data = data
            self.text = text

        def raise_for_status(self):
            return None

        def json(self):
            return self._data

    def fake_request(url, *, verify, timeout=30.0):
        assert url in (ytdlp_runtime.ReleaseApi, "https://example.test/sums")
        if url == ytdlp_runtime.ReleaseApi:
            return FakeResponse(data=payload)
        return FakeResponse(text=f"{'a' * 64}  {asset_name}\n{'b' * 64}  other\n")

    monkeypatch.setattr(runtime, "_request", fake_request)
    release = runtime.fetch_release(verify=False)
    assert release["version"] == "2099.01.01"
    assert release["asset_name"] == asset_name
    assert release["asset_url"] == "https://example.test/bin"
    assert release["sums_url"] == "https://example.test/sums"
    assert runtime.fetch_checksum(release, verify=False) == "a" * 64


def test_update_downloads_checksummed_binary_and_prefers_it(tmp_path, monkeypatch):
    runtime = YtDlpRuntime(tmp_path / "ytdlp")
    content = b"fake yt-dlp binary " * 20_000
    digest = hashlib.sha256(content).hexdigest()
    events: list[dict] = []
    monkeypatch.setattr(runtime, "fetch_release", lambda *, verify=True: _release())
    monkeypatch.setattr(runtime, "fetch_checksum", lambda release, *, verify=True: digest)

    def fake_download(url, dest, *, verify, progress):
        assert url == "https://example.test/yt-dlp.bin"
        assert verify is True
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(content)
        if progress is not None:
            progress({"status": "downloading", "progress": 50})
        return {"success": True, "path": str(dest), "bytes": len(content)}

    monkeypatch.setattr(runtime, "_download", fake_download)
    monkeypatch.setattr(runtime, "_probe_version", lambda _path: "2099.01.01")

    result = runtime.update(on_progress=events.append)

    assert result["success"] is True
    assert result["up_to_date"] is False
    assert result["version"] == "2099.01.01"
    assert result["active"] == "managed"
    assert runtime.executable.is_file()
    if sys.platform != "win32":
        assert runtime.executable.stat().st_mode & 0o111
    assert runtime.managed_version() == "2099.01.01"
    assert runtime.resolve() == str(runtime.executable)
    status = runtime.status()
    assert status["active"] == "managed"
    assert status["version"] == "2099.01.01"
    assert status["bundled_version"]
    assert any(event.get("status") == "checking" for event in events)
    assert any(event.get("status") == "downloading" and event.get("progress") == 50
               for event in events)
    assert events[-1]["status"] == "completed"


def test_update_is_a_noop_when_bundled_already_matches(tmp_path, monkeypatch):
    runtime = YtDlpRuntime(tmp_path / "ytdlp")
    monkeypatch.setattr(runtime, "fetch_release",
                        lambda *, verify=True: _release(runtime.bundled_version))
    called = {"download": 0}

    def fake_download(*args, **kwargs):
        called["download"] += 1
        return {"success": True}

    monkeypatch.setattr(runtime, "_download", fake_download)
    result = runtime.update()
    assert result["success"] is True
    assert result["up_to_date"] is True
    assert called["download"] == 0
    assert not runtime.executable.exists()


def test_checksum_mismatch_keeps_the_previous_runtime(tmp_path, monkeypatch):
    runtime = YtDlpRuntime(tmp_path / "ytdlp")
    content = b"tampered binary " * 20_000
    monkeypatch.setattr(runtime, "fetch_release", lambda *, verify=True: _release())
    monkeypatch.setattr(runtime, "fetch_checksum", lambda release, *, verify=True: "c" * 64)

    def fake_download(url, dest, *, verify, progress):
        Path(dest).write_bytes(content)
        return {"success": True}

    monkeypatch.setattr(runtime, "_download", fake_download)
    monkeypatch.setattr(runtime, "_probe_version", lambda _path: "2099.01.01")

    result = runtime.update()

    assert result["success"] is False
    assert "校验和" in result["error"]
    assert not runtime.executable.exists()
    assert not (tmp_path / "ytdlp" / (runtime.executable.name + ".download")).exists()
    assert runtime.status()["active"] == "bundled"


def test_an_older_managed_copy_does_not_shadow_a_newer_bundled_one(tmp_path, monkeypatch):
    class BundledNewer(YtDlpRuntime):
        @property
        def bundled_version(self) -> str:
            return "2026.12.20"

    runtime = BundledNewer(tmp_path / "ytdlp")
    runtime.tools_dir.mkdir(parents=True)
    runtime.executable.write_bytes(b"old")
    runtime.meta_path.write_text('{"version": "2026.12.12"}', encoding="utf-8")
    if sys.platform != "win32":
        runtime.executable.chmod(0o755)
    status = runtime.status()
    assert status["active"] == "bundled"
    assert status["version"] == "2026.12.20"
    assert runtime.resolve() is None
    monkeypatch.setattr(runtime, "fetch_release",
                        lambda *, verify=True: _release("2026.12.20"))
    result = runtime.update()
    assert result["success"] is True and result["up_to_date"] is True
    assert result["active"] == "bundled"
