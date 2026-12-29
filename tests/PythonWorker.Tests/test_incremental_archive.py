import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

WORKER = Path(__file__).resolve().parents[2] / "src/PythonWorker"
sys.path[:0] = [str(WORKER), str(WORKER / "vendor")]
from wechat_memory.incremental_archive import merge_archive, ArchiveError
from wechat_memory.offline_import import load_json_file


class IncrementalArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / "archive.json"
        self.conversation = {"id": "c", "title": "合成会话", "kind": "direct"}

    def entry(self, key, text="正文", time="2026-12-29T08:00:00+08:00"):
        return key * 64, {"id": "duplicate", "sender": "甲", "timestamp": time,
                          "content": text, "kind": "text"}

    def merge(self, entries, **kwargs):
        return merge_archive(self.output, "source-a", self.conversation, entries, **kwargs)

    def test_repeat_duplicate_ids_late_arrivals_and_reimport(self):
        self.assertEqual(self.merge([self.entry("a"), self.entry("b")])["added"], 2)
        same = self.merge([self.entry("a"), self.entry("b")])
        self.assertEqual((same["added"], same["updated"], same["unchanged"], same["total"]), (0, 0, 2, 2))
        result = self.merge([self.entry("c", time="2026-12-28T08:00:00+08:00")])
        self.assertEqual((result["added"], result["total"]), (1, 3))
        imported = load_json_file(self.output)
        self.assertEqual(len(imported.conversations[0].messages), 3)
        self.assertEqual(len({m.archive_id for m in imported.conversations[0].messages}), 3)
        self.assertEqual(self.merge([self.entry("a", text="更新")])["updated"], 1)

    def test_foreign_files_and_sources_and_tampering_are_preserved(self):
        self.output.write_text('{"private":"unrelated"}', encoding="utf-8")
        original = self.output.read_bytes()
        with self.assertRaises(ArchiveError):
            self.merge([self.entry("a")])
        self.assertEqual(self.output.read_bytes(), original)
        self.output.unlink()
        self.merge([self.entry("a")])
        original = self.output.read_bytes()
        with self.assertRaises(ArchiveError):
            merge_archive(self.output, "source-b", self.conversation, [self.entry("b")])
        self.assertEqual(self.output.read_bytes(), original)
        data = json.loads(original)
        data["conversations"][0]["messages"][0]["content"] = "external edit"
        self.output.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ArchiveError):
            self.merge([self.entry("b")])

    def test_partial_scan_or_replace_failure_never_advances_archive(self):
        self.merge([self.entry("a")])
        original = self.output.read_bytes()
        def broken():
            yield self.entry("b")
            raise RuntimeError("authored read failure")
        with self.assertRaises(RuntimeError):
            self.merge(broken())
        self.assertEqual(self.output.read_bytes(), original)
        with patch("wechat_memory.incremental_archive.os.replace", side_effect=OSError("disk")):
            with self.assertRaises(ArchiveError):
                self.merge([self.entry("b")])
        self.assertEqual(self.output.read_bytes(), original)
        self.assertFalse(list(self.output.parent.glob("*.tmp")))

    def test_concurrent_writer_and_malformed_payloads_are_refused_without_replacement(self):
        from wechat_context_exporter.voice import _lock_cache, _unlock_cache
        for content in ("[]", '{"incrementalArchive":[],"conversations":[]}'):
            self.output.write_text(content, encoding="utf-8")
            with self.assertRaises(ArchiveError):
                self.merge([self.entry("a")])
            self.assertEqual(self.output.read_text(encoding="utf-8"), content)
        self.output.unlink()
        self.merge([self.entry("a")])
        original = self.output.read_bytes()
        with self.output.with_suffix(".json.lock").open("a+b") as lease:
            _lock_cache(lease)
            try:
                with self.assertRaises(ArchiveError) as failure:
                    self.merge([self.entry("b")])
                self.assertEqual(failure.exception.code, "ARCHIVE_BUSY")
            finally:
                _unlock_cache(lease)
        self.assertEqual(self.output.read_bytes(), original)
