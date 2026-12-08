"""Context identity and bounded-neighbour oracles over generated SQLite only."""
from __future__ import annotations

from contextlib import closing
import dataclasses
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from synthetic_messages import SyntheticSourceFactory, table_name
from wechat_memory.message_reader import SQLiteShardReader
from wechat_memory.wechat4_source import SourceFailure


class ContextQueryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="wechat-context-query-")
        self.addCleanup(self.temp.cleanup)
        self.factory = SyntheticSourceFactory(Path(self.temp.name))

    def source(self, count=10000):
        self.factory.add_shard("a.db", {"c": [{"create_time": 1795478400 + i,
            "content": f"Synthetic {i}"} for i in range(count)]}, indexed=True)
        source = self.factory.source()
        self.addCleanup(source.close)
        return source

    def documents(self, source):
        versions = {}
        documents = list(source.iter_search_documents(None, None,
                         deadline=time.monotonic() + 20, generations=versions))
        return documents, versions

    def test_zero_radius_and_repeated_context_do_not_rescan_the_conversation(self):
        source = self.source()
        documents, versions = self.documents(source)
        original = SQLiteShardReader.iter_rows
        with patch.object(SQLiteShardReader, "inspect_table", side_effect=AssertionError("schema was verified for this snapshot")), \
             patch.object(SQLiteShardReader, "iter_rows", autospec=True, wraps=None) as reads:
            # Count delegated production reads, including any accidental full scan.
            reads.side_effect = lambda reader, *args, **kwargs: original(reader, *args, **kwargs)
            context = source.get_verified_context(documents[5000], versions, 0, 0)
            self.assertEqual(len(context["items"]), 1)
            self.assertTrue(context["hasEarlier"])
            self.assertTrue(context["hasLater"])
            self.assertTrue(all(call.kwargs.get("physical_rowid") is not None for call in reads.call_args_list))

    def test_keyset_neighbours_match_independent_full_order_with_ties_and_units(self):
        for name, scale in [("A.db", 1), ("b.db", 1000), ("z.db", 1000000)]:
            self.factory.add_shard(name, {"c": [{"create_time": (1795478400 + i // 3) * scale,
                "local_id": 7, "server_id": 7, "content": f"{name}/{i}"} for i in range(15)]}, indexed=True)
        source = self.factory.source()
        self.addCleanup(source.close)
        documents, versions = self.documents(source)
        ordered = sorted(documents, key=lambda document: document.sort_key)
        for position in [0, 1, 10, 22, 43, 44]:
            for before, after in [(0, 0), (0, 4), (5, 0), (5, 4)]:
                with self.subTest(position=position, before=before, after=after):
                    result = source.get_verified_context(ordered[position], versions, before, after)
                    first, last = max(0, position - before), min(len(ordered), position + after + 1)
                    self.assertEqual([m["content"] for m in result["items"]],
                                     [doc.message["content"] for doc in ordered[first:last]])
                    self.assertEqual(result["focusIndex"], position - first)
                    self.assertEqual(result["hasEarlier"], first > 0)
                    self.assertEqual(result["hasLater"], last < len(ordered))

    def test_changed_snapshot_cannot_reuse_cached_schema_or_identity(self):
        source = self.source(10)
        documents, versions = self.documents(source)
        path = self.factory.paths["message\\a.db"]
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(f'UPDATE "{table_name("c")}" SET message_content=? WHERE rowid=1', ("Changed",))
        with self.assertRaises(SourceFailure) as error:
            source.get_verified_context(documents[0], versions, 0, 0)
        self.assertEqual(error.exception.code, "SEARCH_SOURCE_CHANGED")
        fresh, fresh_versions = self.documents(source)
        self.assertEqual(source.get_verified_context(fresh[0], fresh_versions, 0, 0)["items"][0]["content"], "Changed")

    def test_target_fingerprint_is_checked_even_with_cached_schema(self):
        source = self.source(10)
        documents, versions = self.documents(source)
        forged = dataclasses.replace(documents[0], fingerprint="different")
        with self.assertRaises(SourceFailure) as error:
            source.get_verified_context(forged, versions, 0, 0)
        self.assertEqual(error.exception.code, "CONTEXT_TARGET_CHANGED")
