import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "src/PythonWorker"
sys.path[:0] = [str(ROOT), str(ROOT / "vendor")]
from wechat_context_exporter.voice import VoiceTranscriptCache, audio_fingerprint


class VoiceCorrectionTests(unittest.TestCase):
    def test_correction_overlays_display_and_models_retain_original_and_reset(self):
        with tempfile.TemporaryDirectory() as temp:
            audio = Path(temp) / "authored.silk"
            audio.write_bytes(b"authored")
            cache = VoiceTranscriptCache(Path(temp) / "cache")
            cache.save(audio, "模型原文", "small")
            fingerprint = audio_fingerprint(audio)
            initial = cache.revision()
            cache.set_correction(fingerprint, "人工校正")
            self.assertNotEqual(cache.revision(), initial)
            self.assertEqual(cache.load(audio), "人工校正")
            self.assertEqual(cache.load(audio, "small"), "模型原文")
            cache.save(audio, "另一模型原文", "other")
            self.assertEqual(cache.load(audio), "人工校正")
            self.assertEqual(cache.load(audio, "other"), "另一模型原文")
            audio.unlink()
            self.assertEqual(cache.load_fingerprint(fingerprint), "人工校正")
            cache.set_correction(fingerprint, None)
            self.assertEqual(cache.load_fingerprint(fingerprint), "另一模型原文")

    def test_rejects_invalid_or_excessive_correction(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = VoiceTranscriptCache(Path(temp))
            for fingerprint, value in (("../a", "x"), ("a" * 64, ""), ("a" * 64, "x" * 16001)):
                with self.subTest(value=str(value)[:30]), self.assertRaises(ValueError):
                    cache.set_correction(fingerprint, value)

    def test_manual_text_is_account_scoped_and_stale_editor_cannot_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            audio = root / "authored.silk"; audio.write_bytes(b"same authored audio")
            a = VoiceTranscriptCache(root / "cache", correction_namespace="account-a")
            b = VoiceTranscriptCache(root / "cache", correction_namespace="account-b")
            a.save(audio, "模型原文", "small")
            revision = a.revision()
            a.set_correction(audio_fingerprint(audio), "甲账号校正", expected_revision=revision)
            self.assertEqual(a.load(audio), "甲账号校正")
            self.assertEqual(b.load(audio), "模型原文")
            with self.assertRaises(ValueError):
                a.set_correction(audio_fingerprint(audio), "旧窗口覆盖", expected_revision=revision)
            self.assertEqual(a.load(audio), "甲账号校正")
