"""Synthetic persisted message/audio associations; no media or network reads."""
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "src/PythonWorker", ROOT / "src/PythonWorker/vendor"):
    sys.path.insert(0, str(path))


class TranscriptIndexTests(unittest.TestCase):
    def test_missing_index_is_read_only_and_does_not_create_directories(self):
        from wechat_memory.transcript_index import TranscriptIndex
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "missing"
            index = TranscriptIndex(root, "synthetic-account")
            self.assertEqual(index.revision(), "")
            self.assertIsNone(index.fingerprint("a" * 64))
            self.assertFalse(root.exists())

    def test_account_and_canonical_row_isolation_survive_reopen(self):
        from wechat_memory.transcript_index import TranscriptIndex
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            a = TranscriptIndex(root, "account-a")
            b = TranscriptIndex(root, "account-b")
            key, audio = "a" * 64, "b" * 64
            a.bind(key, audio)
            self.assertEqual(TranscriptIndex(root, "account-a").fingerprint(key), audio)
            self.assertIsNone(b.fingerprint(key))
            self.assertIsNone(a.fingerprint("c" * 64))
            self.assertNotEqual(a.revision(), "")
            revision = a.revision()
            a.bind(key, audio)
            self.assertEqual(a.revision(), revision)
            a.bind(key, "d" * 64)
            self.assertNotEqual(a.revision(), revision)

    def test_digest_inputs_cannot_be_paths(self):
        from wechat_memory.transcript_index import TranscriptIndex
        with tempfile.TemporaryDirectory() as folder:
            index = TranscriptIndex(Path(folder), "synthetic")
            for bad in ("../file", "A" * 64, "", "a" * 63, True):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    index.bind(bad, "b" * 64)
                with self.subTest(audio=bad), self.assertRaises(ValueError):
                    index.bind("a" * 64, bad)

    def test_cache_can_load_an_indexed_fingerprint_without_audio_and_versions_writes(self):
        from wechat_context_exporter.voice import VoiceTranscriptCache, audio_fingerprint
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            audio = root / "synthetic.silk"; audio.write_bytes(b"authored synthetic speech")
            cache = VoiceTranscriptCache(root / "cache")
            before = cache.revision()
            cache.save(audio, "合成转写", "small")
            fingerprint = audio_fingerprint(audio)
            audio.unlink()
            self.assertEqual(cache.load_fingerprint(fingerprint), "合成转写")
            self.assertEqual(cache.load_fingerprint(fingerprint, "small"), "合成转写")
            self.assertIsNone(cache.load_fingerprint(fingerprint, "different-model"))
            self.assertNotEqual(cache.revision(), before)
            self.assertFalse(cache.revision().startswith("writing:"))
            with self.assertRaises(ValueError):
                cache.load_fingerprint("../outside")

    def test_inflight_writer_blocks_competing_writes_and_exposes_inflight_revision(self):
        from wechat_context_exporter.voice import VoiceTranscriptCache
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); audio = root / "audio.silk"; audio.write_bytes(b"synthetic")
            cache = VoiceTranscriptCache(root / "cache")
            cache.save(audio, "第一条", "small")
            original = cache._atomic_text
            def during_write(target, value):
                self.assertTrue(cache.revision().startswith("writing:"))
                with self.assertRaises(OSError):
                    VoiceTranscriptCache(cache.root).save(audio, "竞争写入", "small")
                original(target, value)
            with patch.object(cache, "_atomic_text", side_effect=during_write):
                cache.save(audio, "第二条", "small")
            self.assertFalse(cache.revision().startswith("writing:"))
            (cache.root / ".revision").write_text("writing:dead-owner", encoding="ascii")
            self.assertEqual(cache.revision(), "interrupted:dead-owner")


if __name__ == "__main__":
    unittest.main()
