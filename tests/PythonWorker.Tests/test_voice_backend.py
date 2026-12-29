"""Synthetic voice cache/backend/worker contract regressions."""
from __future__ import annotations

import json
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


if __name__ == "__main__":
    unittest.main()
