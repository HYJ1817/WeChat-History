"""Local-only, bounded AI text snapshots. No model, media, export or network I/O.

Providers own physical traversal and verification. This module owns row tokens,
short prepare steps, immutable wire fragments, hashes, paging and lifecycle.
The ledger is a conservative retained/in-flight estimate, not an RSS limit.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field, is_dataclass, replace
from datetime import datetime, timedelta, timezone
from itertools import zip_longest
from typing import Any, Callable, Protocol

from .global_search import SearchDocument, content_fingerprint


class AiScopeError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code, self.message, self.retryable = code, message, retryable


def _budget() -> AiScopeError:
    return AiScopeError("AI_BUDGET_EXCEEDED", "AI 本地范围超过数量、正文、内存或时间预算，请缩小范围。")


def _protocol() -> AiScopeError:
    return AiScopeError("AI_SCOPE_PROTOCOL_ERROR", "AI 范围请求或续令牌无效，请重新准备。")


@dataclass(frozen=True, slots=True)
class AiLimits:
    max_candidates: int = 200_000
    max_text_bytes: int = 16 * 1024 * 1024
    ledger_bytes: int = 32 * 1024 * 1024
    max_scopes: int = 2
    response_bytes: int = 512 * 1024
    ttl_seconds: float = 2 * 60 * 60
    row_ttl_seconds: float = 2 * 60 * 60
    max_row_tokens: int = 20_000
    batch_size: int = 128
    prepare_seconds: float = 300
    fragment_json_bytes: int = 64 * 1024
    max_metadata_bytes: int = 16 * 1024
    max_evidence_refs: int = 100


@dataclass(frozen=True, slots=True)
class RowIdentity:
    conversation_id: str
    locator: Any
    fingerprint: str
    sort_key: tuple

    @classmethod
    def from_document(cls, document: SearchDocument) -> RowIdentity:
        locator = document.locator
        if is_dataclass(locator) and hasattr(locator, "projection_slot"):
            locator = replace(locator, projection_slot=None)
        return cls(document.conversation["id"], locator, document.fingerprint, document.sort_key)


@dataclass(frozen=True, slots=True)
class RowReference:
    identity: RowIdentity
    version: Any


@dataclass(frozen=True, slots=True)
class AiReadPlan:
    conversation: dict
    version: Any
    state: Any
    total: int | None


@dataclass(frozen=True, slots=True)
class AiReadBatch:
    documents: tuple[SearchDocument, ...]
    boundary: Any
    done: bool


class AiSource(Protocol):
    def prepare(self, conversation_id: str, lower: int | None, upper: int | None,
                *, selection: bool = False) -> AiReadPlan: ...
    def validate(self, plan: AiReadPlan) -> None: ...
    def version_key(self, version: Any) -> Any: ...
    def read_batch(self, plan: AiReadPlan, boundary: Any, limit: int,
                   *, check_budget: Callable[[int], None]) -> AiReadBatch: ...
    def read_identity(self, plan: AiReadPlan, identity: RowIdentity) -> SearchDocument: ...
    def context(self, plan: AiReadPlan, identity: RowIdentity, before: int, after: int) -> dict: ...


@dataclass(frozen=True, slots=True)
class _RegisteredRow:
    source: str
    source_session_id: str
    reference: RowReference
    expires: float
    estimated_bytes: int
    registry_key: str


@dataclass(slots=True)
class _Scope:
    prepare_id: str
    scope_id: str
    source: str
    source_session_id: str
    provider: AiSource
    plan: AiReadPlan
    mode: str
    start_date: str | None
    end_date: str | None
    include_transcripts: bool
    created: float
    expires: float
    created_at: datetime
    continuation: str
    selected: tuple[RowIdentity, ...] | None = None
    boundary: Any = None
    fragments: list[dict] = field(default_factory=list)
    identities: dict[str, RowIdentity] = field(default_factory=dict)
    processed: int = 0
    text_bytes: int = 0
    estimated_bytes: int = 4096
    partial: int = 0
    warnings: set[str] = field(default_factory=set)
    digest: Any = field(default_factory=hashlib.sha256)
    manifest: dict | None = None
    last_key: tuple | None = None


def _ai_timestamp(value: str) -> str:
    try:
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is None:
            raise ValueError
        return instant.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, TypeError, OverflowError):
        raise AiScopeError("AI_SCOPE_READ_FAILED", "部分消息时间无效，AI 范围未完成。") from None


def canonical_fragment(fragment: dict) -> bytes:
    """Frozen wire v1 canonical bytes; JSON escaping is deliberately irrelevant."""
    return (fragment["refId"] + "\n" + str(fragment["fragmentIndex"]) + "\n"
            + str(fragment["fragmentCount"]) + "\n" + fragment["sender"] + "\n"
            + fragment["timestamp"] + "\n" + fragment["kind"] + "\n"
            + fragment["content"] + "\n" + (fragment.get("transcript") or "")).encode("utf-8")


def json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def envelope_size(result: dict, request_id: str = "") -> int:
    return len(json_bytes({"protocolVersion": 1, "requestId": request_id,
                           "type": "response", "ok": True, "result": result})) + 1


def _estimate(value: Any) -> int:
    # Includes Python container/string overhead and private locator/version text.
    # No repr is ever logged or returned on the wire.
    return 256 + 2 * len(repr(value).encode("utf-8", errors="replace"))


def estimate_document_bytes(document: SearchDocument) -> int:
    """Decoded row plus chunk/encoding scratch, checked incrementally by readers."""
    return (3 * _estimate(document.message) + _estimate(document.locator)
            + _estimate(document.sort_key))


def _json_string_chunks(text: str, budget: int) -> list[str]:
    """Split at Unicode scalar boundaries, counting actual JSON string escapes."""
    if not text:
        return [""]
    pieces, start, size = [], 0, 0
    for index, char in enumerate(text):
        value = ord(char)
        if 0xD800 <= value <= 0xDFFF:
            raise AiScopeError("AI_SCOPE_READ_FAILED", "部分正文包含无效字符，AI 范围未完成。")
        cost = 2 if char in '\\"\b\f\n\r\t' else 6 if value < 32 else len(char.encode("utf-8"))
        if size + cost > budget and index > start:
            pieces.append(text[start:index])
            start, size = index, 0
        size += cost
    pieces.append(text[start:])
    return pieces


class AiScopeManager:
    def __init__(self, *, limits: AiLimits | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 utcnow: Callable[[], datetime] | None = None) -> None:
        self.limits = limits or AiLimits()
        self.clock = clock
        self.utcnow = utcnow or (lambda: datetime.now(timezone.utc))
        self.rows: OrderedDict[str, _RegisteredRow] = OrderedDict()
        self._row_keys: dict[str, str] = {}
        self._row_bytes = 0
        self._inflight_bytes = 0
        self.preparations: dict[str, _Scope] = {}
        self.scopes: dict[str, _Scope] = {}
        self._secret = secrets.token_bytes(32)

    @property
    def bytes_used(self) -> int:
        return self._row_bytes + self._inflight_bytes + sum(
            state.estimated_bytes for state in self.preparations.values())

    def clear(self) -> None:
        self.rows.clear()
        self._row_keys.clear()
        self._row_bytes = 0
        self.preparations.clear()
        self.scopes.clear()
        self._secret = secrets.token_bytes(32)

    def _discard(self, state: _Scope) -> None:
        self.preparations.pop(state.prepare_id, None)
        self.scopes.pop(state.scope_id, None)

    def _remove_row(self, token: str) -> None:
        row = self.rows.pop(token)
        self._row_keys.pop(row.registry_key, None)
        self._row_bytes -= row.estimated_bytes

    def purge(self) -> None:
        now = self.clock()
        for token, row in tuple(self.rows.items()):
            if now >= row.expires:
                self._remove_row(token)
        for state in tuple(self.preparations.values()):
            if now >= state.expires or (state.manifest is None and now - state.created >= self.limits.prepare_seconds):
                self._discard(state)

    def _reserve(self, extra: int, *, evict_rows: bool = False) -> None:
        if extra < 0 or extra > self.limits.ledger_bytes:
            raise _budget()
        if evict_rows:
            while self.rows and self.bytes_used + extra > self.limits.ledger_bytes:
                self._remove_row(next(iter(self.rows)))
        if extra < 0 or self.bytes_used + extra > self.limits.ledger_bytes:
            raise _budget()

    def register_row(self, source: str, source_session_id: str, reference: RowReference) -> str:
        self.purge()
        # The full precise key includes the physical shard/table/rowid (or the
        # immutable snapshot index), NOT the public message ID. Projection
        # sidecars/media caches are intentionally not part of row identity.
        # Sort the version map: normal and keyword traversals can visit shards
        # in different orders while referring to the exact same source version.
        version_key = tuple(sorted(reference.version.items())) if isinstance(reference.version, dict) else reference.version
        identity = reference.identity
        registry_key = content_fingerprint(source, source_session_id,
            identity.conversation_id, identity.sort_key, identity.fingerprint, version_key)
        previous = self._row_keys.get(registry_key)
        if previous is not None:
            self.rows.move_to_end(previous)
            return previous  # Hard TTL is NOT extended by repeated browsing.
        if self.limits.max_row_tokens < 1:
            raise _budget()
        # Account for the owned locator/version, token and both dictionary
        # entries. Copy metadata so a caller cannot mutate an issued binding.
        size = _estimate(reference) + _estimate((source, source_session_id)) + 1024
        self._reserve(size, evict_rows=True)
        while len(self.rows) >= self.limits.max_row_tokens:
            self._remove_row(next(iter(self.rows)))
        token = secrets.token_urlsafe(32)
        self.rows[token] = _RegisteredRow(source, source_session_id, copy.deepcopy(reference),
            self.clock() + self.limits.row_ttl_seconds, size, registry_key)
        self._row_keys[registry_key] = token
        self._row_bytes += size
        return token

    def resolve_row(self, token: str, source: str, source_session_id: str) -> RowReference:
        """Resolve an issued local row reference; this grants no AI scope or network consent."""
        self.purge()
        row = self.rows.get(token)
        if row is None:
            raise AiScopeError("MESSAGE_REFERENCE_EXPIRED", "消息引用已过期或被释放，请刷新列表。")
        if row.source != source or row.source_session_id != source_session_id:
            raise AiScopeError("MESSAGE_REFERENCE_INVALID", "消息引用不属于当前数据源。")
        return row.reference

    def start(self, provider: AiSource, source: str, source_session_id: str,
              conversation_id: str, mode: str, start_date: str | None, end_date: str | None,
              lower: int | None, upper: int | None, row_tokens: list[str] | None,
              include_transcripts: bool, *, request_id: str = "") -> dict:
        self.purge()
        if len(self.preparations) >= self.limits.max_scopes:
            raise _budget()
        selected_rows: list[_RegisteredRow] | None = None
        if mode == "selection":
            if not row_tokens or len(row_tokens) > self.limits.max_candidates or len(set(row_tokens)) != len(row_tokens):
                raise _protocol()
            selected_rows = []
            for token in row_tokens:
                row = self.rows.get(token)
                if row is None or self.clock() >= row.expires:
                    raise AiScopeError("AI_SELECTION_EXPIRED", "部分已选消息引用已过期或被预算淘汰，请重新选择全部消息。")
                if row.source != source or row.source_session_id != source_session_id or row.reference.identity.conversation_id != conversation_id:
                    raise AiScopeError("AI_INVALID_REFERENCE", "已选消息不属于当前来源和会话。")
                selected_rows.append(row)
        created = self.clock()
        plan = provider.prepare(conversation_id, lower, upper, selection=selected_rows is not None)
        provider.validate(plan)  # Initial complete version-set check.
        if plan.total is not None and plan.total > self.limits.max_candidates and selected_rows is None:
            raise _budget()
        selected = None
        if selected_rows is not None:
            version_key = provider.version_key(plan.version)
            for row in selected_rows:
                if provider.version_key(row.reference.version) != version_key:
                    raise AiScopeError("AI_SCOPE_STALE", "已选消息的数据版本已变化，请刷新并重新选择。")
            selected = tuple(sorted((row.reference.identity for row in selected_rows), key=lambda item: item.sort_key))
            if len({identity.sort_key for identity in selected}) != len(selected):
                raise AiScopeError("AI_INVALID_REFERENCE", "选择包含同一物理消息的重复引用，请重新选择。")
        state = _Scope(secrets.token_urlsafe(24), secrets.token_urlsafe(24), source,
                       source_session_id, provider, plan, mode, start_date, end_date,
                       include_transcripts, created, created + self.limits.ttl_seconds,
                       self.utcnow().astimezone(timezone.utc), secrets.token_urlsafe(32), selected)
        state.estimated_bytes += (_estimate(plan.version) + _estimate(plan.state)
                                  + _estimate(plan.conversation) + _estimate(selected))
        self._reserve(state.estimated_bytes)
        self.preparations[state.prepare_id] = state
        return self._step(state, request_id)

    def continue_prepare(self, source: str, source_session_id: str,
                         prepare_id: str, continuation: str, *, request_id: str = "") -> dict:
        state = self._get(prepare_id, source, source_session_id, preparing=True)
        if not hmac.compare_digest(state.continuation, continuation):
            raise _protocol()
        if state.manifest is not None:
            return self._ready(state, request_id)
        return self._step(state, request_id)

    def _step(self, state: _Scope, request_id: str) -> dict:
        inflight = 0
        try:
            self._check_time(state)
            state.provider.validate(state.plan)
            if state.selected is not None:
                selected = state.selected[state.processed:state.processed + self.limits.batch_size]
                documents = []
                batch_bytes = 0
                for identity in selected:
                    document = state.provider.read_identity(state.plan, identity)
                    batch_bytes += estimate_document_bytes(document)
                    self._reserve(batch_bytes)
                    documents.append(document)
                done = state.processed + len(documents) == len(state.selected)
            else:
                batch = state.provider.read_batch(state.plan, state.boundary, self.limits.batch_size,
                                                  check_budget=self._reserve)
                documents, done = batch.documents, batch.done
                if not done and (not documents or batch.boundary == state.boundary):
                    raise _protocol()
                state.boundary = batch.boundary
            if len(documents) > self.limits.batch_size:
                raise _protocol()
            # In-flight decoded messages are included while frozen fragments are
            # being built; providers themselves retain no DB cursor or generator.
            # Include decoded batch metadata, chunk strings, canonical/hash and
            # JSON serialization scratch while fragments are retained. This is
            # the SAME ledger as scopes and row tokens, not a second allowance.
            batch_bytes = sum(estimate_document_bytes(document) for document in documents)
            self._reserve(batch_bytes)
            inflight = batch_bytes
            self._inflight_bytes += inflight
            for document in documents:
                self._append(state, document)
            state.provider.validate(state.plan)  # Every batch, after its readers close.
            self._check_time(state)
            if done:
                expected = len(state.selected) if state.selected is not None else state.plan.total
                if expected is None or state.processed != expected:
                    raise AiScopeError("AI_SCOPE_READ_FAILED", "AI 范围读取数量不一致，未发布完整范围。")
                state.provider.validate(state.plan)  # Final entire version set, not only last shard.
                manifest = self._manifest(state)
                manifest_bytes = _estimate(manifest)
                self._reserve(manifest_bytes)
                state.estimated_bytes += manifest_bytes
                state.manifest = manifest
                self.scopes[state.scope_id] = state
                return self._ready(state, request_id)
            state.continuation = secrets.token_urlsafe(32)
            result = {"status": "preparing", "prepareId": state.prepare_id,
                      "continuationToken": state.continuation, "processedMessages": state.processed}
            self._check_response(result, request_id)
            return result
        except Exception:
            self._discard(state)
            raise
        finally:
            self._inflight_bytes -= inflight

    def _check_time(self, state: _Scope) -> None:
        now = self.clock()
        if now >= state.expires:
            raise AiScopeError("AI_SCOPE_EXPIRED", "AI 本地范围已过期，请重新准备。")
        if state.manifest is None and now - state.created >= self.limits.prepare_seconds:
            raise _budget()

    def _append(self, state: _Scope, document: SearchDocument) -> None:
        if document.conversation["id"] != state.plan.conversation["id"] or (
            state.last_key is not None and document.sort_key <= state.last_key
        ):
            raise _protocol()
        if state.processed >= self.limits.max_candidates:
            raise _budget()
        message = document.message
        fields = {key: message.get(key) for key in ("sender", "timestamp", "kind", "content")}
        if not all(isinstance(value, str) for value in fields.values()):
            raise _protocol()
        fields["timestamp"] = _ai_timestamp(fields["timestamp"])
        transcript = message.get("transcript") if state.include_transcripts else None
        if transcript is not None and not isinstance(transcript, str):
            raise _protocol()
        try:
            body_bytes = len(fields["content"].encode("utf-8")) + len((transcript or "").encode("utf-8"))
            metadata_bytes = len(json_bytes({key: fields[key] for key in ("sender", "timestamp", "kind")}))
        except UnicodeEncodeError:
            raise AiScopeError("AI_SCOPE_READ_FAILED", "部分正文包含无效字符，AI 范围未完成。") from None
        if state.text_bytes + body_bytes > self.limits.max_text_bytes or metadata_bytes > self.limits.max_metadata_bytes:
            raise _budget()
        ref_id = f"M{state.processed + 1:06d}"
        probe = {"refId": ref_id, "fragmentIndex": self.limits.max_text_bytes,
                 "fragmentCount": self.limits.max_text_bytes, "sender": fields["sender"],
                 "timestamp": fields["timestamp"], "kind": fields["kind"], "content": "",
                 "transcript": ""}
        overhead = envelope_size({"scopeId": state.scope_id, "sourceSessionId": state.source_session_id,
                                 "items": [probe], "nextCursor": "x" * 512}, "\x00" * 256)
        chunk_budget = min(self.limits.fragment_json_bytes, (self.limits.response_bytes - overhead) // 2)
        if chunk_budget < 6:
            raise _budget()
        content_chunks = _json_string_chunks(fields["content"], chunk_budget)
        transcript_chunks = _json_string_chunks(transcript, chunk_budget) if transcript is not None else []
        count = max(len(content_chunks), len(transcript_chunks))
        identity = RowIdentity.from_document(document)
        identity_size = _estimate(identity)
        self._reserve(identity_size)
        state.estimated_bytes += identity_size
        for index, (content, text) in enumerate(zip_longest(content_chunks, transcript_chunks, fillvalue="")):
            fragment = {"refId": ref_id, "fragmentIndex": index, "fragmentCount": count,
                        "sender": fields["sender"], "timestamp": fields["timestamp"],
                        "kind": fields["kind"], "content": content}
            if transcript is not None:
                fragment["transcript"] = text
            size = len(json_bytes(fragment)) * 2 + 1024
            if envelope_size({"scopeId": state.scope_id, "sourceSessionId": state.source_session_id,
                              "items": [fragment], "nextCursor": "x" * 512}, "\x00" * 256) > self.limits.response_bytes:
                raise _budget()
            self._reserve(size)
            state.estimated_bytes += size
            state.fragments.append(fragment)
            canonical = canonical_fragment(fragment)
            state.digest.update(str(len(canonical)).encode("ascii") + b":" + canonical)
        state.identities[ref_id] = identity
        state.processed += 1
        state.text_bytes += body_bytes
        state.last_key = document.sort_key
        if (document.parse_status != "ok" or document.content_truncated
                or (state.source == "wechat4" and fields["kind"] == "system"
                    and fields["content"].startswith("[消息类型 "))):
            state.partial += 1
            state.warnings.add("部分复杂或未知类型消息未被完整解析，请核对原消息。")
        if fields["kind"] in {"image", "voice", "file"}:
            state.warnings.add("不包含媒体或附件二进制，仅使用正文、已有转写或占位文本。")
        if state.source == "wechat4" and state.include_transcripts and fields["kind"] == "voice" and not transcript:
            state.warnings.add("部分语音尚无可用的本地转写，本范围保留语音占位文本。")

    def _manifest(self, state: _Scope) -> dict:
        return {"scopeId": state.scope_id, "sourceSessionId": state.source_session_id,
                "source": state.source,
                "conversation": {key: state.plan.conversation[key] for key in ("id", "title", "kind")},
                "mode": state.mode, "startDate": state.start_date, "endDate": state.end_date,
                "totalMessages": state.processed, "totalFragments": len(state.fragments),
                "textBytes": state.text_bytes, "scopeHash": state.digest.hexdigest(),
                "rangeComplete": True, "coverage": {"complete": state.partial == 0,
                "partialMessages": state.partial, "warnings": sorted(state.warnings)},
                "createdAt": state.created_at.isoformat(),
                "expiresAt": (state.created_at + timedelta(seconds=self.limits.ttl_seconds)).isoformat(),
                "includeTranscripts": state.include_transcripts}

    def _check_response(self, result: dict, request_id: str) -> dict:
        if envelope_size(result, request_id) > self.limits.response_bytes:
            raise _budget()
        # Charge response copying/encoding scratch against the shared ledger.
        self._reserve(_estimate(result))
        return result

    def _ready(self, state: _Scope, request_id: str) -> dict:
        try:
            state.provider.validate(state.plan)
            result = {"status": "ready", "prepareId": state.prepare_id, "manifest": state.manifest}
            self._check_response(result, request_id)
            return copy.deepcopy(result)
        except Exception:
            self._discard(state)
            raise

    def _get(self, identifier: str, source: str, source_session_id: str, *, preparing: bool = False) -> _Scope:
        self.purge()
        state = (self.preparations if preparing else self.scopes).get(identifier)
        if state is None:
            raise AiScopeError("AI_SCOPE_EXPIRED", "AI 本地范围已过期或被释放，请重新准备。")
        if state.source != source or state.source_session_id != source_session_id:
            raise AiScopeError("AI_SCOPE_STALE", "AI 本地范围来源已失效，请重新准备。")
        self._check_time(state)
        return state

    def _cursor(self, state: _Scope, mode: str, evidence_hash: str, position: int) -> str:
        data = json_bytes([state.scope_id, mode, evidence_hash, position])
        encoded = base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")
        return encoded + "." + hmac.new(self._secret, data, hashlib.sha256).hexdigest()

    def page(self, source: str, source_session_id: str, scope_id: str, cursor: str | None,
             limit: int, ref_ids: list[str] | None, *, request_id: str = "") -> dict:
        state = self._get(scope_id, source, source_session_id)
        try:
            state.provider.validate(state.plan)
        except Exception:
            self._discard(state)
            raise
        mode, evidence_hash = "all", ""
        if ref_ids is not None:
            if not ref_ids or len(ref_ids) > self.limits.max_evidence_refs or len(set(ref_ids)) != len(ref_ids):
                raise _protocol()
            if any(ref not in state.identities for ref in ref_ids):
                raise AiScopeError("AI_INVALID_REFERENCE", "引用不属于当前 AI 范围。")
            mode = "evidence"
            evidence_hash = hashlib.sha256(json_bytes(sorted(ref_ids))).hexdigest()
        position = 0
        if cursor is not None:
            try:
                encoded, signature = cursor.split(".")
                data = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
                scope, cursor_mode, cursor_hash, position = json.loads(data)
                if (scope != state.scope_id or cursor_mode != mode or cursor_hash != evidence_hash
                        or type(position) is not int or position < 0 or not hmac.compare_digest(
                            signature, hmac.new(self._secret, data, hashlib.sha256).hexdigest())):
                    raise ValueError
            except (ValueError, TypeError, UnicodeError):
                raise _protocol() from None
        requested = set(ref_ids) if ref_ids is not None else None
        # Positions refer to the full frozen fragment sequence in both modes.
        if position > len(state.fragments):
            raise _protocol()
        result = {"scopeId": state.scope_id, "sourceSessionId": state.source_session_id,
                  "items": [], "nextCursor": None}
        while position < len(state.fragments):
            fragment = state.fragments[position]
            if requested is not None and fragment["refId"] not in requested:
                position += 1
                continue
            result["items"].append(fragment)
            next_position = position + 1
            while next_position < len(state.fragments) and requested is not None and state.fragments[next_position]["refId"] not in requested:
                next_position += 1
            next_cursor = self._cursor(state, mode, evidence_hash, next_position) if next_position < len(state.fragments) else None
            old_cursor = result["nextCursor"]
            result["nextCursor"] = next_cursor
            if envelope_size(result, request_id) > self.limits.response_bytes:
                result["items"].pop()
                result["nextCursor"] = old_cursor
                if not result["items"]:
                    raise _budget()
                break
            position = next_position
            if len(result["items"]) >= limit:
                break
        self._check_response(result, request_id)
        return copy.deepcopy(result)

    def context(self, source: str, source_session_id: str, scope_id: str,
                ref_id: str, before: int, after: int, *, request_id: str = "") -> dict:
        state = self._get(scope_id, source, source_session_id)
        identity = state.identities.get(ref_id)
        if identity is None:
            raise AiScopeError("AI_INVALID_REFERENCE", "引用不属于当前 AI 范围。")
        try:
            state.provider.validate(state.plan)
            result = state.provider.context(state.plan, identity, before, after)
            self._reserve(_estimate(result))
            for message in result["items"]:
                message["timestamp"] = _ai_timestamp(message["timestamp"])
                if not state.include_transcripts:
                    message.pop("transcript", None)
            state.provider.validate(state.plan)
        except Exception:
            self._discard(state)
            raise
        result.update(scopeId=scope_id, refId=ref_id, sourceSessionId=source_session_id)
        # Never clip the verified target; furthest local-only neighbours may be removed.
        while envelope_size(result, request_id) > self.limits.response_bytes:
            focus = result["focusIndex"]
            trailing = len(result["items"]) - focus - 1
            if focus >= trailing and focus:
                result["items"].pop(0)
                result["focusIndex"] -= 1
                result["hasEarlier"] = True
            elif trailing:
                result["items"].pop()
                result["hasLater"] = True
            else:
                raise _budget()
        self._check_response(result, request_id)
        return result

    def release(self, source: str, source_session_id: str, identifier: str, *, preparing: bool = False) -> dict:
        # Stale releases are safe no-ops: they never bind an ID to a new epoch.
        state = (self.preparations if preparing else self.scopes).get(identifier)
        if state is not None and state.source == source and state.source_session_id == source_session_id:
            self._discard(state)
        self.purge()
        return {"released": True}
