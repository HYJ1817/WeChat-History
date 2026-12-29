"""Synthetic voice cache/backend/worker contract regressions."""
from __future__ import annotations

import json
import hashlib
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "src/PythonWorker", ROOT / "src/PythonWorker/vendor"):
    sys.path.insert(0, str(path))
from wechat_context_exporter.voice import VoiceTranscriptCache, audio_fingerprint
from wechat_context_exporter.models import Message, MessageType
import worker


class TranscriptCacheTests(unittest.TestCase):
    def test_models_have_independent_caches_and_latest_remains_displayable(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            audio = root / "synthetic.silk"; audio.write_bytes(b"synthetic")
            cache = VoiceTranscriptCache(root / "cache")
            cache.save(audio, "模型甲结果", "small")
            cache.save(audio, "模型乙结果", "tinyasr@revision:zh-Hans")
            self.assertEqual(cache.load(audio, "small"), "模型甲结果")
            self.assertEqual(cache.load(audio, "tinyasr@revision:zh-Hans"), "模型乙结果")
            self.assertEqual(cache.load(audio), "模型乙结果")

    def test_legacy_small_cache_remains_readable(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            audio = root / "synthetic.silk"; audio.write_bytes(b"synthetic")
            (root / (audio_fingerprint(audio) + ".json")).write_text(
                json.dumps({"model": "small", "transcript": "旧结果"}), encoding="utf-8")
            cache = VoiceTranscriptCache(root)
            self.assertEqual(cache.load(audio, "small"), "旧结果")
            self.assertIsNone(cache.load(audio, "tinyasr@revision:zh-Hans"))


class BackendTests(unittest.TestCase):
    def setUp(self):
        from wechat_memory import voice_backend
        self.backend = voice_backend

    def message(self, root, transcript="旧模型结果"):
        audio = root / "synthetic.silk"; audio.write_bytes(b"synthetic")
        return Message("m", "c", "synthetic", datetime.now(timezone.utc), MessageType.VOICE,
                       "[语音]", audio_path=audio, transcript=transcript)

    def test_profile_default_and_unknown_model(self):
        self.assertEqual(self.backend.get_profile(None).id, "whisper-small")
        for bad in ("", "small", "../model", True, {}, "tinyasr-en"):
            with self.subTest(bad=bad), self.assertRaises(self.backend.VoiceError) as error:
                self.backend.get_profile(bad)
            self.assertEqual(error.exception.code, "INVALID_ARGUMENT")

    def test_old_message_text_does_not_bypass_selected_engine_and_a_b_a_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); message = self.message(root)
            cache = VoiceTranscriptCache(root / "cache")
            a = self.backend.get_profile("tinyasr-zh"); b = self.backend.get_profile("tinyasr-yue")
            engine = Mock(); engine.transcribe_wav.side_effect = ["普通话结果", "粤语结果"]
            with patch.object(self.backend, "_open_engine", return_value=engine) as opened, \
                    patch.object(self.backend, "decode_silk_to_wav"):
                results = [self.backend.VoiceTranscriber(profile=p, cache=cache, model_root=root)
                           .transcribe_messages([message])[0].transcript for p in (a, b, a)]
            self.assertEqual(results, ["普通话结果", "粤语结果", "普通话结果"])
            self.assertEqual(opened.call_count, 2)
            self.assertEqual(engine.close.call_count, 2)

    def test_empty_output_is_not_cached_as_recognized_speech(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); message = self.message(root, transcript=None)
            cache = VoiceTranscriptCache(root / "cache")
            profile = self.backend.get_profile("tinyasr-zh")
            engine = Mock(); engine.transcribe_wav.return_value = ""
            with patch.object(self.backend, "_open_engine", return_value=engine), \
                    patch.object(self.backend, "decode_silk_to_wav"):
                result = self.backend.VoiceTranscriber(profile=profile, cache=cache, model_root=root).transcribe_messages([message])[0]
            self.assertIsNone(result.transcript)
            self.assertIsNone(cache.load(message.voice_path, profile.cache_key))
            self.assertIn("未识别", result.content)

    def test_cancel_before_first_audio_does_not_load_engine(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); message = self.message(root, transcript=None)
            with patch.object(self.backend, "_open_engine") as opened:
                result = self.backend.VoiceTranscriber(profile=self.backend.get_profile("tinyasr-zh"),
                    cache=VoiceTranscriptCache(root / "cache"), model_root=root).transcribe_messages([message], cancelled=lambda: True)
            self.assertIsNone(result[0].transcript)
            opened.assert_not_called()

    def test_missing_whisper_weights_cannot_trigger_an_implicit_download(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(self.backend.tinyasr, "urlopen") as request:
            with self.assertRaises(self.backend.VoiceError) as error:
                self.backend._open_engine(self.backend.get_profile("whisper-small"), Path(folder))
            self.assertEqual(error.exception.code, "MODEL_NOT_READY")
            request.assert_not_called()

    def test_status_rejects_an_unrelated_directory_as_an_installed_model(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(self.backend.tinyasr, "urlopen") as request:
            root = Path(folder)
            (root / "unrelated-file").write_text("unrelated", encoding="utf-8")
            for model in ("whisper-small", "tinyasr-zh", "tinyasr-yue"):
                result = self.backend.voice_status(self.backend.get_profile(model), root)
                self.assertFalse(result["installed"])
                self.assertTrue(result["requiresDownload"])
            request.assert_not_called()

    def batch_messages(self, root, count=3):
        messages = []
        for index in range(count):
            audio = root / f"synthetic-{index}.silk"
            audio.write_bytes(f"synthetic-{index}".encode())
            messages.append(Message(f"m{index}", "c", "synthetic", datetime.now(timezone.utc),
                                    MessageType.VOICE, "[语音]", audio_path=audio))
        return messages

    def test_bad_audio_does_not_stop_following_messages_and_only_failed_item_is_retryable(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); messages = self.batch_messages(root)
            cache = VoiceTranscriptCache(root / "cache")
            engine = Mock()
            engine.transcribe_wav.side_effect = ["第一条", self.backend.VoiceError(
                "TRANSCRIBE_FAILED", "不能包含任意异常细节"), "第三条"]
            transcriber = self.backend.VoiceTranscriber(cache=cache, model_root=root)
            with patch.object(self.backend, "_open_engine", return_value=engine), \
                    patch.object(self.backend, "decode_silk_to_wav"):
                report = transcriber.transcribe_batch(messages)
            self.assertEqual((report.voice_total, report.succeeded, report.cached, report.failed), (3, 2, 0, 1))
            self.assertEqual(report.retry_indices, [1])
            self.assertEqual(report.failures[0].code, "TRANSCRIBE_FAILED")
            self.assertIsNone(report.messages[1].transcript)
            self.assertEqual(report.messages[2].transcript, "第三条")
            self.assertIsNone(cache.load(messages[1].voice_path))
            self.assertEqual(cache.load(messages[2].voice_path), "第三条")
            engine.close.assert_called_once()

    def test_decode_failure_and_empty_result_have_separate_counts(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); messages = self.batch_messages(root)
            engine = Mock(); engine.transcribe_wav.side_effect = ["", "第三条"]
            with patch.object(self.backend, "_open_engine", return_value=engine), \
                    patch.object(self.backend, "decode_silk_to_wav", side_effect=[ValueError("bad"), None, None]):
                report = self.backend.VoiceTranscriber(cache=VoiceTranscriptCache(root / "cache"),
                    model_root=root).transcribe_batch(messages)
            self.assertEqual((report.failed, report.empty, report.succeeded), (1, 1, 1))
            self.assertEqual(report.failures[0].code, "AUDIO_DECODE_FAILED")

    def test_cancel_finishes_current_item_and_resume_uses_success_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); messages = self.batch_messages(root)
            cache = VoiceTranscriptCache(root / "cache")
            stop = False
            def recognize(_):
                nonlocal stop
                stop = True
                return "第一条"
            engine = Mock(); engine.transcribe_wav.side_effect = recognize
            transcriber = self.backend.VoiceTranscriber(cache=cache, model_root=root)
            with patch.object(self.backend, "_open_engine", return_value=engine), \
                    patch.object(self.backend, "decode_silk_to_wav"):
                report = transcriber.transcribe_batch(messages, cancelled=lambda: stop)
                self.assertTrue(report.cancelled)
                self.assertEqual(report.succeeded, 1)
                self.assertEqual(report.retry_indices, [1, 2])
                engine.transcribe_wav.side_effect = ["第二条", "第三条"]
                resumed = transcriber.transcribe_batch(messages)
            self.assertEqual((resumed.cached, resumed.succeeded, resumed.failed), (1, 2, 0))
            self.assertEqual(engine.transcribe_wav.call_count, 3)
            self.assertEqual(engine.close.call_count, 2)

    def test_model_and_cache_write_failures_remain_batch_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); messages = self.batch_messages(root)
            cache = VoiceTranscriptCache(root / "cache")
            transcriber = self.backend.VoiceTranscriber(cache=cache, model_root=root)
            with patch.object(self.backend, "_open_engine", side_effect=self.backend.VoiceError(
                    "MODEL_NOT_READY", "model missing")):
                with self.assertRaises(self.backend.VoiceError) as failure:
                    transcriber.transcribe_batch(messages)
                self.assertEqual(failure.exception.code, "MODEL_NOT_READY")
            engine = Mock(); engine.transcribe_wav.return_value = "第一条"
            with patch.object(self.backend, "_open_engine", return_value=engine), \
                    patch.object(self.backend, "decode_silk_to_wav"), \
                    patch.object(cache, "save", side_effect=OSError("private-path")):
                with self.assertRaises(self.backend.VoiceError) as failure:
                    transcriber.transcribe_batch(messages)
            self.assertEqual(failure.exception.code, "TRANSCRIPT_CACHE_FAILED")
            self.assertNotIn("private-path", failure.exception.message)
            engine.close.assert_called_once()


class WorkerVoiceTests(unittest.TestCase):
    def test_unknown_model_and_absent_consent_fail_before_network_or_source(self):
        context = worker.Context(worker.load_demo(ROOT / "demo/conversations.json"))
        for handler in (worker.handle_voice_status, worker.handle_prepare_voice_model, worker.handle_transcribe_messages):
            with self.subTest(handler=handler.__name__), self.assertRaises(worker.WorkerError) as error:
                handler({"model": "unknown", "consent": True}, context)
            self.assertEqual(error.exception.code, "INVALID_ARGUMENT")
        with self.assertRaises(worker.WorkerError) as error:
            worker.handle_prepare_voice_model({"model": "tinyasr-zh"}, context)
        self.assertEqual(error.exception.code, "CONSENT_REQUIRED")

    def test_retry_token_retries_only_original_failures_and_rejects_scope_substitution(self):
        from wechat_memory import voice_backend as backend
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            messages = BackendTests().batch_messages(root)
            cache = VoiceTranscriptCache(root / "cache")
            context = worker.Context(str(ROOT / "demo/conversations.json"))
            source = Mock(); source.voice_available = True
            context.wechat = source
            worker._activate_source(context, "wechat4", force=True)
            source.transcribe.side_effect = lambda items, **kwargs: backend.VoiceTranscriber(
                cache=cache, model_root=root, profile=kwargs["profile"]).transcribe_batch(items,
                    cancelled=kwargs["cancelled"], progress=kwargs["progress"])
            engine = Mock()
            engine.transcribe_wav.side_effect = ["第一条", backend.VoiceError("TRANSCRIBE_FAILED", "failure"), "第三条", "第二条"]
            with patch.object(worker, "_real_export_models", return_value=(Mock(), messages)) as read, \
                    patch.object(backend, "_open_engine", return_value=engine), patch.object(backend, "decode_silk_to_wav"):
                first = worker.handle_transcribe_messages({"source": "wechat4", "conversationId": "c"}, context)
                self.assertEqual((first["succeeded"], first["failed"], first["voiceTotal"]), (2, 1, 3))
                with self.assertRaises(worker.WorkerError) as failure:
                    worker.handle_retry_voice_transcription({"retryToken": first["retryToken"], "model": "tinyasr-yue"}, context)
                self.assertEqual(failure.exception.code, "INVALID_ARGUMENT")
                second = worker.handle_retry_voice_transcription({"retryToken": first["retryToken"]}, context)
                self.assertEqual((second["voiceTotal"], second["succeeded"], second["failed"]), (1, 1, 0))
                self.assertIsNone(second["retryToken"])
                read.assert_called_once()
                self.assertEqual(engine.transcribe_wav.call_count, 4)
                with self.assertRaises(worker.WorkerError):
                    worker.handle_retry_voice_transcription({"retryToken": first["retryToken"]}, context)

    def test_cancel_marker_stops_after_current_audio_and_source_change_invalidates_resume(self):
        from wechat_memory import voice_backend as backend
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"WECHAT_MEMORY_TEMP_ROOT": folder}):
            root = Path(folder); messages = BackendTests().batch_messages(root)
            context = worker.Context(str(ROOT / "demo/conversations.json")); context.request_id = "../opaque-request"
            source = Mock(); source.voice_available = True; context.wechat = source
            worker._activate_source(context, "wechat4", force=True)
            self.assertFalse(context.voice_cancelled())
            def recognize(_):
                marker = root / "voice-cancel" / hashlib.sha256(context.request_id.encode()).hexdigest()
                marker.parent.mkdir(exist_ok=True); marker.touch()
                return "已经完成"
            engine = Mock(); engine.transcribe_wav.side_effect = recognize
            source.transcribe.side_effect = lambda items, **kwargs: backend.VoiceTranscriber(
                cache=VoiceTranscriptCache(root / "cache"), model_root=root).transcribe_batch(
                    items, cancelled=kwargs["cancelled"])
            with patch.object(worker, "_real_export_models", return_value=(Mock(), messages)), \
                    patch.object(backend, "_open_engine", return_value=engine), patch.object(backend, "decode_silk_to_wav"):
                result = worker.handle_transcribe_messages({"source": "wechat4", "conversationId": "c"}, context)
            self.assertTrue(result["cancelled"])
            self.assertEqual((result["succeeded"], result["unprocessed"]), (1, 2))
            worker._activate_source(context, "demo", force=True)
            with self.assertRaises(worker.WorkerError) as failure:
                worker.handle_retry_voice_transcription({"retryToken": result["retryToken"]}, context)
            self.assertEqual(failure.exception.code, "VOICE_RETRY_EXPIRED")


if __name__ == "__main__":
    unittest.main()
