"""Explicit message actions over existing, revalidated physical row references."""
from __future__ import annotations

import os
import secrets
import sqlite3
import time
from pathlib import Path

from .ai_scopes import RowIdentity, RowReference
from .message_bodies import bounded_preview
from .message_library import LibraryStore, LibraryError
from .incremental_archive import merge_archive, ArchiveError
from .private_temp import get_worker_temp_root

COMMANDS = ("get_message_details", "save_message_annotation", "update_message_annotation", "list_message_annotations",
            "open_message_annotation", "correct_voice_transcript", "prepare_voice_playback",
            "release_voice_playback", "archive_conversation")


def release_playbacks(context):
    for path in context.voice_playbacks.values():
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass  # Native-owned temporary root is also removed after worker exit.
    context.voice_playbacks.clear()


def _namespace(source, context, api):
    if source == "wechat4":
        return api._require_wechat(context).workspace_namespace()
    path = context.offline_path if source == "offline" else context.demo_path
    return api.content_fingerprint(source, os.path.normcase(str(Path(path).resolve())))


def _store(source, context, api):
    base = Path(context.jobs_dir).parent if context.jobs_dir else (
        Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "WechatMemoryNative")
    return LibraryStore(base / "message-library.sqlite3", _namespace(source, context, api))


def _key(identity, source, context, api):
    if source == "wechat4":
        location = identity.sort_key[1:]
    else:
        conversation = api._find_demo_conversation(api._memory_search_conversations(context, source),
                                                  {"conversationId": identity.conversation_id})
        item = conversation.messages[identity.locator.index]
        location = (conversation.id, getattr(item, "archive_id", None) or item.id)
    return api.content_fingerprint(*location, identity.fingerprint)


def _archive_key(identity, message, source, context, api):
    if source == "wechat4":
        return api.content_fingerprint(*identity.sort_key, message["id"])
    conversation = api._find_demo_conversation(api._memory_search_conversations(context, source),
                                              {"conversationId": identity.conversation_id})
    item = conversation.messages[identity.locator.index]
    return api.content_fingerprint(conversation.id, getattr(item, "archive_id", None) or item.id)


def _resolve(payload, source, context, api, *, voice=False, media=False):
    token = api._search_token(payload, "rowToken")
    reference = context.ai_scopes.resolve_row(token, source, context.source_session_id)
    if source == "wechat4":
        live = api._require_wechat(context)
        result = live.read_preview_identity(reference.identity, reference.version,
                                            enrich_media=media, voice_details=voice)
        conversation = live._conversations_by_id(reference.identity.conversation_id)
        conversation = {"id": conversation.id, "title": conversation.name, "kind": conversation.kind.value}
    else:
        provider = api._MemoryAiSource(context, source)
        plan = provider.prepare(reference.identity.conversation_id, None, None, selection=True)
        if provider.version_key(plan.version) != provider.version_key(reference.version):
            raise api.WorkerError("SOURCE_CHANGED", "原消息版本已变化，请刷新列表。")
        provider.validate(plan)
        result = dict(provider.read_identity(plan, reference.identity).message)
        conversation = plan.conversation
        provider.validate(plan)
    return reference, conversation, result


def _details(payload, source, context, api):
    reference, conversation, message = _resolve(payload, source, context, api)
    key = _key(reference.identity, source, context, api)
    result = {"annotation": _store(source, context, api).get(key), "conversation": conversation,
              "canCorrect": False, "canPlay": False, "transcript": "", "originalTranscript": "",
              "isCorrected": False, "transcriptRevision": ""}
    if source == "wechat4" and message["kind"] == "voice":
        _, _, details = _resolve(payload, source, context, api, voice=True)
        cache, fingerprint = details["cache"], details["fingerprint"]
        result["canPlay"] = bool(api._require_wechat(context).voice_available)
        if cache is not None and fingerprint is not None:
            revision = cache.revision()
            if revision.startswith("writing:"):
                raise api.WorkerError("VOICE_CORRECTION_CONFLICT", "转写正在更新，请稍后重新打开。")
            current = cache.load_fingerprint(fingerprint) or ""
            original = cache.load_fingerprint(fingerprint, include_correction=False) or ""
            if cache.revision() != revision:
                raise api.WorkerError("VOICE_CORRECTION_CONFLICT", "转写在读取期间发生变化，请重新打开。")
            result.update(canCorrect=len(current) <= 16000, transcript=current[:16000],
                          originalTranscript=original[:16000], isCorrected=cache._correction_path(fingerprint).exists(),
                          transcriptRevision=revision)
    return result


def _scan(provider, plan, *, deadline):
    boundary = None
    scanned = 0
    while True:
        if time.monotonic() > deadline:
            raise LibraryError("WORKSPACE_BUDGET", "读取范围超过时间预算，请缩小日期范围后重试。")
        def budget(size):
            if size > 16 * 1024 * 1024:
                raise LibraryError("WORKSPACE_BUDGET", "单批消息超过读取预算，请缩小范围。")
        batch = provider.read_batch(plan, boundary, 100, check_budget=budget)
        for document in batch.documents:
            scanned += 1
            if scanned > 200000:
                raise LibraryError("WORKSPACE_BUDGET", "读取范围超过 200000 条上限。")
            yield document
        if batch.done:
            break
        if batch.boundary == boundary:
            raise LibraryError("WORKSPACE_READ_FAILED", "消息读取没有推进，范围未完成。")
        boundary = batch.boundary
    provider.validate(plan)


def dispatch(command, payload, context, api):
    allowed = {
        "get_message_details": {"rowToken"},
        "save_message_annotation": {"rowToken", "favorite", "tags", "note", "expectedRevision"},
        "update_message_annotation": {"entryId", "favorite", "tags", "note", "expectedRevision"},
        "list_message_annotations": {"query", "offset", "limit", "favoritesOnly"},
        "open_message_annotation": {"entryId"},
        "correct_voice_transcript": {"rowToken", "text", "expectedRevision"},
        "prepare_voice_playback": {"rowToken"},
        "release_voice_playback": {"playbackId"},
        "archive_conversation": {"conversationId", "startDate", "endDate", "query", "includeTranscripts", "outputPath"},
    }[command] | {"source", "sourceSessionId"}
    if "source" not in payload or set(payload) - allowed:
        raise api.WorkerError("INVALID_ARGUMENT", "消息操作包含不支持的字段；请使用当前界面签发的消息引用。")
    source = api._require_search_source(payload, context)
    try:
        result = _dispatch(command, payload, source, context, api)
        result["sourceSessionId"] = context.source_session_id
        if "rowToken" in payload:
            result["rowToken"] = payload["rowToken"]
        return result
    except (LibraryError, ArchiveError) as error:
        raise api.WorkerError(error.code, error.message) from None
    except (OSError, sqlite3.Error, ValueError):
        raise api.WorkerError("WORKSPACE_UNAVAILABLE", "本地消息资料不可用，请检查磁盘和目录权限。", True) from None


def _dispatch(command, payload, source, context, api):
    if command == "get_message_details":
        return _details(payload, source, context, api)
    if command in {"save_message_annotation", "update_message_annotation"}:
        # Validate text before source I/O; the store repeats validation for direct callers.
        LibraryStore.validate(payload.get("favorite"), payload.get("tags"), payload.get("note"))
        if command == "save_message_annotation":
            reference, conversation, message = _resolve(payload, source, context, api)
            key = _key(reference.identity, source, context, api)
        else:
            key = payload.get("entryId")
            if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
                raise api.WorkerError("INVALID_ARGUMENT", "收藏引用无效。")
            saved = _store(source, context, api).get(key)
            if "conversation" not in saved:
                raise api.WorkerError("LIBRARY_NOT_FOUND", "当前来源没有这条已保存的资料。")
            conversation, message = saved["conversation"], saved["message"]
        saved = _store(source, context, api).save(key, conversation, message,
            favorite=payload["favorite"], tags=payload["tags"], note=payload["note"],
            expected_revision=payload.get("expectedRevision"))
        return {"annotation": saved}
    if command == "list_message_annotations":
        return _store(source, context, api).list(query=payload.get("query", ""),
            offset=api._int_arg(payload, "offset", 0, 0, 1_000_000),
            limit=api._int_arg(payload, "limit", 50, 1, 50),
            favorites_only=api._bool_arg(payload, "favoritesOnly"))
    if command == "open_message_annotation":
        key = payload.get("entryId")
        if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise api.WorkerError("INVALID_ARGUMENT", "收藏引用无效。")
        saved = _store(source, context, api).get(key)
        if "conversation" not in saved:
            raise api.WorkerError("LIBRARY_NOT_FOUND", "找不到当前来源的这条收藏或备注。")
        provider = api._ai_source(source, context)
        plan = provider.prepare(saved["conversation"]["id"], None, None, selection=True)
        for document in _scan(provider, plan, deadline=time.monotonic() + 45):
            identity = RowIdentity.from_document(document)
            if _key(identity, source, context, api) == key:
                provider.validate(plan)
                message = dict(document.message)
                if message["kind"] == "voice":
                    message["content"] = "[语音消息]"
                message["rowToken"] = context.ai_scopes.register_row(source, context.source_session_id,
                    RowReference(identity, plan.version))
                return {"entryId": key, "conversation": plan.conversation, "message": bounded_preview(message)}
        raise api.WorkerError("LIBRARY_MESSAGE_CHANGED", "原消息已变化或暂不可读；保存的收藏和备注仍保留。")
    if command in {"correct_voice_transcript", "prepare_voice_playback"}:
        if source != "wechat4":
            raise api.WorkerError("VOICE_UNAVAILABLE", "离线 JSON 不打开媒体路径；请在已启用语音的本地来源中操作。")
        if command == "correct_voice_transcript":
            text, revision = payload.get("text"), payload.get("expectedRevision")
            if ("text" not in payload or not isinstance(revision, str) or len(revision) > 256
                    or text is not None and (not isinstance(text, str) or not text.strip() or len(text) > 16000 or "\0" in text)):
                raise api.WorkerError("INVALID_ARGUMENT", "校正文本不能为空且最多 16000 字；恢复原文请明确传入 null。")
        _, _, details = _resolve(payload, source, context, api, voice=True,
                                  media=command == "prepare_voice_playback")
        if command == "correct_voice_transcript":
            cache, fingerprint = details["cache"], details["fingerprint"]
            if cache is None or fingerprint is None:
                raise api.WorkerError("VOICE_UNAVAILABLE", "尚未建立音频关联，请先启用语音并正常浏览该消息。")
            try:
                cache.set_correction(fingerprint, text, expected_revision=revision)
            except ValueError:
                raise api.WorkerError("VOICE_CORRECTION_CONFLICT", "转写在编辑期间发生变化，请重新打开校正窗口。") from None
            context.search_cache.clear()
            context.ai_scopes.clear()
            api._clear_keyword_pages(context)
            context.voice_retry = None
            return {"saved": True, "restored": text is None}
        path = details["audio"]
        if path is None or not path.is_file():
            raise api.WorkerError("VOICE_UNAVAILABLE", "原始音频暂不可读，请检查来源并启用语音。")
        if path.stat().st_size > 16 * 1024 * 1024:
            raise api.WorkerError("VOICE_UNAVAILABLE", "音频超过本地播放预算。")
        release_playbacks(context)
        token = secrets.token_hex(16)
        output = get_worker_temp_root() / "playback" / f"{token}.wav"
        try:
            api.voice_backend.decode_silk_to_wav(path, output, sample_rate=24000)
            if output.stat().st_size > 64 * 1024 * 1024:
                raise ValueError("playback budget")
        except Exception:
            output.unlink(missing_ok=True)
            raise api.WorkerError("VOICE_PLAYBACK_FAILED", "此语音无法解码为可播放音频。") from None
        context.voice_playbacks[token] = output
        return {"playbackId": token, "path": str(output)}
    if command == "release_voice_playback":
        token = payload.get("playbackId")
        if not isinstance(token, str) or len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
            raise api.WorkerError("INVALID_ARGUMENT", "播放引用无效。")
        path = context.voice_playbacks.get(token)
        if path is not None:
            path.unlink(missing_ok=True)
            del context.voice_playbacks[token]
        return {"released": True}
    if command == "archive_conversation":
        output = api._output_path(payload, ".json")
        # Never replace the active input file, even when it is itself an app archive.
        source_path = context.offline_path if source == "offline" else context.demo_path if source == "demo" else None
        if source_path and output.resolve() == Path(source_path).resolve():
            raise api.WorkerError("INVALID_ARGUMENT", "归档不能覆盖当前数据源文件，请选择独立文件。")
        include = api._bool_arg(payload, "includeTranscripts")
        lower, upper = api.inclusive_bounds(api._date_arg(payload, "startDate"), api._date_arg(payload, "endDate"))
        query = payload.get("query")
        if query is not None and (not isinstance(query, str) or len(query) > 200):
            raise api.WorkerError("INVALID_ARGUMENT", "归档关键词无效或过长。")
        provider = api._ai_source(source, context, include_transcripts=include)
        plan = provider.prepare(payload.get("conversationId"), int(lower.timestamp()) if lower else None,
                                int(upper.timestamp()) if upper else None)
        def entries():
            for document in _scan(provider, plan, deadline=time.monotonic() + 90):
                message = dict(document.message)
                if not include:
                    message.pop("transcript", None)
                if query and not any(query.casefold() in str(message.get(field, "")).casefold()
                                     for field in ("content", "sender", "kind", "transcript")):
                    continue
                yield _archive_key(RowIdentity.from_document(document), message, source, context, api), message
        return merge_archive(output, _namespace(source, context, api), plan.conversation, entries(),
                             validate=lambda: provider.validate(plan))
    raise api.WorkerError("UNKNOWN_COMMAND", "消息操作不可用。")
