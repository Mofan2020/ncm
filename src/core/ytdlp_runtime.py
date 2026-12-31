"""yt-dlp 运行时：内置一份，另外允许用户单独更新。

应用打进安装包里的 yt-dlp 是 Python 模块（``yt_dlp``），它跟着 SkycMedia 的
版本走。YouTube 的接口一变，旧版 yt-dlp 就会抓不到视频；为了不让用户为了一个
小修复就升级整个应用，这里另外维护一份「独立的 yt-dlp 可执行文件」：

* 首次使用仍用内置模块（保证离线、开箱可用）；
* 用户在界面上点「更新 yt-dlp」时，从 yt-dlp 的 GitHub Release 下载当前平台
  的单文件版本，放到用户数据目录下并校验 SHA-256；
* 之后所有 YouTube 下载（取格式与下载）都优先走这份新版本；它坏了或没有时
  自动退回内置模块。

可执行文件与版本元数据放在配置目录旁边的 ``yt-dlp/`` 里，升级 SkycMedia
不会覆盖它，卸载应用时可以连同配置目录一起清理。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.core import update_fetch

log = logging.getLogger("skycmedia.ytdlp")

ReleaseApi = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
SUMS_ASSET = "SHA2-256SUMS"
PLATFORM_ASSETS = {
    "win32": "yt-dlp.exe",
    "darwin": "yt-dlp_macos",
    "linux": "yt-dlp_linux",
}
Progress = Callable[[dict[str, Any]], None]
#: 下载下来的可执行文件小得离谱时一定是拿到了错误页或空文件。
MIN_BINARY_BYTES = 200_000


def _asset_name(platform: str | None = None) -> str:
    return PLATFORM_ASSETS.get(platform or sys.platform, "yt-dlp")


def _tools_dir() -> Path:
    from src.config import get_settings

    return Path(get_settings().config_path).parent / "yt-dlp"


def _version_key(version: str) -> tuple[int, ...]:
    """把 ``2026.12.12`` 这样的版本号变成可比较的数字元组。"""
    parts = tuple(int(part) for part in re.findall(r"\d+", str(version or "")))
    return parts or (0,)


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _run_version(binary: Path, timeout: float = 20.0) -> str:
    proc = subprocess.run(
        [str(binary), "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_creation_flags(),
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "yt-dlp --version 失败").strip()[:200])
    first = (proc.stdout or "").strip().splitlines()
    return first[0].strip() if first else ""


class YtDlpRuntime:
    """Select between the bundled yt-dlp Python module and a managed binary."""

    def __init__(self, tools_dir: str | Path | None = None) -> None:
        self.tools_dir = Path(tools_dir) if tools_dir is not None else _tools_dir()
        self.executable = self.tools_dir / ("yt-dlp.exe" if sys.platform == "win32" else "yt-dlp")
        self.meta_path = self.tools_dir / "version.json"

    # -- discovery ---------------------------------------------------------

    @property
    def bundled_version(self) -> str:
        try:
            from yt_dlp import version as yt_version

            return str(getattr(yt_version, "__version__", "") or "")
        except Exception:  # noqa: BLE001 - 内置模块异常时只当作没有版本号
            log.debug("cannot read bundled yt-dlp version", exc_info=True)
            return ""

    def read_meta(self) -> dict[str, Any]:
        try:
            data = json.loads(self.meta_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - 元数据缺失按未更新处理
            return {}
        return data if isinstance(data, dict) else {}

    def managed_executable(self) -> str | None:
        if not self.executable.is_file():
            return None
        if os.name != "nt" and not os.access(self.executable, os.X_OK):
            try:
                self.executable.chmod(self.executable.stat().st_mode | 0o111)
            except OSError:
                return None
            if not os.access(self.executable, os.X_OK):
                return None
        return str(self.executable)

    def managed_version(self) -> str:
        if self.managed_executable() is None:
            return ""
        return str(self.read_meta().get("version") or "")

    def _managed_is_active(self, managed: str | None, managed_version: str) -> bool:
        if not managed:
            return False
        bundled = self.bundled_version
        if managed_version and bundled:
            return _version_key(managed_version) >= _version_key(bundled)
        return bool(managed_version) or not bundled

    def resolve(self) -> str | None:
        """Return the managed executable if it is at least as new as the bundled one."""
        managed = self.managed_executable()
        if not managed:
            return None
        managed_version = str(self.read_meta().get("version") or "")
        return managed if self._managed_is_active(managed, managed_version) else None

    def status(self) -> dict[str, Any]:
        managed = self.managed_executable()
        managed_version = str(self.read_meta().get("version") or "") if managed else ""
        bundled = self.bundled_version
        active_managed = self._managed_is_active(managed, managed_version)
        meta = self.read_meta() if managed else {}
        return {
            "bundled_version": bundled,
            "managed_version": managed_version,
            "version": (managed_version or bundled) if active_managed else bundled,
            "active": "managed" if active_managed else "bundled",
            "managed_path": managed or "",
            "updated_at": str(meta.get("updated_at") or "") if managed else "",
        }

    # -- update ------------------------------------------------------------

    @staticmethod
    def _request(url: str, *, verify: bool, timeout: float = 30.0) -> Any:
        import requests

        response = requests.get(
            url,
            timeout=timeout,
            verify=verify,
            headers={
                "User-Agent": "SkycMedia yt-dlp updater",
                "Accept": "application/vnd.github+json",
            },
        )
        response.raise_for_status()
        return response

    def fetch_release(self, *, verify: bool = True) -> dict[str, Any]:
        payload = self._request(ReleaseApi, verify=verify).json()
        if not isinstance(payload, dict):
            raise RuntimeError("GitHub 返回了无法识别的 Release 信息")
        version = str(payload.get("tag_name") or payload.get("name") or "").strip()
        if not version:
            raise RuntimeError("GitHub 的 Release 里没有版本号")
        assets = {
            str(item.get("name") or ""): item
            for item in payload.get("assets", [])
            if isinstance(item, dict)
        }
        asset_name = _asset_name()
        asset = assets.get(asset_name)
        if not asset or not asset.get("browser_download_url"):
            raise RuntimeError(f"最新 Release 里没有 {asset_name} 资产")
        sums = assets.get(SUMS_ASSET) or {}
        return {
            "version": version,
            "asset_name": asset_name,
            "asset_url": str(asset["browser_download_url"]),
            "size": int(asset.get("size") or 0),
            "sums_url": str(sums.get("browser_download_url") or ""),
        }

    def fetch_checksum(self, release: dict[str, Any], *, verify: bool = True) -> str:
        sums_url = str(release.get("sums_url") or "")
        if not sums_url:
            raise RuntimeError("最新 Release 里没有校验和文件")
        text = self._request(sums_url, verify=verify).text
        asset_name = str(release.get("asset_name") or _asset_name())
        for line in text.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[-1] == asset_name:
                digest = parts[0].strip().lower()
                if len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest):
                    return digest
        raise RuntimeError(f"校验和文件里没有 {asset_name}")

    def _download(self, url: str, dest: Path, *, verify: bool, progress: Progress | None) -> dict[str, Any]:
        def report(downloaded: int, total: int, _speed: float) -> None:
            if progress is None:
                return
            percent = int(round(downloaded * 100 / total)) if total else 0
            try:
                progress({
                    "status": "downloading",
                    "downloaded": int(downloaded),
                    "total": int(total),
                    "progress": max(0, min(100, percent)),
                })
            except Exception:  # noqa: BLE001 - 界面回调失败不能中断下载
                log.debug("yt-dlp download progress callback failed", exc_info=True)

        return update_fetch.download(
            url, str(dest), on_progress=report, verify=verify, use_sdm=False,
        )

    @staticmethod
    def _probe_version(binary: Path) -> str:
        return _run_version(binary)

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def update(self, *, on_progress: Progress | None = None, verify: bool = True) -> dict[str, Any]:
        """Download and activate the latest yt-dlp standalone binary."""

        def report(payload: dict[str, Any]) -> None:
            if on_progress is None:
                return
            try:
                on_progress(payload)
            except Exception:  # noqa: BLE001 - 界面回调失败不能中断更新
                log.debug("yt-dlp update progress callback failed", exc_info=True)

        report({"status": "checking"})
        try:
            release = self.fetch_release(verify=verify)
        except Exception as exc:  # noqa: BLE001 - 网络、证书、GitHub 错误都收成一句
            return {"success": False, "error": f"检查 yt-dlp 更新失败：{exc}"}

        version = str(release.get("version") or "")
        current = self.managed_executable()
        if current and self.managed_version() == version:
            report({"status": "completed", "version": version})
            return {
                "success": True,
                "up_to_date": True,
                "version": version,
                "active": "managed",
            }
        if self.bundled_version == version:
            report({"status": "completed", "version": version})
            active = "managed" if self._managed_is_active(current, self.managed_version()) else "bundled"
            return {
                "success": True,
                "up_to_date": True,
                "version": version,
                "active": active,
            }

        temp = self.tools_dir / (self.executable.name + ".download")
        try:
            expected = self.fetch_checksum(release, verify=verify)
            self.tools_dir.mkdir(parents=True, exist_ok=True)
            outcome = self._download(
                str(release.get("asset_url") or ""),
                temp,
                verify=verify,
                progress=on_progress,
            )
            if not outcome.get("success"):
                detail = str(outcome.get("message") or outcome.get("reason") or "下载失败")
                raise RuntimeError(detail[:200])
            if not temp.is_file() or temp.stat().st_size < MIN_BINARY_BYTES:
                raise RuntimeError("下载到的 yt-dlp 文件不完整")
            actual = self._sha256_file(temp)
            if expected and actual != expected:
                raise RuntimeError("下载到的 yt-dlp 校验和不匹配")
            if os.name != "nt":
                temp.chmod(0o755)
            probed = self._probe_version(temp)
            if not probed:
                raise RuntimeError("新下载的 yt-dlp 无法运行")
            os.replace(temp, self.executable)
            if os.name != "nt":
                self.executable.chmod(0o755)
            meta = {
                "version": probed or version,
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "asset": str(release.get("asset_name") or ""),
                "sha256": actual,
            }
            meta_tmp = self.meta_path.with_suffix(".json.tmp")
            meta_tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(meta_tmp, self.meta_path)
            log.info("yt-dlp updated to %s (%s)", meta["version"], meta["asset"])
            report({"status": "completed", "version": meta["version"]})
            return {
                "success": True,
                "up_to_date": False,
                "version": meta["version"],
                "active": "managed",
            }
        except Exception as exc:  # noqa: BLE001 - 所有失败都变成界面能显示的一句话
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            log.info("yt-dlp update failed: %s", exc)
            report({"status": "failed", "error": str(exc)})
            return {"success": False, "error": f"更新 yt-dlp 失败：{exc}"}
