# Vendored from wechat-ai-memory (MIT), commit 14d94db8b1affa12a2d7d88f0f830c1e0b8d752a.
# Copyright (c) 2026 WeChat AI Memory contributors. See LICENSES/wechat-ai-memory-LICENSE.txt.
from __future__ import annotations

import collections
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from Crypto.Cipher import AES

from .base import SourceError, newest_files, safe_is_file


V2_MAGIC = b"\x07\x08V2\x08\x07"
WXGF_MAGIC = b"wxgf"


def derive_image_xor_key(attachment_dir: Path, sample_limit: int = 32) -> int | None:
    candidates = newest_files(attachment_dir, "*_t.dat")
    votes: collections.Counter[int] = collections.Counter()
    for path in candidates[:sample_limit]:
        try:
            with path.open("rb") as stream:
                if stream.read(6) != V2_MAGIC:
                    continue
                stream.seek(-2, 2)
                tail = stream.read(2)
        except OSError:
            continue
        if len(tail) != 2:
            continue
        first = tail[0] ^ 0xFF
        second = tail[1] ^ 0xD9
        if first == second:
            votes[first] += 1
    return votes.most_common(1)[0][0] if votes else None


def decrypt_v2_image(source: Path, aes_key: bytes, xor_key: int) -> bytes:
    if len(aes_key) != 16:
        raise SourceError("The WeChat image AES key must be 16 bytes")
    data = source.read_bytes()
    if len(data) < 31 or data[:6] != V2_MAGIC:
        raise SourceError(f"Unsupported WeChat image format: {source.name}")
    aes_size, xor_size = struct.unpack("<II", data[6:14])
    # WeChat applies PKCS#7 to this segment, so an already aligned plaintext
    # still receives a complete 16-byte padding block.
    encrypted_size = aes_size + (16 - (aes_size % 16))
    aes_start = 15
    aes_end = aes_start + encrypted_size
    xor_start = len(data) - xor_size
    if aes_end > xor_start or xor_start < aes_start:
        raise SourceError(f"Invalid WeChat image layout: {source.name}")
    decrypted_padded = AES.new(aes_key, AES.MODE_ECB).decrypt(data[aes_start:aes_end])
    padding = decrypted_padded[-1] if decrypted_padded else 0
    if not 1 <= padding <= 16 or decrypted_padded[-padding:] != bytes([padding]) * padding:
        raise SourceError(f"Invalid WeChat image padding: {source.name}")
    decrypted_head = decrypted_padded[:-padding]
    if len(decrypted_head) != aes_size:
        raise SourceError(f"Invalid WeChat image AES length: {source.name}")
    middle = data[aes_end:xor_start]
    tail = bytes(byte ^ xor_key for byte in data[xor_start:])
    return decrypted_head + middle + tail


def image_extension(data: bytes) -> str | None:
    signatures = (
        (b"\xff\xd8\xff", ".jpg"),
        (b"\x89PNG\r\n\x1a\n", ".png"),
        (b"GIF87a", ".gif"),
        (b"GIF89a", ".gif"),
        (b"RIFF", ".webp"),
    )
    for signature, extension in signatures:
        if data.startswith(signature):
            return extension
    return None


def decode_wxgf_image(data: bytes, ffmpeg_path: str | Path | None = None) -> bytes:
    """Decode the largest HEVC image partition from WeChat's WXGF container."""
    if not data.startswith(WXGF_MAGIC):
        raise SourceError("Invalid WeChat WXGF image")
    partitions = _wxgf_partitions(data)
    if not partitions:
        raise SourceError("No HEVC image partition was found in the WeChat WXGF file")
    offset, size = max(partitions, key=lambda item: item[1])
    ffmpeg = _require_ffmpeg_file(ffmpeg_path, "The explicit FFmpeg path") if ffmpeg_path is not None else _find_ffmpeg()
    if not ffmpeg:
        raise SourceError("WXGF original images require the bundled FFmpeg decoder")
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "hevc",
        "-i",
        "pipe:0",
        "-frames:v",
        "1",
        "-c:v",
        "png",
        "-f",
        "image2pipe",
        "pipe:1",
    ]
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        result = subprocess.run(
            command,
            input=data[offset : offset + size],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
            creationflags=creation_flags,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceError("Failed to start the WXGF image decoder") from exc
    if result.returncode or not result.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise SourceError(f"Failed to decode the WeChat WXGF image: {detail or 'empty FFmpeg output'}")
    return result.stdout


def _wxgf_partitions(data: bytes) -> list[tuple[int, int]]:
    if len(data) < 15 or not data.startswith(WXGF_MAGIC):
        return []
    header_length = data[4]
    if header_length >= len(data):
        return []
    for marker in (b"\x00\x00\x00\x01", b"\x00\x00\x01"):
        partitions: list[tuple[int, int]] = []
        cursor = header_length
        while cursor < len(data):
            offset = data.find(marker, cursor)
            if offset < 0:
                break
            if offset >= 4:
                size = int.from_bytes(data[offset - 4 : offset], "big")
                if size > 0 and offset + size <= len(data):
                    partitions.append((offset, size))
                    cursor = offset + size
                    continue
            cursor = offset + 1
        if partitions:
            return partitions
    return []


def _require_ffmpeg_file(path: str | Path, source: str) -> str:
    candidate = Path(path)
    if not safe_is_file(candidate):
        raise SourceError(f"{source} must point to an existing FFmpeg file")
    return str(candidate)


def _is_within(path: Path, directory: Path) -> bool:
    try:
        path.resolve().relative_to(directory)
        return True
    except ValueError:
        return False
    except OSError:
        # Fail closed when a candidate cannot be resolved safely.
        return True


def _find_ffmpeg() -> str | None:
    configured = os.environ.get("FFMPEG_PATH")
    if configured:
        return _require_ffmpeg_file(configured, "FFMPEG_PATH")

    if getattr(sys, "frozen", False):
        # In a frozen worker, trust only the sibling worker payload—not CWD or
        # a globally installed executable which might differ across machines.
        worker_dir = Path(sys.executable).resolve().parent
        bundled = worker_dir / "ffmpeg" / "ffmpeg.exe"
        return str(bundled) if safe_is_file(bundled) else None

    # Source/dev fallback is deliberately PATH-only and excludes the current
    # directory (including relative PATH entries that resolve beneath it).
    try:
        cwd = Path.cwd().resolve()
        search_entries = []
        for entry in os.get_exec_path():
            if not entry:
                continue
            directory = Path(entry)
            if not _is_within(directory, cwd):
                search_entries.append(entry)
        found = shutil.which("ffmpeg", path=os.pathsep.join(search_entries))
        if found and safe_is_file(Path(found)) and not _is_within(Path(found), cwd):
            return found
    except OSError:
        return None
    return None


class DecryptedImageCache:
    def __init__(
        self,
        attachment_dir: Path,
        aes_key: bytes | None,
        temp_root: Path | None = None,
    ) -> None:
        self.attachment_dir = attachment_dir
        self.aes_key = aes_key
        self.xor_key = derive_image_xor_key(attachment_dir)
        if temp_root is not None:
            temp_root.mkdir(parents=True, exist_ok=True)
        self._temp = tempfile.TemporaryDirectory(prefix="wce-images-", dir=temp_root)
        self._root = Path(self._temp.name)
        self._index: dict[str, list[Path]] | None = None
        self._index_built_at = 0.0
        self._cache: dict[Path, Path] = {}

    def resolve(self, identifiers: list[str]) -> Path | None:
        if self.aes_key is None or self.xor_key is None:
            return None
        if self._index is None:
            self._rebuild_index()
        result = self._resolve_from_index(identifiers)
        if result is not None:
            return result
        # Messages continue to arrive while a session is connected.  Rebuild
        # the index periodically so an image whose file lands after the first
        # query is not a permanent placeholder, without walking the whole
        # attachment tree on every miss.
        if time.monotonic() - self._index_built_at >= 30.0:
            self._rebuild_index()
            return self._resolve_from_index(identifiers)
        return None

    def _resolve_from_index(self, identifiers: list[str]) -> Path | None:
        index = self._index or {}
        for identifier in identifiers:
            paths = index.get(identifier.casefold(), [])
            for source in sorted(paths, key=_image_variant_rank):
                result = self._decrypt(source)
                if result is not None:
                    return result
        return None

    def _rebuild_index(self) -> None:
        self._index = self._build_index()
        self._index_built_at = time.monotonic()

    def close(self) -> None:
        self._cache.clear()
        self._index = None
        self._index_built_at = 0.0
        self._temp.cleanup()

    def _build_index(self) -> dict[str, list[Path]]:
        index: dict[str, list[Path]] = {}
        for path in self.attachment_dir.rglob("*.dat"):
            stem = path.stem
            if stem.endswith(("_t", "_h")):
                stem = stem[:-2]
            index.setdefault(stem.casefold(), []).append(path)
        return index

    def _decrypt(self, source: Path) -> Path | None:
        cached = self._cache.get(source)
        if cached and safe_is_file(cached):
            return cached
        try:
            data = decrypt_v2_image(source, self.aes_key or b"", self.xor_key or 0)
            if data.startswith(WXGF_MAGIC):
                data = decode_wxgf_image(data)
        except (OSError, SourceError, ValueError):
            return None
        extension = image_extension(data)
        if extension is None:
            return None
        destination = self._root / f"{source.stem}{extension}"
        destination.write_bytes(data)
        self._cache[source] = destination
        return destination


def _image_variant_rank(path: Path) -> tuple[int, int]:
    if path.stem.endswith("_t"):
        variant = 2
    elif path.stem.endswith("_h"):
        variant = 1
    else:
        variant = 0
    try:
        size = -path.stat().st_size
    except OSError:
        size = 0
    return variant, size
