"""B2/B3 end-to-end JSONL/stdio regression coverage with offline/demo JSON only.

The child runs the real worker.serve, dispatch, providers, caches, serializers
and framing. Only test-local clocks, counters and provider faults are injected;
no accounts, existing databases, network, benchmark or Native app are involved.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).with_name("paging_stdio_fixture.py")
MAX_LINE_BYTES = 1024 * 1024
MAX_DIAGNOSTIC_BYTES = 8192
FORBIDDEN_COUNTS = (
    "decode", "parser", "media", "transcript", "sql", "account", "network", "process", "outside_file",
)
RANGE_IDS = ["tie-first", "tie-second", "late", "image", "voice", "card", "plain", "day-end"]
KEYWORD_IDS = [item for item in RANGE_IDS if item != "plain"]


class StdioWorker:
    """Bounded pipe reads; every success/failure path kills and waits if needed."""

    def __init__(self, root: Path, *, plain: bool = False):
        self.root, self.counter, self.closed = root, 0, False
        self.last_progress = []
        self.line_sizes = []
        self.output = queue.Queue()
        self.diagnostics = []
        self.diagnostic_bytes = 0
        environment = os.environ.copy()
        for variable in ("LOCALAPPDATA", "APPDATA", "USERPROFILE", "HOME", "TEMP", "TMP"):
            directory = root / variable.lower()
            directory.mkdir()
            environment[variable] = str(directory)
        private_temp = root / "private-worker-temp"
        private_temp.mkdir()
        environment["WECHAT_MEMORY_TEMP_ROOT"] = str(private_temp)
        command = [sys.executable, "-I", "-B", "-X", "utf8", "-u"]
        if plain:
            command += [
                str(ROOT / "src/PythonWorker/worker.py"), "--demo", str(root / "demo.json"),
                "--jobs-dir", str(root / "jobs"), "--scenes-file", str(root / "scenes.json"),
                "--model-root", str(root / "models"),
            ]
        else:
            command += [str(FIXTURE), str(root)]
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(ROOT), env=environment,
        )
        self.readers = [
            threading.Thread(target=self._read_stdout, daemon=True),
            threading.Thread(target=self._read_stderr, daemon=True),
        ]
        try:
            for reader in self.readers:
                reader.start()
        except BaseException as error:
            error.add_note(self._failure_details(self._reap()))
            raise

    def _read_stdout(self):
        try:
            while line := self.process.stdout.readline(MAX_LINE_BYTES + 1):
                self.output.put(line)
        finally:
            self.output.put(None)

    def _read_stderr(self):
        while chunk := self.process.stderr.read(4096):
            self.diagnostic_bytes += len(chunk)
            retained = b"".join(self.diagnostics) + chunk
            half = MAX_DIAGNOSTIC_BYTES // 2
            self.diagnostics[:] = ([retained[:half], retained[-half:]]
                                   if len(retained) > MAX_DIAGNOSTIC_BYTES else [retained])

    def _reap(self):
        """Return cleanup failures so they never replace a communication failure."""
        if self.closed:
            return []
        errors = []

        def attempt(label, operation):
            try:
                operation()
            except Exception as error:
                errors.append(f"{label}: {type(error).__name__}: {error}")

        def kill_running():
            if self.process.poll() is None:
                self.process.kill()

        attempt("kill if running", kill_running)
        attempt("wait", lambda: self.process.wait(timeout=5))
        for reader in self.readers:
            attempt("join pipe reader", lambda: reader.join(timeout=5))
        if any(reader.is_alive() for reader in self.readers):
            errors.append("worker pipe reader was not reclaimed")
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            attempt("close pipe", stream.close)
        self.closed = True
        return errors

    def _failure_details(self, cleanup_errors=()):
        stderr = b"".join(self.diagnostics)
        if self.diagnostic_bytes > MAX_DIAGNOSTIC_BYTES:
            half = MAX_DIAGNOSTIC_BYTES // 2
            marker = f"\n... {self.diagnostic_bytes - MAX_DIAGNOSTIC_BYTES} stderr bytes omitted ...\n"
            text = stderr[:half].decode("utf-8", "replace") + marker + stderr[half:].decode("utf-8", "replace")
        else:
            text = stderr.decode("utf-8", "replace")
        details = f"pid={self.process.pid}, exit={self.process.returncode}; stderr:\n{text or '<empty>'}"
        if cleanup_errors:
            details += "\ncleanup failures: " + "; ".join(cleanup_errors)
        return details

    def _failure(self, message):
        cleanup_errors = self._reap()  # Wait/join before formatting stderr, including pre-hello exits.
        return AssertionError(message + "\n" + self._failure_details(cleanup_errors))

    def call(self, command, payload=None, *, ok=True, timeout=15):
        try:
            return self._call(command, payload, ok=ok, timeout=timeout)
        except BaseException as error:
            if not self.closed:
                error.add_note(self._failure_details(self._reap()))
            raise

    def _call(self, command, payload=None, *, ok=True, timeout=15):
        self.counter += 1
        request_id = f"分页-{self.counter}"
        frame = {"protocolVersion": 1, "requestId": request_id, "type": "request",
                 "command": command, "payload": {} if payload is None else payload}
        try:
            self.process.stdin.write((json.dumps(frame, ensure_ascii=False) + "\n").encode("utf-8"))
            self.process.stdin.flush()
        except OSError as error:
            raise self._failure(f"worker pipe failed while sending {command}: {error}") from error
        self.last_progress = []
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = self.output.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                raise self._failure(f"worker did not answer {command} within {timeout}s") from None
            if line is None:
                raise self._failure(f"worker exited without answering {command}")
            if not line.endswith(b"\n") or len(line) > MAX_LINE_BYTES:
                raise AssertionError("worker emitted an incomplete or oversized JSONL line")
            self.line_sizes.append(len(line))
            response = json.loads(line.decode("utf-8"))
            if response.get("protocolVersion") != 1 or response.get("requestId") != request_id:
                raise AssertionError(f"invalid response envelope for {command}: {response}")
            if response.get("type") == "progress":
                if (type(response.get("current")) is not int or type(response.get("total")) is not int
                        or not 0 <= response["current"] <= response["total"]
                        or not isinstance(response.get("label"), str)):
                    raise AssertionError("invalid progress frame")
                self.last_progress.append(response)
                continue
            result_key = "result" if ok else "error"
            if (response.get("type") != "response" or response.get("ok") is not ok
                    or set(response) != {"protocolVersion", "requestId", "type", "ok", result_key}
                    or not isinstance(response[result_key], dict)):
                raise AssertionError(f"unexpected response to {command}: {response}")
            return response[result_key]

    def audit(self):
        return self.call("fixture_counts")

    def close(self):
        if self.closed:
            return
        try:
            if self.process.poll() is None:
                if self.call("shutdown", timeout=2) != {"shutdown": True}:
                    raise self._failure("invalid shutdown acknowledgement")
                self.process.stdin.close()
                self.process.wait(timeout=5)
            if self.process.returncode != 0:
                raise self._failure(f"worker exit code was {self.process.returncode}")
            if self.output.get(timeout=2) is not None:
                raise self._failure("worker emitted extra output after its final response")
        finally:
            primary = sys.exception()
            cleanup_errors = self._reap()
            if cleanup_errors:
                details = self._failure_details(cleanup_errors)
                if primary is not None:
                    primary.add_note(details)
                else:
                    raise AssertionError(details)
        if self.diagnostic_bytes:
            raise self._failure("worker wrote unexpected diagnostics")


class PagingStdioEndToEndTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="paging-stdio-e2e-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.worker_count = 0

    def messages(self, root):
        entries = [
            ("earlier", "2026-11-23T23:59:59.999999+08:00", "text", "needle outside date"),
            ("late", "2026-11-24T12:00:00.000900+08:00", "text", "Needle late 中文\nJSONL"),
            ("tie-first", "2026-11-24T12:00:00.000250+08:00", "text", "needle tie 1"),
            ("tie-second", "2026-11-24T12:00:00.000250+08:00", "text", "NEEDLE tie 2"),
            ("image", "2026-11-24T12:00:01.000001+08:00", "image", str(root / "never-open-needle.png")),
            ("voice", "2026-11-24T12:00:02.000002+08:00", "voice", "needle voice placeholder"),
            ("card", "2026-11-24T12:00:03.000003+08:00", "file",
             "<msg><appmsg><type>5</type><title>needle literal XML</title></appmsg></msg>"),
            ("plain", "2026-11-24T12:00:04.000004+08:00", "text", "ordinary 100%_ literal"),
            ("day-end", "2026-11-24T23:59:59.999999+08:00", "text", "needle day end"),
            ("later", "2026-11-25T00:00:00+08:00", "text", "needle outside date"),
        ]
        messages = [{"id": mid, "sender": "合成发送者", "timestamp": stamp, "type": kind, "content": body}
                    for mid, stamp, kind, body in entries]
        messages[5].update(transcript="already imported transcript", duration_ms=1234, reply_to="late")
        return messages

    def write_history(self, path, messages):
        path.write_text(json.dumps({"version": 1, "conversations": [
            {"id": "c", "name": "合成会话", "kind": "direct", "messages": messages},
            {"id": "empty", "name": "空合成会话", "kind": "group", "messages": []},
            {"id": "other", "name": "其他合成会话", "kind": "direct", "messages": [
                {"id": "other-message", "sender": "sender", "timestamp": "2026-11-24T12:00:00+08:00",
                 "type": "text", "content": "needle other conversation"},
            ]},
        ]}, ensure_ascii=False), encoding="utf-8")

    def worker(self, source="demo", *, body=None, plain=False):
        self.worker_count += 1
        root = self.root / f"worker-{self.worker_count}"
        root.mkdir()
        messages = self.messages(root) if body is None else [
            {"id": f"large-{index}", "sender": "sender", "type": "text", "content": body,
             "timestamp": f"2026-11-24T12:00:0{index}+08:00"}
            for index in range(3)
        ]
        self.write_history(root / "demo.json", messages)
        self.write_history(root / "offline.json", messages)
        pipe = StdioWorker(root, plain=plain)
        self.addCleanup(pipe.close)
        sid = pipe.call("hello")["sourceSessionId"]
        if source == "offline":
            sid = pipe.call("import_json", {"path": str(root / "offline.json")})["sourceSessionId"]
        return pipe, sid

    def first(self, pipe, source, sid, *, ok=True, **extra):
        return pipe.call("get_messages_page", {
            "source": source, "sourceSessionId": sid, "conversationId": "c",
            "startDate": "2026-11-24", "endDate": "2026-11-24", "order": "asc", "limit": 2, **extra,
        }, ok=ok)

    def more(self, pipe, source, sid, page, *, previous=False, ok=True, **extra):
        return pipe.call("get_messages_page", {
            "source": source, "sourceSessionId": sid, "pageSessionId": page["pageSessionId"],
            "cursor": page["previousCursor" if previous else "nextCursor"], "limit": 2, **extra,
        }, ok=ok)

    def ids(self, page):
        return [item["id"] for item in page["items"]]

    def assert_safe(self, pipe):
        counts = pipe.audit()["counts"]
        self.assertEqual({key: counts[key] for key in FORBIDDEN_COUNTS}, dict.fromkeys(FORBIDDEN_COUNTS, 0))

    def assert_error(self, error, code, *, retryable=None):
        self.assertEqual(set(error), {"code", "message", "retryable"})
        self.assertEqual(error["code"], code)
        self.assertTrue(error["message"])
        self.assertIs(type(error["retryable"]), bool)
        if retryable is not None:
            self.assertIs(error["retryable"], retryable)
        self.assertNotIn("needle", error["message"].casefold())
        self.assertNotIn(str(self.root), error["message"])

    def test_hello_source_capabilities_and_token_lifecycle_are_discovered_over_stdio(self):
        pipe, sid = self.worker()
        hello = pipe.call("hello")
        self.assertEqual((hello["source"], hello["sourceSessionId"], hello["timezone"], hello["pageSizeLimit"]),
                         ("demo", sid, "UTC+08:00", 100))
        self.assertTrue(sid.strip())
        self.assertLessEqual(len(sid), 256)
        for capability in ("message_cursor_pagination", "message_keyword_pagination",
                           "global_message_search", "message_context"):
            self.assertIn(capability, hello["capabilities"])
        self.assertEqual(hello["sourceCapabilities"], {
            source: ["message_cursor_pagination", "message_keyword_pagination", "ai_scope_v1", "message_row_refs_v1"]
            for source in ("demo", "offline", "wechat4")
        })
        audit = pipe.audit()
        self.assertEqual(audit["counts"], dict.fromkeys(audit["counts"], 0))
        self.assertEqual(audit["ttls"], {"b2": 600, "b3": 600, "search": 600})
        for _ in range(2):
            self.assertEqual(pipe.call("list_conversations", {"source": "demo"})["sourceSessionId"], sid)
        offline_sid = pipe.call("import_json", {"path": str(pipe.root / "offline.json")})["sourceSessionId"]
        self.assertNotEqual(offline_sid, sid)
        for _ in range(2):
            self.assertEqual(pipe.call("list_conversations", {"source": "offline"})["sourceSessionId"], offline_sid)
        reimported = pipe.call("import_json", {"path": str(pipe.root / "offline.json")})["sourceSessionId"]
        self.assertNotEqual(reimported, offline_sid)
        disconnected = pipe.call("disconnect")["sourceSessionId"]
        self.assertNotEqual(disconnected, reimported)
        self.assertNotEqual(pipe.call("disconnect")["sourceSessionId"], disconnected)
        self.assert_safe(pipe)

    def test_b2_first_next_previous_keep_precise_order_exact_total_and_snapshot(self):
        for source in ("demo", "offline"):
            for order in ("asc", "desc"):
                with self.subTest(source=source, order=order):
                    pipe, sid = self.worker(source)
                    expected = RANGE_IDS if order == "asc" else RANGE_IDS[::-1]
                    first = self.first(pipe, source, sid, order=order, query=None)
                    self.assertEqual((first["total"], first["sortVersion"]), (8, "precise-v1"))
                    self.assertEqual(self.ids(first), expected[:2])
                    self.assertIsNone(first["previousCursor"])
                    self.assertNotIn("sourceSessionId", first)  # B2 intentionally does not echo it.
                    self.assertNotIn("mode", first)
                    initial = pipe.audit()["counts"]
                    (pipe.root / f"{source}.json").unlink()
                    second = self.more(pipe, source, sid, first, limit=3)
                    self.assertEqual(self.ids(second), expected[2:5])
                    back = self.more(pipe, source, sid, second, previous=True)
                    self.assertEqual(back["items"], first["items"])
                    self.assertIsNone(back["previousCursor"])
                    items, page = list(first["items"]), first
                    while page["nextCursor"] is not None:
                        page = self.more(pipe, source, sid, page, limit=3)
                        self.assertEqual((page["pageSessionId"], page["total"]), (first["pageSessionId"], 8))
                        items.extend(page["items"])
                    self.assertEqual([item["id"] for item in items], expected)
                    self.assertEqual(len(items), len({item["id"] for item in items}))
                    final = pipe.audit()["counts"]
                    for key in ("demo_load", "offline_load", "fixture_open"):
                        self.assertEqual(final[key], initial[key])
                    self.assertEqual((final["b2_prepare"], final["keyword_scan"]), (1, 0))
                    self.assert_safe(pipe)

    def test_b3_first_scan_then_forward_backward_pages_have_zero_repeat_work(self):
        for source in ("demo", "offline"):
            for order in ("asc", "desc"):
                with self.subTest(source=source, order=order):
                    pipe, sid = self.worker(source)
                    expected = KEYWORD_IDS if order == "asc" else KEYWORD_IDS[::-1]
                    first = self.first(pipe, source, sid, query="NEEDLE", order=order)
                    progress = json.dumps(pipe.last_progress, ensure_ascii=False)
                    self.assertEqual(len(pipe.last_progress), 2)
                    self.assertNotIn("needle", progress.casefold())
                    self.assertNotIn(str(pipe.root), progress)
                    self.assertEqual((first["total"], first["candidateCount"], first["sourceSessionId"]), (7, 8, sid))
                    self.assertEqual((first["mode"], first["order"], first["sortVersion"]), ("keyword", order, "precise-v1"))
                    self.assertTrue(first["projectionVersion"].startswith("canonical-"))
                    self.assertIsNone(first["previousCursor"])
                    initial = pipe.audit()
                    self.assertEqual({key: initial["counts"][key] for key in
                                      ("keyword_scan", "source_scan", "documents", "transform")},
                                     # All 8 candidates are scanned; only the 7 matches
                                     # allocate wire dictionaries after early filtering.
                                     {"keyword_scan": 1, "source_scan": 1, "documents": 8, "transform": len(KEYWORD_IDS)})
                    self.assertGreater(initial["queryCacheBytes"], 0)
                    (pipe.root / "demo.json").unlink()
                    (pipe.root / "offline.json").unlink()
                    second = self.more(pipe, source, sid, first, limit=3)
                    self.assertEqual(pipe.last_progress, [])
                    self.assertEqual(self.ids(second), expected[2:5])
                    self.assertEqual(self.more(pipe, source, sid, second, previous=True)["items"], first["items"])
                    items, page = list(first["items"]), first
                    while page["nextCursor"] is not None:
                        page = self.more(pipe, source, sid, page, limit=3)
                        self.assertEqual(pipe.last_progress, [])
                        for key in ("pageSessionId", "sourceSessionId", "total", "candidateCount", "mode",
                                    "order", "sortVersion", "projectionVersion"):
                            self.assertEqual(page[key], first[key])
                        items.extend(page["items"])
                    self.assertEqual([item["id"] for item in items], expected)
                    by_id = {item["id"]: item for item in items}
                    self.assertEqual(by_id["card"]["content"], self.messages(pipe.root)[6]["content"])
                    self.assertNotIn("displayKind", by_id["card"])  # Imported XML is not reparsed.
                    self.assertNotIn("attachmentPath", by_id["image"])
                    if source == "offline":
                        self.assertEqual(by_id["image"]["content"], "[图片]")
                        self.assertEqual(by_id["voice"]["transcript"], "already imported transcript")
                    self.assertEqual(pipe.audit(), initial)  # Including scan/transform/media/parser/SQL counters.
                    self.assert_safe(pipe)

    def test_null_omitted_empty_and_literal_queries_select_the_documented_modes(self):
        for source in ("demo", "offline"):
            with self.subTest(source=source):
                pipe, sid = self.worker(source)
                for extra in ({}, {"query": None}):
                    self.assertNotIn("mode", self.first(pipe, source, sid, **extra))
                empty = self.first(pipe, source, sid, query="")
                self.assertEqual((empty["mode"], empty["total"], empty["candidateCount"]), ("keyword", 8, 8))
                whitespace = self.first(pipe, source, sid, query="  ")
                self.assertEqual((whitespace["total"], whitespace["candidateCount"], whitespace["items"]), (0, 8, []))
                self.assertIsNone(whitespace["nextCursor"])
                self.assertIsNone(whitespace["previousCursor"])
                self.assertEqual(self.ids(self.first(pipe, source, sid, query="%_")), ["plain"])
                self.assert_safe(pipe)

    def test_source_identity_and_continuation_validation_do_not_destroy_valid_pages(self):
        for source in ("demo", "offline"):
            for query in (None, "needle"):
                with self.subTest(source=source, query=query):
                    pipe, sid = self.worker(source)
                    first = self.first(pipe, source, sid, query=query)
                    before = pipe.audit()["counts"]
                    base = {"source": source, "sourceSessionId": sid, "conversationId": "c", "query": query}
                    for key in ("source", "sourceSessionId"):
                        request = {name: value for name, value in base.items() if name != key}
                        self.assert_error(pipe.call("get_messages_page", request, ok=False), "INVALID_ARGUMENT")
                    for bad in (None, " ", 42, "x" * 257):
                        self.assert_error(pipe.call("get_messages_page", {**base, "sourceSessionId": bad}, ok=False),
                                          "INVALID_ARGUMENT")
                    continuation = {"source": source, "sourceSessionId": sid, "pageSessionId": first["pageSessionId"],
                                    "cursor": first["nextCursor"]}
                    for key in ("source", "sourceSessionId"):
                        request = {name: value for name, value in continuation.items() if name != key}
                        self.assert_error(pipe.call("get_messages_page", request, ok=False), "INVALID_ARGUMENT")
                    for changes in ({"sourceSessionId": "stale-token"}, {"source": "wechat4"}):
                        self.assert_error(pipe.call("get_messages_page", {**continuation, **changes}, ok=False),
                                          "SOURCE_SESSION_CHANGED")
                    self.assert_error(self.more(pipe, source, sid, first, order="desc", ok=False),
                                      "PAGE_CRITERIA_CHANGED" if query is not None else "INVALID_ARGUMENT")
                    self.assert_error(self.more(pipe, source, sid, first, mode="keyword", ok=False), "INVALID_ARGUMENT")
                    self.assertEqual(pipe.audit()["counts"], before)
                    self.assertTrue(self.more(pipe, source, sid, first)["items"])
                    self.assert_safe(pipe)

    def test_default_ttl_is_sliding_for_b2_but_fixed_for_b3_and_search(self):
        for source in ("demo", "offline"):
            with self.subTest(source=source):
                pipe, sid = self.worker(source)
                b2, b3 = self.first(pipe, source, sid), self.first(pipe, source, sid, query="needle")
                search = pipe.call("search_messages", {"source": source, "sourceSessionId": sid, "query": "needle", "limit": 2})
                more_search = {"source": source, "sourceSessionId": sid, "searchId": search["searchId"], "offset": 2}
                pipe.call("fixture_clock", {"seconds": 599})
                self.more(pipe, source, sid, b2)
                self.more(pipe, source, sid, b3)
                pipe.call("search_messages", more_search)
                before = pipe.audit()["counts"]
                pipe.call("fixture_clock", {"seconds": 1})
                self.assert_error(self.more(pipe, source, sid, b3, ok=False), "PAGE_EXPIRED", retryable=True)
                self.assert_error(pipe.call("search_messages", more_search, ok=False), "SEARCH_EXPIRED", retryable=False)
                self.assertEqual(pipe.audit()["counts"], before)
                self.more(pipe, source, sid, b2)  # Successful reads renewed B2, not B3/A.
                before = pipe.audit()["counts"]
                pipe.call("fixture_clock", {"seconds": 600})
                self.assert_error(self.more(pipe, source, sid, b2, ok=False), "PAGE_EXPIRED", retryable=True)
                self.assertEqual(pipe.audit()["counts"], before)
                self.assertEqual(pipe.audit()["queryCacheBytes"], 0)
                self.assertEqual(pipe.call("hello")["sourceSessionId"], sid)
                for old, query in ((b2, None), (b3, "needle")):
                    fresh = self.first(pipe, source, sid, query=query)
                    self.assertNotEqual(fresh["pageSessionId"], old["pageSessionId"])
                    self.assertEqual(fresh["items"], old["items"])
                self.assert_safe(pipe)

    def test_failed_import_preserves_pages_and_source_switch_cannot_resurrect_old_sessions(self):
        pipe, demo_sid = self.worker()
        demo_pages = [self.first(pipe, "demo", demo_sid, query=query) for query in (None, "needle")]
        bad = pipe.root / "bad.json"
        bad.write_text("{invalid", encoding="utf-8")
        self.assert_error(pipe.call("import_json", {"path": str(bad)}, ok=False), "SOURCE_INVALID")
        self.assertEqual(pipe.call("hello")["sourceSessionId"], demo_sid)
        for page in demo_pages:
            self.assertTrue(self.more(pipe, "demo", demo_sid, page)["items"])
        offline_sid = pipe.call("import_json", {"path": str(pipe.root / "offline.json")})["sourceSessionId"]
        self.assertNotEqual(offline_sid, demo_sid)
        for page in demo_pages:
            self.assert_error(self.more(pipe, "demo", demo_sid, page, ok=False), "SOURCE_SESSION_CHANGED")
            self.assert_error(self.more(pipe, "offline", offline_sid, page, ok=False), "PAGE_EXPIRED", retryable=True)
        offline_pages = [self.first(pipe, "offline", offline_sid, query=query) for query in (None, "needle")]
        new_demo_sid = pipe.call("list_conversations", {"source": "demo"})["sourceSessionId"]
        self.assertNotEqual(new_demo_sid, demo_sid)
        for page in demo_pages + offline_pages:
            self.assert_error(self.more(pipe, "demo", new_demo_sid, page, ok=False), "PAGE_EXPIRED", retryable=True)
        for page in offline_pages:
            self.assert_error(self.more(pipe, "offline", offline_sid, page, ok=False), "SOURCE_SESSION_CHANGED")
        for query in (None, "needle"):
            self.assertTrue(self.first(pipe, "demo", new_demo_sid, query=query)["items"])
        disconnected_sid = pipe.call("disconnect")["sourceSessionId"]
        self.assertNotEqual(disconnected_sid, new_demo_sid)
        self.assert_error(self.first(pipe, "demo", new_demo_sid, ok=False), "SOURCE_SESSION_CHANGED")
        self.assert_safe(pipe)

    def test_offline_reimport_rotates_identity_and_replaces_both_page_modes(self):
        pipe, sid = self.worker("offline")
        pages = [self.first(pipe, "offline", sid, query=query) for query in (None, "needle")]
        replacement = self.messages(pipe.root)[:2]
        for index, message in enumerate(replacement):
            message.update(id=f"replacement-{index}", content=f"needle replacement {index}",
                           timestamp=f"2026-11-24T12:00:0{index}+08:00")
        self.write_history(pipe.root / "offline.json", replacement)
        new_sid = pipe.call("import_json", {"path": str(pipe.root / "offline.json")})["sourceSessionId"]
        self.assertNotEqual(new_sid, sid)
        (pipe.root / "offline.json").unlink()
        for page, query in zip(pages, (None, "needle")):
            self.assert_error(self.more(pipe, "offline", sid, page, ok=False), "SOURCE_SESSION_CHANGED")
            self.assert_error(self.more(pipe, "offline", new_sid, page, ok=False), "PAGE_EXPIRED", retryable=True)
            fresh = self.first(pipe, "offline", new_sid, query=query, limit=1)
            self.assertEqual((fresh["total"], self.ids(fresh)), (2, ["replacement-0"]))
            last = self.more(pipe, "offline", new_sid, fresh, limit=1)
            self.assertEqual(self.ids(last), ["replacement-1"])
            self.assertIsNone(last["nextCursor"])
        self.assert_safe(pipe)

    def test_generation_change_without_token_rotation_is_changed_then_expired(self):
        pipe, sid = self.worker("offline")
        pages = [self.first(pipe, "offline", sid, query=query) for query in (None, "needle")]
        before = pipe.audit()["counts"]
        (pipe.root / "offline.json").unlink()
        generation = pipe.call("fixture_generation")
        self.assertEqual(generation["after"], generation["before"] + 1)
        self.assertEqual(pipe.call("hello")["sourceSessionId"], sid)
        for page in pages:
            self.assert_error(self.more(pipe, "offline", sid, page, ok=False), "PAGE_SOURCE_CHANGED", retryable=True)
            self.assert_error(self.more(pipe, "offline", sid, page, ok=False), "PAGE_EXPIRED", retryable=True)
        audit = pipe.audit()
        self.assertEqual(audit["counts"], before)
        self.assertEqual((audit["b2Sessions"], audit["keywordSessions"], audit["keywordStates"], audit["queryCacheBytes"]),
                         (0, 0, 0, 0))
        for page, query in zip(pages, (None, "needle")):
            fresh = self.first(pipe, "offline", sid, query=query)
            self.assertEqual(len(fresh["items"]), len(page["items"]))
            for current, previous in zip(fresh["items"], page["items"]):
                self.assertTrue(current["rowToken"])
                self.assertTrue(previous["rowToken"])
                # Same displayed content after generation change is NOT the
                # same authorized row binding. All other fields remain exact.
                self.assertNotEqual(current["rowToken"], previous["rowToken"])
                self.assertEqual({k: v for k, v in current.items() if k != "rowToken"},
                                 {k: v for k, v in previous.items() if k != "rowToken"})
        self.assert_safe(pipe)

    def test_b2_response_limit_is_atomic_and_smaller_pages_replay_the_same_boundary(self):
        body = "needle " + "界" * 190_000  # One fits, two exceed the unchanged 1 MiB wire budget.
        for source in ("demo", "offline"):
            with self.subTest(source=source):
                pipe, sid = self.worker(source, body=body)
                self.assert_error(self.first(pipe, source, sid, limit=2, ok=False), "PAGE_RESPONSE_TOO_LARGE", retryable=False)
                self.assertLess(pipe.line_sizes[-1], 4096)
                first = self.first(pipe, source, sid, limit=1)
                self.assertEqual((first["total"], self.ids(first)), (3, ["large-0"]))
                self.assert_error(self.more(pipe, source, sid, first, limit=2, ok=False), "PAGE_RESPONSE_TOO_LARGE")
                second = self.more(pipe, source, sid, first, limit=1)
                self.assertEqual(self.ids(second), ["large-1"])
                back = self.more(pipe, source, sid, second, previous=True, limit=1)
                self.assertEqual(back["items"], first["items"])
                last = self.more(pipe, source, sid, second, limit=1)
                self.assertEqual(self.ids(last), ["large-2"])
                self.assertIsNone(last["nextCursor"])
                for page in (first, second, back, last):
                    self.assertEqual(page["items"][0]["content"], body)
                self.assert_safe(pipe)

    def test_b3_byte_limited_pages_shrink_without_truncation_gaps_or_repeat_work(self):
        body = "needle " + "界" * 190_000
        for source in ("demo", "offline"):
            with self.subTest(source=source):
                pipe, sid = self.worker(source, body=body)
                first = self.first(pipe, source, sid, query="needle", limit=3)
                self.assertEqual((first["total"], first["candidateCount"], self.ids(first)), (3, 3, ["large-0"]))
                before = pipe.audit()
                second = self.more(pipe, source, sid, first, limit=3)
                self.assertEqual(self.ids(second), ["large-1"])
                back = self.more(pipe, source, sid, second, previous=True, limit=3)
                self.assertEqual(back["items"], first["items"])
                last = self.more(pipe, source, sid, second, limit=3)
                self.assertEqual(self.ids(last), ["large-2"])
                self.assertIsNone(last["nextCursor"])
                for page in (first, second, back, last):
                    self.assertEqual(page["items"][0]["content"], body)
                self.assertEqual(pipe.audit(), before)
                self.assert_safe(pipe)

    def test_single_oversized_message_has_mode_specific_errors_and_no_partial_keyword_session(self):
        body = "needle " + "x" * MAX_LINE_BYTES
        for source in ("demo", "offline"):
            with self.subTest(source=source):
                pipe, sid = self.worker(source, body=body)
                self.assert_error(self.first(pipe, source, sid, limit=1, ok=False), "PAGE_RESPONSE_TOO_LARGE")
                self.assert_error(self.first(pipe, source, sid, query="needle", limit=1, ok=False), "RESPONSE_LIMIT_EXCEEDED")
                audit = pipe.audit()
                self.assertEqual((audit["keywordSessions"], audit["keywordStates"], audit["queryCacheBytes"]), (0, 0, 0))
                self.assertEqual(pipe.call("hello")["sourceSessionId"], sid)
                self.assert_safe(pipe)

    def test_page_budget_fault_maps_reader_error_over_stdio_and_preserves_retry_boundary(self):
        for source in ("demo", "offline"):
            with self.subTest(source=source):
                pipe, sid = self.worker(source)
                for stage in ("prepare", "read"):
                    pipe.call("fixture_budget", {"stage": stage})
                    self.assert_error(self.first(pipe, source, sid, ok=False), "PAGE_BUDGET_EXCEEDED", retryable=True)
                    self.assertEqual(pipe.audit()["b2Sessions"], 0)
                first = self.first(pipe, source, sid)
                pipe.call("fixture_budget", {"stage": "read"})
                self.assert_error(self.more(pipe, source, sid, first, ok=False), "PAGE_BUDGET_EXCEEDED", retryable=True)
                self.assertEqual(pipe.audit()["b2Sessions"], 1)
                second = self.more(pipe, source, sid, first)
                self.assertEqual(self.ids(second), RANGE_IDS[2:4])
                self.assertEqual(self.more(pipe, source, sid, second, previous=True)["items"], first["items"])
                self.assertEqual(pipe.audit()["counts"]["budget_fault"], 3)
                self.assert_safe(pipe)

    def test_b3_deadline_failure_releases_partial_scan_and_allows_fresh_query(self):
        for source in ("demo", "offline"):
            with self.subTest(source=source):
                pipe, sid = self.worker(source)
                pipe.call("fixture_budget", {"stage": "keyword"})
                self.assert_error(self.first(pipe, source, sid, query="needle", ok=False), "SEARCH_BUDGET_EXCEEDED", retryable=True)
                audit = pipe.audit()
                self.assertEqual((audit["keywordSessions"], audit["keywordStates"], audit["queryCacheBytes"]), (0, 0, 0))
                self.assertEqual((audit["counts"]["documents"], audit["counts"]["budget_fault"]), (1, 1))
                fresh = self.first(pipe, source, sid, query="needle")
                self.assertEqual((fresh["total"], fresh["candidateCount"]), (7, 8))
                self.assert_safe(pipe)

    def test_fixture_controls_are_unknown_in_the_unmodified_worker_entrypoint(self):
        pipe, sid = self.worker(plain=True)
        for command in ("fixture_counts", "fixture_clock", "fixture_generation", "fixture_budget"):
            self.assert_error(pipe.call(command, ok=False), "UNKNOWN_COMMAND")
        self.assertEqual(self.first(pipe, "demo", sid)["total"], 8)


if __name__ == "__main__":
    unittest.main()
