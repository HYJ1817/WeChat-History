"""Worker action integration on authored JSON and synthetic plaintext SQLite."""
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src/PythonWorker"), str(ROOT / "src/PythonWorker/vendor")]
import worker
from synthetic_messages import SyntheticSourceFactory
from wechat_memory.transcript_index import TranscriptIndex
from wechat_context_exporter.voice import VoiceTranscriptCache


class WorkspaceProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.context = worker.Context(str(ROOT / "demo/conversations.json"), jobs_dir=str(self.root / "jobs"))

    def call(self, command, **payload):
        return worker.HANDLERS[command]({"source": self.context.active_source,
            "sourceSessionId": self.context.source_session_id, **payload}, self.context)

    def test_notes_round_trip_reopen_and_stale_token_and_invalid_fields(self):
        preview = self.call("get_messages_page", conversationId="demo-chat-001", limit=2, order="asc")
        token = preview["items"][0]["rowToken"]
        details = self.call("get_message_details", rowToken=token)
        self.assertFalse(details["canPlay"])
        saved = self.call("save_message_annotation", rowToken=token, favorite=True, tags=["待办"], note="合成备注",
                          expectedRevision=details["annotation"]["revision"])["annotation"]
        listed = self.call("list_message_annotations", query="待办")
        self.assertEqual(listed["total"], 1)
        opened = self.call("open_message_annotation", entryId=saved["entryId"])
        self.assertEqual(opened["message"]["id"], preview["items"][0]["id"])
        self.assertTrue(opened["message"]["rowToken"])
        # New worker: the source-scoped note survives; old row tokens do not.
        self.context = worker.Context(str(ROOT / "demo/conversations.json"), jobs_dir=str(self.root / "jobs"))
        self.assertEqual(self.call("list_message_annotations")["total"], 1)
        self.call("update_message_annotation", entryId=saved["entryId"], favorite=False, tags=[], note="",
                  expectedRevision=saved["revision"])
        self.assertEqual(self.call("list_message_annotations")["total"], 0)
        with self.assertRaises(Exception):
            self.call("get_message_details", rowToken=token)
        with self.assertRaises(worker.WorkerError):
            self.call("save_message_annotation", rowToken=token, audioPath="private", favorite=True, tags=[], note="")

    def test_archive_repeated_and_prevents_input_overwrite(self):
        path = self.root / "archive.json"
        one = self.call("archive_conversation", conversationId="demo-chat-001", outputPath=str(path))
        two = self.call("archive_conversation", conversationId="demo-chat-001", outputPath=str(path))
        self.assertEqual((one["added"], two["added"], two["unchanged"], two["total"]), (12, 0, 12, 12))
        with self.assertRaises(worker.WorkerError):
            self.call("archive_conversation", conversationId="demo-chat-001", outputPath=self.context.demo_path)


class LiveWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        factory = SyntheticSourceFactory(self.root)
        factory.add_shard("message_0.db", {"c": [
            {"create_time": 1795478400 + i, "local_id": i + 1, "server_id": 7, "local_type": 34,
             "content": '<msg><voicemsg voicelength="1000"/></msg>'} for i in range(2)]})
        self.source = factory.source()
        self.addCleanup(self.source.close)
        self.cache = VoiceTranscriptCache(self.root / "cache", correction_namespace="authored-a")
        self.source._transcripts = self.cache
        self.source._transcript_index = TranscriptIndex(self.cache.root, "authored-a")
        self.source.voice_available = True
        self.audio = []
        for i in range(2):
            path = self.root / f"authored-{i}.silk"
            path.write_bytes(f"authored-{i}".encode())
            self.cache.save(path, f"模型原文{i}", "small")
            self.audio.append(path)
        self.source._voices = Mock()
        self.source._voices.resolve.side_effect = lambda db, conv, local, server: self.audio[local - 1]
        self.context = worker.Context(str(ROOT / "demo/conversations.json"), jobs_dir=str(self.root / "jobs"))
        self.context.wechat = self.source
        worker._activate_source(self.context, "wechat4", force=True)
        preview = self.call("get_messages_page", conversationId="c", limit=2, order="asc")
        self.tokens = [item["rowToken"] for item in preview["items"]]

    def call(self, command, **payload):
        return worker.HANDLERS[command]({"source": "wechat4", "sourceSessionId": self.context.source_session_id,
                                         **payload}, self.context)

    def test_correction_does_not_recover_media_affects_search_and_reset_preserves_model(self):
        self.source._voices.resolve.side_effect = AssertionError("correction must not recover media")
        details = self.call("get_message_details", rowToken=self.tokens[1])
        self.assertTrue(details["canCorrect"])
        self.assertEqual(details["originalTranscript"], "模型原文1")
        self.call("correct_voice_transcript", rowToken=self.tokens[1], text="人工校正关键词",
                  expectedRevision=details["transcriptRevision"])
        found = self.call("search_messages", query="人工校正关键词", includeTranscripts=True)
        self.assertEqual(found["total"], 1)
        self.assertEqual(self.cache.load(self.audio[0]), "模型原文0")
        self.assertEqual(self.cache.load(self.audio[1], "small"), "模型原文1")
        self.source._voices.resolve.side_effect = lambda db, conv, local, server: self.audio[local - 1]
        fresh = self.call("get_messages_page", conversationId="c", limit=2, order="asc")
        token = fresh["items"][1]["rowToken"]
        details = self.call("get_message_details", rowToken=token)
        self.assertTrue(details["isCorrected"])
        self.call("correct_voice_transcript", rowToken=token, text=None,
                  expectedRevision=details["transcriptRevision"])
        self.assertEqual(self.cache.load(self.audio[1]), "模型原文1")

    def test_duplicate_ids_notes_are_distinct_and_reopen(self):
        keys = []
        for token in self.tokens:
            saved = self.call("save_message_annotation", rowToken=token, favorite=True, tags=[], note="独立备注",
                              expectedRevision=None)["annotation"]
            keys.append(saved["entryId"])
        self.assertNotEqual(*keys)
        self.assertEqual(self.call("list_message_annotations")["total"], 2)
        for key in keys:
            self.assertEqual(self.call("open_message_annotation", entryId=key)["message"]["id"], "7")

    def test_correction_editor_refuses_a_mixed_cache_revision(self):
        with patch.object(self.cache, "revision", side_effect=["first", "changed"]):
            with self.assertRaises(worker.WorkerError) as failure:
                self.call("get_message_details", rowToken=self.tokens[0])
        self.assertEqual(failure.exception.code, "VOICE_CORRECTION_CONFLICT")

    def test_playback_is_explicit_bound_to_row_and_deleted_on_release_or_source_change(self):
        playback = self.root / "private"
        def decode(source, destination, sample_rate):
            destination.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(destination), "wb") as audio:
                audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(sample_rate)
                audio.writeframes(b"\0\0" * sample_rate)
        with patch("wechat_memory.message_workspace.get_worker_temp_root", return_value=playback), \
             patch.object(worker.voice_backend, "decode_silk_to_wav", side_effect=decode) as decoder:
            prepared = self.call("prepare_voice_playback", rowToken=self.tokens[1])
            self.assertEqual(decoder.call_args.args[0], self.audio[1])
            path = Path(prepared["path"])
            self.assertTrue(path.is_file())
            self.call("release_voice_playback", playbackId=prepared["playbackId"])
            self.assertFalse(path.exists())
            prepared = self.call("prepare_voice_playback", rowToken=self.tokens[0])
            worker._activate_source(self.context, "demo", force=True)
            self.assertFalse(Path(prepared["path"]).exists())

    def test_archive_duplicate_ids_and_correction_update_do_not_add_rows(self):
        path = self.root / "archive.json"
        first = self.call("archive_conversation", conversationId="c", outputPath=str(path), includeTranscripts=True)
        self.assertEqual(first["total"], 2)
        details = self.call("get_message_details", rowToken=self.tokens[1])
        self.call("correct_voice_transcript", rowToken=self.tokens[1], text="校正归档",
                  expectedRevision=details["transcriptRevision"])
        second = self.call("archive_conversation", conversationId="c", outputPath=str(path), includeTranscripts=True)
        self.assertEqual((second["added"], second["updated"], second["total"]), (0, 1, 2))
