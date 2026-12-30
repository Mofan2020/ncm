"""Import a downloaded track into the macOS Music library.

Only macOS has the Music app.  On other platforms :func:`available` is false
and the bridge reports a normal error instead of a crash.  Apple Lossless
conversion uses the built-in ``afconvert`` so a lossless FLAC download can be
added to a library that expects Apple's own containers; the original FLAC is
left untouched in the download folder.

The ``osascript`` call is the only external side effect; it is isolated here
so the bridge and the tests can replace it.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

__all__ = ["available", "AppleMusicImporter"]

_OSASCRIPT = "/usr/bin/osascript"
_AFCONVERT = "/usr/bin/afconvert"

_ADD_SCRIPT = """
on run argv
    set filePath to item 1 of argv
    tell application "Music"
        set addedItems to (add (POSIX file filePath) to library playlist 1)
        return count of addedItems
    end tell
end run
"""


def available() -> bool:
    """Whether this machine can add a file to an Apple Music library."""
    return platform.system() == "Darwin" and bool(shutil.which("osascript") or Path(_OSASCRIPT).exists())


def _run(command: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """Small seam the tests replace instead of launching Music."""
    return subprocess.run(
        command, capture_output=True, text=True, timeout=timeout, check=False,
        encoding="utf-8", errors="replace",
    )


class AppleMusicImporter:
    """Import one audio file into ``Music.app``'s library."""

    def __init__(self, *, convert_flac: bool = True) -> None:
        self.convert_flac = bool(convert_flac)

    def import_file(self, path: str | Path, metadata: dict[str, Any] | None = None,
                    *, cover: tuple[bytes, str] | None = None) -> dict[str, Any]:
        target = Path(path)
        if not available():
            return {
                "success": False,
                "error_key": "apple_music.error_unsupported",
                "error": "Apple Music is only available on macOS",
            }
        if not target.is_file() or target.stat().st_size <= 0:
            return {
                "success": False,
                "error_key": "apple_music.error_missing_file",
                "error": "the downloaded file does not exist",
            }

        work_path = target
        temp_path: Path | None = None
        converted = False
        try:
            if self.convert_flac and target.suffix.lower() == ".flac":
                meta, cover_data = self._source_metadata(target, metadata, cover)
                converted_path = self._convert_flac(target)
                if isinstance(converted_path, dict):
                    return converted_path
                temp_path = converted_path
                try:
                    from src.core.tagwriter import write_metadata

                    write_metadata(temp_path, meta, cover=cover_data)
                except Exception:
                    # A missing tag on the converted copy must not lose the
                    # conversion; the import can still succeed.
                    pass
                work_path = temp_path
                converted = True

            result = self._add_to_library(work_path)
            if result.get("success"):
                result["path"] = str(target)
                result["imported_path"] = str(work_path)
                result["converted"] = converted
            return result
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink()
                except OSError:
                    pass

    @staticmethod
    def _source_metadata(target: Path, metadata: dict[str, Any] | None,
                         cover: tuple[bytes, str] | None) -> tuple[dict[str, Any], tuple[bytes, str] | None]:
        meta = dict(metadata or {})
        cover_data = cover
        try:
            from src.core.localmusic import read_metadata

            read = read_metadata(target, lyrics=True, cover=True)
            for key in ("title", "artist", "album", "lyrics"):
                if not meta.get(key) and read.get(key):
                    meta[key] = read[key]
            if cover_data is None and read.get("cover"):
                cover_data = (bytes(read["cover"]), str(read.get("cover_mime") or "image/jpeg"))
        except Exception:
            pass
        return meta, cover_data

    @staticmethod
    def _convert_flac(target: Path) -> Path | dict[str, Any]:
        afconvert = shutil.which("afconvert") or (_AFCONVERT if Path(_AFCONVERT).exists() else "")
        if not afconvert:
            return {
                "success": False,
                "error_key": "apple_music.error_convert",
                "error": "afconvert is not available",
            }
        fd, temp_name = tempfile.mkstemp(prefix="skycmedia-import-", suffix=".m4a")
        os.close(fd)
        temp_path = Path(temp_name)
        temp_path.unlink(missing_ok=True)
        try:
            proc = _run([afconvert, "-f", "m4af", "-d", "alac", str(target), str(temp_path)], timeout=300)
        except subprocess.TimeoutExpired:
            temp_path.unlink(missing_ok=True)
            return {
                "success": False,
                "error_key": "apple_music.error_import_failed",
                "error": "timeout converting FLAC to Apple Lossless",
            }
        if proc.returncode != 0 or not temp_path.is_file() or temp_path.stat().st_size <= 0:
            temp_path.unlink(missing_ok=True)
            detail = (proc.stderr or proc.stdout or "").strip()
            return {
                "success": False,
                "error_key": "apple_music.error_convert",
                "error": f"afconvert failed: {detail}" if detail else "afconvert failed",
            }
        return temp_path

    @staticmethod
    def _add_to_library(path: Path) -> dict[str, Any]:
        osascript = shutil.which("osascript") or _OSASCRIPT
        try:
            proc = _run([osascript, "-e", _ADD_SCRIPT, str(path)], timeout=180)
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "error_key": "apple_music.error_timeout",
                "error": "Music did not answer in time",
            }
        except OSError as exc:
            return {
                "success": False,
                "error_key": "apple_music.error_import_failed",
                "error": str(exc),
            }
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            key = "apple_music.error_permission" if ("-1743" in detail or "Not authorized" in detail
                                                       or "not allowed" in detail.lower()) else "apple_music.error_import_failed"
            return {"success": False, "error_key": key, "error": detail or "Music rejected the file"}
        added = 0
        try:
            added = int((proc.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            added = 1
        return {"success": True, "added": added}
