"""Synthetic identity, lifecycle, budget and cross-wire defenses for AI wire v1."""
from __future__ import annotations

import dataclasses
from contextlib import closing
import hashlib
import json
import sqlite3
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from test_ai_scopes import AiFixture
from synthetic_messages import table_name
import worker
from wechat_memory import ai_scopes as ai
from wechat_memory import wechat4_source as live
from wechat_memory.message_reader import SQLiteShardReader
from wechat_memory.offline_import import JsonMessage


class AiDefenseTests(AiFixture):
    def error(self, code, call, *args, **kwargs):
        with self.assertRaises(Exception) as caught:
            call(*args, **kwargs)
        self.assertEqual(getattr(caught.exception, "code", None), code)
        return caught.exception

    def preview(self, base, **kwargs):
        return worker.handle_get_messages_page({**base, "conversationId": "c", "limit": 3,
                                                "order": "asc", **kwargs}, self.context)

    def assert_ledger(self):
        manager = self.context.ai_scopes
        self.assertEqual(len(manager.rows), len(manager._row_keys))
        self.assertEqual(manager._row_bytes, sum(row.estimated_bytes for row in manager.rows.values()))
        self.assertEqual(manager._inflight_bytes, 0)
        self.assertEqual(manager.bytes_used, manager._row_bytes + sum(
            state.estimated_bytes for state in manager.preparations.values()))
        self.assertLessEqual(manager.bytes_used, manager.limits.ledger_bytes)
        for token, row in manager.rows.items():
            self.assertEqual(manager._row_keys[row.registry_key], token)

    def test_frozen_default_budgets_and_three_source_capability_gating(self):
        limits = ai.AiLimits()
        self.assertEqual((limits.max_candidates, limits.max_text_bytes, limits.max_scopes,
                          limits.ledger_bytes, limits.response_bytes, limits.ttl_seconds),
                         (200000, 16 * 1024**2, 2, 32 * 1024**2, 512 * 1024, 7200))
        hello = worker.handle_hello({}, self.context)
        for source in ("demo", "offline", "wechat4"):
            for capability in ("ai_scope_v1", "message_row_refs_v1"):
                self.assertIn(capability, hello["capabilities"])
                self.assertIn(capability, hello["sourceCapabilities"][source])
        with patch.object(live.LiveAiSource, "read_identity", None):
            hello = worker.handle_hello({}, self.context)
            self.assertNotIn("ai_scope_v1", hello["sourceCapabilities"]["wechat4"])
            self.assertIn("ai_scope_v1", hello["sourceCapabilities"]["offline"])
        base = self.source()
        with patch.object(worker, "_ai_scope_supported", return_value=False):
            self.error("CAPABILITY_UNAVAILABLE", worker.handle_prepare_ai_scope,
                       self.initial(base), self.context)
        self.assertFalse(self.context.ai_scopes.preparations)

    def test_tokens_stable_across_replay_reverse_normal_keyword_and_eviction(self):
        for source in ("demo", "offline", "wechat4"):
            with self.subTest(source=source):
                self.context.ai_scopes.clear()
                base = self.source(source, count=12)
                first = self.preview(base)
                tokens = [item["rowToken"] for item in first["items"]]
                used = self.context.ai_scopes.bytes_used
                self.assertEqual(first["items"], self.preview(base)["items"])
                keyword = self.preview(base, query="synthetic")
                self.assertEqual(tokens, [item["rowToken"] for item in keyword["items"]])
                self.assertEqual(self.context.ai_scopes.bytes_used, used)
                second = worker.handle_get_messages_page({**base, "pageSessionId": first["pageSessionId"],
                    "cursor": first["nextCursor"], "limit": 3}, self.context)
                back = worker.handle_get_messages_page({**base, "pageSessionId": first["pageSessionId"],
                    "cursor": second["previousCursor"], "limit": 3}, self.context)
                self.assertEqual(back["items"], first["items"])
                # Drop the UI page/window state, not the independently owned row binding.
                worker._clear_keyword_pages(self.context)
                if source == "wechat4":
                    self.context.wechat._cursor_sessions.clear()
                else:
                    provider = self.context.demo_page_provider if source == "demo" else self.context.offline_page_provider
                    provider._page_sessions.clear()
                self.assertEqual(tokens, [item["rowToken"] for item in self.preview(base)["items"]])
                self.assert_ledger()

    def test_same_public_id_body_timestamp_distinct_physical_rows_and_shards(self):
        base = self.source("wechat4", count=4, content="identical")
        source = self.context.wechat
        for path in self.factory.paths.values():
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.execute(f'UPDATE "{table_name("c")}" SET create_time=?, local_id=1', (1795478400,))
        page = self.preview(base, limit=4)
        self.assertEqual(len({item["id"] for item in page["items"]}), 1)
        self.assertEqual(len({item["content"] for item in page["items"]}), 1)
        self.assertEqual(len({item["timestamp"] for item in page["items"]}), 1)
        tokens = [item["rowToken"] for item in page["items"]]
        self.assertEqual(len(set(tokens)), 4)
        keyword = self.preview(base, query="identical", limit=4)
        self.assertEqual(tokens, [item["rowToken"] for item in keyword["items"]])
        manifest = self.finish(base, self.initial(base, mode="selection", rowTokens=tokens[::-1]))["manifest"]
        state = self.context.ai_scopes.scopes[manifest["scopeId"]]
        self.assertEqual(len({(x.locator.relative_path, x.locator.physical_rowid)
                              for x in state.identities.values()}), 4)
        self.assertEqual(manifest["totalMessages"], 4)
        for index, identity in enumerate(state.identities.values()):
            result = worker.handle_get_ai_message_context({**base, "scopeId": manifest["scopeId"],
                "refId": f"M{index + 1:06d}", "before": 20, "after": 20}, self.context)
            self.assertEqual(result["focusIndex"], index)
            self.assertEqual(result["items"][index]["content"], "identical")
        self.assert_ledger()

    def test_memory_equal_objects_are_bound_to_snapshot_indices_not_equality(self):
        base = self.source("offline", count=4, content="identical")
        conversation = self.context.offline.conversations[0]
        instant = conversation.messages[0].timestamp
        messages = tuple(dataclasses.replace(item, id="same", timestamp=instant) for item in conversation.messages)
        snapshot = dataclasses.replace(self.context.offline,
            conversations=(dataclasses.replace(conversation, messages=messages),))
        self.context.offline = snapshot
        self.context.offline_page_provider.replace_snapshot(snapshot)
        page = self.preview(base, limit=4)
        tokens = [item["rowToken"] for item in page["items"]]
        self.assertEqual(len(set(tokens)), 4)
        legacy = worker.handle_get_messages({"source": "offline", "conversationId": "c", "limit": 4}, self.context)
        self.assertEqual(tokens, [item["rowToken"] for item in legacy["items"]])
        self.assertEqual(tokens, [item["rowToken"] for item in self.preview(base, query="identical", limit=4)["items"]])
        manifest = self.finish(base, self.initial(base, mode="selection", rowTokens=tokens))["manifest"]
        self.assertEqual([identity.locator.index for identity in
            self.context.ai_scopes.scopes[manifest["scopeId"]].identities.values()], list(range(4)))

    def test_registry_count_byte_eviction_reverse_index_and_owned_version(self):
        base = self.source("offline", count=4)
        page = self.preview(base, limit=4)
        manager = self.context.ai_scopes
        tokens = [item["rowToken"] for item in page["items"]]
        rows = [manager.rows[token] for token in tokens]
        self.assert_ledger()
        manager.clear()
        self.assertEqual((manager.bytes_used, len(manager._row_keys)), (0, 0))
        manager.limits = dataclasses.replace(manager.limits, max_row_tokens=2)
        first = manager.register_row(base["source"], base["sourceSessionId"], rows[0].reference)
        size = manager.bytes_used
        for _ in range(100):
            self.assertEqual(manager.register_row(base["source"], base["sourceSessionId"], rows[0].reference), first)
        self.assertEqual(manager.bytes_used, size)
        second = manager.register_row(base["source"], base["sourceSessionId"], rows[1].reference)
        manager.register_row(base["source"], base["sourceSessionId"], rows[0].reference)  # LRU touch
        manager.register_row(base["source"], base["sourceSessionId"], rows[2].reference)
        self.assertIn(first, manager.rows)
        self.assertNotIn(second, manager.rows)
        self.assertNotIn(rows[1].registry_key, manager._row_keys)
        self.assert_ledger()
        manager.limits = dataclasses.replace(manager.limits, max_row_tokens=100, ledger_bytes=size + 10)
        third = manager.register_row(base["source"], base["sourceSessionId"], rows[3].reference)
        self.assertEqual(len(manager.rows), 1)
        self.assertIn(third, manager.rows)
        self.assert_ledger()
        original = {**rows[3].reference.version}
        manager.clear()
        owned = ai.RowReference(rows[3].reference.identity, original)
        token = manager.register_row(base["source"], base["sourceSessionId"], owned)
        original["snapshot"] = -1
        self.assertNotEqual(manager.rows[token].reference.version, original)
        manager.clear()
        self.assert_ledger()

    def test_token_hard_ttl_does_not_slide_and_selection_fails_as_a_whole(self):
        base = self.source("offline", count=3)
        now = [0.0]
        manager = self.context.ai_scopes
        manager.clock = lambda: now[0]
        manager.limits = dataclasses.replace(manager.limits, row_ttl_seconds=10)
        first = self.preview(base, limit=1)["items"][0]["rowToken"]
        now[0] = 9
        self.assertEqual(self.preview(base, limit=1)["items"][0]["rowToken"], first)
        all_tokens = [item["rowToken"] for item in self.preview(base)["items"]]
        now[0] = 10
        self.error("AI_SELECTION_EXPIRED", self.finish, base,
                   self.initial(base, mode="selection", rowTokens=all_tokens))
        self.assertNotIn(first, manager.rows)
        self.assertFalse(manager.preparations)
        self.assertEqual(len(manager.rows), 2)
        replacement = self.preview(base, limit=1)["items"][0]["rowToken"]
        self.assertNotEqual(replacement, first)
        self.assert_ledger()

    def test_scope_hard_ttl_preparation_timeout_state_cap_and_release(self):
        base = self.source("offline", count=10)
        manager = self.context.ai_scopes
        now = [0.0]
        manager.clock = lambda: now[0]
        manager.limits = dataclasses.replace(manager.limits, ttl_seconds=20, prepare_seconds=10)
        ready = self.finish(base)
        preparing = worker.handle_prepare_ai_scope(self.initial(base), self.context)
        self.error("AI_BUDGET_EXCEEDED", worker.handle_prepare_ai_scope, self.initial(base), self.context)
        self.assertEqual(len(manager.preparations), 2)
        self.assert_ledger()
        now[0] = 10
        manager.purge()
        self.assertNotIn(preparing["prepareId"], manager.preparations)
        self.assertIn(ready["manifest"]["scopeId"], manager.scopes)
        wrong = {**base, "sourceSessionId": "old-epoch", "scopeId": ready["manifest"]["scopeId"]}
        self.assertEqual(worker.handle_release_ai_scope(wrong, self.context), {"released": True})
        self.assertEqual(len(manager.scopes), 1)
        now[0] = 20
        self.error("AI_SCOPE_EXPIRED", self.pages, base, ready["manifest"])
        for _ in range(2):
            self.assertEqual(worker.handle_release_ai_scope({**base, "prepareId": ready["prepareId"]}, self.context), {"released": True})
        self.assertEqual(manager.bytes_used, 0)
        self.assert_ledger()

    def test_source_switch_reimport_and_stale_release_never_rebind(self):
        path = self.root / "import.json"
        path.write_text(json.dumps({"version": 1, "conversations": [{"id": "c", "name": "synthetic", "messages": [
            {"id": "one", "sender": "synthetic", "timestamp": "2026-11-24T00:00:00+08:00",
             "type": "text", "content": "same"}]}]}), encoding="utf-8")
        imported = worker.handle_import_json({"path": str(path)}, self.context)
        base = {"source": "offline", "sourceSessionId": imported["sourceSessionId"]}
        old_token = self.preview(base)["items"][0]["rowToken"]
        old_scope = self.finish(base)["manifest"]
        imported = worker.handle_import_json({"path": str(path)}, self.context)
        current = {**base, "sourceSessionId": imported["sourceSessionId"]}
        new_scope = self.finish(current)["manifest"]
        self.assertNotEqual(base["sourceSessionId"], current["sourceSessionId"])
        self.error("SOURCE_SESSION_CHANGED", self.pages, base, old_scope)
        self.error("AI_SELECTION_EXPIRED", self.finish, current,
                   self.initial(current, mode="selection", rowTokens=[old_token]))
        worker.handle_release_ai_scope({**base, "scopeId": new_scope["scopeId"]}, self.context)
        self.assertEqual(len(self.pages(current, new_scope)), 1)
        worker.handle_disconnect({}, self.context)
        self.assertEqual(self.context.ai_scopes.bytes_used, 0)
        self.assert_ledger()

    def test_mutation_between_batches_and_wal_commit_inside_batch_publish_no_scope(self):
        base = self.source("wechat4", count=20)
        source = self.context.wechat
        path = self.factory.paths["message\\a.db"]
        first = worker.handle_prepare_ai_scope(self.initial(base), self.context)
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(f'UPDATE "{table_name("c")}" SET message_content=? WHERE rowid=1', ("changed first shard",))
        self.error("AI_SCOPE_STALE", worker.handle_prepare_ai_scope,
                   {**base, "prepareId": first["prepareId"], "continuationToken": first["continuationToken"]}, self.context)
        self.assertFalse(self.context.ai_scopes.preparations)
        writer = sqlite3.connect(path)
        self.addCleanup(writer.close)
        self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower(), "wal")
        # Materialize the WAL before capturing a fresh source version. Otherwise the first
        # read-only connection can create it and correctly invalidate preparation before
        # our projection hook runs, which would test setup churn rather than a mid-read commit.
        writer.execute(f'UPDATE "{table_name("c")}" SET packed_info_data=? WHERE rowid=1', (b"WAL initialized",))
        writer.commit()
        self.assertTrue(path.with_name(path.name + "-wal").is_file())
        project = source._search_document
        changed = False
        def write_during_reader(*args, **kwargs):
            nonlocal changed
            result = project(*args, **kwargs)
            if not changed:
                changed = True
                writer.execute(f'UPDATE "{table_name("c")}" SET message_content=? WHERE rowid=1', ("WAL changed",))
                writer.commit()
            return result
        with patch.object(source, "_search_document", side_effect=write_during_reader):
            self.error("AI_SCOPE_STALE", self.finish, base)
        self.assertTrue(changed)
        self.assertFalse(self.context.ai_scopes.scopes)
        self.assertEqual(self.context.ai_scopes.bytes_used, 0)

    def test_final_version_recheck_detects_earlier_shard_and_location_change(self):
        base = self.source("wechat4", count=14)
        source = self.context.wechat
        self.context.ai_scopes.limits = dataclasses.replace(self.context.ai_scopes.limits, batch_size=14)
        original = live.LiveAiSource.validate
        calls = [0]
        def validate(provider, plan):
            calls[0] += 1
            if calls[0] == 6:  # explicit final full-set recheck, after post-batch check
                path = self.factory.paths["message\\a.db"]
                with closing(sqlite3.connect(path)) as connection, connection:
                    connection.execute(f'UPDATE "{table_name("c")}" SET message_content=? WHERE rowid=1', ("late",))
            return original(provider, plan)
        with patch.object(live.LiveAiSource, "validate", validate):
            self.error("AI_SCOPE_STALE", self.finish, base)
        self.assertGreaterEqual(calls[0], 6)
        self.assertFalse(self.context.ai_scopes.scopes)
        first = worker.handle_prepare_ai_scope(self.initial(base), self.context)
        # This one is already ready (batch=14); page revalidation still fails.
        source._locations["c"].pop()
        self.error("AI_SCOPE_STALE", self.pages, base, first["manifest"])
        self.assertFalse(self.context.ai_scopes.scopes)

    def test_no_open_reader_transaction_or_generator_survives_any_prepare_rpc(self):
        base = self.source("wechat4", count=23)
        readers = []
        initialize = SQLiteShardReader.__init__
        def capture(reader, *args, **kwargs):
            initialize(reader, *args, **kwargs)
            readers.append(reader)
        def check_state(value):
            self.assertNotIsInstance(value, (types.GeneratorType, sqlite3.Connection, sqlite3.Cursor))
            if dataclasses.is_dataclass(value):
                for field in dataclasses.fields(value):
                    check_state(getattr(value, field.name))
            elif isinstance(value, (tuple, list)):
                for item in value:
                    check_state(item)
            elif isinstance(value, dict):
                for item in value.values():
                    check_state(item)
        with patch.object(SQLiteShardReader, "__init__", capture):
            result = worker.handle_prepare_ai_scope(self.initial(base), self.context)
            while True:
                self.assertTrue(readers)
                self.assertTrue(all(reader._closed for reader in readers))
                for state in self.context.ai_scopes.preparations.values():
                    for value in (state.plan, state.boundary, state.selected):
                        check_state(value)
                if result["status"] == "ready":
                    break
                result = worker.handle_prepare_ai_scope({**base, "prepareId": result["prepareId"],
                    "continuationToken": result["continuationToken"]}, self.context)
        self.assertEqual(result["manifest"]["totalMessages"], 23)

    def test_candidate_text_metadata_and_incremental_inflight_budget_fail_closed(self):
        base = self.source("offline", count=10, content="中😀")
        manager = self.context.ai_scopes
        manager.limits = dataclasses.replace(manager.limits, max_candidates=9)
        self.error("AI_BUDGET_EXCEEDED", self.finish, base)
        manager.limits = dataclasses.replace(manager.limits, max_candidates=10, max_text_bytes=69)
        self.error("AI_BUDGET_EXCEEDED", self.finish, base)
        manager.limits = dataclasses.replace(manager.limits, max_text_bytes=70)
        self.assertEqual(self.finish(base)["manifest"]["textBytes"], 70)
        manager.clear()
        manager.limits = dataclasses.replace(manager.limits, max_metadata_bytes=1)
        self.error("AI_BUDGET_EXCEEDED", self.finish, base)
        manager.limits = dataclasses.replace(ai.AiLimits(), ledger_bytes=110000, batch_size=10)
        conversation = self.context.offline.conversations[0]
        messages = tuple(dataclasses.replace(item, content="x" * 10000) for item in conversation.messages)
        self.context.offline = dataclasses.replace(self.context.offline,
            conversations=(dataclasses.replace(conversation, messages=messages),))
        with patch.object(worker, "_memory_search_document", wraps=worker._memory_search_document) as project:
            self.error("AI_BUDGET_EXCEEDED", self.finish, base)
        self.assertLess(project.call_count, 10)  # stop building, not reject after allocating the entire batch
        self.assertFalse(manager.preparations)
        self.assertEqual(manager.bytes_used, 0)
        self.assert_ledger()

    def test_dates_include_microsecond_boundaries_in_all_sources(self):
        for source in ("demo", "offline", "wechat4"):
            with self.subTest(source=source):
                self.context.ai_scopes.clear()
                base = self.source(source, count=4)
                first = datetime(2026, 11, 24, tzinfo=worker.DEMO_TIMEZONE)
                stamps = [first - timedelta(microseconds=1), first,
                          first + timedelta(days=1, microseconds=-1), first + timedelta(days=1)]
                if source == "wechat4":
                    for path in self.factory.paths.values():
                        with closing(sqlite3.connect(path)) as connection, connection:
                            for rowid, raw in connection.execute(f'SELECT rowid, message_content FROM "{table_name("c")}"').fetchall():
                                index = int(raw.split()[-1])
                                stamp = worker.datetime_microseconds(stamps[index])
                                connection.execute(f'UPDATE "{table_name("c")}" SET create_time=? WHERE rowid=?', (stamp, rowid))
                else:
                    conversations = worker._memory_search_conversations(self.context, source)
                    conversation = dataclasses.replace(conversations[0], messages=tuple(
                        dataclasses.replace(item, timestamp=stamp) for item, stamp in zip(conversations[0].messages, stamps)))
                    if source == "demo":
                        self.context.demo_search_snapshot = (conversation,)
                    else:
                        self.context.offline = dataclasses.replace(self.context.offline, conversations=(conversation,))
                manifest = self.finish(base, self.initial(base, startDate="2026-11-24", endDate="2026-11-24"))["manifest"]
                self.assertEqual([item["content"] for item in self.pages(base, manifest)], ["synthetic 1", "synthetic 2"])

    def test_invalid_unicode_is_fixed_safe_read_failure_and_no_partial_state(self):
        base = self.source("offline", count=1, content="bad\ud800text")
        error = self.error("AI_SCOPE_READ_FAILED", self.finish, base)
        self.assertNotIn("bad", error.message)
        self.assertEqual(self.context.ai_scopes.bytes_used, 0)


if __name__ == "__main__":
    unittest.main()
