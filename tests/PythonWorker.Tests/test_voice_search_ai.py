"""Existing-text-only search/AI integration against authored SQLite rows."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from synthetic_messages import ROOT, SyntheticSourceFactory
from wechat_context_exporter.voice import VoiceTranscriptCache
from wechat_memory.transcript_index import TranscriptIndex
import worker


class VoiceSearchAiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.factory = SyntheticSourceFactory(self.root)
        self.factory.add_shard("message_0.db", {"c": [
            {"create_time": 1795478400 + i, "local_id": i + 1, "server_id": 7, "local_type": 34,
             "content": '<msg><voicemsg voicelength="1000"/></msg>'} for i in range(2)]})
        self.source = self.factory.source()
        self.addCleanup(self.source.close)
        self.cache = VoiceTranscriptCache(self.root / "cache")
        self.source._transcripts = self.cache
        self.source._transcript_index = TranscriptIndex(self.cache.root, "authored-account")
        self.source.voice_available = True
        self.audio = []
        for i in range(2):
            audio = self.root / f"authored-{i}.silk"; audio.write_bytes(f"authored {i}".encode())
            self.cache.save(audio, f"独立转写关键词{i}", "small")
            self.audio.append(audio)
        self.source._voices = Mock()
        self.source._voices.resolve.side_effect = lambda db, conversation, local, server: self.audio[local - 1]
        self.context = worker.Context(str(ROOT / "demo/conversations.json"))
        self.context.wechat = self.source
        worker._activate_source(self.context, "wechat4", force=True)
        self.addCleanup(self.context.ai_scopes.clear)
        self.addCleanup(self.context.search_cache.clear)
        self.source.get_messages("c", start_epoch=None, end_epoch_exclusive=None,
                                 query=None, offset=0, limit=10)
        self.source._voices.resolve.side_effect = AssertionError("search must not recover audio")

    def payload(self, **extra):
        return {"source": "wechat4", "sourceSessionId": self.context.source_session_id, **extra}

    def prepare(self, include, **extra):
        result = worker.handle_prepare_ai_scope(self.payload(conversationId="c", mode="conversation",
            includeTranscripts=include, **extra), self.context)
        while result["status"] == "preparing":
            result = worker.handle_prepare_ai_scope(self.payload(prepareId=result["prepareId"],
                continuationToken=result["continuationToken"]), self.context)
        manifest = result["manifest"]
        page = worker.handle_get_ai_scope_page(self.payload(scopeId=manifest["scopeId"], cursor=None, limit=100), self.context)
        return manifest, page["items"]

    def test_explicit_search_finds_transcripts_after_audio_removed_and_reopen(self):
        for path in self.audio:
            path.unlink()
        plain = worker.handle_search_messages(self.payload(query="独立转写关键词"), self.context)
        self.assertEqual(plain["total"], 0)
        found = worker.handle_search_messages(self.payload(query="关键词1", includeTranscripts=True), self.context)
        self.assertEqual(found["total"], 1)
        self.assertIn("transcript", found["items"][0]["matchedFields"])
        context = worker.handle_get_message_context(self.payload(searchId=found["searchId"],
            hitId=found["items"][0]["hitId"], before=0, after=0), self.context)
        self.assertEqual(context["items"][0]["transcript"], "独立转写关键词1")
        self.assertNotIn("关键词", context["items"][0]["content"])
        reopened = self.factory.source()
        self.addCleanup(reopened.close)
        reopened._transcripts = VoiceTranscriptCache(self.cache.root)
        reopened._transcript_index = TranscriptIndex(self.cache.root, "authored-account")
        self.context.wechat = reopened
        worker._activate_source(self.context, "wechat4", force=True)
        self.assertEqual(worker.handle_search_messages(self.payload(query="关键词1", includeTranscripts=True),
                                                       self.context)["total"], 1)
        reopened._transcript_index = TranscriptIndex(self.cache.root, "different-account")
        self.assertEqual(worker.handle_search_messages(self.payload(query="关键词1", includeTranscripts=True),
                                                       self.context)["total"], 0)

    def test_ai_opt_in_contains_transcript_but_opt_out_never_reads_index_or_leaks_text(self):
        with patch.object(self.source._transcript_index, "fingerprint", side_effect=AssertionError("opt out read")):
            manifest, fragments = self.prepare(False)
            self.assertNotIn("关键词", str(fragments))
            result = worker.handle_get_ai_message_context(self.payload(scopeId=manifest["scopeId"],
                refId=fragments[0]["refId"], before=0, after=0), self.context)
            self.assertNotIn("关键词", str(result))
        manifest, fragments = self.prepare(True)
        self.assertEqual([item["transcript"] for item in fragments], ["独立转写关键词0", "独立转写关键词1"])
        result = worker.handle_get_ai_message_context(self.payload(scopeId=manifest["scopeId"],
            refId=fragments[1]["refId"], before=0, after=0), self.context)
        self.assertEqual(result["items"][0]["transcript"], "独立转写关键词1")
        self.assertEqual(result["items"][0]["id"], "7")

    def test_changing_text_invalidates_old_search_and_ai_range(self):
        found = worker.handle_search_messages(self.payload(query="关键词1", includeTranscripts=True), self.context)
        manifest, _ = self.prepare(True)
        self.cache.save(self.audio[1], "修改后的转写", "small")
        with self.assertRaises(Exception) as failure:
            worker.handle_search_messages(self.payload(searchId=found["searchId"]), self.context)
        self.assertEqual(failure.exception.code, "SEARCH_SOURCE_CHANGED")
        with self.assertRaises(worker.WorkerError) as failure:
            worker.handle_get_ai_scope_page(self.payload(scopeId=manifest["scopeId"], cursor=None), self.context)
        self.assertEqual(failure.exception.code, "AI_SCOPE_STALE")

    def test_unavailable_audio_remains_a_voice_candidate_and_is_counted(self):
        self.source._voices.resolve.side_effect = None
        self.source._voices.resolve.return_value = None
        messages = self.source.get_messages("c", start_epoch=None, end_epoch_exclusive=None,
                                            query=None, offset=0, limit=10).items
        from wechat_memory.voice_backend import VoiceTranscriber
        with patch("wechat_memory.voice_backend._open_engine") as opened:
            report = VoiceTranscriber(cache=self.cache, model_root=self.root).transcribe_batch(messages)
        self.assertEqual((report.voice_total, report.unavailable, report.succeeded), (2, 2, 0))
        opened.assert_not_called()

    def test_ai_selection_keeps_physical_identity_with_duplicate_public_ids(self):
        self.source._voices.resolve.side_effect = lambda db, conversation, local, server: self.audio[local - 1]
        preview = worker.handle_get_messages_page(self.payload(conversationId="c", limit=2, order="asc"), self.context)
        token = preview["items"][1]["rowToken"]
        self.source._voices.resolve.side_effect = AssertionError("AI must not read media")
        prepared = worker.handle_prepare_ai_scope(self.payload(conversationId="c", mode="selection",
            startDate=None, endDate=None, includeTranscripts=True, rowTokens=[token]), self.context)
        manifest = prepared["manifest"]
        page = worker.handle_get_ai_scope_page(self.payload(scopeId=manifest["scopeId"], cursor=None), self.context)
        self.assertEqual(len(page["items"]), 1)
        self.assertEqual(page["items"][0]["transcript"], "独立转写关键词1")

    def test_writing_cache_cannot_be_prepared_as_stable_text(self):
        original = self.cache._atomic_text
        def during_write(target, value):
            with self.assertRaises(Exception) as failure:
                worker.handle_search_messages(self.payload(query="关键词", includeTranscripts=True), self.context)
            self.assertEqual(failure.exception.code, "SEARCH_SOURCE_CHANGED")
            original(target, value)
        with patch.object(self.cache, "_atomic_text", side_effect=during_write):
            self.cache.save(self.audio[0], "更新的合成文本", "small")


if __name__ == "__main__":
    unittest.main()
