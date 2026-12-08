"""Opt-in bounded previews and scalar-indexed local body reads; no retained text."""
from __future__ import annotations

import hashlib
from typing import Any

PREVIEW_CHARACTERS = 1024
BODY_CHUNK_CHARACTERS = 8192
BODY_FIELDS = ("content", "transcript")


class MessageBodyError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def body_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def bounded_preview(message: dict[str, Any]) -> dict[str, Any]:
    """Preserve metadata and mark every shortened field explicitly.

    Called only where the host can bind a physical rowToken. Search predicates
    and exports always use the full original text, before this wire projection.
    """
    result = dict(message)
    for field in BODY_FIELDS:
        text = result.get(field)
        if isinstance(text, str) and len(text) > PREVIEW_CHARACTERS:
            result[field] = text[:PREVIEW_CHARACTERS]
            result[field + "Length"] = len(text)
            result[field + "Hash"] = body_hash(text)
    return result


def validate_body_slice(field: str, expected_hash: str, offset: int, limit: int) -> None:
    if (field not in BODY_FIELDS or not isinstance(expected_hash, str)
            or len(expected_hash) != 64 or any(c not in "0123456789abcdef" for c in expected_hash)
            or type(offset) is not int or offset < 0
            or type(limit) is not int or not 1 <= limit <= BODY_CHUNK_CHARACTERS):
        raise MessageBodyError("INVALID_ARGUMENT", "正文分段的字段、摘要或位置无效。")


def body_chunk(message: dict[str, Any], field: str, expected_hash: str,
               offset: int, limit: int) -> dict[str, Any]:
    validate_body_slice(field, expected_hash, offset, limit)
    text = message.get(field) or ""
    if not isinstance(text, str) or body_hash(text) != expected_hash:
        raise MessageBodyError("MESSAGE_BODY_CHANGED", "正文或转写已变化，请刷新消息列表后重新打开。")
    if offset >= len(text) and (offset != 0 or text):
        raise MessageBodyError("INVALID_ARGUMENT", "正文分段位置超出范围。")
    end = min(len(text), offset + limit)
    return {"field": field, "offset": offset, "totalCharacters": len(text),
            "text": text[offset:end], "bodyHash": expected_hash,
            "nextOffset": end if end < len(text) else None}
