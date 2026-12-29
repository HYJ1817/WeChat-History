"""Authored local metadata only; no WeChat access."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src/PythonWorker"))
from wechat_memory.message_library import LibraryStore, LibraryError


class MessageLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "library.sqlite3"
        self.store = LibraryStore(self.path, "account-a")
        self.conversation = {"id": "c", "title": "合成会话", "kind": "direct"}
        self.message = {"id": "same", "sender": "甲", "timestamp": "2026-12-29T08:00:00+08:00",
                        "content": "合成正文", "kind": "text"}

    def save(self, key="a" * 64, **changes):
        return self.store.save(key, self.conversation, self.message, favorite=True,
                               tags=changes.pop("tags", ["工作"]), note=changes.pop("note", "待核对"),
                               expected_revision=changes.pop("revision", None), **changes)

    def test_read_does_not_create_and_restart_and_accounts_are_isolated(self):
        self.assertEqual(self.store.list()["total"], 0)
        self.assertFalse(self.path.exists())
        saved = self.save()
        self.assertEqual(LibraryStore(self.path, "account-a").get("a" * 64), saved)
        self.assertEqual(LibraryStore(self.path, "account-b").list()["total"], 0)
        self.assertEqual(self.store.list()["total"], 1)

    def test_duplicate_public_ids_stay_independent_and_filter_and_pagination(self):
        self.save()
        self.save("b" * 64, note="另一个物理行", tags=["学习"])
        self.assertEqual(self.store.list()["total"], 2)
        self.assertEqual(self.store.list(query="工作")["total"], 1)
        self.assertEqual(self.store.list(query="另一个")["items"][0]["entryId"], "b" * 64)
        first = self.store.list(limit=1)
        self.assertEqual(first["nextOffset"], 1)
        self.assertNotEqual(first["items"][0]["entryId"], self.store.list(offset=1)["items"][0]["entryId"])

    def test_conflict_and_clear(self):
        initial = self.save()
        with self.assertRaises(LibraryError) as failure:
            self.save(note="stale")
        self.assertEqual(failure.exception.code, "LIBRARY_CONFLICT")
        self.store.save("a" * 64, self.conversation, self.message, favorite=False, tags=[], note="",
                        expected_revision=initial["revision"])
        self.assertEqual(self.store.list()["total"], 0)

    def test_limits_and_literal_search(self):
        for values in ({"tags": ["x"] * 21}, {"tags": ["x" * 41]}, {"note": "x" * 4001}):
            with self.subTest(values=str(values)[:70]), self.assertRaises(LibraryError):
                self.save(**values)
        self.save(note="100%_\\ literal")
        self.assertEqual(self.store.list(query="%_")["total"], 1)
        self.assertEqual(self.store.list(query="nonexistent")["total"], 0)
