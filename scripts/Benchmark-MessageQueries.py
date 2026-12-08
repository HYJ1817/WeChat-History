#!/usr/bin/env python3
"""Reproducible synthetic-only message-query benchmarks; no account discovery.

Run with the project venv, -I and -B. Each case runs in a fresh subprocess;
fixtures live only in a new TemporaryDirectory and are always removed. There
is deliberately no --database, --account, --source or existing-fixture option.

Measures production legacy/B1/B2 source methods, reader/parser, A helpers, and
B3 keyword snapshot/cache helpers against generated SQLite shards. Global search
uses a SYNTHETIC HARNESS document adapter, not the worker's A command. B2/B3 call
production source/service implementations; stdio/UI, decryption and real media
are NOT benchmarked. resolve() calls use no-I/O stubs. SQL yielded rows are NOT
SQLite scan counts; progress callbacks approximate VM instructions, not rows.
"""
from __future__ import annotations

import argparse
from collections import deque
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
from html import escape
import importlib
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time
import tracemalloc
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
FORMAT = "wechat-history-synthetic-benchmark-v1"
DENSE = "BENCH_COMMON"
SPARSE = "Bench_命中_Straße🙂"
QUERIES = {"sparse": SPARSE.casefold(), "dense": DENSE, "none": "BENCH_NO_MATCH_8d70c1"}
CASES = (
    "legacy_first", "legacy_deep", "b1_first", "b1_deep",
    "b2_first", "b2_deep", "b2_reverse",
    "keyword_legacy_first", "keyword_legacy_deep",
    "b3_keyword_first", "b3_keyword_dense_first", "b3_keyword_none_first",
    "b3_keyword_continuation", "b3_keyword_multiple_sessions", "b3_keyword_ttl",
    "b3_cache_near", "b3_cache_overflow",
    "global_sparse", "global_dense", "global_none", "global_cached_page", "parser_sample",
)
SOURCE_FILES = (
    "scripts/Benchmark-MessageQueries.py", "src/PythonWorker/worker.py",
    "src/PythonWorker/wechat_memory/wechat4_source.py",
    "src/PythonWorker/wechat_memory/message_reader.py",
    "src/PythonWorker/wechat_memory/global_search.py",
    "src/PythonWorker/wechat_memory/page_sessions.py",
    "src/PythonWorker/wechat_memory/appmsg_parser.py",
    "src/PythonWorker/vendor/wechat_context_exporter/sources/wechat4_crypto.py",
)


def encoded(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def source_hashes() -> dict[str, str | None]:
    return {name: file_hash(ROOT / name) if (ROOT / name).is_file() else None for name in SOURCE_FILES}


def system_metadata() -> dict[str, Any]:
    """Native/environment sources only: platform.uname/win32_ver may spawn a shell."""
    sources = {"platform": "sys.platform", "machine": "unavailable", "processor": "unavailable"}
    result: dict[str, Any] = {
        "platform": sys.platform, "machine": "", "processor": "", "system_metadata_sources": sources,
    }
    if sys.platform == "win32":
        for variable in ("PROCESSOR_ARCHITEW6432", "PROCESSOR_ARCHITECTURE"):
            if os.environ.get(variable):
                result["machine"] = os.environ[variable]
                sources["machine"] = "os.environ." + variable
                break
        if os.environ.get("PROCESSOR_IDENTIFIER"):
            result["processor"] = os.environ["PROCESSOR_IDENTIFIER"]
            sources["processor"] = "os.environ.PROCESSOR_IDENTIFIER"
        try:
            version = sys.getwindowsversion()
        except (AttributeError, OSError):
            pass  # Keep the explicit sys.platform fallback; never try ver/uname.
        else:
            result["platform"] = f"Windows-{version.major}.{version.minor}.{version.build}-SP{version.service_pack_major}"
            result["windows_version"] = {
                "reported": list(version), "platform_version": list(version.platform_version),
                "service_pack_major": version.service_pack_major,
                "service_pack_minor": version.service_pack_minor,
                "suite_mask": version.suite_mask, "product_type": version.product_type,
            }
            sources["platform"] = "sys.getwindowsversion"
    else:
        try:
            version = os.uname()
        except (AttributeError, OSError):
            pass
        else:
            result["platform"] = "-".join((version.sysname, version.release, version.version, version.machine))
            result["machine"] = version.machine
            sources.update(platform="os.uname", machine="os.uname.machine")
        # No uname -p or other subprocess fallback for a processor description.
    return result


def production() -> tuple[Any, Any, Any, Any]:
    # Explicit repository code only; -I prevents cwd/PYTHONPATH import injection.
    worker = ROOT / "src" / "PythonWorker"
    sys.path[:0] = [str(worker), str(worker / "vendor")]
    return tuple(importlib.import_module(name) for name in (
        "wechat_memory.wechat4_source", "wechat_memory.message_reader",
        "wechat_memory.global_search", "wechat_context_exporter.models",
    ))


def conversation_id(index: int) -> str:
    return f"bench-{index:04d}" + ("@chatroom" if index % 2 else "")


def table_name(index: int) -> str:
    return "Msg_" + hashlib.md5(conversation_id(index).encode("utf-8")).hexdigest()


def synthetic_message(index: int, config: dict[str, Any]) -> tuple[int, str, bool, bool]:
    """Only deterministic generated literals; never read user content."""
    bucket = index % 100
    card = bucket < config["card_percent"]
    media = config["card_percent"] <= bucket < config["card_percent"] + config["media_percent"]
    sparse = (index + config["seed"]) % config["sparse_every"] == 0
    body = f"{DENSE} synthetic message {index}" + (f" {SPARSE}" if sparse else "")
    if config["long_every"] and index % config["long_every"] == 0:
        body += " x" * (config["long_chars"] // 2)
    if card:
        subtype = (5, 6, 57, 19)[(index // config["conversations"]) % 4]
        if subtype == 5:
            fields = f"<title>{DENSE} link</title><des>{escape(body)}</des><url>https://example.invalid/bench</url>"
        elif subtype == 6:
            fields = f"<title>{escape(body)}.txt</title><appattach><totallen>1234</totallen></appattach>"
        elif subtype == 57:
            fields = (f"<title>{DENSE} reply</title><refermsg><type>1</type><svrid>{index + 1}</svrid>"
                      f"<displayname>synthetic peer</displayname><content>{'q' * 96}{escape(body)}</content></refermsg>")
        else:
            record = ("<recordinfo><title>synthetic record</title><datalist count=\"2\">"
                      "<dataitem datatype=\"1\"><dataitemsource><sourcename>inner peer</sourcename>"
                      "<sourcetime>2026-01-01 00:00:00</sourcetime></dataitemsource>"
                      f"<datadesc>{escape(body)}</datadesc></dataitem>"
                      "<dataitem datatype=\"2\"><datatitle>synthetic image</datatitle></dataitem>"
                      "</datalist></recordinfo>")
            fields = f"<title>{DENSE} forward</title><recorditem>{escape(record)}</recorditem>"
        body = f"<msg><appmsg><type>{subtype}</type>{fields}</appmsg></msg>"
        raw_type = (subtype << 32) | 49
    elif media:
        raw_type = 3 if (index // config["conversations"]) % 2 else 34
        body = "[synthetic image]" if raw_type == 3 else '<msg><voicemsg voicelength="1234"/></msg>'
    else:
        raw_type = 1
    return raw_type, body, sparse and not media, not media


def generate(root: Path, config: dict[str, Any]) -> dict[str, Any]:
    zstd = importlib.import_module("zstandard") if config["compress_every"] else None
    compressor = zstd.ZstdCompressor(level=1) if zstd else None
    start = time.perf_counter_ns()
    logical = hashlib.sha256()
    connections: list[sqlite3.Connection] = []
    sparse_total = dense_total = stored_bytes = raw_bytes = 0
    # Timestamps strictly increase with generated index (conversations <=64,
    # ordinal step 137ms). Keep only the last two pages for a bounded, independent
    # newest-first identity oracle; no parser/search code builds this oracle.
    newest = {name: deque(maxlen=2 * config["page_size"]) for name in QUERIES}
    keyword_newest = {
        name: [deque(maxlen=2 * config["page_size"]) for _ in range(config["conversations"])]
        for name in QUERIES
    }
    matches_by_conversation = {name: [0] * config["conversations"] for name in QUERIES}
    counts = [0] * config["conversations"]
    paths = [root / f"shard_{s:03d}.sqlite" for s in range(config["shards"])]
    try:
        for path in paths:
            connection = sqlite3.connect(path)
            connections.append(connection)
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("CREATE TABLE benchmark_meta (marker TEXT NOT NULL)")
            connection.execute("INSERT INTO benchmark_meta VALUES (?)", (FORMAT,))
            connection.execute("CREATE TABLE Name2Id (user_name TEXT NOT NULL)")
            connection.executemany("INSERT INTO Name2Id VALUES (?)", [("bench_self",), ("bench_peer",)])
            for c in range(config["conversations"]):
                table = table_name(c)
                connection.execute(f'CREATE TABLE "{table}" (local_id INTEGER, create_time INTEGER, '
                                   'local_type INTEGER, real_sender_id INTEGER, message_content BLOB, '
                                   'packed_info_data BLOB, server_id INTEGER, WCDB_CT_message_content INTEGER)')
        batches: dict[tuple[int, int], list[tuple[Any, ...]]] = {}
        pending = 0
        for index in range(config["rows"]):
            c = index % config["conversations"]
            ordinal = index // config["conversations"]
            shard = ordinal % config["shards"]
            local_id = ordinal // config["shards"] + 1
            raw_type, text, sparse, dense = synthetic_message(index, config)
            sparse_total += sparse
            dense_total += dense
            counts[c] += 1
            timestamp = 1_767_225_600_000 + ordinal * 137 + c
            identity = [conversation_id(c), str(local_id), timestamp * 1000]
            if sparse:
                newest["sparse"].append(identity)
                keyword_newest["sparse"][c].append(identity)
                matches_by_conversation["sparse"][c] += 1
            if dense:
                newest["dense"].append(identity)
                keyword_newest["dense"][c].append(identity)
                matches_by_conversation["dense"][c] += 1
            if c % 2:
                text = "bench_peer:\n" + text
            data = text.encode("utf-8")
            raw_bytes += len(data)
            logical.update(encoded([index, raw_type, text]))
            compressed = bool(compressor and index % config["compress_every"] == 0)
            value = compressor.compress(data) if compressed else text
            stored_bytes += len(value) if isinstance(value, bytes) else len(data)
            # Repeated local/server IDs across shards/conversations are intentional.
            row = (local_id, timestamp, raw_type, 1 if index % 7 == 0 else 2,
                   value, b"", local_id, 4 if compressed else 0)
            batches.setdefault((shard, c), []).append(row)
            pending += 1
            if pending >= 1024:
                # Bound generation memory globally, not 256 rows per table.
                for (batch_shard, batch_c), batch in batches.items():
                    if batch:
                        connections[batch_shard].executemany(
                            f'INSERT INTO "{table_name(batch_c)}" VALUES (?,?,?,?,?,?,?,?)', batch)
                        batch.clear()
                pending = 0
        for (shard, c), batch in batches.items():
            if batch:
                connections[shard].executemany(f'INSERT INTO "{table_name(c)}" VALUES (?,?,?,?,?,?,?,?)', batch)
        for connection in connections:
            for c in range(config["conversations"]):
                if config["index"] == "time":
                    table = table_name(c)
                    # Both precise raw-time and legacy truncated-second order.
                    connection.execute(f'CREATE INDEX "idx_raw_{c}" ON "{table}" (create_time,local_id)')
                    connection.execute(f'CREATE INDEX "idx_legacy_{c}" ON "{table}" '
                                       '(CAST(create_time/1000 AS INTEGER),local_id,create_time)')
            connection.commit()
    finally:
        for connection in connections:
            connection.close()
    return {
        "generation_ms": (time.perf_counter_ns() - start) / 1e6,
        "logical_sha256": logical.hexdigest(), "rows": config["rows"],
        "conversation_rows": counts, "expected_matches": {"sparse": sparse_total, "dense": dense_total, "none": 0},
        "expected_identity_sha256": {name: {
            "first": hashlib.sha256(encoded(list(reversed(keys))[:config["page_size"]])).hexdigest(),
            "second": hashlib.sha256(encoded(list(reversed(keys))[config["page_size"]:2 * config["page_size"]])).hexdigest(),
        } for name, keys in newest.items()},
        "expected_matches_by_conversation": matches_by_conversation,
        "expected_keyword_identity_sha256": {
            name: {str(c): {
                "first": hashlib.sha256(encoded(list(reversed(keys))[:config["page_size"]])).hexdigest(),
                "second": hashlib.sha256(encoded(list(reversed(keys))[config["page_size"]:2 * config["page_size"]])).hexdigest(),
            } for c, keys in enumerate(conversations)}
            for name, conversations in keyword_newest.items()
        },
        "raw_content_bytes": raw_bytes, "stored_content_bytes": stored_bytes,
        "database_bytes": sum(path.stat().st_size for path in paths),
        "files": {path.name: file_hash(path) for path in paths},
    }


class Metrics:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.times: dict[str, int] = {}
        self.statements: dict[str, tuple[str, tuple[Any, ...]]] = {}

    def inc(self, key: str, value: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + value

    def timed(self, key: str, function: Any, *args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter_ns()
        try:
            return function(*args, **kwargs)
        finally:
            self.times[key] = self.times.get(key, 0) + time.perf_counter_ns() - start

    def snapshot(self) -> dict[str, Any]:
        keys = ("python_rows_yielded", "metadata_rows_yielded", "body_rows_yielded",
                "keyset_rows_yielded", "keyword_documents_yielded", "transform_calls",
                "image_resolve_calls", "voice_resolve_calls", "transcript_load_calls", "parser_calls",
                "decode_calls", "database_acquisitions", "sql_statements", "sql_count_calls",
                "cursor_count_calls", "schema_inspections", "snapshot_validations",
                "sql_progress_callbacks", "retained_search_hits")
        counts = {key: self.counts.get(key, 0) for key in keys}
        counts["media_resolve_calls"] = counts["image_resolve_calls"] + counts["voice_resolve_calls"]
        counts["approx_sql_vm_instructions"] = counts["sql_progress_callbacks"] * 1000
        return {"counts": counts, "timing_ms_non_additive": {key: value / 1e6 for key, value in self.times.items()}}


def instrument(source_module: Any, reader_module: Any, metrics: Metrics) -> None:
    cls = reader_module.SQLiteShardReader
    original_execute, original_iter = cls.execute, cls.iter_rows
    original_keyset, original_progress = cls.iter_keyset_rows, cls._progress

    def execute(self: Any, sql: str, parameters: Any = ()) -> Any:
        metrics.inc("sql_statements")
        # Store at most one example per SELECT shape, for EXPLAIN after timing.
        if sql.startswith("SELECT") and len(metrics.statements) < 32:
            metrics.statements.setdefault(sql, (sql, tuple(parameters)))
        return metrics.timed("sql_execute", original_execute, self, sql, parameters)

    def iterate(self: Any, *args: Any, **kwargs: Any) -> Any:
        iterator = original_iter(self, *args, **kwargs)
        try:
            while True:
                try:
                    row = metrics.timed("sql_iteration", next, iterator)
                except StopIteration:
                    return
                metrics.inc("python_rows_yielded")
                metrics.inc("metadata_rows_yielded" if kwargs.get("metadata_only") else "body_rows_yielded")
                yield row
        finally:
            iterator.close()

    def iterate_keyset(self: Any, *args: Any, **kwargs: Any) -> Any:
        iterator = original_keyset(self, *args, **kwargs)
        try:
            while True:
                try:
                    row = metrics.timed("keyset_iteration", next, iterator)
                except StopIteration:
                    return
                metrics.inc("keyset_rows_yielded")
                metrics.inc("metadata_rows_yielded")
                yield row
        finally:
            iterator.close()

    def progress(self: Any) -> int:
        metrics.inc("sql_progress_callbacks")
        return original_progress(self)

    cls.execute, cls.iter_rows, cls.iter_keyset_rows, cls._progress = execute, iterate, iterate_keyset, progress
    for name, counter, timing in (("count_rows", "sql_count_calls", "sql_count"),
                                   ("count_cursor_rows", "cursor_count_calls", "cursor_count"),
                                   ("inspect_table", "schema_inspections", "sql_schema")):
        original = getattr(cls, name)

        def wrapper(self: Any, *args: Any, _original: Any = original, _counter: str = counter,
                    _timing: str = timing, **kwargs: Any) -> Any:
            metrics.inc(_counter)
            return metrics.timed(_timing, _original, self, *args, **kwargs)
        setattr(cls, name, wrapper)
    original_transform = source_module.WeChat4Source._row_to_message

    def transform(self: Any, *args: Any, **kwargs: Any) -> Any:
        metrics.inc("transform_calls")
        return metrics.timed("transform", original_transform, self, *args, **kwargs)

    source_module.WeChat4Source._row_to_message = transform
    for name, counter, timing in (("parse_appmsg", "parser_calls", "parser"),
                                   ("_decode_content", "decode_calls", "decode")):
        original = getattr(source_module, name)

        def wrapper(*args: Any, _original: Any = original, _counter: str = counter,
                    _timing: str = timing, **kwargs: Any) -> Any:
            metrics.inc(_counter)
            return metrics.timed(_timing, _original, *args, **kwargs)
        setattr(source_module, name, wrapper)


class SyntheticDatabases:
    def __init__(self, root: Path, shards: int, metrics: Metrics) -> None:
        self.paths = {f"message\\message_{s:03d}.db": root / f"shard_{s:03d}.sqlite" for s in range(shards)}
        self.metrics = metrics

    def get(self, name: str) -> Path:
        self.metrics.inc("database_acquisitions")
        return self.paths[name]  # Unknown paths fail closed; no directory discovery.

    @staticmethod
    def _signature(path: Path) -> tuple[int, int, int]:
        info = path.stat()
        return info.st_size, info.st_mtime_ns, getattr(info, "st_ino", 0)

    def get_snapshot(self, name: str) -> Any:
        path = self.get(name)
        return SimpleNamespace(path=path, generation=1, signature=self._signature(path))

    def is_snapshot_current(self, name: str, snapshot: Any) -> bool:
        self.metrics.inc("snapshot_validations")
        try:
            path = self.paths[name]
            return (snapshot.path == path and snapshot.generation == 1
                    and snapshot.signature == self._signature(path))
        except (KeyError, OSError, AttributeError):
            return False


class NoIOMedia:
    def __init__(self, counter: str, metrics: Metrics) -> None:
        self.counter, self.metrics = counter, metrics

    def resolve(self, *_args: Any) -> None:
        self.metrics.inc(self.counter)
        return None

    def load(self, *_args: Any) -> None:
        self.metrics.inc("transcript_load_calls")
        return None


def synthetic_source(root: Path, config: dict[str, Any], modules: Any, metrics: Metrics) -> Any:
    source_module, _reader, _search, models = modules
    # Bypass __init__: even PrivateTempRoot/product-data initialization is avoided.
    source = source_module.WeChat4Source.__new__(source_module.WeChat4Source)
    source._connected = True
    source._page_generation = 1
    source._media_revision = 0
    source._cursor_sessions = source_module.PageSessionManager()
    source._own_wxid = "bench_self"
    source._contacts = {"bench_peer": "synthetic peer", "bench_self": "synthetic self"}
    source._databases = SyntheticDatabases(root, config["shards"], metrics)
    source._images = NoIOMedia("image_resolve_calls", metrics)
    source._voices = NoIOMedia("voice_resolve_calls", metrics)
    source._transcripts = NoIOMedia("transcript_load_calls", metrics)
    source.image_key_available = False
    source.voice_available = False
    source._conversations = [models.Conversation(conversation_id(c), f"synthetic conversation {c}",
                             models.ConversationKind.GROUP if c % 2 else models.ConversationKind.DIRECT)
                             for c in range(config["conversations"])]
    source._locations = {conversation_id(c): [(relative, table_name(c)) for relative in source._databases.paths]
                         for c in range(config["conversations"])}
    return source


def message_wire(message: Any) -> dict[str, Any]:
    # Harness serialization, NOT a claim that worker optional fields are wired up.
    return {"id": message.id, "sender": message.sender, "timestamp": message.timestamp.isoformat(),
            "content": message.content, "kind": message.type.value, "isOutgoing": message.is_outgoing,
            "replyTo": message.reply_to, "transcript": message.transcript}


def documents(source: Any, config: dict[str, Any], modules: Any, deadline: float) -> Any:
    """Harness adapter: production reader + converter; no live media or cache I/O."""
    _source_module, reader_module, search, _models = modules
    with ExitStack() as stack:
        for shard, relative in enumerate(source._databases.paths):
            reader = stack.enter_context(reader_module.SQLiteShardReader(source._databases.get(relative), deadline=deadline))
            own = reader.own_sender_id(source._own_wxid)
            for c, conversation in enumerate(source._conversations):
                table = table_name(c)
                schema = reader.inspect_table(table)
                for row in reader.iter_rows(table, schema, None, None, precise=True):
                    converted = source._row_to_message(conversation, row, own, relative, enrich_media=False, precise=True)
                    message = message_wire(converted.message)
                    locator = (shard, table, int(row["physical_rowid"]))
                    yield search.SearchDocument(
                        {"id": conversation.id, "title": conversation.name, "kind": conversation.kind.value},
                        message, (reader_module.epoch_microseconds(row["create_time"]), conversation.id,
                                  f"shard-{shard:03d}", table, int(row["physical_rowid"])),
                        locator, search.content_fingerprint(*locator, row["create_time"], row["message_content"]),
                        converted.parse_status, converted.content_truncated,
                    )


def prepare_keyword_session(
    source: Any, config: dict[str, Any], modules: Any, metrics: Metrics, *,
    query_name: str = "sparse", cache: Any = None, phase_times: dict[str, float] | None = None,
) -> Any:
    """Production B3 scan/cache adapter over the synthetic WeChat4 source."""
    source_module, _reader, search, _models = modules
    query = QUERIES[query_name]
    conversation = conversation_id(0)
    generations: dict[str, Any] = {}
    criteria = search.KeywordSearchCriteria(
        query, None, None, "desc", conversation_id=conversation,
        media_selection=source.keyword_media_selection(),
    )
    deadline = time.monotonic() + config["timeout"]
    documents = source.iter_keyword_documents(
        conversation, None, None, deadline=deadline, generations=generations,
        query=query if config.get("keyword_prefilter", False) else None,
    )

    def counted_documents() -> Any:
        try:
            for document in documents:
                metrics.inc("keyword_documents_yielded")
                if document is not None:
                    metrics.inc("keyword_identities_built")
                yield document
        finally:
            documents.close()

    preview = None
    if config.get("body_preview", False):
        # Production wire preview hook, applied after full-text matching.
        from wechat_memory.message_bodies import bounded_preview
        preview = bounded_preview
    scan_started = time.perf_counter_ns()
    entries, total, candidates = search.scan_keyword_documents(
        counted_documents(), query, "desc", deadline=deadline, max_candidates=source_module.MAX_MESSAGES,
        preview=preview,
    )
    if phase_times is not None:
        phase_times["scan_keyword_documents_ms"] = (time.perf_counter_ns() - scan_started) / 1e6
    cache = cache or search.KeywordPageCache()
    publication_started = time.perf_counter_ns()
    session = cache.create(
        "wechat4", "synthetic-source-v1", entries, total, candidates, generations, criteria,
    )
    if phase_times is not None:
        phase_times["cache_publication_ms"] = (time.perf_counter_ns() - publication_started) / 1e6
    return cache, session, generations, criteria


def keyword_cursor_page(source: Any, cache: Any, session: Any, generations: Any,
                        criteria: Any, cursor: str | None, limit: int) -> dict[str, Any]:
    source.validate_keyword_generations(generations)
    return cache.cursor_page(
        session.page_session_id, "wechat4", "synthetic-source-v1", generations, criteria,
        cursor=cursor, limit=limit,
    )


def synthetic_stress_document(index: int, text: str, search: Any) -> Any:
    conversation = {"id": "synthetic-offline", "title": "Synthetic B3 cache fixture", "kind": "direct"}
    timestamp = f"2026-11-24T00:{index // 60 % 60:02d}:{index % 60:02d}+08:00"
    message = {"id": f"stress-{index:04d}", "sender": "synthetic sender", "timestamp": timestamp,
               "content": text, "kind": "text"}
    return search.SearchDocument(
        conversation, message, (1_795_478_400_000_000 + index, "synthetic-offline", "memory", "messages", index),
        ("synthetic-offline", "messages", index), f"synthetic-fingerprint-{index:04d}",
    )


def stress_fixture(search: Any, *, target_bytes: int, include_publication_overhead: bool) -> Any:
    """Size a single synthetic offline B3 snapshot against the real default ledger."""
    if search.QUERY_CACHE_BYTES != 32 * 1024 * 1024:
        raise RuntimeError("cache stress requires the production 32 MiB default")
    query = "B3_STRESS_NEEDLE"
    text = query + "x" * (32_768 - len(query))
    criteria = search.KeywordSearchCriteria(
        query, None, None, "asc", conversation_id="synthetic-offline",
        media_selection={"recoverVoice": False, "recoverImages": False},
    )
    generations = {"synthetic": "offline-fixture-v1"}
    fixed = search._SESSION_OVERHEAD_BYTES
    if include_publication_overhead:
        fixed += 4 * len(repr(generations)) + 4 * len(search._criteria_fingerprint(criteria))
    documents = []
    retained = fixed
    index = 0
    while index < 2_000:
        document = synthetic_stress_document(index, text, search)
        borrowed = search.KeywordPageEntry(
            document.conversation, document.message, document.sort_key, document.locator, document.fingerprint,
        )
        entry_bytes = search._keyword_entry_cache_bytes(borrowed)
        if retained + entry_bytes > target_bytes:
            break
        documents.append(document)
        retained += entry_bytes
        index += 1
    if not documents:
        raise RuntimeError("stress target did not fit one synthetic B3 entry")
    return documents, criteria, generations, retained, text


def process_high_water_working_set_bytes() -> int | None:
    """Return Win32 PSAPI's process high-water working set, not an RSS bound."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        size_t = ctypes.c_size_t

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                (name, size_t) for name in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                          "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                          "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
        current = ctypes.windll.kernel32.GetCurrentProcess
        current.restype = ctypes.c_void_p
        query = ctypes.windll.psapi.GetProcessMemoryInfo
        query.argtypes = [ctypes.c_void_p, ctypes.POINTER(Counters), wintypes.DWORD]
        query.restype = wintypes.BOOL
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        if query(current(), ctypes.byref(counters), counters.cb):
            return int(counters.PeakWorkingSetSize)
    except (AttributeError, OSError):
        return None
    return None


def parser_samples(source_module: Any, config: dict[str, Any]) -> dict[str, Any]:
    fixed = {**config, "card_percent": 100, "media_percent": 0, "long_every": 0, "conversations": 1}
    samples = [synthetic_message(i, fixed)[:2] for i in range(4)]
    samples.extend([
        (49, '<!DOCTYPE msg [<!ENTITY x SYSTEM "file:///BENCH_NEVER_OPEN">]><msg>&x;</msg>'),
        (49, "<msg><broken>"),
        (49, "<x>" * 33 + "deep" + "</x>" * 33),
    ])
    items = []
    for raw_type, text in samples:
        projection = source_module.parse_appmsg(text, raw_type)
        items.append({"status": projection.parse_status, "truncated": projection.truncated,
                      "canonicalBytes": len(projection.canonical_text.encode("utf-8")),
                      "kind": projection.display_kind})
    return {"items": items, "total": len(items), "nextOffset": None}


def explain(root: Path, statements: Any) -> list[dict[str, Any]]:
    # Collected after measurement. All generated shards have identical schema.
    with sqlite3.connect((root / "shard_000.sqlite").as_uri() + "?mode=ro", uri=True) as connection:
        results = []
        for sql, parameters in statements:
            try:
                plan = [row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + sql, parameters)]
            except sqlite3.Error:
                plan = ["EXPLAIN unavailable"]
            results.append({"sql": sql, "plan": plan})
        return results


def measure(function: Any, metrics: Metrics, trace: bool, temperature: str, *,
            prepare: Any = None, identity_conversation: str | None = None) -> tuple[dict[str, Any], Any]:
    metrics.counts.clear()
    metrics.times.clear()
    if trace:
        tracemalloc.start()
    prepared = None
    setup_ms = 0.0
    setup_work = None
    setup_details = None
    payload = None
    identity_hash_override = None
    cache_bytes: int | None = 0
    wire = b""
    status: dict[str, Any]
    try:
        if prepare is not None:
            setup_start = time.perf_counter_ns()
            prepared = prepare()
            setup_ms = (time.perf_counter_ns() - setup_start) / 1e6
            setup_work = metrics.snapshot()
            if isinstance(prepared, dict):
                setup_details = prepared.get("benchmark_details")
            metrics.counts.clear()
            metrics.times.clear()
        start, cpu = time.perf_counter_ns(), time.process_time_ns()
        try:
            measured = function(prepared) if prepare is not None else function()
            if len(measured) == 3:
                payload, cache_bytes, identity_hash_override = measured
            else:
                payload, cache_bytes = measured
            wire = encoded({key: value for key, value in payload.items() if key != "benchmark_details"})
            status = {"status": "ok"}
        except Exception as error:
            status = {"status": "error", "error_code": getattr(error, "code", type(error).__name__)}
        elapsed, cpu_elapsed = time.perf_counter_ns() - start, time.process_time_ns() - cpu
    except Exception as error:
        elapsed = cpu_elapsed = 0
        status = {"status": "error", "error_code": getattr(error, "code", type(error).__name__)}
    peak = tracemalloc.get_traced_memory()[1] if trace else None
    if trace:
        tracemalloc.stop()
    report = {**status, "temperature": temperature, "latency_ms": elapsed / 1e6,
              "measured_operation_latency_ms": elapsed / 1e6,
              "setup_latency_ms": setup_ms, "cpu_ms": cpu_elapsed / 1e6,
              "tracemalloc_peak_bytes": peak,
              "process_high_water_working_set_bytes": process_high_water_working_set_bytes(),
              "process_memory_measurement": "Win32 PSAPI PeakWorkingSetSize" if os.name == "nt" else None,
              "response_bytes": len(wire), "cache_accounted_bytes": cache_bytes,
              "setup_work": setup_work, "setup_details": setup_details, **metrics.snapshot()}
    if payload is not None:
        details = payload.get("benchmark_details")
        if details is not None:
            report["benchmark_details"] = details
        items = payload.get("items", [])
        stable_items = [{key: value for key, value in item.items() if key != "hitId"} for item in items]
        report.update({"returned_items": len(items), "total": payload.get("total"),
                       "candidate_count": payload.get("candidateCount"),
                       "next_offset": payload.get("nextOffset"), "truncated": payload.get("truncated", False),
                       "coverage": payload.get("coverage"),
                       "canonical_output_bytes": sum(len(item.get("content", "").encode("utf-8")) for item in items),
                       "snippet_output_bytes": sum(len(item.get("snippet", "").encode("utf-8")) for item in items),
                       "output_sha256": hashlib.sha256(encoded(stable_items)).hexdigest()})
        if ((not items and ("searchId" in payload or identity_conversation is not None))
                or (items and ("conversationId" in items[0] or identity_conversation is not None))):
            identities = []
            for item in items:
                delta = datetime.fromisoformat(item["timestamp"]).astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
                micros = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
                identities.append([item.get("conversationId", identity_conversation),
                                   item.get("messageId", item.get("id")), micros])
            report["identity_sha256"] = hashlib.sha256(encoded(identities)).hexdigest()
        if items and "canonicalBytes" in items[0]:
            report["canonical_output_bytes"] = sum(item["canonicalBytes"] for item in items)
            report["parser_statuses"] = [item["status"] for item in items]
    if identity_hash_override is not None:
        report["identity_sha256"] = identity_hash_override
    return report, payload


def b2_page_offset(config: dict[str, Any], *, reverse: bool = False) -> int:
    rows_in_conversation = (config["rows"] + config["conversations"] - 1) // config["conversations"]
    maximum_start = max(0, rows_in_conversation - config["page_size"])
    target = min(config["deep_offset"], maximum_start) // config["page_size"] * config["page_size"]
    if reverse and maximum_start >= config["page_size"]:
        target = max(config["page_size"], target)
    return target


def page_object_identity_sha256(page: Any, conversation: str) -> str:
    identities = []
    for item in page.items:
        message = getattr(item, "message", item)
        delta = message.timestamp.astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
        micros = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
        identities.append([conversation, message.id, micros])
    return hashlib.sha256(encoded(identities)).hexdigest()


def message_items_identity_sha256(items: Any, conversation: str) -> str:
    identities = []
    for item in items:
        delta = datetime.fromisoformat(item["timestamp"]).astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
        micros = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
        identities.append([conversation, item["id"], micros])
    return hashlib.sha256(encoded(identities)).hexdigest()


def cursor_page_at(source: Any, source_session_id: str, config: dict[str, Any], offset: int) -> Any:
    page = source.get_messages_page(
        conversation_id(0), source_session_id=source_session_id,
        start_epoch=None, end_epoch_exclusive=None, order="desc", limit=config["page_size"],
    )
    if page.total != (config["rows"] + config["conversations"] - 1) // config["conversations"]:
        raise RuntimeError("cursor first-page total differs from the synthetic row oracle")
    current_offset = 0
    while current_offset < offset:
        if page_object_identity_sha256(page, conversation_id(0)) != expected_cursor_identity_sha256(config, current_offset):
            raise RuntimeError("cursor traversal page differs from the synthetic identity oracle")
        if page.next_cursor is None:
            raise RuntimeError("cursor ended before the synthetic target offset")
        prior_count = len(page.items)
        page = source.get_messages_cursor_page(
            source_session_id, page.page_session_id, page.next_cursor, limit=config["page_size"],
        )
        current_offset += prior_count
    if current_offset != offset:
        raise RuntimeError("cursor page size changed before the synthetic target offset")
    if page_object_identity_sha256(page, conversation_id(0)) != expected_cursor_identity_sha256(config, current_offset):
        raise RuntimeError("cursor target page differs from the synthetic identity oracle")
    return page


def expected_cursor_identity_sha256(config: dict[str, Any], offset: int, *, order: str = "desc") -> str:
    rows = (config["rows"] + config["conversations"] - 1) // config["conversations"]
    size = min(config["page_size"], max(0, rows - offset))
    if order == "desc":
        ordinals = range(rows - 1 - offset, rows - 1 - offset - size, -1)
    else:
        ordinals = range(offset, offset + size)
    identities = []
    for ordinal in ordinals:
        timestamp_ms = 1_767_225_600_000 + ordinal * 137
        local_id = ordinal // config["shards"] + 1
        identities.append([conversation_id(0), str(local_id), timestamp_ms * 1000])
    return hashlib.sha256(encoded(identities)).hexdigest()


def expected_keyword_page_identity_sha256(
    config: dict[str, Any], query_name: str, offset: int, limit: int,
) -> str:
    rows = (config["rows"] + config["conversations"] - 1) // config["conversations"]
    matches = []
    for ordinal in range(rows):
        index = ordinal * config["conversations"]
        _raw_type, _body, sparse, dense = synthetic_message(index, config)
        matched = sparse if query_name == "sparse" else dense if query_name == "dense" else False
        if not matched:
            continue
        timestamp_ms = 1_767_225_600_000 + ordinal * 137
        matches.append([conversation_id(0), str(ordinal // config["shards"] + 1), timestamp_ms * 1000])
    selected = list(reversed(matches))[offset:offset + limit]
    return hashlib.sha256(encoded(selected)).hexdigest()


def child(spec: dict[str, Any]) -> dict[str, Any]:
    config, root, case = spec["config"], Path(spec["root"]), spec["case"]
    # Refuse anything without the marker created by this harness.
    for shard in range(config["shards"]):
        with sqlite3.connect((root / f"shard_{shard:03d}.sqlite").as_uri() + "?mode=ro", uri=True) as connection:
            if connection.execute("SELECT marker FROM benchmark_meta").fetchone() != (FORMAT,):
                raise ValueError("Not a synthetic benchmark fixture")
    modules = production()
    source_module, _reader_module, search, _models = modules
    metrics = Metrics()
    instrument(source_module, modules[1], metrics)
    source = synthetic_source(root, config, modules, metrics)
    row_count = (config["rows"] + config["conversations"] - 1) // config["conversations"]
    limited_cases = (case.startswith(("legacy_", "b1_", "keyword_legacy", "b3_keyword_")))
    if limited_cases and row_count > source_module.MAX_MESSAGES:
        return {"case": case, "status": "skipped", "reason": "production conversation candidate limit", "runs": []}
    offset = config["deep_offset"] if case.endswith("deep") else 0
    cache = search.SearchCache()
    worker_module = importlib.import_module("worker")
    setup = None
    prepare = None
    identity_conversation = None

    def scan(pattern: str) -> tuple[dict[str, Any], int]:
        deadline = time.monotonic() + config["timeout"]
        hits, total, coverage = search.scan_documents(documents(source, config, modules, deadline),
                                                       QUERIES[pattern], "desc", deadline=deadline)
        metrics.inc("retained_search_hits", len(hits))
        session = cache.create("synthetic-harness", "synthetic-source-v1", hits, total, coverage, "immutable-fixture-v1")
        return search.search_page(session, 0, config["page_size"]), session.cache_bytes

    if case == "global_cached_page":
        setup, initial = measure(lambda: scan("dense"), metrics, config["tracemalloc"], "setup_scan_not_a_continuation")
        if initial is None or setup["status"] != "ok":
            return {"case": case, "status": "error", "setup": setup, "runs": []}
        search_id = initial["searchId"]

        def operation() -> tuple[dict[str, Any], int]:
            session = cache.get(search_id, "synthetic-harness", "synthetic-source-v1")
            return search.search_page(session, config["page_size"], config["page_size"]), session.cache_bytes
        path = "production SearchCache.get/search_page (A only; setup scan reported separately)"
    elif case.startswith("global_"):
        def operation() -> tuple[dict[str, Any], int]:
            cache.clear()
            return scan(case.removeprefix("global_"))
        path = "production scan_documents/SearchCache with harness-only synthetic iterator"
    elif case == "parser_sample":
        def operation() -> tuple[dict[str, Any], int]:
            return parser_samples(source_module, config), 0
        path = "production parse_appmsg; four supported shapes plus DTD/malformed/depth probes"
    elif case == "b2_first":
        def operation() -> tuple[dict[str, Any], int | None]:
            page = source.get_messages_page(
                conversation_id(0), source_session_id="synthetic-source-v1",
                start_epoch=None, end_epoch_exclusive=None, order="desc", limit=config["page_size"],
            )
            return (worker_module._cursor_page_result(page, config["page_size"], first_page=True), None,
                    page_object_identity_sha256(page, conversation_id(0)))
        identity_conversation = conversation_id(0)
        path = "production WeChat4Source.get_messages_page + worker cursor response validator"
    elif case == "b2_deep":
        target = b2_page_offset(config)
        prepare = lambda: cursor_page_at(source, "synthetic-source-v1", config, max(0, target - config["page_size"])) if target else None

        def operation(prior_page: Any) -> tuple[dict[str, Any], int | None]:
            if prior_page is None:
                page = source.get_messages_page(
                    conversation_id(0), source_session_id="synthetic-source-v1",
                    start_epoch=None, end_epoch_exclusive=None, order="desc", limit=config["page_size"],
                )
                first = True
            else:
                if prior_page.next_cursor is None:
                    raise RuntimeError("deep cursor setup produced no next boundary")
                page = source.get_messages_cursor_page(
                    "synthetic-source-v1", prior_page.page_session_id, prior_page.next_cursor,
                    limit=config["page_size"],
                )
                first = False
            return (worker_module._cursor_page_result(
                page, config["page_size"], page.page_session_id, first_page=first,
            ), None, page_object_identity_sha256(page, conversation_id(0)))
        identity_conversation = conversation_id(0)
        offset = target
        path = "production B2 keyset continuation at computed deep page; setup traversal reported separately"
    elif case == "b2_reverse":
        target = b2_page_offset(config, reverse=True)
        prepare = lambda: cursor_page_at(source, "synthetic-source-v1", config, target)

        def operation(current_page: Any) -> tuple[dict[str, Any], int | None]:
            if current_page.previous_cursor is None:
                raise RuntimeError("reverse cursor setup produced no previous boundary")
            page = source.get_messages_cursor_page(
                "synthetic-source-v1", current_page.page_session_id, current_page.previous_cursor,
                limit=config["page_size"],
            )
            return (worker_module._cursor_page_result(
                page, config["page_size"], current_page.page_session_id,
            ), None, page_object_identity_sha256(page, conversation_id(0)))
        identity_conversation = conversation_id(0)
        offset = max(0, target - config["page_size"])
        path = "production B2 before-cursor continuation after deep traversal; setup reported separately"
    elif case in {"b3_keyword_first", "b3_keyword_dense_first", "b3_keyword_none_first"}:
        query_name = {"b3_keyword_first": "sparse", "b3_keyword_dense_first": "dense",
                      "b3_keyword_none_first": "none"}[case]

        def operation() -> tuple[dict[str, Any], int]:
            phase_times: dict[str, float] = {}
            keyword_cache, session, generations, criteria = prepare_keyword_session(
                source, config, modules, metrics, query_name=query_name, phase_times=phase_times,
            )
            page_started = time.perf_counter_ns()
            page = keyword_cursor_page(source, keyword_cache, session, generations, criteria, None, config["page_size"])
            phase_times["first_page_creation_ms"] = (time.perf_counter_ns() - page_started) / 1e6
            page["benchmark_details"] = phase_times
            return page, session.cache_bytes
        identity_conversation = conversation_id(0)
        path = "production WeChat4Source.iter_keyword_documents + scan_keyword_documents + KeywordPageCache"
    elif case == "b3_keyword_continuation":
        holder: dict[str, Any] = {}

        def initial_keyword_scan() -> tuple[dict[str, Any], int]:
            phase_times: dict[str, float] = {}
            keyword_cache, session, generations, criteria = prepare_keyword_session(
                source, config, modules, metrics, phase_times=phase_times,
            )
            if session.total < 2:
                raise RuntimeError("B3 continuation fixture requires at least two sparse matches")
            initial_limit = min(config["page_size"], max(1, session.total - 1))
            page_started = time.perf_counter_ns()
            page = keyword_cursor_page(source, keyword_cache, session, generations, criteria, None, initial_limit)
            phase_times["initial_page_creation_ms"] = (time.perf_counter_ns() - page_started) / 1e6
            page["benchmark_details"] = {"initial_page_limit": initial_limit, **phase_times}
            holder.update(cache=keyword_cache, session=session, generations=generations,
                          criteria=criteria, initial=page, initial_limit=initial_limit)
            return page, session.cache_bytes

        setup, _initial = measure(initial_keyword_scan, metrics, config["tracemalloc"], "B3_full_first_scan_separately_measured")
        if setup["status"] != "ok":
            return {"case": case, "status": "error", "setup": setup, "runs": []}

        def operation() -> tuple[dict[str, Any], int]:
            initial = holder["initial"]
            if not initial["nextCursor"]:
                raise RuntimeError("B3 setup scan has no continuation cursor")
            session = holder["session"]
            page = keyword_cursor_page(
                source, holder["cache"], session, holder["generations"], holder["criteria"],
                initial["nextCursor"], config["page_size"],
            )
            return page, session.cache_bytes
        identity_conversation = conversation_id(0)
        offset = holder.get("initial_limit", config["page_size"])
        path = "production KeywordPageCache.cursor_page continuation; complete B3 first scan reported separately"
    elif case == "b3_keyword_multiple_sessions":
        holder: dict[str, Any] = {}

        def prepare_multiple() -> Any:
            keyword_cache = search.KeywordPageCache()
            sessions = {}
            for query_name in ("sparse", "dense"):
                phase_times: dict[str, float] = {}
                current_cache, session, generations, criteria = prepare_keyword_session(
                    source, config, modules, metrics, query_name=query_name, cache=keyword_cache,
                    phase_times=phase_times,
                )
                initial_limit = min(config["page_size"], max(1, session.total // 2))
                page_started = time.perf_counter_ns()
                initial = keyword_cursor_page(
                    source, current_cache, session, generations, criteria, None, initial_limit,
                )
                phase_times["initial_page_creation_ms"] = (time.perf_counter_ns() - page_started) / 1e6
                sessions[query_name] = {
                    "cache": current_cache, "session": session, "generations": generations,
                    "criteria": criteria, "initial": initial, "initial_limit": initial_limit,
                    "phase_times": phase_times,
                }
            holder.update(cache=keyword_cache, sessions=sessions)
            holder["benchmark_details"] = {
                "queries": {name: {
                    "total": values["session"].total,
                    "candidate_count": values["session"].candidate_count,
                    "cache_accounted_bytes": values["session"].cache_bytes,
                    "initial_page_limit": values["initial_limit"],
                    "phase_timings_ms": values["phase_times"],
                } for name, values in sessions.items()},
                "combined_cache_accounted_bytes": keyword_cache.bytes_used,
                "all_sessions_retained_together": len(keyword_cache.sessions) == 2,
            }
            return holder

        def operation_multiple(prepared: Any) -> tuple[dict[str, Any], int]:
            pages, session_bytes = {}, {}
            for query_name, values in prepared["sessions"].items():
                cursor = values["initial"]["nextCursor"]
                if cursor is None:
                    raise RuntimeError(f"B3 {query_name} session has no continuation page")
                pages[query_name] = keyword_cursor_page(
                    source, values["cache"], values["session"], values["generations"],
                    values["criteria"], cursor, config["page_size"],
                )
                session_bytes[query_name] = values["session"].cache_bytes
            sparse = pages["sparse"]
            sparse["benchmark_details"] = {
                "simultaneous_query_count": len(prepared["sessions"]),
                "queries": {name: {
                    "total": values["session"].total,
                    "candidate_count": values["session"].candidate_count,
                    "cache_accounted_bytes": values["session"].cache_bytes,
                    "initial_page_limit": values["initial_limit"],
                    "first_scan_phase_timings_ms": values["phase_times"],
                    "first_page_items": len(values["initial"]["items"]),
                    "continuation_items": len(pages[name]["items"]),
                    "continuation_identity_sha256": message_items_identity_sha256(
                        pages[name]["items"], conversation_id(0),
                    ),
                } for name, values in prepared["sessions"].items()},
                "combined_cache_accounted_bytes": prepared["cache"].bytes_used,
                "shared_ledger_bytes": search._QUERY_MEMORY.bytes_used,
                "all_sessions_retained_together": len(prepared["cache"].sessions) == 2,
            }
            return sparse, sum(session_bytes.values())

        prepare = prepare_multiple
        operation = lambda prepared: operation_multiple(prepared)
        identity_conversation = conversation_id(0)
        path = "two production B3 snapshots resident together in one KeywordPageCache; both continuations measured"
    elif case == "b3_keyword_ttl":
        def operation_ttl() -> tuple[dict[str, Any], int]:
            phase_times: dict[str, float] = {}
            keyword_cache, session, generations, criteria = prepare_keyword_session(
                source, config, modules, metrics, phase_times=phase_times,
            )
            before = keyword_cache.bytes_used
            expired_code = None
            expiry_started = time.perf_counter_ns()
            with patch.object(search.time, "monotonic", return_value=session.expires_at):
                try:
                    keyword_cache.get(
                        session.page_session_id, "wechat4", "synthetic-source-v1", generations, criteria,
                    )
                except search.SearchError as error:
                    expired_code = error.code
            expiry_latency_ms = (time.perf_counter_ns() - expiry_started) / 1e6
            payload = {"items": [], "total": session.total, "benchmark_details": {
                "ttl_seconds": search.KEYWORD_PAGE_TTL_SECONDS,
                "scan_and_publication_phase_timings_ms": phase_times,
                "ttl_expiry_operation_latency_ms": expiry_latency_ms,
                "expired_code": expired_code,
                "cache_bytes_before_expiry": before,
                "cache_bytes_after_expiry": keyword_cache.bytes_used,
                "session_count_after_expiry": len(keyword_cache.sessions),
            }}
            return payload, keyword_cache.bytes_used

        operation = operation_ttl
        path = "production KeywordPageCache fixed-TTL purge with monotonic time advanced to expires_at"
    elif case in {"b3_cache_near", "b3_cache_overflow"}:
        if case == "b3_cache_near":
            target = int(search.QUERY_CACHE_BYTES * 0.98)
            prepare = lambda: stress_fixture(
                search, target_bytes=target, include_publication_overhead=True,
            )

            def operation_stress_near(prepared: Any) -> tuple[dict[str, Any], int]:
                documents_fixture, criteria, generations, estimated_bytes, _text = prepared
                cache = search.KeywordPageCache()

                def counted() -> Any:
                    try:
                        for document in documents_fixture:
                            metrics.inc("keyword_documents_yielded")
                            yield document
                    finally:
                        pass

                deadline = time.monotonic() + config["timeout"]
                scan_started = time.perf_counter_ns()
                entries, total, candidates = search.scan_keyword_documents(
                    counted(), criteria.query, criteria.order, deadline=deadline,
                    max_candidates=len(documents_fixture),
                )
                scan_ms = (time.perf_counter_ns() - scan_started) / 1e6
                publication_started = time.perf_counter_ns()
                session = cache.create(
                    "offline", "synthetic-offline-session", entries, total, candidates, generations, criteria,
                )
                publication_ms = (time.perf_counter_ns() - publication_started) / 1e6
                page_started = time.perf_counter_ns()
                page = cache.cursor_page(
                    session.page_session_id, "offline", "synthetic-offline-session", generations,
                    criteria, limit=min(config["page_size"], max(1, total)),
                )
                first_page_ms = (time.perf_counter_ns() - page_started) / 1e6
                cache_bytes = session.cache_bytes
                page["benchmark_details"] = {
                    "fixture": "synthetic in-memory offline SearchDocument corpus; no product data",
                    "target_cache_bytes": target,
                    "predicted_cache_bytes": estimated_bytes,
                    "actual_cache_accounted_bytes": cache_bytes,
                    "cache_budget_bytes": search.QUERY_CACHE_BYTES,
                    "budget_utilization_percent": cache_bytes * 100.0 / search.QUERY_CACHE_BYTES,
                    "candidate_count": candidates,
                    "scan_keyword_documents_ms": scan_ms,
                    "cache_publication_ms": publication_ms,
                    "first_page_creation_ms": first_page_ms,
                    "cache_bytes_after_explicit_clear": None,
                }
                clear_started = time.perf_counter_ns()
                cache.clear()
                page["benchmark_details"]["explicit_clear_ms"] = (time.perf_counter_ns() - clear_started) / 1e6
                page["benchmark_details"]["cache_bytes_after_explicit_clear"] = cache.bytes_used
                return page, cache_bytes

            operation = operation_stress_near
            path = "production scan_keyword_documents/KeywordPageCache on generated in-memory offline documents at default 32 MiB"
        else:
            prepare = lambda: stress_fixture(
                search, target_bytes=search.QUERY_CACHE_BYTES + 512 * 1024,
                include_publication_overhead=False,
            )

            def operation_stress_overflow(prepared: Any) -> tuple[dict[str, Any], int]:
                budget = search.QUERY_CACHE_BYTES
                documents_fixture, criteria, generations, estimated_bytes, _text = prepared
                cache = search.KeywordPageCache()
                closed = []
                yielded = 0

                def counted() -> Any:
                    nonlocal yielded
                    try:
                        for document in documents_fixture:
                            yielded += 1
                            metrics.inc("keyword_documents_yielded")
                            yield document
                    finally:
                        closed.append(True)

                failure_code = None
                failure_stage = "scan_keyword_documents"
                start_ns = time.perf_counter_ns()
                try:
                    entries, total, candidates = search.scan_keyword_documents(
                        counted(), criteria.query, criteria.order, deadline=time.monotonic() + config["timeout"],
                        max_candidates=len(documents_fixture),
                    )
                except search.SearchError as error:
                    failure_code = error.code
                    total = candidates = None
                failure_latency_ms = (time.perf_counter_ns() - start_ns) / 1e6
                if failure_code is None:
                    failure_stage = "unexpected_scan_completion"
                    reservation = getattr(entries, "reservation", None)
                    if reservation is not None:
                        reservation.release()
                        entries.reservation = None
                budget_after_failure = search._QUERY_MEMORY.bytes_used
                sessions_after_failure = len(cache.sessions)

                retry_started = time.perf_counter_ns()
                retry_document = synthetic_stress_document(0, criteria.query + "retry", search)

                def retry_documents() -> Any:
                    metrics.inc("keyword_documents_yielded")
                    yield retry_document

                retry_scan_started = time.perf_counter_ns()
                retry_entries, retry_total, retry_candidates = search.scan_keyword_documents(
                    retry_documents(), criteria.query, criteria.order,
                    deadline=time.monotonic() + config["timeout"], max_candidates=1,
                )
                retry_scan_ms = (time.perf_counter_ns() - retry_scan_started) / 1e6
                retry_publication_started = time.perf_counter_ns()
                retry_session = cache.create(
                    "offline", "synthetic-offline-session", retry_entries, retry_total,
                    retry_candidates, generations, criteria,
                )
                retry_publication_ms = (time.perf_counter_ns() - retry_publication_started) / 1e6
                retry_page_started = time.perf_counter_ns()
                page = cache.cursor_page(
                    retry_session.page_session_id, "offline", "synthetic-offline-session", generations,
                    criteria, limit=1,
                )
                retry_page_ms = (time.perf_counter_ns() - retry_page_started) / 1e6
                retry_latency_ms = (time.perf_counter_ns() - retry_started) / 1e6
                retry_cache_bytes = cache.bytes_used
                page["benchmark_details"] = {
                    "fixture": "synthetic in-memory offline SearchDocument corpus; no product data",
                    "cache_budget_bytes": budget,
                    "estimated_scan_reservation_bytes": estimated_bytes,
                    "failure_stage": failure_stage,
                    "failure_code": failure_code,
                    "overflow_scan_failure_latency_ms": failure_latency_ms,
                    "overflow_candidate_count": len(documents_fixture),
                    "overflow_documents_yielded_including_failing_document": yielded,
                    "iterator_closed": bool(closed),
                    "cache_bytes_after_failure": budget_after_failure,
                    "session_count_after_failure": sessions_after_failure,
                    "retry_total_latency_ms": retry_latency_ms,
                    "retry_scan_keyword_documents_ms": retry_scan_ms,
                    "retry_cache_publication_ms": retry_publication_ms,
                    "retry_page_creation_ms": retry_page_ms,
                    "retry_total": retry_total,
                    "retry_candidate_count": retry_candidates,
                    "cache_bytes_after_successful_retry": retry_cache_bytes,
                    "cache_bytes_after_final_clear": None,
                }
                cache.clear()
                page["benchmark_details"]["cache_bytes_after_final_clear"] = cache.bytes_used
                return page, retry_cache_bytes

            operation = operation_stress_overflow
            path = "production scan_keyword_documents default-budget scan failure and same-process successful retry"
        identity_conversation = "synthetic-offline"
    else:
        def operation() -> tuple[dict[str, Any], int]:
            function = source.get_messages if case.startswith("b1_") else source._get_messages_legacy
            page = function(conversation_id(0), start_epoch=None, end_epoch_exclusive=None,
                            query=QUERIES["dense"] if case.startswith("keyword_legacy") else None,
                            offset=offset, limit=config["page_size"], order="desc")
            return {"items": [message_wire(item) for item in page.items], "total": page.total,
                    "nextOffset": page.next_offset}, 0
        path = "production WeChat4Source." + ("get_messages (inspect counts to detect fallback)" if case.startswith("b1_") else "_get_messages_legacy")

    runs = [measure(
        operation, metrics, config["tracemalloc"],
        "first_call_fresh_process_os_cache_unspecified" if index == 0 and setup is None else "repeat_os_warm_likely_new_sql_connections",
        prepare=prepare, identity_conversation=identity_conversation,
    )[0] for index in range(config["repeats"])]
    result = {"case": case, "status": "ok" if all(run["status"] == "ok" for run in runs) else "error",
              "path": path, "offset": offset, "setup": setup, "runs": runs,
              "query_plans": explain(root, metrics.statements.values())}
    if case in {"b3_keyword_first", "b3_keyword_dense_first", "b3_keyword_none_first"}:
        for run in runs:
            details = run.get("benchmark_details") or {}
            run["scan_keyword_documents_ms"] = details.get("scan_keyword_documents_ms")
            run["cache_publication_ms"] = details.get("cache_publication_ms")
            run["first_page_creation_ms"] = details.get("first_page_creation_ms")
            run["scan_publish_page_and_response_serialization_ms"] = run["measured_operation_latency_ms"]
    elif case == "b3_keyword_continuation":
        setup_details = (setup or {}).get("benchmark_details") or {}
        result["first_scan_setup_latency_ms_including_initial_page_and_response_serialization"] = (
            setup.get("latency_ms") if setup else None
        )
        result["first_scan_phase_timings_ms"] = setup_details
        result["offset"] = setup_details.get("initial_page_limit", offset)
        for run in runs:
            run["continuation_direct_latency_including_response_serialization_ms"] = run["measured_operation_latency_ms"]
            run["cache_accounted_bytes_after_setup"] = setup["cache_accounted_bytes"] if setup else None
    elif case == "b3_keyword_multiple_sessions":
        result["two_query_first_scan_setup_latency_ms_including_pages_and_serialization"] = (
            setup["latency_ms"] if setup else None
        )
        result["two_query_first_scan_phase_timings"] = (setup or {}).get("setup_details")
        result["setup"] = {
            "latency_ms_by_run": [run["setup_latency_ms"] for run in runs],
            "scope": "both full production B3 scans, cache publication, first pages and response serialization",
        }
        for run in runs:
            run["continuation_direct_latency_including_response_serialization_ms"] = run["measured_operation_latency_ms"]
    elif case == "b3_keyword_ttl":
        for run in runs:
            details = run.get("benchmark_details") or {}
            run["ttl_expiry_operation_latency_ms"] = details.get("ttl_expiry_operation_latency_ms")
    elif case == "b3_cache_near":
        result["setup"] = {
            "fixture_setup_latency_ms_by_run": [run["setup_latency_ms"] for run in runs],
            "scope": "create and size generated in-memory synthetic offline documents to target 98% of the real ledger",
        }
        for run in runs:
            details = run.get("benchmark_details") or {}
            run["scan_keyword_documents_ms"] = details.get("scan_keyword_documents_ms")
            run["cache_publication_ms"] = details.get("cache_publication_ms")
            run["first_page_creation_ms"] = details.get("first_page_creation_ms")
            run["full_operation_latency_including_clear_and_response_serialization_ms"] = (
                run["measured_operation_latency_ms"]
            )
    elif case == "b3_cache_overflow":
        result["setup"] = {
            "fixture_setup_latency_ms_by_run": [run["setup_latency_ms"] for run in runs],
            "scope": "create and size enough generated in-memory synthetic offline documents to exceed the real ledger during scan",
        }
        for run in runs:
            details = run.get("benchmark_details") or {}
            run["fixture_setup_latency_ms"] = run["setup_latency_ms"]
            run["overflow_scan_failure_latency_ms"] = details.get("overflow_scan_failure_latency_ms")
            run["successful_retry_total_latency_ms"] = details.get("retry_total_latency_ms")
    return result


def validate(results: list[dict[str, Any]], dataset: dict[str, Any], config: dict[str, Any], search_limits: dict[str, int]) -> list[str]:
    """No timing thresholds: assert observed work/contracts, not machine speed."""
    by_case = {result["case"]: result for result in results}
    failures = []
    for result in results:
        if result["status"] == "error":
            failures.append(f"{result['case']}: execution failed")
    for suffix in ("first", "deep"):
        reference = by_case.get("legacy_" + suffix, {}).get("runs", [])
        candidate = by_case.get("b1_" + suffix, {}).get("runs", [])
        for old, new in zip(reference, candidate):
            if old["status"] != "ok" or new["status"] != "ok":
                continue
            if (old["total"], old["next_offset"], old["output_sha256"]) != (new["total"], new["next_offset"], new["output_sha256"]):
                failures.append(f"b1_{suffix}: not equivalent to same-contract legacy output")
            counts = new["counts"]
            if counts["transform_calls"] != new["returned_items"] or counts["media_resolve_calls"] > new["returned_items"]:
                failures.append(f"b1_{suffix}: off-page conversion/media work or fallback on supported fixture")
    for case in ("b2_first", "b2_deep", "b2_reverse"):
        result = by_case.get(case, {})
        expected_offset = 0 if case == "b2_first" else (
            max(0, b2_page_offset(config, reverse=True) - config["page_size"])
            if case == "b2_reverse" else b2_page_offset(config)
        )
        for run in result.get("runs", []):
            if run["status"] != "ok":
                continue
            expected_total = (config["rows"] + config["conversations"] - 1) // config["conversations"]
            expected_items = min(config["page_size"], max(0, expected_total - expected_offset))
            if run["total"] != expected_total or run["returned_items"] != expected_items:
                failures.append(f"{case}: exact total or page cardinality differs from oracle")
            if run.get("identity_sha256") != expected_cursor_identity_sha256(config, expected_offset):
                failures.append(f"{case}: cursor page order/identity has a duplicate, gap, or ordering error")
            counts = run["counts"]
            if counts["keyset_rows_yielded"] > config["shards"] * (config["page_size"] + 1):
                failures.append(f"{case}: Python received more than the per-shard bounded keyset window")
            if counts["transform_calls"] != expected_items or counts["body_rows_yielded"] != expected_items:
                failures.append(f"{case}: row projection work is not bounded to the returned page")
            if counts["media_resolve_calls"] > expected_items:
                failures.append(f"{case}: media resolver attempts exceed the returned page")
            if run["response_bytes"] > 1024 * 1024:
                failures.append(f"{case}: serialized response exceeds the benchmark 1 MiB target")

    for pattern in ("sparse", "dense", "none"):
        for run in by_case.get("global_" + pattern, {}).get("runs", []):
            if run["status"] != "ok":
                continue
            if run["total"] != dataset["expected_matches"][pattern]:
                failures.append(f"global_{pattern}: total differs from generator oracle")
            if run["identity_sha256"] != dataset["expected_identity_sha256"][pattern]["first"]:
                failures.append(f"global_{pattern}: newest-first Top-K selection differs from generator oracle")
            if run["coverage"]["scannedMessages"] != config["rows"]:
                failures.append(f"global_{pattern}: incomplete scan")
            if run["counts"]["media_resolve_calls"] or run["counts"]["transcript_load_calls"]:
                failures.append(f"global_{pattern}: media/transcript I/O stub was invoked")
            if run["response_bytes"] > search_limits["max_response_bytes"] or run["cache_accounted_bytes"] > search_limits["cache_bytes"]:
                failures.append(f"global_{pattern}: response/cache budget exceeded")
            if run["truncated"] != (run["total"] > search_limits["result_limit"]):
                failures.append(f"global_{pattern}: wrong Top-K truncation flag")
            if run["counts"]["retained_search_hits"] != min(run["total"], search_limits["result_limit"]):
                failures.append(f"global_{pattern}: retained hits do not obey the Top-K limit")
    for run in by_case.get("global_cached_page", {}).get("runs", []):
        if run["status"] == "ok" and run["identity_sha256"] != dataset["expected_identity_sha256"]["dense"]["second"]:
            failures.append("global_cached_page: second-page identity/order differs from generator oracle")
        if run["status"] == "ok" and any(run["counts"][key] for key in (
            "python_rows_yielded", "transform_calls", "media_resolve_calls", "parser_calls", "decode_calls", "sql_statements")):
            failures.append("global_cached_page: continuation repeated scan/projection work")
    expected_keyword_candidates = dataset["conversation_rows"][0]
    first_page_cases = {
        "b3_keyword_first": "sparse",
        "b3_keyword_dense_first": "dense",
        "b3_keyword_none_first": "none",
    }
    for case, query_name in first_page_cases.items():
        result = by_case.get(case, {})
        expected_total = dataset["expected_matches_by_conversation"][query_name][0]
        expected_hash = dataset["expected_keyword_identity_sha256"][query_name]["0"]["first"]
        for run in result.get("runs", []):
            if run["status"] != "ok":
                continue
            if run["total"] != expected_total or run["candidate_count"] != expected_keyword_candidates:
                failures.append(f"{case}: total or full candidate count differs from generator oracle")
            if run["identity_sha256"] != expected_hash:
                failures.append(f"{case}: first-page identity/order differs from generator oracle")
            if run["cache_accounted_bytes"] > search_limits["cache_bytes"]:
                failures.append(f"{case}: production keyword cache accounting exceeds its shared budget")
            if run["response_bytes"] > search_limits["max_response_bytes"]:
                failures.append(f"{case}: keyword response exceeds the production response budget")
            counts = run["counts"]
            if counts["keyword_documents_yielded"] != expected_keyword_candidates:
                failures.append(f"{case}: first scan did not process every synthetic candidate")
            if counts["transform_calls"] != expected_keyword_candidates or counts["body_rows_yielded"] != expected_keyword_candidates:
                failures.append(f"{case}: first scan transform/body work differs from candidate count")

    continuation = by_case.get("b3_keyword_continuation", {})
    continuation_setup = continuation.get("setup") or {}
    continuation_details = continuation_setup.get("benchmark_details") or {}
    continuation_offset = continuation_details.get("initial_page_limit")
    for run in continuation.get("runs", []):
        if run["status"] != "ok":
            continue
        expected_total = dataset["expected_matches_by_conversation"]["sparse"][0]
        expected_hash = expected_keyword_page_identity_sha256(
            config, "sparse", continuation_offset or 0, config["page_size"],
        )
        if run["total"] != expected_total or run["candidate_count"] != expected_keyword_candidates:
            failures.append("b3_keyword_continuation: exact total/candidate count differs from oracle")
        if run["identity_sha256"] != expected_hash:
            failures.append("b3_keyword_continuation: continuation page identity differs from oracle")
        if run["cache_accounted_bytes"] != continuation_setup.get("cache_accounted_bytes"):
            failures.append("b3_keyword_continuation: cache accounting changed after setup")
        if any(run["counts"][key] for key in (
            "keyset_rows_yielded", "keyword_documents_yielded", "body_rows_yielded",
            "transform_calls", "media_resolve_calls", "image_resolve_calls", "voice_resolve_calls",
            "transcript_load_calls", "parser_calls", "decode_calls", "database_acquisitions",
            "sql_statements", "sql_count_calls", "cursor_count_calls", "schema_inspections",
        )):
            failures.append("b3_keyword_continuation: continuation repeated source scan, conversion, media, parser, decode, acquisition, or SQL work")

    for run in by_case.get("b3_keyword_multiple_sessions", {}).get("runs", []):
        if run["status"] != "ok":
            continue
        details = run.get("benchmark_details") or {}
        queries = details.get("queries", {})
        if set(queries) != {"sparse", "dense"} or details.get("all_sessions_retained_together") is not True:
            failures.append("b3_keyword_multiple_sessions: sparse and dense snapshots were not simultaneously retained")
        if details.get("combined_cache_accounted_bytes") != details.get("shared_ledger_bytes"):
            failures.append("b3_keyword_multiple_sessions: ledger bytes differ from retained session accounting")
        if run["cache_accounted_bytes"] != details.get("combined_cache_accounted_bytes"):
            failures.append("b3_keyword_multiple_sessions: reported aggregate cache bytes differ")
        for query_name, query_data in queries.items():
            if query_data.get("total") != dataset["expected_matches_by_conversation"][query_name][0]:
                failures.append(f"b3_keyword_multiple_sessions: {query_name} total differs from oracle")
            expected_hash = expected_keyword_page_identity_sha256(
                config, query_name, query_data.get("initial_page_limit", 0), config["page_size"],
            )
            if query_data.get("continuation_identity_sha256") != expected_hash:
                failures.append(f"b3_keyword_multiple_sessions: {query_name} continuation identity differs from oracle")
        if any(run["counts"][key] for key in (
            "keyset_rows_yielded", "keyword_documents_yielded", "body_rows_yielded", "transform_calls",
            "media_resolve_calls", "transcript_load_calls", "parser_calls", "decode_calls",
            "database_acquisitions", "sql_statements", "sql_count_calls", "cursor_count_calls",
            "schema_inspections",
        )):
            failures.append("b3_keyword_multiple_sessions: continuation repeated scan/projection/SQL work")

    for run in by_case.get("b3_keyword_ttl", {}).get("runs", []):
        if run["status"] != "ok":
            continue
        details = run.get("benchmark_details") or {}
        if details.get("ttl_seconds") != 600 or details.get("expired_code") != "PAGE_EXPIRED":
            failures.append("b3_keyword_ttl: fixed 10-minute expiry did not reject the expired session")
        if details.get("cache_bytes_before_expiry", 0) <= 0 or details.get("cache_bytes_after_expiry") != 0:
            failures.append("b3_keyword_ttl: expiry did not release the retained cache ledger")
        if details.get("session_count_after_expiry") != 0:
            failures.append("b3_keyword_ttl: expired session remained published")

    for run in by_case.get("b3_cache_near", {}).get("runs", []):
        if run["status"] != "ok":
            continue
        details = run.get("benchmark_details") or {}
        budget = search_limits["cache_bytes"]
        if details.get("cache_budget_bytes") != 32 * 1024 * 1024 or budget != 32 * 1024 * 1024:
            failures.append("b3_cache_near: stress did not use the real default 32 MiB ledger")
        accounted = details.get("actual_cache_accounted_bytes", 0)
        if not int(budget * 0.95) <= accounted <= budget:
            failures.append("b3_cache_near: retained cache is not near but within the actual default budget")
        if details.get("cache_bytes_after_explicit_clear") != 0:
            failures.append("b3_cache_near: explicit cache clear did not release the ledger")
        if run["candidate_count"] != details.get("candidate_count") or run["total"] != details.get("candidate_count"):
            failures.append("b3_cache_near: stress fixture did not retain every matching synthetic document")

    for run in by_case.get("b3_cache_overflow", {}).get("runs", []):
        if run["status"] != "ok":
            continue
        details = run.get("benchmark_details") or {}
        if details.get("cache_budget_bytes") != 32 * 1024 * 1024 or search_limits["cache_bytes"] != 32 * 1024 * 1024:
            failures.append("b3_cache_overflow: stress did not use the real default 32 MiB ledger")
        if details.get("failure_stage") != "scan_keyword_documents" or details.get("failure_code") != "SEARCH_CACHE_LIMIT":
            failures.append("b3_cache_overflow: over-budget scan did not fail during scan with SEARCH_CACHE_LIMIT")
        if details.get("iterator_closed") is not True or details.get("cache_bytes_after_failure") != 0:
            failures.append("b3_cache_overflow: failed scan did not close its iterator and release its reservation")
        if details.get("session_count_after_failure") != 0:
            failures.append("b3_cache_overflow: failed partial snapshot was published")
        if details.get("retry_total") != 1 or details.get("retry_candidate_count") != 1:
            failures.append("b3_cache_overflow: same-process retry did not return one matching result")
        if details.get("cache_bytes_after_successful_retry", 0) <= 0:
            failures.append("b3_cache_overflow: successful retry did not reserve cache bytes")
        if details.get("cache_bytes_after_final_clear") != 0:
            failures.append("b3_cache_overflow: final cache clear did not release retry bytes")
    for run in by_case.get("parser_sample", {}).get("runs", []):
        if run["status"] == "ok" and run.get("parser_statuses") != ["ok"] * 4 + ["rejected", "invalid", "limit_exceeded"]:
            failures.append("parser_sample: supported/safety probe statuses differ")
    return failures


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rows", type=int, default=10_000)
    parser.add_argument("--shards", type=int, default=4)
    parser.add_argument("--conversations", type=int, default=4)
    parser.add_argument("--seed", type=int, default=20261128)
    parser.add_argument("--index", choices=("time", "none"), default="time")
    parser.add_argument("--page-size", type=int, default=50)
    parser.add_argument("--deep-offset", type=int, default=500)
    parser.add_argument("--sparse-every", type=int, default=97)
    parser.add_argument("--long-every", type=int, default=23, help="0 disables long messages")
    parser.add_argument("--long-chars", type=int, default=2048)
    parser.add_argument("--compress-every", type=int, default=7, help="0 disables zstd content")
    parser.add_argument("--card-percent", type=int, default=12)
    parser.add_argument("--media-percent", type=int, default=20)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=20.0, help="harness search deadline; does not change production B1 deadline")
    parser.add_argument("--keyword-prefilter", action="store_true", help="use production early keyword matching before building row fingerprints; default retains the eager comparison path")
    parser.add_argument("--body-preview", action="store_true", help="retain the production 1024-character wire preview in keyword snapshots instead of full bodies; matching always uses full bodies")
    parser.add_argument("--no-tracemalloc", action="store_true", help="lower instrumentation overhead; peak Python allocation becomes null")
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--output", type=Path, help="optional NEW JSON file; never overwritten; fixtures are not retained")
    parser.add_argument("--self-test", action="store_true", help="fixed 1,600-row safety/equivalence smoke configuration, all cases")
    args = parser.parse_args()
    if args.self_test:
        for name, value in {"rows": 1600, "shards": 4, "conversations": 4, "page_size": 25,
                            "deep_offset": 90, "sparse_every": 7, "repeats": 1, "index": "time",
                            "card_percent": 12, "media_percent": 20, "long_every": 11,
                            "compress_every": 7, "long_chars": 2048, "seed": 20261128, "timeout": 20.0}.items():
            setattr(args, name, value)
        args.cases = list(CASES)
    ranges = {"rows": (1, 20_000_000), "shards": (1, 64), "conversations": (1, 64),
              "page_size": (1, 100), "deep_offset": (0, 1_000_000_000), "sparse_every": (1, 10_000_000),
              "long_every": (0, 10_000_000), "long_chars": (128, 32768), "compress_every": (0, 10_000_000),
              "card_percent": (0, 100), "media_percent": (0, 100), "repeats": (1, 20), "timeout": (0.01, 600)}
    for name, (low, high) in ranges.items():
        if not low <= getattr(args, name) <= high:
            parser.error(f"--{name.replace('_', '-')} must be in [{low}, {high}]")
    if args.card_percent + args.media_percent > 100:
        parser.error("card-percent + media-percent must not exceed 100")
    if args.output and (args.output.exists() or not args.output.resolve().parent.is_dir()):
        parser.error("--output must not exist and its parent directory must exist")
    return args


def main() -> int:
    if sys.argv[1:] == ["--_child"]:
        try:
            result = child(json.load(sys.stdin))
        except Exception as error:
            result = {"status": "error", "error_code": getattr(error, "code", type(error).__name__), "runs": []}
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["status"] != "error" else 1
    args = arguments()
    config = {key: value for key, value in vars(args).items() if key not in {"output", "self_test", "cases", "no_tracemalloc"}}
    config["tracemalloc"] = not args.no_tracemalloc
    before = source_hashes()
    _source, _reader, search, _models = production()
    limits = {"result_limit": search.RESULT_LIMIT, "max_response_bytes": search.MAX_RESPONSE_BYTES,
              "cache_bytes": search.QUERY_CACHE_BYTES}
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="wechat-history-synthetic-bench-") as directory:
        root = Path(directory)
        dataset = generate(root, config)
        for case in args.cases:
            spec = {"case": case, "config": config, "root": str(root)}
            try:
                completed = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), "--_child"],
                                           input=json.dumps(spec, ensure_ascii=False), text=True, encoding="utf-8",
                                           capture_output=True, timeout=max(120, (config["timeout"] * config["repeats"] + 60) * 3),
                                           check=False)
                result = json.loads(completed.stdout)
                result["case"] = case
                if completed.returncode and result.get("status") != "error":
                    result["status"] = "error"
                # No traceback/body/path logging; structured errors suffice.
                result["child_exit_code"] = completed.returncode
                result["unexpected_stderr"] = bool(completed.stderr)
            except subprocess.TimeoutExpired:
                result = {"case": case, "status": "error", "error_code": "HARNESS_PROCESS_TIMEOUT", "runs": []}
            except (json.JSONDecodeError, OSError):
                result = {"case": case, "status": "error", "error_code": "HARNESS_CHILD_FAILED", "runs": []}
            results.append(result)
        unchanged = all(file_hash(root / name) == digest for name, digest in dataset["files"].items())
    after = source_hashes()
    failures = validate(results, dataset, config, limits)
    if not unchanged:
        failures.append("generated SQLite fixtures changed during read-only measurements")
    if before != after:
        failures.append("production/harness source changed concurrently; rerun before comparing performance")
    invocation_argv = [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), *sys.argv[1:]]
    report = {
        "format": FORMAT, "synthetic_only": True, "config": config, "dataset": dataset,
        "invocation": {"argv": invocation_argv, "windows_command_line": subprocess.list2cmdline(invocation_argv),
                       "working_directory": str(Path.cwd())},
        "environment": {"python": platform.python_version(), "implementation": platform.python_implementation(),
                        "sqlite": sqlite3.sqlite_version, **system_metadata(),
                        "zstandard": importlib.import_module("zstandard").__version__, "cpu_count": os.cpu_count()},
        "source_sha256_before": before, "source_sha256_after": after,
        "source_files_changed_during_run": [name for name in before if before[name] != after[name]],
        "fixtures_unchanged": unchanged, "fixtures_retained": False, "limits_from_helpers": limits,
        "cache_budget_interpretation": "32 MiB is the shared query-cache ledger budget, not a process memory/RSS hard limit.",
        "results": results, "checks": {"passed": not failures, "failures": failures},
        "not_measured": {"decrypt_copy_ms": None, "real_media_recovery_ms": None,
                         "b2_cursor_pagination": "measured via production WeChat4Source cursor methods on synthetic SQLite snapshots",
                         "b3_keyword_session": "measured via production source iterator, scan_keyword_documents and KeywordPageCache",
                         "b3_near_overflow_fixture": "in-memory synthetic offline SearchDocument helper corpus; not SQLite import, worker stdio, or UI",
                         "worker_stdio_native_ui": "not exercised", "source_generation_ttl_invalidation": "TTL purge is simulated; live source-generation invalidation is not exercised",
                         "markdown_json_pdf_export": "not exercised", "physical_sql_rows_scanned": None,
                         "b2_cursor_session_retained_bytes": None, "isolated_sql_sort_ms": None,
                         "process_rss_hard_bound": None},
        "measurement_notes": [
            "The exact argument vector and Windows command-line rendering are recorded in invocation.",
            "Fresh process is not OS-cold disk cache; repeat calls may benefit from OS/import/schema caches.",
            "Query SQL connections are reopened; this is not an assertion of retained SQLite page caches.",
            "B2 deep/reverse setup and B3 continuation first-scan setup are separate from direct continuation latency.",
            "B3 scan_keyword_documents_ms, cache_publication_ms and first-page creation are separated where reported; measured operation latency also includes synthetic response JSON serialization, and near-cache operation includes explicit clear.",
            "B3 overflow fixture generation/sizing is a distinct setup_latency_ms; the failure latency measures the over-budget scan separately from the successful retry phases.",
            "Tracemalloc includes setup plus measured operation when setup is reported; on Win32 process_high_water_working_set_bytes uses PSAPI PeakWorkingSetSize and is a process lifetime high-water, not an RSS hard bound.",
            "32 MiB is only the conservative shared query-cache ledger; it excludes unrelated live allocations and is not a process working-set limit.",
            "SQL/schema/iteration/decode/parser/transform timings overlap: never add them together.",
            "SQL yielded rows and LIMIT are not engine scanned rows; physical_sql_rows_scanned is explicitly null; progress counts approximate 1000-op VM callbacks.",
            "sql_statements counts reader.execute calls, not direct connection calls such as BEGIN; sort cost is not isolated.",
            "B2 reports bounded Python keyset rows and VM progress callbacks, not SQLite physical rows visited.",
            "B2 uses production live-source cursor/response validation; regular B3 cases use the production live-source iterator, matcher and memory cache. Worker JSON-lines dispatch is not invoked.",
            "B2 cursor metadata has no production byte ledger; B3 cache bytes use its shared conservative accounting, not a proof of bounded process memory.",
            "Media stubs count resolver attempts without opening resources; no real media, transcript cache, audio, image, network, or decrypt I/O occurs.",
            "Global document iteration and message serialization are harness adapters, not worker command verification.",
            "Near/overflow cache cases use generated in-memory offline documents, not real data, SQLite import, worker stdio, or UI.",
            "Unchanged fixture SHA-256 checks cover generated SQLite files, not real account DB/WAL safety.",
        ],
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text + "\n")
        print(json.dumps({"report": str(args.output.resolve()), "passed": not failures}, ensure_ascii=False))
    else:
        print(text)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
