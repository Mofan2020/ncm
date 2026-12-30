"""Dependency-free metadata writer for downloaded audio files.

The project ships MIT and cannot depend on mutagen (GPL), so the tag writers
live here next to the hand-written readers in :mod:`src.core.localmusic`.
Supported containers:

* MP3  -- ID3v2.3 tag in front of the MPEG frames
* FLAC -- VORBIS_COMMENT + PICTURE metadata blocks before the audio frames
* M4A/MP4 -- iTunes-style ``moov/udta/meta/ilst`` atoms

Every writer replaces the file atomically (temp file + ``os.replace``) and
leaves the audio payload byte-for-byte untouched.  Unknown containers raise
:class:`UnsupportedFormat`; the downloader treats that as "metadata skipped"
and keeps the audio file.
"""
from __future__ import annotations

import html
import os
import re
import shutil
import struct
import tempfile
from pathlib import Path
from typing import Any

__all__ = ["TagWriteError", "UnsupportedFormat", "write_metadata"]


class TagWriteError(Exception):
    """A container we know, but could not rewrite."""


class UnsupportedFormat(TagWriteError):
    """The file is not a container this writer can tag."""


# --------------------------------------------------------------- normalising
def _text(meta: dict[str, Any], key: str) -> str:
    value = meta.get(key)
    return html.unescape(str(value).strip()) if value is not None else ""


def _positive_int(value: Any) -> int:
    match = re.match(r"\s*(\d+)", str(value if value is not None else ""))
    if not match:
        return 0
    number = int(match.group(1))
    return number if number > 0 else 0


def _date_text(value: Any) -> str:
    match = re.match(r"\s*(\d{4})(?:[-/.](\d{1,2}))?(?:[-/.](\d{1,2}))?", str(value or ""))
    if not match:
        return ""
    parts = [match.group(1)]
    if match.group(2):
        parts.append(match.group(2).zfill(2))
    if match.group(3):
        parts.append(match.group(3).zfill(2))
    return "-".join(parts)


def _sniff_image(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _atomic_replace(path: Path, writer) -> None:
    """Create a temp file next to ``path`` and swap it into place."""
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as out:
            writer(out)
        try:
            shutil.copymode(path, temp_path)
        except OSError:
            pass
        os.replace(temp_path, path)
    except BaseException:
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise


def _copy_tail(src_path: Path, offset: int, out) -> None:
    with open(src_path, "rb") as src:
        src.seek(offset)
        shutil.copyfileobj(src, out, 1024 * 1024)


# --------------------------------------------------------------------- MP3/ID3
def _synchsafe(size: int) -> bytes:
    return bytes([(size >> 21) & 0x7F, (size >> 14) & 0x7F, (size >> 7) & 0x7F, size & 0x7F])


def _id3_frame(frame_id: bytes, body: bytes) -> bytes:
    return frame_id + len(body).to_bytes(4, "big") + b"\x00\x00" + body


def _id3_text_frame(frame_id: bytes, text: str) -> bytes:
    # ID3v2.3: UTF-16 with BOM is what every player (including Music.app) reads.
    return _id3_frame(frame_id, b"\x01" + text.encode("utf-16"))


def _old_id3_size(path: Path) -> int:
    with open(path, "rb") as handle:
        header = handle.read(10)
        if len(header) < 10 or header[:3] != b"ID3":
            return 0
        size = 0
        for byte in header[6:10]:
            size = (size << 7) | (byte & 0x7F)
        footer = 10 if (header[5] & 0x10) else 0
        return 10 + size + footer


def _write_mp3(path: Path, meta: dict[str, Any], cover: tuple[bytes, str] | None) -> dict[str, Any]:
    old_tag = _old_id3_size(path)
    with open(path, "rb") as handle:
        handle.seek(old_tag)
        probe = handle.read(4)
    if old_tag == 0:
        if len(probe) < 2 or probe[0] != 0xFF or (probe[1] & 0xE0) != 0xE0:
            raise UnsupportedFormat("not an MPEG audio file")

    frames: list[bytes] = []
    title = _text(meta, "title")
    artist = _text(meta, "artist")
    album = _text(meta, "album")
    album_artist = _text(meta, "album_artist")
    genre = _text(meta, "genre")
    lyrics = _text(meta, "lyrics")
    comment = _text(meta, "comment")
    date = _date_text(meta.get("date"))
    track = _positive_int(meta.get("track"))
    track_total = _positive_int(meta.get("track_total"))
    disc = _positive_int(meta.get("disc"))
    disc_total = _positive_int(meta.get("disc_total"))

    if title:
        frames.append(_id3_text_frame(b"TIT2", title))
    if artist:
        frames.append(_id3_text_frame(b"TPE1", artist))
    if album:
        frames.append(_id3_text_frame(b"TALB", album))
    if album_artist:
        frames.append(_id3_text_frame(b"TPE2", album_artist))
    if genre:
        frames.append(_id3_text_frame(b"TCON", genre))
    if date:
        frames.append(_id3_text_frame(b"TYER", date[:4]))
        if len(date) == 10:
            frames.append(_id3_text_frame(b"TDAT", date[8:10] + date[5:7]))
    if track:
        frames.append(_id3_text_frame(b"TRCK", f"{track}/{track_total}" if track_total else str(track)))
    if disc:
        frames.append(_id3_text_frame(b"TPOS", f"{disc}/{disc_total}" if disc_total else str(disc)))
    if comment:
        # COMM: encoding + language + short description terminator + text.
        frames.append(_id3_frame(b"COMM", b"\x01" + b"eng" + b"\x00\x00" + comment.encode("utf-16")))
    if lyrics:
        frames.append(_id3_frame(b"USLT", b"\x01" + b"eng" + b"\x00\x00" + lyrics.encode("utf-16")))
    if cover:
        image, mime = cover
        if image:
            mime_text = (mime or _sniff_image(image)).encode("latin-1", "replace")
            frames.append(_id3_frame(
                b"APIC",
                b"\x01" + mime_text + b"\x00" + b"\x03" + b"\x00\x00" + image,
            ))

    payload = b"".join(frames)
    tag = b"ID3\x03\x00\x00" + _synchsafe(len(payload)) + payload
    if len(tag) > 16 * 1024 * 1024:
        raise TagWriteError("ID3 tag is too large")

    def write(out) -> None:
        out.write(tag)
        _copy_tail(path, old_tag, out)

    _atomic_replace(path, write)
    return {"format": "mp3"}


# ------------------------------------------------------------------------- FLAC
def _le32(value: int) -> bytes:
    return struct.pack("<I", value)


def _vorbis_comment(comments: list[tuple[str, str]]) -> bytes:
    vendor = b"SkycMedia"
    out = bytearray(_le32(len(vendor)) + vendor + _le32(len(comments)))
    for key, value in comments:
        item = f"{key}={value}".encode()
        out += _le32(len(item)) + item
    return bytes(out)


def _flac_picture_block(image: bytes, mime: str) -> bytes:
    mime_bytes = (mime or _sniff_image(image)).encode("latin-1", "replace")
    return (
        struct.pack(">I", 3)
        + struct.pack(">I", len(mime_bytes)) + mime_bytes
        + struct.pack(">I", 0)
        + struct.pack(">IIII", 0, 0, 0, 0)
        + struct.pack(">I", len(image)) + image
    )


def _write_flac(path: Path, meta: dict[str, Any], cover: tuple[bytes, str] | None) -> dict[str, Any]:
    blocks: list[tuple[int, bytes]] = []
    audio_offset = 0
    with open(path, "rb") as handle:
        if handle.read(4) != b"fLaC":
            raise UnsupportedFormat("not a FLAC stream")
        while True:
            header = handle.read(4)
            if len(header) < 4:
                raise TagWriteError("truncated FLAC metadata")
            last = bool(header[0] & 0x80)
            block_type = header[0] & 0x7F
            size = int.from_bytes(header[1:4], "big")
            if size > 64 * 1024 * 1024:
                raise TagWriteError("FLAC metadata block is too large")
            data = handle.read(size)
            if len(data) != size:
                raise TagWriteError("truncated FLAC metadata")
            blocks.append((block_type, data))
            if last:
                audio_offset = handle.tell()
                break

    if not blocks or blocks[0][0] != 0:
        raise TagWriteError("FLAC is missing STREAMINFO")
    streaminfo = blocks[0][1]

    comments: list[tuple[str, str]] = []
    for key, field in (
        ("TITLE", "title"), ("ARTIST", "artist"), ("ALBUM", "album"),
        ("ALBUMARTIST", "album_artist"), ("GENRE", "genre"),
        ("DATE", "date"), ("COMMENT", "comment"), ("LYRICS", "lyrics"),
    ):
        value = _text(meta, field)
        if field == "date":
            value = _date_text(value)
        if value:
            comments.append((key, value))
    track = _positive_int(meta.get("track"))
    track_total = _positive_int(meta.get("track_total"))
    if track:
        comments.append(("TRACKNUMBER", str(track)))
    if track_total:
        comments.append(("TRACKTOTAL", str(track_total)))
    disc = _positive_int(meta.get("disc"))
    if disc:
        comments.append(("DISCNUMBER", str(disc)))

    kept: list[tuple[int, bytes]] = [blocks[0]]
    for block_type, data in blocks[1:]:
        if block_type in (4, 6):          # replaced below
            continue
        if block_type == 127:             # invalid per spec
            continue
        kept.append((block_type, data))
    kept.append((4, _vorbis_comment(comments)))
    if cover and cover[0]:
        kept.append((6, _flac_picture_block(cover[0], cover[1])))

    def write(out) -> None:
        out.write(b"fLaC")
        for index, (block_type, data) in enumerate(kept):
            last = index == len(kept) - 1
            out.write(bytes([(0x80 if last else 0) | block_type]))
            out.write(len(data).to_bytes(3, "big"))
            out.write(data)
        _copy_tail(path, audio_offset, out)

    if streaminfo:
        _atomic_replace(path, write)
    return {"format": "flac"}


# --------------------------------------------------------------------- MP4/M4A
def _atom(atom_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload) + 8) + atom_type + payload


def _atoms(buf: bytes, start: int, end: int):
    offset = start
    while offset + 8 <= end:
        size = int.from_bytes(buf[offset:offset + 4], "big")
        atom_type = buf[offset + 4:offset + 8]
        header_size = 8
        if size == 1:
            if offset + 16 > end:
                raise TagWriteError("truncated MP4 atom")
            size = int.from_bytes(buf[offset + 8:offset + 16], "big")
            header_size = 16
        elif size == 0:
            size = end - offset
        if size < header_size or offset + size > end:
            raise TagWriteError(f"invalid MP4 atom {atom_type!r}")
        yield atom_type, offset, header_size, size
        offset += size


def _mp4_data_atom(data_type: int, payload: bytes) -> bytes:
    return _atom(b"data", struct.pack(">I", data_type) + b"\x00\x00\x00\x00" + payload)


def _mp4_text_item(tag: bytes, value: str) -> bytes:
    return _atom(tag, _mp4_data_atom(1, value.encode("utf-8")))


def _mp4_int_item(tag: bytes, number: int, total: int = 0) -> bytes:
    payload = struct.pack(">HHHH", 0, max(0, number), max(0, total), 0)
    return _atom(tag, _mp4_data_atom(0, payload))


def _mp4_upsert(buf: bytes, start: int, end: int, delta: int, threshold: int) -> bytes:
    """Adjacent chunk offsets in ``stco`` / ``co64`` when ``moov`` grows."""
    out = bytearray()
    containers = {b"trak", b"mdia", b"minf", b"stbl", b"edts", b"dinf", b"mvex"}
    for atom_type, offset, header_size, size in _atoms(buf, start, end):
        payload_start = offset + header_size
        payload_end = offset + size
        if atom_type in containers:
            inner = _mp4_upsert(buf, payload_start, payload_end, delta, threshold)
            out += _atom(atom_type, inner)
        elif atom_type in (b"stco", b"co64") and delta and threshold:
            payload = bytearray(buf[payload_start:payload_end])
            if len(payload) >= 8:
                count = int.from_bytes(payload[4:8], "big")
                entry_size = 4 if atom_type == b"stco" else 8
                limit = min(count, (len(payload) - 8) // entry_size)
                for index in range(limit):
                    pos = 8 + index * entry_size
                    value = int.from_bytes(payload[pos:pos + entry_size], "big")
                    if value >= threshold:
                        payload[pos:pos + entry_size] = (value + delta).to_bytes(entry_size, "big")
            out += _atom(atom_type, bytes(payload))
        else:
            out += buf[offset:offset + size]
    return bytes(out)


def _mp4_meta(meta: dict[str, Any], cover: tuple[bytes, str] | None) -> bytes:
    items: list[bytes] = []
    for tag, field in ((b"\xa9nam", "title"), (b"\xa9ART", "artist"),
                       (b"aART", "album_artist"), (b"\xa9alb", "album"),
                       (b"\xa9day", "date"), (b"\xa9gen", "genre"), (b"\xa9cmt", "comment"),
                       (b"\xa9lyr", "lyrics")):
        value = _text(meta, field)
        if field == "date":
            value = _date_text(value)
        if value:
            items.append(_mp4_text_item(tag, value))
    track = _positive_int(meta.get("track"))
    if track:
        items.append(_mp4_int_item(b"trkn", track, _positive_int(meta.get("track_total"))))
    disc = _positive_int(meta.get("disc"))
    if disc:
        items.append(_mp4_int_item(b"disk", disc, _positive_int(meta.get("disc_total"))))
    if cover and cover[0]:
        image, mime = cover
        kind = 14 if (mime or "").lower() in ("image/png", "png") or image.startswith(b"\x89PNG") else 13
        items.append(_atom(b"covr", _mp4_data_atom(kind, image)))

    ilst = _atom(b"ilst", b"".join(items))
    hdlr_payload = (
        b"\x00\x00\x00\x00" + b"\x00\x00\x00\x00" + b"mdir" + b"appl"
        + b"\x00" * 8 + b"\x00"
    )
    hdlr = _atom(b"hdlr", hdlr_payload)
    return _atom(b"meta", b"\x00\x00\x00\x00" + hdlr + ilst)


def _write_mp4(path: Path, meta: dict[str, Any], cover: tuple[bytes, str] | None) -> dict[str, Any]:
    file_size = path.stat().st_size
    with open(path, "rb") as handle:
        top: list[tuple[bytes, int, int, int]] = []
        offset = 0
        while offset + 8 <= file_size:
            handle.seek(offset)
            header = handle.read(8)
            if len(header) < 8:
                raise TagWriteError("truncated MP4 file")
            size = int.from_bytes(header[:4], "big")
            atom_type = header[4:8]
            header_size = 8
            if size == 1:
                extended = handle.read(8)
                if len(extended) < 8:
                    raise TagWriteError("truncated MP4 atom")
                size = int.from_bytes(extended, "big")
                header_size = 16
            elif size == 0:
                size = file_size - offset
            if size < header_size or offset + size > file_size:
                raise TagWriteError("invalid MP4 top-level atom")
            top.append((atom_type, offset, header_size, size))
            offset += size
        moov = next((atom for atom in top if atom[0] == b"moov"), None)
        if moov is None:
            raise UnsupportedFormat("not an MP4 container (no moov)")
        if not any(atom[0] == b"ftyp" for atom in top):
            raise UnsupportedFormat("not an MP4 container (no ftyp)")
        _, moov_offset, moov_header, moov_size = moov
        handle.seek(moov_offset)
        moov_raw = handle.read(moov_size)

        moov_payload_start = moov_header
        moov_payload_end = len(moov_raw)
        children: list[tuple[bytes, bytes]] = []
        for child_type, child_offset, _child_header, child_size in _atoms(
                moov_raw, moov_payload_start, moov_payload_end):
            raw = moov_raw[child_offset:child_offset + child_size]
            children.append((child_type, raw))

        new_meta = _mp4_meta(meta, cover)
        new_udta = None
        rebuilt: list[bytes] = []
        for child_type, raw in children:
            if child_type != b"udta":
                rebuilt.append(raw)
                continue
            udta_payload = _atoms(raw, 8, len(raw))
            kept = bytearray()
            for sub_type, sub_offset, _sub_header, sub_size in udta_payload:
                if sub_type == b"meta":
                    continue
                kept += raw[sub_offset:sub_offset + sub_size]
            new_udta = _atom(b"udta", bytes(kept) + new_meta)
            rebuilt.append(new_udta)
        if new_udta is None:
            rebuilt.append(_atom(b"udta", new_meta))
        new_moov_payload = b"".join(rebuilt)
        new_moov = _atom(b"moov", new_moov_payload)
        delta = len(new_moov) - moov_size
        old_moov_end = moov_offset + moov_size
        has_mdat_after = any(atom[0] == b"mdat" and atom[1] >= old_moov_end for atom in top)
        if delta and has_mdat_after:
            prefix_header = new_moov[:8]
            inner = _mp4_upsert(new_moov[8:], 0, len(new_moov) - 8, delta, old_moov_end)
            new_moov = prefix_header + inner

    def write(out) -> None:
        for atom_type, atom_offset, _atom_header, atom_size in top:
            if atom_type == b"moov":
                out.write(new_moov)
                continue
            with open(path, "rb") as source:
                source.seek(atom_offset)
                remaining = atom_size
                while remaining > 0:
                    chunk = source.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise TagWriteError("failed to copy MP4 atom")
                    out.write(chunk)
                    remaining -= len(chunk)

    _atomic_replace(path, write)
    return {"format": "m4a"}


# --------------------------------------------------------------------- public
def write_metadata(path: str | Path, metadata: dict[str, Any],
                   *, cover: tuple[bytes, str] | None = None) -> dict[str, Any]:
    """Embed ``metadata`` (and optional cover) into ``path`` in place.

    Returns ``{"format": "mp3"|"flac"|"m4a"}``.  Raises
    :class:`UnsupportedFormat` when the container is unknown and
    :class:`TagWriteError` when the file claims a supported container but is
    malformed.
    """
    target = Path(path)
    if not target.is_file():
        raise TagWriteError("audio file does not exist")
    suffix = target.suffix.lower()
    meta = dict(metadata or {})
    if suffix == ".mp3":
        return _write_mp3(target, meta, cover)
    if suffix == ".flac":
        return _write_flac(target, meta, cover)
    if suffix in (".m4a", ".m4b", ".mp4", ".alac"):
        return _write_mp4(target, meta, cover)
    raise UnsupportedFormat(f"unsupported container: {suffix or '(none)'}")
