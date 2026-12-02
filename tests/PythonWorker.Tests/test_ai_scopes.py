"""AI wire v1 synthetic-only scope, selection and defense tests."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from synthetic_messages import ROOT, SyntheticSourceFactory, table_name
import worker
from wechat_memory.ai_scopes import AiLimits, AiScopeError, AiScopeManager, canonical_fragment, envelope_size
from wechat_memory.offline_import import ImportedJson, JsonConversation, JsonMessage, OfflineJsonPageProvider


class AiFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ai-synthetic-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.context = worker.Context(str(ROOT / "demo/conversations.json"))
        self.context.ai_scopes = AiScopeManager(limits=AiLimits(batch_size=7))
        self.addCleanup(self.context.ai_scopes.clear)

    def source(self, source="demo", count=22, content=None):
        if source == "wechat4":
            factory = SyntheticSourceFactory(self.root)
            rows = [{"create_time": 1795478400 + index, "server_id": 7,
                     "content": content if content is not None else "synthetic " + str(index)}
                    for index in range(count)]
            factory.add_shard("a.db", {"c": rows[::2]})
            factory.add_shard("B.db", {"c": rows[1::2]})
            self.factory = factory
            self.context.wechat = factory.source()
            worker._activate_source(self.context, source, force=True)
            self.addCleanup(self.context.wechat.close)
        else:
            from datetime import datetime, timedelta
            instant = datetime.fromisoformat("2026-11-24T00:00:00+08:00")
            if source == "offline":
                messages = tuple(JsonMessage(str(index), "发送者", instant + timedelta(seconds=index),
                    "text", content if content is not None else "synthetic " + str(index)) for index in range(count))
                snapshot = ImportedJson((JsonConversation("c", "合成", "direct", messages),), "demo-v1", count)
                self.context.offline = snapshot
                self.context.offline_page_provider = OfflineJsonPageProvider(snapshot)
                worker._activate_source(self.context, source, force=True)
            else:
                messages = tuple(worker.DemoMessage(str(index), "发送者", instant + timedelta(seconds=index),
                    "text", content if content is not None else "synthetic " + str(index)) for index in range(count))
                self.context.demo_search_snapshot = (worker.DemoConversation("c", "合成", "direct", messages),)
        return {"source": source, "sourceSessionId": self.context.source_session_id}

    def initial(self, base, **kwargs):
        return {**base, "conversationId": "c", "mode": "conversation", "startDate": None,
                "endDate": None, "includeTranscripts": False, **kwargs}

    def finish(self, base, payload=None):
        result = worker.handle_prepare_ai_scope(payload or self.initial(base), self.context)
        self.steps = 1
        while result["status"] == "preparing":
            result = worker.handle_prepare_ai_scope({**base, "prepareId": result["prepareId"],
                "continuationToken": result["continuationToken"]}, self.context)
            self.steps += 1
        return result

    def pages(self, base, manifest, **kwargs):
        items, cursor = [], None
        while True:
            page = worker.handle_get_ai_scope_page({**base, "scopeId": manifest["scopeId"],
                "cursor": cursor, "limit": 100, **kwargs}, self.context)
            self.assertLessEqual(envelope_size(page, self.context.request_id), 512 * 1024)
            items.extend(page["items"])
            cursor = page["nextCursor"]
            if cursor is None:
                return items

    def assert_hash(self, manifest, items):
        digest = hashlib.sha256()
        for item in items:
            encoded = canonical_fragment(item)
            digest.update(str(len(encoded)).encode("ascii") + b":" + encoded)
        self.assertEqual(manifest["scopeHash"], digest.hexdigest())
        self.assertEqual(manifest["textBytes"], sum(len(item["content"].encode("utf-8")) +
            len((item.get("transcript") or "").encode("utf-8")) for item in items))


class AiScopeTests(AiFixture):
    def test_three_sources_short_steps_complete_hash_and_context(self):
        for name in ("demo", "offline", "wechat4"):
            with self.subTest(name=name):
                self.context.ai_scopes.clear()
                base = self.source(name, count=32)
                result = self.finish(base)
                self.assertGreater(self.steps, 1)
                manifest = result["manifest"]
                self.assertTrue(manifest["rangeComplete"])
                self.assertEqual(manifest["totalMessages"], 32)
                items = self.pages(base, manifest)
                self.assertEqual([item["content"] for item in items], ["synthetic " + str(i) for i in range(32)])
                self.assert_hash(manifest, items)
                context = worker.handle_get_ai_message_context({**base, "scopeId": manifest["scopeId"],
                    "refId": "M000012", "before": 2, "after": 3}, self.context)
                self.assertEqual(context["focusIndex"], 2)
                self.assertEqual(context["items"][2]["content"], "synthetic 11")
                self.assertEqual(context["scopeId"], manifest["scopeId"])
                worker.handle_release_ai_scope({**base, "prepareId": result["prepareId"]}, self.context)
                worker.handle_release_ai_scope({**base, "scopeId": manifest["scopeId"]}, self.context)
                self.assertEqual(self.context.ai_scopes.bytes_used, 0)

    def test_empty_and_inclusive_date_range(self):
        base = self.source("offline", count=20)
        full = self.finish(base, self.initial(base, startDate="2026-11-24", endDate="2026-11-24"))["manifest"]
        self.assertEqual(full["totalMessages"], 20)
        empty = self.finish(base, self.initial(base, startDate="2026-11-25", endDate="2026-11-25"))["manifest"]
        self.assertEqual(empty["totalMessages"], 0)
        self.assertEqual(empty["scopeHash"], hashlib.sha256(b"").hexdigest())
        self.assertEqual(self.pages(base, empty), [])

    def test_whole_conversation_not_twenty_ui_pages_and_no_keyword_inheritance(self):
        base = self.source(count=2105)
        self.context.ai_scopes.limits = replace(self.context.ai_scopes.limits, batch_size=128)
        result = self.finish(base)["manifest"]
        self.assertEqual(len(self.pages(base, result)), 2105)
        with self.assertRaises(worker.WorkerError):
            worker.handle_prepare_ai_scope(self.initial(base, query="synthetic 1"), self.context)

    def test_long_unicode_escaped_content_fragments_no_loss_and_evidence_paging(self):
        text = ('中😀\x01\\"\n' * 45_000)
        base = self.source("offline", count=1, content=text)
        self.context.request_id = '\\"' * 128
        manifest = self.finish(base)["manifest"]
        items = self.pages(base, manifest)
        self.assertGreater(len(items), 1)
        self.assertEqual("".join(item["content"] for item in items), text)
        self.assertEqual([item["fragmentIndex"] for item in items], list(range(len(items))))
        self.assertTrue(all(item["fragmentCount"] == len(items) for item in items))
        self.assertEqual(self.pages(base, manifest, refIds=["M000001"]), items)
        self.assert_hash(manifest, items)
        self.assertEqual(set(items[0]), {"refId", "fragmentIndex", "fragmentCount", "sender", "timestamp", "kind", "content"})

    def test_selection_duplicate_ids_same_content_and_page_release(self):
        base = self.source("wechat4", count=25, content="identical")
        first = worker.handle_get_messages_page({**base, "conversationId": "c", "limit": 1, "order": "asc"}, self.context)
        next_page = worker.handle_get_messages_page({**base, "pageSessionId": first["pageSessionId"],
            "cursor": first["nextCursor"], "limit": 1}, self.context)
        self.assertEqual(first["items"][0]["id"], next_page["items"][0]["id"])
        tokens = [first["items"][0]["rowToken"], next_page["items"][0]["rowToken"]]
        self.assertNotEqual(*tokens)
        self.context.wechat._cursor_sessions.clear()
        manifest = self.finish(base, self.initial(base, mode="selection", rowTokens=tokens))["manifest"]
        self.assertEqual(manifest["totalMessages"], 2)
        state = self.context.ai_scopes.scopes[manifest["scopeId"]]
        self.assertNotEqual(state.identities["M000001"].sort_key, state.identities["M000002"].sort_key)
        self.assertEqual(len(self.pages(base, manifest)), 2)

    def test_memory_cursor_and_keyword_row_tokens_survive_page_cache_release(self):
        for name in ("demo", "offline"):
            with self.subTest(name=name):
                self.context.ai_scopes.clear()
                base = self.source(name)
                page = worker.handle_get_messages_page({**base, "conversationId": "c", "limit": 3}, self.context)
                keyword = worker.handle_get_messages_page({**base, "conversationId": "c", "query": "synthetic 1", "limit": 3}, self.context)
                tokens = [page["items"][0]["rowToken"], keyword["items"][0]["rowToken"]]
                worker._clear_keyword_pages(self.context)
                provider = self.context.demo_page_provider if name == "demo" else self.context.offline_page_provider
                provider._page_sessions.clear()
                manifest = self.finish(base, self.initial(base, mode="selection", rowTokens=tokens))["manifest"]
                self.assertEqual(manifest["totalMessages"], 2)

    def test_live_keyword_and_legacy_preview_tokens(self):
        base = self.source("wechat4")
        keyword = worker.handle_get_messages_page({**base, "conversationId": "c", "query": "synthetic", "limit": 2}, self.context)
        legacy = worker.handle_get_messages({"source": "wechat4", "conversationId": "c", "limit": 2}, self.context)
        for page in (keyword, legacy):
            manifest = self.finish(base, self.initial(base, mode="selection", rowTokens=[page["items"][0]["rowToken"]]))["manifest"]
            self.assertEqual(manifest["totalMessages"], 1)

    def test_expired_token_all_fail_never_partial_and_registry_eviction(self):
        base = self.source("offline")
        self.context.ai_scopes.limits = replace(self.context.ai_scopes.limits, max_row_tokens=2)
        page = worker.handle_get_messages_page({**base, "conversationId": "c", "limit": 3}, self.context)
        self.assertEqual(len(self.context.ai_scopes.rows), 2)
        tokens = [item["rowToken"] for item in page["items"]]
        with self.assertRaises(AiScopeError) as error:
            self.finish(base, self.initial(base, mode="selection", rowTokens=tokens))
        self.assertEqual(error.exception.code, "AI_SELECTION_EXPIRED")
        self.assertEqual(len(self.context.ai_scopes.preparations), 0)

    def test_partial_coverage_and_no_media_network_export_or_tasks(self):
        base = self.source("wechat4", count=0)
        # Separate fixture with XML, unknown and voice records.
        self.context.wechat.close()
        factory = SyntheticSourceFactory(self.root)
        factory.add_shard("pure.db", {"c": [
            {"create_time": 1795478400, "local_type": 49, "content": "<msg><appmsg><type>999</type><title>未知卡片</title></appmsg></msg>"},
            {"create_time": 1795478401, "local_type": 34, "content": "<msg><voicemsg voicelength='1000'/></msg>"},
            {"create_time": 1795478402, "local_type": 3, "content": "image"},
        ]})
        self.context.wechat = factory.source()
        self.addCleanup(self.context.wechat.close)
        for name in ("_images", "_voices", "_transcripts"):
            mock = Mock()
            mock.resolve.side_effect = AssertionError("media forbidden")
            mock.load.side_effect = AssertionError("transcript forbidden")
            setattr(self.context.wechat, name, mock)
        with patch("socket.create_connection", side_effect=AssertionError("network forbidden")), patch.object(
                self.context.wechat, "get_messages", side_effect=AssertionError("export path forbidden")), patch.object(
                worker, "_task_service", side_effect=AssertionError("task forbidden")):
            manifest = self.finish(base, self.initial(base, includeTranscripts=True))["manifest"]
            items = self.pages(base, manifest)
            worker.handle_get_ai_message_context({**base, "scopeId": manifest["scopeId"], "refId": "M000002"}, self.context)
        self.assertFalse(manifest["coverage"]["complete"])
        self.assertGreater(manifest["coverage"]["partialMessages"], 0)
        self.assertTrue(all("transcript" not in item for item in items))
        for name in ("_images", "_voices", "_transcripts"):
            getattr(self.context.wechat, name).resolve.assert_not_called()
            getattr(self.context.wechat, name).load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
