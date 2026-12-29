"""Atomic, idempotent merging into an explicitly selected app-owned JSON archive."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from datetime import datetime, timezone

MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_ARCHIVE_MESSAGES = 200_000


class ArchiveError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def merge_archive(output: Path, namespace: str, conversation: dict, entries, *, validate=lambda: None):
    # Import only the file-lock helpers, not any source/crypto implementation.
    from wechat_context_exporter.voice import _lock_cache, _unlock_cache
    output = Path(output)
    if not output.is_absolute() or output.suffix.lower() != ".json" or output.is_symlink():
        raise ArchiveError("INVALID_ARGUMENT", "请选择普通本地 JSON 归档文件。")
    binding = _digest([namespace, conversation["id"]])
    temporary = None
    try:
        with output.with_suffix(output.suffix + ".lock").open("a+b") as lease:
            try:
                _lock_cache(lease)
            except OSError:
                raise ArchiveError("ARCHIVE_BUSY", "该归档正由另一进程更新，请稍后重试。") from None
            try:
                records = {}
                if output.exists():
                    if output.stat().st_size > MAX_ARCHIVE_BYTES:
                        raise ArchiveError("ARCHIVE_LIMIT", "归档超过 64 MiB，请选择另一个归档文件。")
                    data = json.loads(output.read_text(encoding="utf-8"))
                    if not isinstance(data, dict):
                        raise ArchiveError("ARCHIVE_MISMATCH", "所选文件不是本应用的增量归档。")
                    marker = data.get("incrementalArchive", {})
                    if (not isinstance(marker, dict) or not isinstance(data.get("conversations"), list)
                            or marker.get("schemaVersion") != 1 or marker.get("binding") != binding
                            or data.get("version") != 2 or len(data.get("conversations", [])) != 1
                            or marker.get("digest") != _digest(data["conversations"])):
                        raise ArchiveError("ARCHIVE_MISMATCH", "所选文件不是此来源和会话的完整增量归档，或已被外部修改。")
                    existing = data["conversations"][0]
                    if not isinstance(existing, dict) or existing.get("id") != conversation["id"] or not isinstance(existing.get("messages"), list):
                        raise ArchiveError("ARCHIVE_MISMATCH", "归档会话不一致。")
                    for item in existing["messages"]:
                        if not isinstance(item, dict):
                            raise ArchiveError("ARCHIVE_MISMATCH", "归档消息结构无效。")
                        key = item["archive_id"]
                        if key in records:
                            raise ArchiveError("ARCHIVE_MISMATCH", "归档包含重复物理身份。")
                        records[key] = item
                added = updated = unchanged = 0
                seen = set()
                for key, message in entries:
                    if (not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key)
                            or key in seen):
                        raise ArchiveError("ARCHIVE_IDENTITY_INVALID", "范围中存在重复或不完整的消息物理身份，归档未更新。")
                    seen.add(key)
                    # Projection content is already path-free. Never recover or copy media.
                    item = {"archive_id": key, "id": message["id"], "sender": message["sender"],
                            "timestamp": message["timestamp"], "type": message["kind"],
                            "content": message["content"], "is_outgoing": message.get("isOutgoing", False)}
                    for wire, archive in (("transcript", "transcript"), ("durationMs", "duration_ms"), ("replyTo", "reply_to")):
                        if message.get(wire) is not None:
                            item[archive] = message[wire]
                    previous = records.get(key)
                    if previous is None:
                        added += 1
                    elif previous != item:
                        updated += 1
                    else:
                        unchanged += 1
                    records[key] = item
                    if len(records) > MAX_ARCHIVE_MESSAGES:
                        raise ArchiveError("ARCHIVE_LIMIT", "归档超过 200000 条，请缩小范围或选择另一个文件。")
                messages = sorted(records.values(), key=lambda item: (datetime.fromisoformat(item["timestamp"]), item["archive_id"]))
                conversations = [{"id": conversation["id"], "name": conversation["title"],
                                  "kind": conversation["kind"], "messages": messages}]
                result = {"version": 2, "conversations": conversations,
                          "incrementalArchive": {"schemaVersion": 1, "binding": binding,
                                                 "digest": _digest(conversations),
                                                 "updatedAt": datetime.now(timezone.utc).isoformat()}}
                encoded = json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_ARCHIVE_BYTES:
                    raise ArchiveError("ARCHIVE_LIMIT", "归档超过 64 MiB，请选择另一个归档文件。")
                validate()
                with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".tmp", delete=False) as stream:
                    temporary = Path(stream.name)
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, output)
                return {"path": str(output), "added": added, "updated": updated,
                        "unchanged": unchanged, "total": len(messages), "bytes": len(encoded)}
            finally:
                _unlock_cache(lease)
    except ArchiveError:
        raise
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        raise ArchiveError("ARCHIVE_FAILED", "增量归档失败，原归档未被替换。请检查文件、磁盘及目录权限。") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
