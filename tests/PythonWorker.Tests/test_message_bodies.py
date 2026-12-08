"""Bounded preview and full-body identity tests using generated local sources only."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src/PythonWorker"), str(ROOT / "src/PythonWorker/vendor")]
import worker
from wechat_memory.message_bodies import BODY_CHUNK_CHARACTERS, PREVIEW_CHARACTERS, body_hash
from synthetic_messages import SyntheticSourceFactory


class MessageBodyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="wechat-body-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.text = ('中文🙂\x01\n\\"' * 60000) + "ONLY_AT_TAIL"
        self.path = self.root / "synthetic.json"
        self.path.write_text(json.dumps({"version": 2, "conversations": [{"id": "c", "name": "Synthetic",
            "kind": "direct", "messages": [{"id": "same", "archive_id": f"row-{i}", "sender": "Synthetic",
            "timestamp": "2026-01-01T00:00:00Z", "type": "text", "content": self.text + str(i),
            "transcript": self.text[::-1]} for i in range(2)]}]}), encoding="utf-8")
        self.ctx = worker.Context(str(self.path), jobs_dir=str(self.root / "jobs"))
        worker.handle_import_json({"path": str(self.path)}, self.ctx)
        self.addCleanup(self.ctx.ai_scopes.clear)
        self.addCleanup(self.ctx.keyword_page_cache.clear)

    def page(self, **extra):
        return worker.handle_get_messages_page({"source": "offline", "sourceSessionId": self.ctx.source_session_id,
            "conversationId": "c", "limit": 50, "bodyPreview": True, **extra}, self.ctx)

    def request(self, item, **extra):
        return worker.handle_get_message_body({"source": "offline", "sourceSessionId": self.ctx.source_session_id,
            "rowToken": item["rowToken"], "field": "content", "bodyHash": item["contentHash"], **extra}, self.ctx)

    def test_oversized_page_has_bounded_previews_and_distinct_physical_handles(self):
        page = self.page()
        self.assertEqual(page["total"], 2)
        self.assertLess(len(json.dumps(page).encode()), 100000)
        self.assertEqual(len({m["rowToken"] for m in page["items"]}), 2)
        for item in page["items"]:
            self.assertEqual(len(item["content"]), PREVIEW_CHARACTERS)
            self.assertEqual(item["contentLength"], len(self.text) + 1)
            self.assertEqual(item["transcriptLength"], len(self.text))
        first = page["items"][0]
        expected = self.text + "1"  # desc uses physical tie order, not public ID
        chunks, offset = [], 0
        while True:
            part = self.request(first, offset=offset)
            self.assertLess(len(json.dumps(part).encode()), 100000)
            self.assertLessEqual(len(part["text"]), BODY_CHUNK_CHARACTERS)
            chunks.append(part["text"])
            if part["nextOffset"] is None:
                break
            self.assertGreater(part["nextOffset"], offset)
            offset = part["nextOffset"]
        self.assertEqual("".join(chunks), expected)
        self.assertEqual(first["contentHash"], body_hash(expected))
        self.assertGreater(len(json.dumps({"content": expected}, ensure_ascii=False).encode()), 1024 * 1024)
        transcript = self.request(first, field="transcript", bodyHash=first["transcriptHash"])
        self.assertEqual(transcript["text"], self.text[::-1][:BODY_CHUNK_CHARACTERS])

    def test_tail_keyword_matches_full_text_while_snapshot_retains_only_previews(self):
        page = self.page(query="ONLY_AT_TAIL")
        self.assertEqual(page["total"], 2)
        self.assertEqual(page["candidateCount"], 2)
        self.assertNotIn("ONLY_AT_TAIL", page["items"][0]["content"])
        self.assertLess(self.ctx.keyword_page_cache.bytes_used, 100000)
        self.assertTrue(self.request(page["items"][0])["text"])
        # A client cannot turn a preview snapshot into an unmarked full body.
        page = self.page(query="ONLY_AT_TAIL", limit=1)
        with self.assertRaises(worker.WorkerError) as error:
            worker.handle_get_messages_page({"source": "offline", "sourceSessionId": self.ctx.source_session_id,
                "pageSessionId": page["pageSessionId"], "cursor": page["nextCursor"], "limit": 1}, self.ctx)
        self.assertEqual(error.exception.code, "PAGE_CRITERIA_CHANGED")

    def test_legacy_opt_in_and_export_keep_complete_original_text(self):
        result = worker.handle_get_messages({"source": "offline", "conversationId": "c", "bodyPreview": True}, self.ctx)
        self.assertEqual(len(result["items"][0]["content"]), PREVIEW_CHARACTERS)
        output = self.root / "complete.json"
        worker.handle_export_json({"source": "offline", "conversationId": "c", "outputPath": str(output)}, self.ctx)
        archive = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual([m["content"] for m in archive["conversations"][0]["messages"]],
                         [self.text + "0", self.text + "1"])

    def test_body_hash_offset_and_token_are_enforced(self):
        item = self.page()["items"][0]
        for changes, code in [({"bodyHash": "0" * 64}, "MESSAGE_BODY_CHANGED"),
                              ({"offset": item["contentLength"]}, "INVALID_ARGUMENT"),
                              ({"limit": True}, "INVALID_ARGUMENT"),
                              ({"field": "attachmentPath"}, "INVALID_ARGUMENT"),
                              ({"path": str(self.path)}, "INVALID_ARGUMENT"),
                              ({"rowToken": "unknown"}, "MESSAGE_REFERENCE_EXPIRED")]:
            with self.subTest(changes=changes), self.assertRaises(Exception) as error:
                self.request(item, **changes)
            self.assertEqual(error.exception.code, code)
        self.ctx.ai_scopes.clear()
        with self.assertRaises(Exception) as error:
            self.request(item)
        self.assertEqual(error.exception.code, "MESSAGE_REFERENCE_EXPIRED")

    def test_reimport_invalidates_old_body_and_snapshot_is_not_reopened(self):
        item = self.page()["items"][0]
        session = self.ctx.source_session_id
        self.path.unlink()
        self.assertTrue(self.request(item)["text"])
        worker._activate_source(self.ctx, "offline", force=True)
        with self.assertRaises(worker.WorkerError) as error:
            worker.handle_get_message_body({"source": "offline", "sourceSessionId": session,
                "rowToken": item["rowToken"], "field": "content", "bodyHash": item["contentHash"]}, self.ctx)
        self.assertEqual(error.exception.code, "SOURCE_SESSION_CHANGED")

    def test_live_identity_and_source_change_are_checked(self):
        (self.root / "shards").mkdir()
        factory = SyntheticSourceFactory(self.root / "shards")
        factory.add_shard("a.db", {"c": [{"content": self.text, "create_time": 1795478400}]}, indexed=True)
        source = factory.source()
        self.addCleanup(source.close)
        self.ctx.wechat = source
        worker._activate_source(self.ctx, "wechat4", force=True)
        page = worker.handle_get_messages_page({"source": "wechat4", "sourceSessionId": self.ctx.source_session_id,
            "conversationId": "c", "bodyPreview": True}, self.ctx)
        item = page["items"][0]
        payload = {"source": "wechat4", "sourceSessionId": self.ctx.source_session_id,
            "rowToken": item["rowToken"], "field": "content", "bodyHash": item["contentHash"]}
        self.assertEqual(worker.handle_get_message_body(payload, self.ctx)["text"], self.text[:BODY_CHUNK_CHARACTERS])
        with patch.object(source._databases, "is_snapshot_current", return_value=False):
            with self.assertRaises(Exception) as error:
                worker.handle_get_message_body(payload, self.ctx)
        self.assertIn(error.exception.code, {"PAGE_SOURCE_CHANGED", "SEARCH_SOURCE_CHANGED"})
