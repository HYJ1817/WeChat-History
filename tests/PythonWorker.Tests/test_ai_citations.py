"""Frozen evidence, physical revalidation and privacy tests, synthetic sources only."""
from __future__ import annotations

import dataclasses
from contextlib import closing
import json
import sqlite3
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from test_ai_scopes import AiFixture
from synthetic_messages import table_name
import worker
from wechat_memory import ai_scopes as ai


class AiCitationTests(AiFixture):
    def error(self, code, call, *args, **kwargs):
        with self.assertRaises(Exception) as caught:
            call(*args, **kwargs)
        self.assertEqual(getattr(caught.exception, "code", None), code)
        return caught.exception

    def get_page(self, base, manifest, **kwargs):
        return worker.handle_get_ai_scope_page({**base, "scopeId": manifest["scopeId"],
            "cursor": None, "limit": 1, **kwargs}, self.context)

    def test_cursor_binds_scope_source_mode_and_entire_evidence_refset(self):
        base = self.source("offline", count=5)
        first = self.finish(base)["manifest"]
        second = self.finish(base)["manifest"]
        page = self.get_page(base, first, refIds=["M000003", "M000001"])
        self.assertEqual(page["items"][0]["refId"], "M000001")
        cursor = page["nextCursor"]
        continued = self.get_page(base, first, refIds=["M000001", "M000003"], cursor=cursor)
        self.assertEqual(continued["items"][0]["refId"], "M000003")
        self.assertIsNone(continued["nextCursor"])
        for manifest, kwargs in ((second, {"refIds": ["M000001", "M000003"]}),
                                 (first, {}), (first, {"refIds": ["M000001", "M000002"]})):
            self.error("AI_SCOPE_PROTOCOL_ERROR", self.get_page, base, manifest, cursor=cursor, **kwargs)
        self.error("SOURCE_SESSION_CHANGED", self.get_page,
                   {**base, "sourceSessionId": "another-epoch"}, first, cursor=cursor,
                   refIds=["M000001", "M000003"])
        for bad in ("forged", cursor[:-1] + ("0" if cursor[-1] != "0" else "1"), "@@@.bad"):
            self.error("AI_SCOPE_PROTOCOL_ERROR", self.get_page, base, first, cursor=bad,
                       refIds=["M000001", "M000003"])
        for refs, code in (([], "AI_SCOPE_PROTOCOL_ERROR"), (["M000001"] * 2, "AI_SCOPE_PROTOCOL_ERROR"),
                           (["M999999"], "AI_INVALID_REFERENCE"), ([f"M{i:06d}" for i in range(101)], "AI_SCOPE_PROTOCOL_ERROR")):
            self.error(code, self.get_page, base, first, refIds=refs)
        # All failures leave the authorized frozen range unchanged, not partial.
        self.assertEqual(len(self.pages(base, first)), 5)

    def test_continuation_is_single_step_bound_and_replacement_conditions_rejected(self):
        base = self.source("offline", count=25)
        first = worker.handle_prepare_ai_scope(self.initial(base), self.context)
        request = {**base, "prepareId": first["prepareId"], "continuationToken": first["continuationToken"]}
        self.error("AI_SCOPE_PROTOCOL_ERROR", worker.handle_prepare_ai_scope,
                   {**request, "continuationToken": "forged"}, self.context)
        for field, value in (("conversationId", "other"), ("startDate", None), ("rowTokens", []),
                             ("includeTranscripts", True), ("mode", "selection")):
            self.error("AI_SCOPE_PROTOCOL_ERROR", worker.handle_prepare_ai_scope,
                       {**request, field: value}, self.context)
        next_step = worker.handle_prepare_ai_scope(request, self.context)
        self.error("AI_SCOPE_PROTOCOL_ERROR", worker.handle_prepare_ai_scope, request, self.context)
        self.assertEqual(next_step["processedMessages"], 14)
        worker.handle_release_ai_scope({**base, "prepareId": first["prepareId"]}, self.context)
        self.assertEqual(self.context.ai_scopes.bytes_used, 0)

    def test_initial_and_context_whitelists_reject_locators_search_bypass_and_wrong_members(self):
        base = self.source("offline", count=3)
        for extra in ({"query": "synthetic"}, {"path": "forbidden"}, {"rowid": 1}, {"searchId": "forged"},
                      {"hitId": "forged"}, {"apiKey": "synthetic-only"}, {"enrichMedia": True}):
            self.error("AI_SCOPE_PROTOCOL_ERROR", worker.handle_prepare_ai_scope,
                       self.initial(base, **extra), self.context)
        page = worker.handle_get_messages_page({**base, "conversationId": "c", "limit": 1}, self.context)
        token = page["items"][0]["rowToken"]
        for values, code in (({"rowTokens": ["forged"]}, "AI_SELECTION_EXPIRED"),
                             ({"rowTokens": [token, "forged"]}, "AI_SELECTION_EXPIRED"),
                             ({"rowTokens": [token, token]}, "AI_SCOPE_PROTOCOL_ERROR"),
                             ({"rowTokens": [token], "conversationId": "other"}, "AI_INVALID_REFERENCE"),
                             ({"rowTokens": [token], "startDate": "2026-11-24"}, "AI_SCOPE_PROTOCOL_ERROR")):
            self.error(code, self.finish, base, self.initial(base, mode="selection", **values))
        self.assertFalse(self.context.ai_scopes.preparations)
        manifest = self.finish(base)["manifest"]
        request = {**base, "scopeId": manifest["scopeId"], "refId": "M000001"}
        for field in ("locator", "rowid", "rowToken", "hitId", "searchId", "path", "query"):
            self.error("AI_SCOPE_PROTOCOL_ERROR", worker.handle_get_ai_message_context,
                       {**request, field: "forged"}, self.context)
        self.error("AI_INVALID_REFERENCE", worker.handle_get_ai_message_context,
                   {**request, "refId": "M999999"}, self.context)
        # An AI ref is never a global-search membership credential.
        result = worker.handle_search_messages({**base, "query": "synthetic"}, self.context)
        self.error("CONTEXT_TARGET_UNKNOWN", worker.handle_get_message_context,
                   {**base, "searchId": result["searchId"], "hitId": "M000001"}, self.context)

    def test_rowid_reuse_is_detected_even_if_version_provider_lies(self):
        base = self.source("wechat4", count=4)
        manifest = self.finish(base)["manifest"]
        scope = self.context.ai_scopes.scopes[manifest["scopeId"]]
        target = scope.identities["M000001"].locator
        path = self.factory.paths[target.relative_path]
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(f'DELETE FROM "{target.table}" WHERE rowid=?', (target.physical_rowid,))
            connection.execute(f'INSERT INTO "{target.table}" (rowid,local_id,create_time,local_type,real_sender_id,message_content,server_id,WCDB_CT_message_content) VALUES (?,1,?,1,2,?,7,0)',
                (target.physical_rowid, 1795478400, "reused row, same public id and time"))
        with patch.object(self.context.wechat._databases, "is_snapshot_current", return_value=True):
            self.error("AI_SCOPE_STALE", worker.handle_get_ai_message_context,
                       {**base, "scopeId": manifest["scopeId"], "refId": "M000001"}, self.context)
        self.assertFalse(self.context.ai_scopes.scopes)
        self.assertEqual(self.context.ai_scopes.bytes_used, 0)

    def test_stale_selection_version_cannot_rebind_after_identical_reimport_or_change(self):
        base = self.source("wechat4", count=4)
        page = worker.handle_get_messages_page({**base, "conversationId": "c", "order": "asc", "limit": 1}, self.context)
        token = page["items"][0]["rowToken"]
        path = self.factory.paths["message\\a.db"]
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(f'UPDATE "{table_name("c")}" SET packed_info_data=? WHERE rowid=1', (b"new revision",))
        self.error("AI_SCOPE_STALE", self.finish, base, self.initial(base, mode="selection", rowTokens=[token]))
        new = worker.handle_get_messages_page({**base, "conversationId": "c", "order": "asc", "limit": 1}, self.context)
        self.assertEqual({k: v for k, v in page["items"][0].items() if k != "rowToken"},
                         {k: v for k, v in new["items"][0].items() if k != "rowToken"})
        self.assertNotEqual(new["items"][0]["rowToken"], token)

    def test_frozen_long_content_and_transcript_fragments_contiguous_complete_and_immutable(self):
        content = ('中😀\x01\\"\n' * 1700)
        transcript = ('已转写\t\"\n' * 1500)
        base = self.source("offline", count=1, content=content)
        conversation = self.context.offline.conversations[0]
        self.context.offline = dataclasses.replace(self.context.offline, conversations=(
            dataclasses.replace(conversation, messages=(dataclasses.replace(conversation.messages[0], transcript=transcript),)),))
        self.context.ai_scopes.limits = dataclasses.replace(self.context.ai_scopes.limits,
            fragment_json_bytes=256, response_bytes=4096)
        manifest = self.finish(base, self.initial(base, includeTranscripts=True))["manifest"]
        items = self.pages(base, manifest)
        self.assertGreater(len(items), 100)
        self.assertEqual({item["refId"] for item in items}, {"M000001"})
        self.assertEqual([item["fragmentIndex"] for item in items], list(range(len(items))))
        self.assertTrue(all(item["fragmentCount"] == len(items) for item in items))
        self.assertEqual("".join(item["content"] for item in items), content)
        self.assertEqual("".join(item["transcript"] for item in items), transcript)
        self.assertEqual(items, self.pages(base, manifest, refIds=["M000001"]))
        self.assert_hash(manifest, items)
        self.assertEqual(manifest["totalMessages"], 1)
        changed = self.get_page(base, manifest)
        changed["items"][0]["content"] = "not the frozen content"
        self.assertEqual(self.get_page(base, manifest)["items"][0], items[0])

    def test_utc_context_focus_exactly_matches_frozen_fields_and_only_safe_projection(self):
        allowed = {"id", "sender", "timestamp", "content", "kind", "transcript", "isOutgoing", "durationMs",
                   "displayKind", "replyTo", "quoteSummary", "quoteSender", "forwardItems", "parseStatus", "truncated", "omittedCount"}
        for source in ("demo", "offline", "wechat4"):
            with self.subTest(source=source):
                self.context.ai_scopes.clear()
                base = self.source(source, count=5)
                manifest = self.finish(base)["manifest"]
                fragments = self.pages(base, manifest)
                for fragment in fragments:
                    self.assertEqual(datetime.fromisoformat(fragment["timestamp"]).utcoffset(), timedelta_zero())
                context = worker.handle_get_ai_message_context({**base, "scopeId": manifest["scopeId"],
                    "refId": "M000003", "before": 2, "after": 2}, self.context)
                focus = context["items"][context["focusIndex"]]
                self.assertEqual({key: focus[key] for key in ("sender", "timestamp", "kind", "content")},
                                 {key: fragments[2][key] for key in ("sender", "timestamp", "kind", "content")})
                for item in context["items"]:
                    self.assertFalse(set(item) - allowed)
                preview = worker.handle_get_messages_page({**base, "conversationId": "c", "limit": 1}, self.context)
                self.assertEqual(datetime.fromisoformat(preview["items"][0]["timestamp"]).utcoffset().total_seconds(), 8 * 3600)

    def test_offline_transcripts_opt_in_and_no_hidden_file_network_media_export_or_task(self):
        base = self.source("offline", count=1)
        conversation = self.context.offline.conversations[0]
        voice = dataclasses.replace(conversation.messages[0], kind="voice", content="https://invalid.example/voice.silk",
                                    transcript="existing offline transcript")
        self.context.offline = dataclasses.replace(self.context.offline, conversations=(
            dataclasses.replace(conversation, messages=(voice,)),))
        with patch.object(Path, "open", side_effect=AssertionError("path I/O forbidden")), \
                patch.object(Path, "stat", side_effect=AssertionError("path stat forbidden")), \
                patch("socket.socket", side_effect=AssertionError("network forbidden")), \
                patch.object(worker, "_real_export_models", side_effect=AssertionError("export forbidden")), \
                patch.object(worker, "_task_service", side_effect=AssertionError("task forbidden")):
            no = self.finish(base)["manifest"]
            yes = self.finish(base, self.initial(base, includeTranscripts=True))["manifest"]
            self.assertNotIn("transcript", self.pages(base, no)[0])
            self.assertEqual(self.pages(base, yes)[0]["transcript"], "existing offline transcript")
            context = worker.handle_get_ai_message_context({**base, "scopeId": yes["scopeId"], "refId": "M000001"}, self.context)
            self.assertEqual(context["items"][0]["transcript"], "existing offline transcript")
            self.assertNotIn("https://", context["items"][0]["content"])


def timedelta_zero():
    from datetime import timedelta
    return timedelta(0)


if __name__ == "__main__":
    unittest.main()
