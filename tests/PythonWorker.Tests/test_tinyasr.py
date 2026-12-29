"""Synthetic-only model/download/ABI tests. No network or user audio."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/PythonWorker"))
from wechat_memory import tinyasr as tiny


def asset(data=b"synthetic model"):
    packed = gzip.compress(data)
    return tiny.Asset("synthetic.tzf.gz", len(packed), hashlib.sha256(packed).hexdigest(),
                      len(data), hashlib.sha256(data).hexdigest()), packed


class ModelDownloadTests(unittest.TestCase):
    def test_without_consent_does_not_create_files_or_access_network(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(tiny, "urlopen") as request:
            root = Path(folder) / "not-created"
            with self.assertRaises(tiny.VoiceError) as error:
                tiny.prepare_model(root, "zh-Hans", consent=False)
            self.assertEqual(error.exception.code, "CONSENT_REQUIRED")
            self.assertFalse(root.exists())
            request.assert_not_called()

    def test_valid_download_is_checked_and_reused_offline(self):
        spec, data = asset()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(tiny, "urlopen", return_value=io.BytesIO(data)) as request:
                target = tiny._fetch_asset(root, spec)
            self.assertEqual(target.read_bytes(), b"synthetic model")
            self.assertTrue(tiny.asset_ready(root, spec))
            self.assertIn(tiny.MODEL_REVISION, request.call_args.args[0].full_url)
            with patch.object(tiny, "urlopen", side_effect=AssertionError("network")):
                self.assertEqual(tiny._fetch_asset(root, spec), target)
            self.assertFalse(list(root.glob("*.part")))

    def test_bad_download_never_overwrites_existing_file(self):
        spec, data = asset()
        for broken in (data[:-1], data + b"overflow", b"x" * len(data)):
            with self.subTest(size=len(broken)), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                target = root / "synthetic.tzf"
                target.write_bytes(b"previous file")
                with patch.object(tiny, "urlopen", return_value=io.BytesIO(broken)):
                    with self.assertRaises(tiny.VoiceError):
                        tiny._fetch_asset(root, spec)
                self.assertEqual(target.read_bytes(), b"previous file")
                self.assertFalse(list(root.glob("*.part")))

    def test_valid_gzip_with_wrong_uncompressed_hash_is_rejected(self):
        spec, data = asset()
        spec = tiny.Asset(spec.filename, spec.download_bytes, spec.download_sha256,
                          spec.size_bytes, "0" * 64)
        with tempfile.TemporaryDirectory() as folder, patch.object(tiny, "urlopen", return_value=io.BytesIO(data)):
            with self.assertRaises(tiny.VoiceError):
                tiny._fetch_asset(Path(folder), spec)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_same_size_corruption_is_not_installed(self):
        spec, _ = asset()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "synthetic.tzf").write_bytes(b"x" * spec.size_bytes)
            self.assertFalse(tiny.asset_ready(root, spec))

    def test_unknown_language_does_not_touch_network(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(tiny, "urlopen") as request:
            with self.assertRaises(tiny.VoiceError) as error:
                tiny.prepare_model(Path(folder), "en,zh", consent=True)
            self.assertEqual(error.exception.code, "INVALID_ARGUMENT")
            request.assert_not_called()


class NativeTests(unittest.TestCase):
    def test_runtime_hash_failure_or_wrong_abi_does_not_report_a_usable_component(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            library_path = root / "tinyasr.dll"
            library_path.write_bytes(b"synthetic dll")
            manifest = {"schemaVersion": 1, "sourceRevision": tiny.SOURCE_REVISION,
                        "apiVersion": tiny.API_VERSION, "target": "x86_64-pc-windows-msvc",
                        "library": {"filename": "tinyasr.dll", "sizeBytes": library_path.stat().st_size,
                                    "sha256": hashlib.sha256(library_path.read_bytes()).hexdigest()}}
            (root / "runtime.json").write_text(json.dumps(manifest), encoding="utf-8")
            with patch.object(tiny, "runtime_directory", return_value=root):
                self.assertEqual(tiny._runtime_library(), library_path)
                library_path.write_bytes(b"tampered dll!")
                self.assertIsNone(tiny._runtime_library())
            with patch.object(tiny, "_runtime_library", return_value=library_path), \
                    patch.object(tiny.sys, "platform", "win32"), patch.object(tiny.ctypes, "CDLL") as load:
                load.return_value.tinyasr_version.return_value = 999
                with self.assertRaises(tiny.VoiceError) as error:
                    tiny._open_library()
                self.assertEqual(error.exception.code, "CAPABILITY_UNAVAILABLE")

    def test_invalid_native_output_frees_file_and_model_without_leaking_details(self):
        library = self.make_library()
        library.tinyasr_file_next.side_effect = None
        library.tinyasr_file_next.return_value = b"sensitive invalid native output"
        with tempfile.TemporaryDirectory() as folder, patch.object(tiny, "_open_library", return_value=library), \
                patch.object(tiny, "model_ready", return_value=True):
            root = Path(folder)
            with tiny.TinyAsrEngine(root, "zh-Hans") as engine:
                with self.assertRaises(tiny.VoiceError) as error:
                    engine.transcribe_wav(self.wav(root))
                self.assertNotIn("sensitive", error.exception.message)
        library.tinyasr_file_free.assert_called_once_with(202)
        library.tinyasr_free.assert_called_once_with(101)

    def make_library(self, words=(), fail_file=False):
        chunks = iter([json.dumps(words, ensure_ascii=False).encode()] if words else [])
        return SimpleNamespace(
            tinyasr_load_file=Mock(return_value=101), tinyasr_free=Mock(),
            tinyasr_set_threads=Mock(), tinyasr_file_new=Mock(return_value=0 if fail_file else 202),
            tinyasr_file_push=Mock(), tinyasr_file_finish=Mock(),
            tinyasr_file_next=Mock(side_effect=lambda _: next(chunks, None)), tinyasr_file_free=Mock(),
        )

    def wav(self, root, rate=16000):
        path = root / "合成语音.wav"
        with wave.open(str(path), "wb") as output:
            output.setnchannels(1); output.setsampwidth(2); output.setframerate(rate)
            output.writeframes(b"\0\0" * 1600)
        return path

    def test_chinese_join_and_english_spacing_follow_native_word_flags(self):
        words = [{"text": "明"}, {"text": "天", "join": True},
                 {"text": "开", "join": True}, {"text": "会。", "join": True},
                 {"text": "Project"}, {"text": "ready."}]
        library = self.make_library(words)
        with tempfile.TemporaryDirectory() as folder, patch.object(tiny, "_open_library", return_value=library), \
                patch.object(tiny, "model_ready", return_value=True):
            root = Path(folder)
            with tiny.TinyAsrEngine(root, "zh-Hans") as engine:
                self.assertEqual(engine.transcribe_wav(self.wav(root)), "明天开会。 Project ready.")
        library.tinyasr_file_free.assert_called_once_with(202)
        library.tinyasr_free.assert_called_once_with(101)

    def test_empty_recognition_and_native_allocation_failure_release_models(self):
        for failure in (False, True):
            library = self.make_library(fail_file=failure)
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as folder, \
                    patch.object(tiny, "_open_library", return_value=library), \
                    patch.object(tiny, "model_ready", return_value=True):
                root = Path(folder)
                with tiny.TinyAsrEngine(root, "yue") as engine:
                    if failure:
                        with self.assertRaises(tiny.VoiceError):
                            engine.transcribe_wav(self.wav(root))
                    else:
                        self.assertEqual(engine.transcribe_wav(self.wav(root)), "")
            library.tinyasr_free.assert_called_once_with(101)
            self.assertEqual(library.tinyasr_file_free.call_count, 0 if failure else 1)

    def test_wrong_audio_rate_is_rejected_before_native_file_creation(self):
        library = self.make_library()
        with tempfile.TemporaryDirectory() as folder, patch.object(tiny, "_open_library", return_value=library), \
                patch.object(tiny, "model_ready", return_value=True):
            root = Path(folder)
            with tiny.TinyAsrEngine(root, "zh-Hans") as engine:
                with self.assertRaises(tiny.VoiceError):
                    engine.transcribe_wav(self.wav(root, rate=24000))
            library.tinyasr_file_new.assert_not_called()

    def test_missing_model_does_not_load_library_or_download(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(tiny, "_open_library") as load, \
                patch.object(tiny, "urlopen") as request:
            with self.assertRaises(tiny.VoiceError) as error:
                tiny.TinyAsrEngine(Path(folder), "zh-Hans")
            self.assertEqual(error.exception.code, "MODEL_NOT_READY")
            load.assert_not_called(); request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
