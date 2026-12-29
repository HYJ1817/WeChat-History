#!/usr/bin/env python3
"""Stdlib self-tests of synthetic infrastructure, NOT product acceptance."""
from __future__ import annotations
import argparse
import ctypes
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parent
EVIDENCE = None


def deny_report_replacement(path):
    """Emulate Framework ReadAllText's Windows handle (no FILE_SHARE_DELETE)."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                       ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    create.restype = ctypes.c_void_p
    close = kernel.CloseHandle
    close.argtypes = [ctypes.c_void_p]
    close.restype = ctypes.c_int
    handle = create(str(path), 0x80000000, 3, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return lambda: close(handle)


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


server_module = load("synthetic_server", "ai_test_server.py")
fixture_module = load("synthetic_fixture", "New-AiSyntheticFixture.py")
smoke = load("synthetic_smoke", "Test-AiPackagedWorker.py")


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ai-infra-synthetic-")
        self.directory = Path(self.temp.name)
        self.report = self.directory / "server.json"
        self.process = subprocess.Popen([sys.executable, "-I", "-X", "utf8", str(ROOT / "ai_test_server.py"), "--report", str(self.report),
            "--ready-file", str(self.directory / "ready.json"), "--delay-seconds", "0.7"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.output = []
        self.queue = queue.Queue()
        def read():
            for line in self.process.stdout:
                self.output.append(line)
                self.queue.put(json.loads(line))
        self.thread = threading.Thread(target=read, daemon=True)
        self.thread.start()
        self.addCleanup(self._cleanup_server)  # Also runs when readiness/setUp fails.
        self.ready = self.queue.get(timeout=10)
        self.assertEqual("ready", self.ready["type"])
        self.assertEqual("127.0.0.1", self.ready["host"])
        self.assertGreater(self.ready["port"], 0)

    def _cleanup_server(self):
        forced = False
        try:
            if self.process.poll() is None:
                try:
                    self.control("shutdown", read=False)
                except (BrokenPipeError, OSError):
                    pass
            try:
                self.process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                forced = True
                self.process.kill()  # Only the Popen handle created by this test.
                self.process.wait(timeout=5)
            self.thread.join(timeout=2)
            stderr = self.process.stderr.read()
            data = self.report.read_bytes()
            output = b"".join(self.output)
            final = json.loads(data)
            if EVIDENCE is not None:
                case = EVIDENCE / self._testMethodName
                case.mkdir()
                (case / "server.json").write_bytes(data)
                (case / "stdout.jsonl").write_bytes(output)
                (case / "stderr.log").write_bytes(stderr)
                (case / "lifecycle.json").write_text(json.dumps({"pid": self.process.pid,
                    "exitCode": self.process.returncode, "expectedExitCode": getattr(self, "expected_exit_code", 0),
                    "forcedTermination": forced, "remainingOwnedProcesses": int(self.process.poll() is None),
                    "stopped": final["stopped"], "activeRequests": final["activeRequests"],
                    "requestCount": final["requestCount"], "controlCount": final["controlCount"],
                    "controlErrorCount": final["controlErrorCount"], "stderrBytes": len(stderr)}, indent=2) + "\n", encoding="utf-8")
            self.assertFalse(forced, "owned synthetic server did not exit naturally")
            self.assertEqual(getattr(self, "expected_exit_code", 0), self.process.returncode)
            for secret in (b"synthetic-only-not-a-secret", b"UNLOGGABLE-BODY-CANARY", b"UNLOGGABLE-HEADER-CANARY", b"UNLOGGABLE-PATH-CANARY", b"UNLOGGABLE-CONTROL-CANARY", b"synthetic-header",
                           b"openai-synthetic-profile", b"anthropic-synthetic-profile"):
                self.assertNotIn(secret, data + output + stderr)
            self.assertEqual(b"", stderr)
            self.assertTrue(final["stopped"])
            self.assertEqual(0, final["activeRequests"])
        finally:
            for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
                stream.close()
            self.temp.cleanup()

    def control(self, command, read=True, **values):
        self.process.stdin.write((json.dumps({"command": command, **values}) + "\n").encode())
        self.process.stdin.flush()
        return self.queue.get(timeout=5) if read else None

    def body(self, protocol, refs=True):
        text = 'SYNTHETIC summary UNLOGGABLE-BODY-CANARY ' + ('{"refId":"M000073"}' if refs else "no evidence")
        if protocol == "responses":
            return {"model": "synthetic-model", "stream": True, "store": False, "max_output_tokens": 128,
                "input": [{"type": "message", "role": "system", "content": [{"type": "input_text", "text": "SYNTHETIC instruction"}]},
                          {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}]}
        body = {"model": "synthetic-model", "stream": True, "messages": [{"role": "user", "content": text}]}
        if protocol == "openai":
            body.update(max_completion_tokens=128, stream_options={"include_usage": True}, store=False)
        else:
            body.update(max_tokens=128, system="SYNTHETIC instruction")
        return body

    def request(self, protocol, body=None, path=None, method="POST", extra_headers=None):
        path = path or {"openai": "/v1/chat/completions", "responses": "/v1/responses", "anthropic": "/v1/messages"}[protocol]
        headers = {"Content-Type": "application/json", "X-Synthetic-Ignored": "UNLOGGABLE-HEADER-CANARY"}
        headers.update({"x-api-key": server_module.CREDENTIAL, "anthropic-version": "2023-06-01"} if protocol == "anthropic"
            else {"Authorization": "Bearer " + server_module.CREDENTIAL})
        headers.update(extra_headers or {})
        connection = http.client.HTTPConnection("127.0.0.1", self.ready["port"], timeout=5)
        raw = None if method == "GET" and body is None else server_module.json_bytes(self.body(protocol) if body is None else body)
        connection.request(method, path, raw, headers)
        response = connection.getresponse()
        payload = response.read()
        result = response.status, payload, dict(response.getheaders())
        connection.close()
        return result

    def test_invalid_controls_have_safe_persistent_classifications_and_continue(self):
        canary = "UNLOGGABLE-CONTROL-CANARY"
        cases = (("﻿" + '{"command":"status"}\n', "parse", "invalid-json", None, True),
                 ('{"command":"' + canary + '"\n', "parse", "invalid-json", None, False),
                 ("\n", "parse", "invalid-json", None, False),
                 ("[]\n", "validate", "object-required", None, False),
                 (json.dumps({"command": canary}) + "\n", "validate", "unknown-command", "unrecognized", False),
                 (json.dumps({"command": [canary]}) + "\n", "validate", "unknown-command", "unrecognized", False),
                 (json.dumps({"command": "status", canary: canary}) + "\n", "validate", "invalid-fields", "status", False),
                 (json.dumps({"command": "shutdown", canary: canary}) + "\n", "validate", "invalid-fields", "shutdown", False),
                 (json.dumps({"command": "mode", "mode": canary}) + "\n", "validate", "invalid-mode", "mode", False),
                 (json.dumps({"command": "mode", "mode": [canary]}) + "\n", "validate", "invalid-mode", "mode", False),
                 ('{"command":"mode"}\n', "validate", "invalid-fields", "mode", False))
        errors = []
        for number, (line, stage, category, command, bom) in enumerate(cases, 1):
            with self.subTest(number=number):
                self.process.stdin.write(line.encode("utf-8"))
                self.process.stdin.flush()
                event = self.queue.get(timeout=5)
                self.assertEqual("control-error", event["type"])
                self.assertEqual("INVALID_CONTROL", event["code"])
                detail = event["control"]
                self.assertEqual(number, detail["number"])
                self.assertEqual(number, detail["controlNumber"])
                self.assertEqual((stage, category, command, bom),
                    (detail["stage"], detail["category"], detail["command"], detail["leadingBom"]))
                self.assertEqual(len(line), detail["lineCharacters"])
                self.assertEqual({"number", "controlNumber", "stage", "category", "command", "leadingBom", "lineCharacters", "errorKind"}
                    | ({"jsonPosition"} if stage == "parse" else set()), set(detail))
                errors.append(detail)
        # Invalid shutdown/changed mode must not apply or stop the owned service.
        before = self.control("status")["report"]
        self.assertEqual(0, before["configurationCount"])
        self.assertEqual("success", before["mode"])
        self.assertEqual(len(cases), before["controlErrorCount"])
        self.assertEqual(errors, before["controlErrors"])
        self.assertEqual(errors, json.loads(self.report.read_text(encoding="utf-8"))["controlErrors"])
        for _ in range(2):
            self.assertEqual("configured", self.control("mode", mode="no-usage")["type"])
        final = self.control("status")["report"]
        self.assertEqual(2, final["configurationCount"])
        self.assertEqual(len(cases) + 4, final["controlCount"])
        self.assertEqual(len(cases), final["controlErrorCount"])
        self.assertEqual(0, final["requestCount"])

    def test_control_error_details_are_bounded_without_losing_count(self):
        total = server_module.MAX_CONTROL_ERROR_DETAILS + 3
        for number in range(1, total + 1):
            event = self.control("UNLOGGABLE-CONTROL-CANARY")
            self.assertEqual("control-error", event["type"])
            self.assertEqual(number, event["control"]["number"])
        state = self.control("status")["report"]
        self.assertEqual(total, state["controlErrorCount"])
        self.assertEqual(total + 1, state["controlCount"])
        self.assertEqual(list(range(1, server_module.MAX_CONTROL_ERROR_DETAILS + 1)),
            [item["number"] for item in state["controlErrors"]])
        self.assertEqual(0, state["configurationCount"])
        self.assertEqual(0, state["requestCount"])

    def test_deeply_nested_control_keeps_safe_parse_evidence_and_nonzero_exit(self):
        self.expected_exit_code = 1
        line = "[" * 2000 + '"UNLOGGABLE-CONTROL-CANARY"' + "]" * 2000 + "\n"
        self.process.stdin.write(line.encode("utf-8"))
        self.process.stdin.flush()
        event = self.queue.get(timeout=5)
        self.assertEqual("error", event["type"])
        self.assertEqual("SYNTHETIC_SERVER_FAILURE", event["code"])
        detail = event["control"]
        self.assertEqual((1, 1, "parse", "invalid-json", "recursion"),
            (detail["number"], detail["controlNumber"], detail["stage"], detail["category"], detail["errorKind"]))
        self.assertIsNone(detail["command"])
        self.assertEqual({"type": "stopped", "activeRequests": 0}, self.queue.get(timeout=5))
        self.process.wait(timeout=5)
        self.assertEqual(1, self.process.returncode)
        final = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(1, final["controlErrorCount"])
        self.assertEqual([detail], final["controlErrors"])
        self.assertEqual(0, final["configurationCount"])
        self.assertEqual(0, final["requestCount"])

    def test_both_protocols_full_endings_all_modes_no_fake_refs(self):
        for protocol in ("openai", "anthropic"):
            for mode in server_module.MODES:
                with self.subTest(protocol=protocol, mode=mode):
                    self.control("mode", mode=mode)
                    status, raw, headers = self.request(protocol)
                    self.assertEqual(307 if mode == "redirect" else 200, status)
                    if mode == "redirect":
                        self.assertTrue(headers["Location"].startswith(self.ready["anthropicBase"] + "/"))
                        continue
                    text = raw.decode()
                    self.assertNotIn("M000001", text)
                    self.assertIn("M000073", text)
                    complete = b"data: [DONE]\n\n" in raw if protocol == "openai" else b"event: message_stop\n" in raw
                    self.assertEqual(mode not in {"disconnect", "stream-error"}, complete)
                    if mode == "no-usage":
                        self.assertNotIn('"usage"', text)
                    if mode == "output-limit":
                        self.assertIn('"length"' if protocol == "openai" else '"max_tokens"', text)
                    if mode == "refusal":
                        self.assertIn('refusal' if protocol == "openai" else '"refusal"', text)
            self.control("mode", mode="success")
            _, raw, _ = self.request(protocol, self.body(protocol, refs=False))
            self.assertNotIn(b"M000", raw)
        state = self.control("status")["report"]
        self.assertEqual(18, state["requestCount"])
        self.assertEqual(0, state["redirectTargetCount"])
        self.assertTrue(all(request["allowlistPassed"] for request in state["requests"]))
        for request in state["requests"]:
            self.assertEqual(64, len(request["bodySha256"]))
            self.assertIn(request["path"], server_module.PATHS)

    def test_cancellation_and_rejection_logs_are_safe(self):
        for protocol in ("openai", "anthropic"):
            self.control("mode", mode="delayed")
            sock = socket.create_connection(("127.0.0.1", self.ready["port"]), timeout=5)
            raw = server_module.json_bytes(self.body(protocol))
            path = "/v1/chat/completions" if protocol == "openai" else "/v1/messages"
            auth = "Authorization: Bearer " if protocol == "openai" else "x-api-key: "
            sock.sendall(("POST " + path + " HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n" + auth + server_module.CREDENTIAL + "\r\nContent-Length: " + str(len(raw)) + "\r\n\r\n").encode() + raw)
            received = b""
            while (b'"content":' if protocol == "openai" else b'"text_delta"') not in received:
                received += sock.recv(4096)
            sock.shutdown(socket.SHUT_RDWR)
            sock.close()
        deadline = time.monotonic() + 3
        while True:
            state = self.control("status")["report"]
            if state["activeRequests"] == 0 or time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        self.assertEqual(2, state["peerDisconnectedCount"])
        self.assertTrue(all(not request["terminalSent"] for request in state["requests"]))
        forbidden = self.body("openai")
        forbidden["UNLOGGABLE-BODY-CANARY"] = "not allowed"
        self.assertEqual(400, self.request("openai", forbidden)[0])
        self.assertEqual(404, self.request("openai", path="/UNLOGGABLE-PATH-CANARY")[0])
        self.assertEqual("control-error", self.control("UNLOGGABLE-CONTROL-CANARY")["type"])
        state = self.control("status")["report"]
        self.assertEqual(1, state["rejectedCount"])
        self.assertEqual(1, state["unknownPathCount"])

    def test_responses_all_modes_are_typed_sse_not_chat_chunks(self):
        for mode in server_module.MODES:
            with self.subTest(mode=mode):
                self.control("mode", mode=mode)
                status, raw, headers = self.request("responses", extra_headers={"X-Ai-Test": server_module.CUSTOM_HEADER_VALUE})
                self.assertEqual(307 if mode == "redirect" else 200, status)
                if mode == "redirect":
                    self.assertTrue(headers["Location"].startswith(self.ready["anthropicBase"] + "/"))
                    continue
                self.assertIn("text/event-stream", headers["Content-Type"])
                events = self.response_frames(raw)
                self.assertEqual("response.created", events[0]["type"])
                self.assertEqual("response.in_progress", events[1]["type"])
                self.assertTrue(all("choices" not in event for event in events))
                self.assertNotIn(b"[DONE]", raw)
                self.assertIn(b"M000073", raw)
                self.assertNotIn(b"M000001", raw)
                self.assertEqual(list(range(len(events))), [event["sequence_number"] for event in events])
                for event in events:
                    if "response" in event:
                        self.assertEqual("resp_synthetic", event["response"]["id"])
                        self.assertEqual("response", event["response"]["object"])
                        self.assertFalse(event["response"]["store"])
                    if "item_id" in event:
                        self.assertEqual("msg_synthetic", event["item_id"])
                        self.assertEqual(0, event["output_index"])
                        self.assertIn(event["content_index"], (0, 1))
                terminal = [event for event in events if event["type"] in {"response.completed", "response.incomplete", "response.failed"}]
                if mode == "disconnect":
                    self.assertEqual([], terminal)
                    self.assertEqual("response.output_text.delta", events[-1]["type"])
                else:
                    expected = "response.failed" if mode == "stream-error" else "response.incomplete" if mode == "output-limit" else "response.completed"
                    self.assertEqual([expected], [event["type"] for event in terminal])
                    self.assertIs(terminal[0], events[-1])
                    response = terminal[0]["response"]
                    self.assertEqual({"response.failed": "failed", "response.incomplete": "incomplete", "response.completed": "completed"}[expected], response["status"])
                    if mode == "stream-error":
                        self.assertEqual("rate_limit_exceeded", response["error"]["code"])
                    else:
                        item = response["output"][0]
                        self.assertEqual("msg_synthetic", item["id"])
                        self.assertEqual("assistant", item["role"])
                        self.assertEqual("message", item["type"])
                        self.assertEqual(response["status"], item["status"])
                        self.assertEqual(item, next(event["item"] for event in events if event["type"] == "response.output_item.done"))
                        part = item["content"][0]
                        self.assertEqual("output_text", part["type"])
                        self.assertEqual([], part["annotations"])
                        delta = next(event["delta"] for event in events if event["type"] == "response.output_text.delta")
                        self.assertEqual(delta, part["text"])
                        self.assertEqual(delta, next(event["text"] for event in events if event["type"] == "response.output_text.done"))
                    if mode == "output-limit":
                        self.assertEqual({"reason": "max_output_tokens"}, response["incomplete_details"])
                if mode == "no-usage":
                    self.assertNotIn(b'"usage"', raw)
                if mode == "refusal":
                    self.assertTrue(any(event["type"] == "response.refusal.delta" for event in events))
                    self.assertEqual("refusal", terminal[0]["response"]["output"][0]["content"][1]["type"])
        self.control("mode", mode="success")
        _, raw, _ = self.request("responses", self.body("responses", refs=False))
        self.assertNotIn(b"M000", raw)
        state = self.control("status")["report"]
        self.assertEqual(9, state["modelGenerationRequestCount"])
        self.assertEqual(0, state["modelListRequestCount"])
        for request in state["requests"]:
            self.assertEqual("openai", request["protocol"])
            self.assertEqual("responses", request["api"])
            self.assertEqual("POST", request["method"])
            self.assertEqual("/v1/responses", request["path"])
            self.assertTrue(request["storeDisabled"])
            self.assertTrue(request["allowlistPassed"])
        self.assertTrue(all(request["customHeaderMatched"] for request in state["requests"][:-1]))

    def response_frames(self, raw):
        events = []
        for frame in raw.decode("utf-8").split("\n\n"):
            if not frame:
                continue
            lines = frame.splitlines()
            self.assertEqual(2, len(lines))
            self.assertTrue(lines[0].startswith("event: response."))
            self.assertTrue(lines[1].startswith("data: "))
            event = json.loads(lines[1][6:])
            self.assertEqual(lines[0][7:], event["type"])
            events.append(event)
        return events

    def test_responses_strict_body_requires_store_false_and_no_side_channels(self):
        mutations = [{"store": True}, {"store": None}, {"store": 0}, {"tools": []}, {"previous_response_id": None},
            {"background": False}, {"conversation": "synthetic"}, {"metadata": {}}, {"messages": []},
            {"max_output_tokens": 0}, {"max_output_tokens": True}, {"stream": False}, {"model": "not-a-synthetic-model"},
            {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": "synthetic-only"}]}]},
            {"input": [{"type": "function_call_output", "call_id": "synthetic", "output": "synthetic"}]},
            {"instructions": {"not": "text"}}, {"input": []},
            {"input": [{"role": "assistant", "content": "UNLOGGABLE-BODY-CANARY prior answer"}]},
            {"input": [{"role": "user", "content": "synthetic question"},
                       {"role": "assistant", "content": "UNLOGGABLE-BODY-CANARY prior answer"}]}]
        for mutation in mutations:
            with self.subTest(fields=list(mutation)):
                self.assertEqual(400, self.request("responses", {**self.body("responses"), **mutation})[0])
        missing = self.body("responses")
        del missing["store"]
        self.assertEqual(400, self.request("responses", missing)[0])
        self.assertEqual(400, self.request("responses", {})[0])
        alternate = {**self.body("responses"), "model": server_module.ALTERNATE_MODEL}
        status, raw, _ = self.request("responses", alternate)
        self.assertEqual(200, status)
        self.assertEqual(server_module.ALTERNATE_MODEL, self.response_frames(raw)[-1]["response"]["model"])
        state = self.control("status")["report"]
        self.assertEqual(len(mutations) + 2, state["rejectedCount"])
        self.assertTrue(all(not request["allowlistPassed"] for request in state["requests"][:-1]))

    def test_responses_cancellation_after_delta_observes_peer_close(self):
        self.control("mode", mode="delayed")
        sock = socket.create_connection(("127.0.0.1", self.ready["port"]), timeout=5)
        raw = server_module.json_bytes(self.body("responses"))
        try:
            sock.sendall(("POST /v1/responses HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nAuthorization: Bearer "
                + server_module.CREDENTIAL + "\r\nContent-Length: " + str(len(raw)) + "\r\n\r\n").encode() + raw)
            received = b""
            while b"event: response.output_text.delta\n" not in received:
                chunk = sock.recv(4096)
                self.assertTrue(chunk, "Responses stream ended before a text delta")
                received += chunk
            self.assertNotIn(b"event: response.completed\n", received)
            sock.shutdown(socket.SHUT_RDWR)
        finally:
            sock.close()
        deadline = time.monotonic() + 3
        while True:
            state = self.control("status")["report"]
            if state["activeRequests"] == 0 or time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        self.assertEqual(1, state["requestCount"])
        self.assertEqual(1, state["peerDisconnectedCount"])
        self.assertFalse(state["requests"][0]["terminalSent"])

    def test_models_both_protocols_auth_custom_headers_dedupe_bounded_pages_no_chat(self):
        expected = {server_module.MODEL, server_module.ALTERNATE_MODEL}
        status, raw, _ = self.request("openai", path="/v1/models", method="GET",
            extra_headers={"X-Ai-Test": server_module.CUSTOM_HEADER_VALUE,
                server_module.PROFILE_HEADER: server_module.PROFILE_HEADER_VALUES["openai"]})
        self.assertEqual(200, status)
        catalog = json.loads(raw)
        self.assertEqual("list", catalog["object"])
        self.assertEqual(expected, {item["id"] for item in catalog["data"]})
        self.assertGreater(len(catalog["data"]), len(expected))
        ids, after, pages = [], None, 0
        while pages < 3:
            path = "/v1/models?limit=100" + ("&after_id=" + after if after else "")
            status, raw, _ = self.request("anthropic", path=path, method="GET",
                extra_headers={"X-Ai-Test": server_module.CUSTOM_HEADER_VALUE,
                    server_module.PROFILE_HEADER: server_module.PROFILE_HEADER_VALUES["anthropic"]})
            self.assertEqual(200, status)
            page = json.loads(raw)
            self.assertEqual(page["data"][0]["id"], page["first_id"])
            self.assertEqual(page["data"][-1]["id"], page["last_id"])
            self.assertTrue(all(item["type"] == "model" for item in page["data"]))
            ids.extend(item["id"] for item in page["data"])
            pages += 1
            if not page["has_more"]:
                break
            self.assertNotEqual(after, page["last_id"])
            after = page["last_id"]
        self.assertEqual(2, pages)
        self.assertEqual(expected, set(ids))
        self.assertGreater(len(ids), len(expected))
        state = self.control("status")["report"]
        self.assertEqual(3, state["requestCount"])
        self.assertEqual(3, state["modelListRequestCount"])
        self.assertEqual(0, state["modelGenerationRequestCount"])
        self.assertEqual([False, False, True], [request["modelPageContinuation"] for request in state["requests"]])
        for request in state["requests"]:
            self.assertEqual("GET", request["method"])
            self.assertEqual("models", request["api"])
            self.assertTrue(request["authenticationPassed"])
            self.assertTrue(request["customHeaderPresent"])
            self.assertTrue(request["customHeaderMatched"])
            self.assertTrue(request["profileHeaderPresent"])
            self.assertTrue(request["profileHeaderMatched"])
            self.assertEqual(0, request["bodyBytes"])
            self.assertIsNone(request["bodySha256"])
            self.assertEqual([], request["refs"])
            self.assertEqual([], request["allowedFields"])

    def test_custom_header_reports_are_boolean_for_all_generation_apis(self):
        for protocol in ("openai", "responses", "anthropic"):
            with self.subTest(protocol=protocol):
                profile = "openai" if protocol == "responses" else protocol
                status, _, _ = self.request(protocol, extra_headers={"X-Ai-Test": server_module.CUSTOM_HEADER_VALUE,
                    server_module.PROFILE_HEADER: server_module.PROFILE_HEADER_VALUES[profile]})
                self.assertEqual(200, status)
        state = self.control("status")["report"]
        self.assertEqual(3, state["modelGenerationRequestCount"])
        self.assertEqual(0, state["modelListRequestCount"])
        for request in state["requests"]:
            self.assertIs(request["customHeaderPresent"], True)
            self.assertIs(request["customHeaderMatched"], True)
            self.assertIs(request["profileHeaderPresent"], True)
            self.assertIs(request["profileHeaderMatched"], True)
            self.assertIs(request["historyAbsent"], True)
            self.assertIs(request["authenticationPassed"], True)
        self.assertEqual(["chat-completions", "responses", "messages"], [request["api"] for request in state["requests"]])
        self.assertEqual(200, self.request("anthropic", extra_headers={
            server_module.PROFILE_HEADER: server_module.PROFILE_HEADER_VALUES["openai"]})[0])
        self.assertFalse(self.control("status")["report"]["requests"][-1]["profileHeaderMatched"])

    def test_models_reject_bodies_queries_auth_without_logging_values(self):
        for method in ("GET", "POST"):
            self.assertEqual(400, self.request("openai", self.body("openai"), "/v1/models", method=method)[0])
        for path in ("/v1/models?after_id=UNLOGGABLE-PATH-CANARY", "/v1/models?limit=0",
                     "/v1/models?limit=1001", "/v1/models?limit=1&limit=2", "/v1/models?prompt=UNLOGGABLE-BODY-CANARY"):
            self.assertEqual(400, self.request("anthropic", path=path, method="GET")[0])
        self.assertEqual(401, self.request("openai", path="/v1/models", method="GET",
            extra_headers={"Authorization": "Bearer UNLOGGABLE-HEADER-CANARY"})[0])
        self.assertEqual(200, self.request("openai", path="/v1/models", method="GET",
            extra_headers={"X-Ai-Test": "UNLOGGABLE-HEADER-CANARY"})[0])
        self.assertEqual(200, self.request("anthropic", path="/v1/models?after_id=" + server_module.MODEL + "&limit=1", method="GET")[0])
        state = self.control("status")["report"]
        self.assertEqual(8, state["rejectedCount"])
        self.assertEqual(0, state["modelGenerationRequestCount"])
        self.assertEqual(1, state["requests"][-1]["modelListCount"])
        self.assertTrue(state["requests"][-2]["customHeaderPresent"])
        self.assertFalse(state["requests"][-2]["customHeaderMatched"])
        self.assertFalse(state["requests"][-1]["customHeaderPresent"])
        for request in state["requests"]:
            self.assertEqual("/v1/models", request["path"])
            self.assertEqual(0, request["bodyBytes"])
            self.assertIsNone(request["bodySha256"])

    @unittest.skipUnless(sys.platform == "win32", "Windows report-sharing regression")
    def test_windows_report_reader_does_not_stop_control_or_lose_requests(self):
        release = deny_report_replacement(self.report)
        timer = threading.Timer(0.25, release)
        timer.start()
        try:
            configured = self.control("mode", mode="no-usage")
        finally:
            timer.join(timeout=2)
        self.assertEqual("configured", configured["type"])
        self.assertEqual("configured", self.control("mode", mode="no-usage")["type"])
        release = deny_report_replacement(self.report)
        timer = threading.Timer(0.25, release)
        timer.start()
        try:
            self.assertEqual(200, self.request("responses")[0])
        finally:
            timer.join(timeout=2)
        self.assertEqual(200, self.request("openai", method="GET", path="/v1/models")[0])
        state = self.control("status")["report"]
        self.assertEqual("no-usage", state["mode"])
        self.assertEqual(2, state["configurationCount"])
        self.assertEqual(2, state["requestCount"])
        self.assertEqual(1, state["modelGenerationRequestCount"])
        self.assertEqual(1, state["modelListRequestCount"])
        self.assertTrue(all(request["terminalSent"] for request in state["requests"]))

    @unittest.skipUnless(sys.platform == "win32", "Windows failure-cleanup regression")
    def test_persistent_report_lock_fails_safely_and_reaps_serving_thread(self):
        self.expected_exit_code = 1
        release = deny_report_replacement(self.report)
        try:
            # Keep the denial until the bounded writer actually reports failure;
            # a fixed release timer could accidentally hide it on a loaded host.
            error = self.control("mode", mode="success")
            self.assertEqual("error", error["type"])
            self.assertEqual("SYNTHETIC_SERVER_FAILURE", error["code"])
            detail = error["control"]
            self.assertEqual((1, 1, "apply", "report-write-failed", "mode", "io"),
                (detail["number"], detail["controlNumber"], detail["stage"], detail["category"], detail["command"], detail["errorKind"]))
            self.assertIn(detail["winerror"], (5, 32, 33))
        finally:
            release()
        stopped = self.queue.get(timeout=5)
        self.assertEqual({"type": "stopped", "activeRequests": 0}, stopped)
        self.process.wait(timeout=5)
        self.assertEqual(1, self.process.returncode)
        final = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertTrue(final["stopped"])
        self.assertEqual(1, final["controlErrorCount"])
        self.assertEqual([detail], final["controlErrors"])

    def test_eof_with_concurrent_requests_preserves_counts_and_reaps_handlers(self):
        self.control("mode", mode="delayed")
        sockets = []
        try:
            for protocol, path, marker in (("openai", "/v1/chat/completions", b'"content":'),
                                           ("responses", "/v1/responses", b"response.output_text.delta"),
                                           ("anthropic", "/v1/messages", b'"text_delta"')):
                sock = socket.create_connection(("127.0.0.1", self.ready["port"]), timeout=5)
                sockets.append(sock)
                raw = server_module.json_bytes(self.body(protocol))
                sock.sendall(("POST " + path + " HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer "
                    + server_module.CREDENTIAL + "\r\nContent-Length: " + str(len(raw)) + "\r\n\r\n").encode() + raw)
                received = b""
                while marker not in received:
                    chunk = sock.recv(4096)
                    self.assertTrue(chunk, "synthetic request closed before its delta")
                    received += chunk
            state = self.control("status")["report"]
            self.assertEqual(3, state["activeRequests"])
            self.process.stdin.close()
            self.process.wait(timeout=5)
            state = json.loads(self.report.read_text(encoding="utf-8"))
            self.assertEqual(3, state["requestCount"])
            self.assertEqual(3, state["modelGenerationRequestCount"])
            self.assertEqual([1, 2, 3], [request["number"] for request in state["requests"]])
            self.assertTrue(all(not request["terminalSent"] and request["outcome"] == "server-shutdown" for request in state["requests"]))
            self.assertEqual(0, state["activeRequests"])
        finally:
            for sock in sockets:
                sock.close()

    def test_eof_owns_lifecycle(self):
        self.process.stdin.close()
        self.process.wait(timeout=5)
        self.assertEqual(0, self.process.returncode)


class PowerShellHarnessTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell infrastructure helpers")
    def test_shared_helpers_syntax_controls_storage_without_starting_ui(self):
        # Extract only named function ASTs. Do NOT dot-source the WinUI script,
        # load UIAutomation assemblies, launch an app, or invoke a build/test SDK.
        script = r'''
param([string]$Scripts,[string]$Python,[string]$Working)
$ErrorActionPreference='Stop'
$process=$null;$forced=$false;$ok=$false;$checks=0;$state=$null
$captureProcess=$null;$captureForced=$false;$rawControl=$null;$encodingRestored=$false
try {
    $functions=@{}
    foreach($file in @('NativeUiTest.Common.ps1','Test-NativeAiAssistant.ps1','Publish.ps1')) {
        $tokens=$null;$errors=$null
        $ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $Scripts $file),[ref]$tokens,[ref]$errors)
        if($errors.Count -ne 0){throw 'PowerShell syntax failure'}
        foreach($function in $ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]},$true)){$functions[$function.Name]=$function.Extent.Text}
        $checks++
    }
    foreach($name in @('Assert','Read-NativeUiJsonFile','Start-NativeUiServerProcess','Write-NativeUiServerControl','Synthetic-Headers','Normalize-HeaderRows','Assert-SyntheticSettingsStorage')) {
        if(-not $functions.ContainsKey($name)){throw 'Missing infrastructure function'}
        Invoke-Expression $functions[$name]
    }
    $expected=Normalize-HeaderRows (Synthetic-Headers 'AiOpenAi')
    foreach($separator in @("`r`n","`r","`n")) {
        Assert ((Normalize-HeaderRows ($expected.Replace("`n",$separator))) -ceq $expected) 'Multiline verifier changed row delimiters'
        $checks++
    }
    Add-Type -AssemblyName System.Security
    for($index=0;$index -lt 3;$index++) {
        $runtime=Join-Path $Working ('storage-'+$index)
        $directory=Join-Path $runtime 'settings'
        [void][IO.Directory]::CreateDirectory($directory)
        $session=[pscustomobject]@{Executable=(Join-Path $runtime 'not-launched.exe')}
        $rememberOpenAi=$index -eq 1;$rememberAnthropic=$index -eq 2
        $metadata=@{openAiCompatible=@{rememberApiKey=$false;rememberCustomHeaders=$rememberOpenAi};anthropic=@{rememberApiKey=$false;rememberCustomHeaders=$rememberAnthropic};keyFile=$null}
        if($index -gt 0) {
            $profile=if($rememberOpenAi){'openai-synthetic-profile'}else{'anthropic-synthetic-profile'}
            $headers=@(@{name='X-Ai-Test';value='synthetic-header'},@{name='X-Ai-Profile';value=$profile})
            $secrets=@{openAiCompatible=$null;anthropic=$null;openAiHeaders=$null;anthropicHeaders=$null}
            if($rememberOpenAi){$secrets.openAiHeaders=$headers}else{$secrets.anthropicHeaders=$headers}
            $plaintext=[Text.Encoding]::UTF8.GetBytes(($secrets|ConvertTo-Json -Depth 8))
            try{$encrypted=[Security.Cryptography.ProtectedData]::Protect($plaintext,[Text.Encoding]::UTF8.GetBytes('WeChat-History/AI/provider-keys/v1'),[Security.Cryptography.DataProtectionScope]::CurrentUser)}finally{[Array]::Clear($plaintext,0,$plaintext.Length)}
            $metadata.keyFile='ai-keys-'+[Guid]::NewGuid().ToString('N')+'.bin'
            [IO.File]::WriteAllBytes((Join-Path $directory $metadata.keyFile),$encrypted)
        }
        [IO.File]::WriteAllText((Join-Path $directory 'ai-settings.json'),($metadata|ConvertTo-Json -Depth 8),(New-Object Text.UTF8Encoding($false)))
        $verification=Assert-SyntheticSettingsStorage $rememberOpenAi $rememberAnthropic
        Assert ($verification.plaintextCanariesAbsent -and -not $verification.rememberKey) 'Synthetic storage verifier failed'
        $checks++
    }
    $capturePsi=New-Object Diagnostics.ProcessStartInfo
    $capturePsi.FileName=$Python
    $capturePsi.Arguments=('-I -X utf8 "{0}"' -f (Join-Path $Working 'capture_stdin.py'))
    $capturePsi.WorkingDirectory=$Working;$capturePsi.UseShellExecute=$false;$capturePsi.CreateNoWindow=$true
    $capturePsi.RedirectStandardInput=$true;$capturePsi.RedirectStandardOutput=$true;$capturePsi.RedirectStandardError=$true
    $captureProcess=New-Object Diagnostics.Process;$captureProcess.StartInfo=$capturePsi
    Assert (Start-NativeUiServerProcess $captureProcess) 'Raw stdin capture process failed to start'
    $captureHandle=$captureProcess.Handle
    $captureOutput=$captureProcess.StandardOutput.ReadToEndAsync();$captureError=$captureProcess.StandardError.ReadToEndAsync()
    $inputEncodingBefore=[Console]::InputEncoding
    $controlLine='{"command":"mode","mode":"success"}'
    Write-NativeUiServerControl $captureProcess $controlLine
    $captureProcess.StandardInput.BaseStream.Close()
    Assert ($captureProcess.WaitForExit(5000)) 'Raw stdin capture process did not exit'
    Assert ($captureOutput.Wait(5000) -and $captureError.Wait(5000) -and $captureError.Result.Length -eq 0) 'Raw stdin capture output did not close cleanly'
    $rawControl=$captureOutput.Result|ConvertFrom-Json
    $inputEncodingAfter=[Console]::InputEncoding
    $encodingRestored=$inputEncodingAfter.CodePage -eq $inputEncodingBefore.CodePage -and [BitConverter]::ToString($inputEncodingAfter.GetPreamble()) -eq [BitConverter]::ToString($inputEncodingBefore.GetPreamble())
    Assert ($captureProcess.ExitCode -eq 0) 'Raw stdin capture process failed'
    Assert ($rawControl.firstHex -eq '7b22636f' -and $rawControl.byteLength -eq 36 -and $rawControl.lastByteHex -eq '0a' -and $rawControl.lineFeeds -eq 1) 'Formal control writer emitted unexpected stdin bytes'
    Assert $encodingRestored 'Control writer did not restore the console input encoding'
    $psi=New-Object Diagnostics.ProcessStartInfo
    $psi.FileName=$Python
    $psi.Arguments=('-I -X utf8 "{0}" --report "{1}" --ready-file "{2}"' -f (Join-Path $Scripts 'ai_test_server.py'),(Join-Path $Working 'server.json'),(Join-Path $Working 'ready.json'))
    $psi.WorkingDirectory=$Working;$psi.UseShellExecute=$false;$psi.CreateNoWindow=$true
    $psi.RedirectStandardInput=$true;$psi.RedirectStandardOutput=$true;$psi.RedirectStandardError=$true
    $process=New-Object Diagnostics.Process;$process.StartInfo=$psi
    Assert (Start-NativeUiServerProcess $process) 'Synthetic helper server failed to start'
    $heldHandle=$process.Handle
    $stderr=$process.StandardError.ReadToEndAsync()
    $line=$process.StandardOutput.ReadLineAsync();Assert ($line.Wait(10000)) 'Synthetic ready timeout'
    $ready=$line.Result|ConvertFrom-Json
    Assert ($ready.type -eq 'ready' -and $ready.pid -eq $process.Id) 'Helper server is not the directly-owned process'
    $reads=0
    for($index=1;$index -le 40;$index++) {
        Write-NativeUiServerControl $process '{"command":"mode","mode":"success"}'
        $deadline=[DateTime]::UtcNow.AddSeconds(5)
        do {
            Assert (-not $process.HasExited) 'Helper server exited during a report read'
            $state=Read-NativeUiJsonFile (Join-Path $Working 'server.json');$reads++
            if([DateTime]::UtcNow -gt $deadline){throw 'Synthetic control acknowledgement timeout'}
        } while($state.configurationCount -ne $index)
        $line=$process.StandardOutput.ReadLineAsync();Assert ($line.Wait(5000)) 'Synthetic configured timeout'
        Assert (($line.Result|ConvertFrom-Json).type -eq 'configured') 'BOM-free control was rejected'
    }
    Write-NativeUiServerControl $process '{"command":"shutdown"}'
    $process.StandardInput.BaseStream.Close()
    Assert ($process.WaitForExit(15000)) 'Synthetic helper server failed to exit'
    $line=$process.StandardOutput.ReadLineAsync();Assert ($line.Wait(5000)) 'Synthetic stopped timeout'
    Assert (($line.Result|ConvertFrom-Json).type -eq 'stopped') 'Synthetic shutdown was not acknowledged'
    Assert ($stderr.Wait(5000) -and $stderr.Result.Length -eq 0) 'Synthetic helper stderr was nonempty'
    Assert ($process.ExitCode -eq 0) 'Synthetic helper server exit was nonzero'
    $state=Read-NativeUiJsonFile (Join-Path $Working 'server.json')
    Assert ($state.stopped -and $state.activeRequests -eq 0 -and $state.requestCount -eq 0 -and $state.configurationCount -eq 40) 'Helper controls lost counts or generated model HTTP'
    Assert ($state.controlCount -eq 41 -and $state.controlErrorCount -eq 0 -and $state.controlErrors.Count -eq 0) 'Helper control evidence lost a line or recorded an error'
    $checks++;$ok=$true
} catch { $code='POWERSHELL_INFRASTRUCTURE_FAILURE';$failureLine=$_.InvocationInfo.ScriptLineNumber;$failureType=$_.Exception.GetType().Name }
finally {
    if($null -ne $captureProcess -and -not $captureProcess.HasExited) {
        try{$captureProcess.StandardInput.BaseStream.Close()}catch{}
        if(-not $captureProcess.WaitForExit(5000)){$captureForced=$true;$captureProcess.Kill();[void]$captureProcess.WaitForExit(5000)}
    }
    if($null -ne $process -and -not $process.HasExited) {
        try{$process.StandardInput.BaseStream.Close()}catch{}
        if(-not $process.WaitForExit(15000)){$forced=$true;$process.Kill();[void]$process.WaitForExit(5000)}
    }
}
[ordered]@{ok=$ok;code=$code;failureLine=$failureLine;failureType=$failureType;checks=$checks;rawControlFirstHex=$(if($null -ne $rawControl){$rawControl.firstHex}else{$null});rawControlByteLength=$(if($null -ne $rawControl){$rawControl.byteLength}else{$null});rawControlLastByteHex=$(if($null -ne $rawControl){$rawControl.lastByteHex}else{$null});rawControlLineFeeds=$(if($null -ne $rawControl){$rawControl.lineFeeds}else{$null});consoleInputEncodingRestored=$encodingRestored;captureServerExitCode=$(if($null -ne $captureProcess -and $captureProcess.HasExited){$captureProcess.ExitCode}else{$null});captureForcedTermination=$captureForced;remainingCaptureProcesses=$(if($null -ne $captureProcess -and -not $captureProcess.HasExited){1}else{0});configurationCount=$state.configurationCount;controlCount=$state.controlCount;controlErrorCount=$state.controlErrorCount;reportReads=$reads;requestCount=$state.requestCount;serverPid=$ready.pid;serverExitCode=$(if($null -ne $process -and $process.HasExited){$process.ExitCode}else{$null});forcedTermination=$forced;remainingOwnedProcesses=$(if($null -ne $process -and -not $process.HasExited){1}else{0});nativeUiStarted=$false;dotnetInvoked=$false}|ConvertTo-Json -Compress
if(-not $ok -or $forced){exit 1}
'''
        with tempfile.TemporaryDirectory(prefix="ai-powershell-infra-") as directory:
            working = Path(directory)
            path = working / "helpers.ps1"
            path.write_text(script, encoding="utf-8-sig")
            (working / "capture_stdin.py").write_text(
                "import json, sys\n"
                "raw = sys.stdin.buffer.readline()\n"
                "print(json.dumps({\"firstHex\": raw[:4].hex(), \"byteLength\": len(raw), \"lastByteHex\": raw[-1:].hex(), \"lineFeeds\": raw.count(b'\\n')}))\n",
                encoding="utf-8")
            command = [str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path),
                "-Scripts", str(ROOT), "-Python", sys._base_executable, "-Working", str(working)]
            completed = subprocess.run(command, capture_output=True, timeout=75)
            if EVIDENCE is not None:
                (EVIDENCE / "powershell-helpers.stdout.json").write_bytes(completed.stdout)
                (EVIDENCE / "powershell-helpers.stderr.log").write_bytes(completed.stderr)
                for filename in ("server.json", "ready.json"):
                    if (working / filename).exists():
                        (EVIDENCE / ("powershell-" + filename)).write_bytes((working / filename).read_bytes())
                if completed.stdout:
                    try:
                        result = json.loads(completed.stdout)
                        (EVIDENCE / "powershell-raw-control.json").write_text(json.dumps({
                            key: result.get(key) for key in ("rawControlFirstHex", "rawControlByteLength",
                                "rawControlLastByteHex", "rawControlLineFeeds", "consoleInputEncodingRestored")}, indent=2) + "\n", encoding="utf-8")
                    except (json.JSONDecodeError, TypeError):
                        pass
            self.assertEqual(0, completed.returncode, completed.stdout.decode("utf-8", errors="replace") + completed.stderr.decode("utf-8", errors="replace"))
            self.assertEqual(b"", completed.stderr)
            result = json.loads(completed.stdout)
            self.assertTrue(result["ok"])
            self.assertFalse(result["nativeUiStarted"])
            self.assertFalse(result["dotnetInvoked"])
            self.assertFalse(result["forcedTermination"])
            self.assertFalse(result["captureForcedTermination"])
            self.assertEqual(0, result["captureServerExitCode"])
            self.assertEqual(0, result["remainingCaptureProcesses"])
            self.assertEqual("7b22636f", result["rawControlFirstHex"])
            self.assertEqual(36, result["rawControlByteLength"])
            self.assertEqual("0a", result["rawControlLastByteHex"])
            self.assertEqual(1, result["rawControlLineFeeds"])
            self.assertTrue(result["consoleInputEncodingRestored"])
            self.assertEqual(40, result["configurationCount"])
            self.assertEqual(41, result["controlCount"])
            self.assertEqual(0, result["controlErrorCount"])
            self.assertEqual(0, result["remainingOwnedProcesses"])


class PowerShellParameterWriteTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell parameter-write AST boundary")
    def test_harness_typed_parameters_are_not_reused_as_body_variables(self):
        # Parse every function, including both parameter declaration forms. No
        # dot-sourcing, UIA assembly loading, or application startup is involved.
        script = r'''
param([string]$Scripts)
$ErrorActionPreference='Stop'
function Get-AssignmentVariables($expression) {
    if($expression -is [Management.Automation.Language.VariableExpressionAst]) { $expression }
    elseif($expression -is [Management.Automation.Language.ConvertExpressionAst]) { Get-AssignmentVariables $expression.Child }
    elseif($expression -is [Management.Automation.Language.ArrayLiteralAst]) {
        foreach($item in $expression.Elements) { Get-AssignmentVariables $item }
    }
    # A property/index assignment does not rebind its receiver or index variables.
}
function Get-TypedParameterWrites($ast) {
    $parameters=New-Object Collections.ArrayList
    $writes=New-Object Collections.ArrayList
    $functions=@($ast.FindAll({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst]},$true))
    foreach($functionAst in $functions) {
        $typed=@{}  # PowerShell keys are case-insensitive, just like variable names.
        foreach($parameterAst in @($functionAst.Parameters)+@($functionAst.Body.ParamBlock.Parameters)) {
            if($null -eq $parameterAst){continue}
            $constraints=@($parameterAst.Attributes|Where-Object {$_ -is [Management.Automation.Language.TypeConstraintAst]})
            if($constraints.Count -eq 0){continue}
            $parameterName=$parameterAst.Name.VariablePath.UserPath
            $typed[$parameterName]=$parameterAst
            [void]$parameters.Add([ordered]@{function=$functionAst.Name;name=$parameterName;type=$parameterAst.StaticType.FullName;line=$parameterAst.Extent.StartLineNumber})
        }
        $writeNodes=@($functionAst.Body.FindAll({param($node)
            $node -is [Management.Automation.Language.AssignmentStatementAst] -or
            $node -is [Management.Automation.Language.ForEachStatementAst] -or
            ($node -is [Management.Automation.Language.UnaryExpressionAst] -and $node.TokenKind -in @('PlusPlus','MinusMinus','PostfixPlusPlus','PostfixMinusMinus'))
        },$true))
        foreach($writeAst in $writeNodes) {
            $owner=$writeAst.Parent
            while($owner -and $owner -isnot [Management.Automation.Language.FunctionDefinitionAst]){$owner=$owner.Parent}
            if(-not [object]::ReferenceEquals($owner,$functionAst)){continue}
            $left=if($writeAst -is [Management.Automation.Language.AssignmentStatementAst]){$writeAst.Left}elseif($writeAst -is [Management.Automation.Language.ForEachStatementAst]){$writeAst.Variable}else{$writeAst.Child}
            foreach($variableAst in @(Get-AssignmentVariables $left)) {
                $variableName=$variableAst.VariablePath.UserPath
                if($variableName -match '^(local|private):(.+)$'){$variableName=$Matches[2]}
                elseif($variableName.Contains(':')){continue}  # Not this function's local parameter.
                if(-not $typed.ContainsKey($variableName)){continue}
                $shadowed=$false;$ancestor=$writeAst.Parent
                while($ancestor -and -not [object]::ReferenceEquals($ancestor,$functionAst.Body)) {
                    if($ancestor -is [Management.Automation.Language.ScriptBlockAst] -and
                        @($ancestor.ParamBlock.Parameters|Where-Object {$_.Name.VariablePath.UserPath -ieq $variableName}).Count -gt 0){$shadowed=$true;break}
                    $ancestor=$ancestor.Parent
                }
                if($shadowed){continue}
                [void]$writes.Add([ordered]@{function=$functionAst.Name;parameter=$typed[$variableName].Name.Extent.Text;
                    variable=$variableAst.Extent.Text;line=$variableAst.Extent.StartLineNumber;kind=$writeAst.GetType().Name;statement=$writeAst.Extent.Text})
            }
        }
    }
    return [pscustomobject]@{functionCount=$functions.Count;parameters=@($parameters);writes=@($writes)}
}
$files=@(foreach($file in @('Test-NativeAiAssistant.ps1','NativeUiTest.Common.ps1')) {
    $tokens=$null;$errors=$null
    $ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $Scripts $file),[ref]$tokens,[ref]$errors)
    if($errors.Count -ne 0){throw ('PowerShell syntax failure: '+$file)}
    [pscustomobject]@{file=$file;scan=(Get-TypedParameterWrites $ast)}
})
# Negative and positive controls exercise the checker, not merely today's files.
$fixtures=@(
    @{name='header-foreach';expected=1;source='function F([DateTime]$Target){foreach($target in @([pscustomobject]@{kind="Button"})) {}}'},
    @{name='paramblock-foreach';expected=1;source='function F {param([DateTime]$Target) foreach($tArGeT in @()) {}}'},
    @{name='exact-spelling';expected=1;source='function F([string]$Text){$Text="new"}'},
    @{name='compound';expected=1;source='function F([string]$Text){$text+="new"}'},
    @{name='prefix-increment';expected=1;source='function F([int]$Index){++$index}'},
    @{name='postfix-decrement';expected=1;source='function F([int]$Index){$index--}'},
    @{name='cast-assignment';expected=1;source='function F([int]$Index){[int]$index=0}'},
    @{name='destructuring';expected=2;source='function F([string]$Format,[string]$Text){$format,$text="a","b"}'},
    @{name='for-writes';expected=2;source='function F([int]$Index){for($index=0;$index -lt 1;$index++){}}'},
    @{name='local-qualified';expected=1;source='function F([string]$Text){$local:text="new"}'},
    @{name='private-qualified';expected=1;source='function F([string]$Text){$private:text="new"}'},
    @{name='member-index-read';expected=0;source='function F([hashtable]$Target){$Target.Value="new";$Target["key"]=1;$items[$Target.Value]=2;$copy=$Target}'},
    @{name='nested-function';expected=0;source='function F([string]$Text){function G {$text="child"}}'},
    @{name='nested-typed-function';expected=1;source='function F([string]$Text){function G([string]$Text){$text="child"}}'},
    @{name='scriptblock-parameter';expected=0;source='function F([string]$Text){& {param($Text) $text="child"}}'},
    @{name='other-scopes';expected=0;source='function F([string]$Text){$script:text="outer";$global:text="outer";$env:text="environment"}'},
    @{name='distinct-locals';expected=0;source='function F([DateTime]$Target){$targetDate=$Target.Date;foreach($valueTarget in @()){$format="yyyy-MM-dd";$text=$Target.ToString($format)}}'},
    @{name='string-not-code';expected=0;source='function F([string]$Text){$other=''$text="not code"''}'}
)
$cases=@(foreach($fixture in $fixtures) {
    $tokens=$null;$errors=$null
    $ast=[Management.Automation.Language.Parser]::ParseInput($fixture.source,[ref]$tokens,[ref]$errors)
    if($errors.Count -ne 0){throw ('Invalid checker fixture: '+$fixture.name)}
    $scan=Get-TypedParameterWrites $ast
    [pscustomobject]@{name=$fixture.name;expected=$fixture.expected;writes=@($scan.writes)}
})
[ordered]@{version=$PSVersionTable.PSVersion.ToString();files=$files;cases=$cases;nativeUiStarted=$false}|ConvertTo-Json -Depth 12 -Compress
'''
        with tempfile.TemporaryDirectory(prefix="ai-parameter-writes-") as directory:
            path = Path(directory) / "parameter-writes.ps1"
            path.write_text(script, encoding="utf-8-sig")
            command = [str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path), "-Scripts", str(ROOT)]
            completed = subprocess.run(command, capture_output=True, timeout=30)
            if EVIDENCE is not None:
                (EVIDENCE / "powershell-parameter-writes.stdout.json").write_bytes(completed.stdout)
                (EVIDENCE / "powershell-parameter-writes.stderr.log").write_bytes(completed.stderr)
            self.assertEqual(0, completed.returncode, completed.stdout.decode("utf-8", errors="replace") + completed.stderr.decode("utf-8", errors="replace"))
            self.assertEqual(b"", completed.stderr)
            result = json.loads(completed.stdout)
        self.assertTrue(result["version"].startswith("5.1."))
        self.assertFalse(result["nativeUiStarted"])
        self.assertEqual(18, len(result["cases"]))
        for case in result["cases"]:
            with self.subTest(case=case["name"]):
                self.assertEqual(case["expected"], len(case["writes"]))
        header = next(case for case in result["cases"] if case["name"] == "header-foreach")["writes"][0]
        self.assertEqual(("$Target", "$target", "ForEachStatementAst"),
            (header["parameter"], header["variable"], header["kind"]))
        self.assertEqual({"Test-NativeAiAssistant.ps1", "NativeUiTest.Common.ps1"}, {file["file"] for file in result["files"]})
        observed = []
        for file in result["files"]:
            self.assertGreater(file["scan"]["functionCount"], 0)
            self.assertGreater(len(file["scan"]["parameters"]), 0)
            for write in file["scan"]["writes"]:
                observed.append((file["file"], write["function"], write["parameter"], write["variable"], write["kind"], write["statement"]))
        # The only intentional rebindings are these exact, same-spelling default
        # initializers. Do not broadly exempt a name, function, or assignment kind.
        self.assertEqual([
            ("Test-NativeAiAssistant.ps1", "Picker-Path", "$SubmissionDeadline", "$SubmissionDeadline", "AssignmentStatementAst",
             "$SubmissionDeadline=[DateTime]::UtcNow.AddSeconds(20)"),
            ("NativeUiTest.Common.ps1", "New-NativeUiSession", "$TestDirectory", "$TestDirectory", "AssignmentStatementAst",
             "$TestDirectory = Join-Path $temp ('wechat-native-ui-' + [Guid]::NewGuid().ToString('N'))"),
        ], observed, "Typed parameters must not be reused as case-insensitive local/loop variables")

    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell real date-helper parameter binding")
    def test_ast_imported_date_setter_preserves_typed_target_with_nonempty_value_targets(self):
        # Import the entire production function, including [DateTime]$Target.
        # Stub only its dependencies: copying its body into an untyped wrapper or
        # returning no ValuePattern candidates would hide the original collision.
        script = r'''
param([string]$Scripts)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object Text.UTF8Encoding($false)
$tokens=$null;$errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $Scripts 'Test-NativeAiAssistant.ps1'),[ref]$tokens,[ref]$errors)
if($errors.Count -ne 0){throw 'PowerShell syntax failure'}
$functions=@($ast.FindAll({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -ceq 'Try-SetDateProgrammatically'},$true))
if($functions.Count -ne 1){throw 'Expected one real date-setter AST'}
Invoke-Expression $functions[0].Extent.Text
function ById($parent,[string]$id){return [pscustomobject]@{id=$id}}
function Get-DatePickerValueTargets($picker) {
    if($script:mode -eq 'unsupported'){return @()}
    $pattern=[pscustomobject]@{values=(New-Object Collections.ArrayList);mode=$script:mode}
    $script:pattern=$pattern
    $pattern|Add-Member ScriptMethod SetValue {
        param([string]$value)
        [void]$this.values.Add($value)
        if($this.mode -eq 'rejected' -or ($this.mode -eq 'format-fallback' -and $value -cne '11/21/2026')){throw 'Synthetic format rejection'}
    }
    return [pscustomobject]@{element=$picker;pattern=$pattern;kind='ControlType.Button';automationId='StartDate'}
}
function Assert-DatePickerReadback([string]$id,[DateTime]$Target,[int]$TimeoutSeconds) {
    if($Target -ne $script:requested -or $Target -isnot [DateTime]){throw 'Typed date argument was overwritten'}
    $script:readbacks++
    if($script:mode -eq 'readback-mismatch'){throw 'Synthetic readback mismatch'}
    return [pscustomobject]@{id=$id;date=$Target.Date;isoDate=$Target.ToString('yyyy-MM-dd')}
}
$script:requested=[DateTime]::new(2026,11,21,17,38,45)
$rows=@(foreach($case in @('success','format-fallback','unsupported','rejected','readback-mismatch')) {
    $script:mode=$case;$script:pattern=$null;$script:readbacks=0
    $outcome=Try-SetDateProgrammatically 'StartDate' $script:requested
    [ordered]@{case=$case;result=$outcome;values=@(if($null -ne $script:pattern){$script:pattern.values});readbacks=$script:readbacks}
})
[ordered]@{rows=$rows;nativeUiStarted=$false}|ConvertTo-Json -Depth 12 -Compress
'''
        with tempfile.TemporaryDirectory(prefix="ai-date-parameter-binding-") as directory:
            path = Path(directory) / "date-parameter-binding.ps1"
            path.write_text(script, encoding="utf-8-sig")
            command = [str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path), "-Scripts", str(ROOT)]
            completed = subprocess.run(command, capture_output=True, timeout=30)
            if EVIDENCE is not None:
                (EVIDENCE / "powershell-date-parameter-binding.stdout.json").write_bytes(completed.stdout)
                (EVIDENCE / "powershell-date-parameter-binding.stderr.log").write_bytes(completed.stderr)
            self.assertEqual(0, completed.returncode, completed.stdout.decode("utf-8", errors="replace") + completed.stderr.decode("utf-8", errors="replace"))
            self.assertEqual(b"", completed.stderr)
            result = json.loads(completed.stdout)
        self.assertFalse(result["nativeUiStarted"])
        rows = {row["case"]: row for row in result["rows"]}
        self.assertEqual({"success", "format-fallback", "unsupported", "rejected", "readback-mismatch"}, set(rows))
        for name, format_name, values in (("success", "yyyy/MM/dd", ["2026/11/21"]),
                ("format-fallback", "MM/dd/yyyy", ["2026/11/21", "2026-11-21", "11/21/2026"])):
            with self.subTest(case=name):
                row = rows[name]
                self.assertTrue(row["result"]["success"])
                self.assertTrue(row["result"]["accepted"])
                self.assertEqual("ValuePattern.SetValue", row["result"]["route"])
                self.assertEqual(format_name, row["result"]["format"])
                self.assertEqual(values, row["values"])
                self.assertEqual("2026-11-21", row["result"]["readback"]["isoDate"])
                self.assertEqual(("ControlType.Button", "StartDate"),
                    (row["result"]["targetKind"], row["result"]["targetAutomationId"]))
                self.assertEqual(1, row["readbacks"])
                self.assertEqual(len(values) - 1, len(row["result"]["attempts"]))
        for name, accepted, attempts, readbacks in (("unsupported", False, 0, 0), ("rejected", False, 3, 0), ("readback-mismatch", True, 3, 3)):
            with self.subTest(case=name):
                row = rows[name]
                self.assertFalse(row["result"]["success"])
                self.assertEqual(accepted, row["result"]["accepted"])
                self.assertEqual(attempts, len(row["result"]["attempts"]))
                self.assertEqual(readbacks, row["readbacks"])
                self.assertEqual("ValuePattern.SetValue.ReadbackMismatch" if accepted else "ValuePattern.UnsupportedOrRejected", row["result"]["route"])


class PowerShellSettingsRestartAstTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows UIA settings-property boundary")
    def test_ast_imported_settings_reads_reject_unknown_values(self):
        # UIA metadata only, never settings persistence or application behavior.
        script = r'''
param([string]$Scripts)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$tokens=$null;$errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $Scripts 'Test-NativeAiAssistant.ps1'),[ref]$tokens,[ref]$errors)
if($errors.Count){throw 'Harness syntax failure'}
foreach($name in @('Assert','Edit-Value','Toggle-IsOn')) {
    $matches=@($ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -ceq $name},$true))
    if($matches.Count -ne 1){throw 'Required settings read helper is not unique'}
    Invoke-Expression $matches[0].Extent.Text
}
function New-PropertyPeer($value,[string]$field,[bool]$fault=$false) {
    $current=[pscustomobject]@{};$current|Add-Member NoteProperty $field $value
    $peer=[pscustomobject]@{Pattern=[pscustomobject]@{Current=$current};Fault=$fault}
    $peer|Add-Member ScriptMethod GetCurrentPattern {param($ignored) if($this.Fault){throw 'UNLOGGABLE-SETTINGS-CANARY'};return $this.Pattern}
    return $peer
}
$cases=@(
    @{kind='edit';value='';accept=$true;label='empty-string'},
    @{kind='edit';value='UNLOGGABLE-SETTINGS-CANARY';accept=$true;label='string'},
    @{kind='edit';value=$null;accept=$false;label='null'},
    @{kind='edit';value=$false;accept=$false;label='bool'},
    @{kind='edit';value=0;accept=$false;label='int'},
    @{kind='edit';value=[System.Windows.Automation.AutomationElement]::NotSupported;accept=$false;label='unsupported'},
    @{kind='edit';value='';accept=$false;label='throw';fault=$true},
    @{kind='edit';value='';accept=$false;label='missing';missing=$true},
    @{kind='toggle';value=[System.Windows.Automation.ToggleState]::On;accept=$true;expected=$true;label='on'},
    @{kind='toggle';value=[System.Windows.Automation.ToggleState]::Off;accept=$true;expected=$false;label='off'},
    @{kind='toggle';value=[System.Windows.Automation.ToggleState]::Indeterminate;accept=$false;label='indeterminate'},
    @{kind='toggle';value=$null;accept=$false;label='null'},
    @{kind='toggle';value=0;accept=$false;label='int'},
    @{kind='toggle';value='Off';accept=$false;label='string'},
    @{kind='toggle';value=[System.Windows.Automation.AutomationElement]::NotSupported;accept=$false;label='unsupported'},
    @{kind='toggle';value=$null;accept=$false;label='throw';fault=$true},
    @{kind='toggle';value=$null;accept=$false;label='missing';missing=$true}
)
$rows=@(foreach($case in $cases) {
    $field=if($case.kind -ceq 'edit'){'Value'}else{'ToggleState'}
    $peer=if($case.missing){$null}else{New-PropertyPeer $case.value $field ([bool]$case.fault)}
    $accepted=$false;$correct=$false
    try {
        if($case.kind -ceq 'edit'){$value=Edit-Value $peer;$correct=$value -is [string] -and $value -ceq $case.value}
        else{$value=Toggle-IsOn $peer;$correct=$value -is [bool] -and $value -eq $case.expected}
        $accepted=$true
    } catch {}
    [ordered]@{kind=$case.kind;case=$case.label;passed=($accepted -eq $case.accept -and (-not $accepted -or $correct))}
})
[ordered]@{cases=$rows;nativeUiStarted=$false;productBehaviorSimulated=$false}|ConvertTo-Json -Depth 5 -Compress
'''
        with tempfile.TemporaryDirectory(prefix="ai-settings-property-ast-") as directory:
            path = Path(directory) / "settings_properties.ps1"
            path.write_text(script, encoding="utf-8-sig")
            command = [str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                       "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path), "-Scripts", str(ROOT)]
            completed = subprocess.run(command, capture_output=True, timeout=20)
        self.assertEqual(0, completed.returncode, completed.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(b"", completed.stderr)
        self.assertNotIn(b"UNLOGGABLE-SETTINGS-CANARY", completed.stdout + completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(17, len(result["cases"]))
        for case in result["cases"]:
            with self.subTest(kind=case["kind"], case=case["case"]):
                self.assertTrue(case["passed"])
        self.assertFalse(result["nativeUiStarted"])
        self.assertFalse(result["productBehaviorSimulated"])

    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell settings-restart AST boundary")
    def test_ast_settings_restart_uses_real_ui_and_graceful_held_process_lifecycle(self):
        # Structural inspection only: parse production PowerShell ASTs and check
        # the real suite's orchestration/cleanup contract. Do not dot-source the
        # harness, simulate settings/product behavior, launch WinUI, or build.
        script = r'''
param([string]$Scripts)
$ErrorActionPreference='Stop'
$tokens=$null;$errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $Scripts 'Test-NativeAiAssistant.ps1'),[ref]$tokens,[ref]$errors)
if($errors.Count){throw 'Harness syntax failure'}
$functions=@{}
foreach($f in $ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]},$true)){$functions[$f.Name]=$f}
$commonTokens=$null;$commonErrors=$null
$commonAst=[Management.Automation.Language.Parser]::ParseFile((Join-Path $Scripts 'NativeUiTest.Common.ps1'),[ref]$commonTokens,[ref]$commonErrors)
if($commonErrors.Count){throw 'Shared helper syntax failure'}
foreach($f in $commonAst.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]},$true)){if(-not $functions.ContainsKey($f.Name)){$functions[$f.Name]=$f}}
$required=@('New-SettingsRestartAppOwner','Register-SettingsRestartChildren','Save-SettingsRestartFailureDiagnostic',
    'Close-SettingsRestartApp','Start-SettingsRestartApp','Set-SettingsRestartDraft','Assert-SettingsRestartUiProfile','Invoke-SettingsRestart',
    'Assert-SyntheticSettingsStorage','Get-NativeUiOwnedExit','Complete-NativeUiSession')
$missing=@($required|Where-Object {-not $functions.ContainsKey($_)})
function Get-Calls($node) { @($node.FindAll({param($n) $n -is [Management.Automation.Language.CommandAst]},$true)|ForEach-Object {$_.GetCommandName()}) }
function Next-CallIndex([string[]]$items,[string]$name,[int]$after) {
    for($i=$after+1;$i -lt $items.Count;$i++){if($items[$i] -ceq $name){return $i}}
    return -1
}
$invoke=$functions['Invoke-SettingsRestart'];$invokeCalls=Get-Calls $invoke
$invokeCommands=@($invoke.FindAll({param($n) $n -is [Management.Automation.Language.CommandAst]},$true))
$initialOwnerCommands=@($ast.FindAll({param($n) $n -is [Management.Automation.Language.CommandAst] -and $n.GetCommandName() -ceq 'New-SettingsRestartAppOwner' -and $n.CommandElements.Count -eq 3 -and $n.CommandElements[2] -is [Management.Automation.Language.StringConstantExpressionAst]},$true))
$startedPhases=@($initialOwnerCommands|ForEach-Object {$_.CommandElements[2].Value})
$startedPhases+=@($invokeCommands|Where-Object {$_.GetCommandName() -ceq 'Start-SettingsRestartApp'}|ForEach-Object {$_.CommandElements[1].Value})
$closedPhases=@($invokeCommands|Where-Object {$_.GetCommandName() -ceq 'Close-SettingsRestartApp'}|ForEach-Object {$_.CommandElements[1].Value})
$phasePairs=$startedPhases.Count -eq 3 -and $closedPhases.Count -eq 3
if($phasePairs){for($i=0;$i -lt 3;$i++){if($startedPhases[$i] -cne $closedPhases[$i]){$phasePairs=$false}}}
$sequence=@(
    'Set-SettingsRestartDraft','Save-SettingsDialog','Assert-SyntheticSettingsStorage','Close-SettingsRestartApp','Start-SettingsRestartApp',
    'Assert-SettingsRestartUiProfile','Assert-SyntheticSettingsStorage','Set-SettingsRestartDraft','Save-SettingsDialog',
    'Assert-SyntheticSettingsStorage','Close-SettingsRestartApp','Start-SettingsRestartApp','Assert-SettingsRestartUiProfile',
    'Assert-SyntheticSettingsStorage','Close-SettingsRestartApp')
$cursor=-1;$sequencePassed=$true
foreach($name in $sequence){$cursor=Next-CallIndex $invokeCalls $name $cursor;if($cursor -lt 0){$sequencePassed=$false;break}}
$closeText=$functions['Close-SettingsRestartApp'].Extent.Text
$closeCalls=Get-Calls $functions['Close-SettingsRestartApp']
$startText=$functions['Start-SettingsRestartApp'].Extent.Text
$startCalls=Get-Calls $functions['Start-SettingsRestartApp']
$childrenText=$functions['Register-SettingsRestartChildren'].Extent.Text
$uiCalls=Get-Calls $functions['Assert-SettingsRestartUiProfile']
$uiText=$functions['Assert-SettingsRestartUiProfile'].Extent.Text
$configCalls=Get-Calls $functions['Set-SettingsRestartDraft']
$configText=$functions['Set-SettingsRestartDraft'].Extent.Text
$dialogOwnership=($invokeCalls -notcontains 'Dialog-Button') -and @($uiCalls|Where-Object {$_ -ceq 'Dialog-Button'}).Count -eq 1
$manualModels=$configText.Contains('synthetic-manual-openai-restart') -and $configText.Contains('synthetic-manual-anthropic-restart') -and
    $uiText.Contains("(`$prefix+'Model')") -and $uiText.Contains('-ceq $expectedModel') -and $uiText.Contains('manualModelsExact=$true')
$failureText=$functions['Save-SettingsRestartFailureDiagnostic'].Extent.Text
$failureCalls=Get-Calls $functions['Save-SettingsRestartFailureDiagnostic']
$cleanupText=$ast.Extent.Text
$sharedCleanupText=$functions['Complete-NativeUiSession'].Extent.Text
$dispatch=$ast.FindAll({param($n) $n -is [Management.Automation.Language.IfStatementAst] -and $n.Extent.Text.Contains('SettingsRestart') -and $n.Extent.Text.Contains('Invoke-SettingsRestart')},$true).Count -gt 0
$selector=$ast.Extent.Text.Contains("ValidateSet('Core','Edges','Selection','Guards','Settings','SettingsRestart')")
$stateString=$ast.Extent.Text.Contains("restartPersistence='unverified'") -and $ast.Extent.Text.Contains("restartPersistence='verified'") -and $ast.Extent.Text.Contains('restartPersistence -is [string]')
$realUi=$true;foreach($name in @('Open-SettingsDialog','Toggle-IsOn','Edit-Value','Assert-HeaderEditor','Dialog-Button','Requests')){if($uiCalls -notcontains $name){$realUi=$false}}
$realDraft=$true;foreach($name in @('Set-Text','Toggle-On','Toggle-Off','Select-Combo','Synthetic-Headers')){if($configCalls -notcontains $name){$realDraft=$false}}
$closeSafe=$closeText.Contains('.CloseMainWindow()') -and $closeText.Contains('.WaitForExit(15000)') -and $closeText.Contains('$workers.Count -gt 0') -and
    ($closeCalls -contains 'Get-NativeUiOwnedExit') -and ($closeCalls -contains 'Register-SettingsRestartChildren') -and
    ($closeCalls -contains 'Save-SettingsRestartFailureDiagnostic') -and $closeText -notmatch '\.Kill\(|Stop-Process|taskkill|Get-Process\s+-Name'
$startSafe=($startCalls -contains 'Start-NativeUiApp') -and ($startCalls -contains 'New-SettingsRestartAppOwner') -and
    ($startCalls -contains 'Register-SettingsRestartChildren') -and $startText.Contains('FromHandle') -and $startText.Contains('$script:window=')
$childSafe=$childrenText.Contains('Get-CimInstance Win32_Process') -and $childrenText.Contains('StartTicks') -and $childrenText.Contains('.Handle') -and
    $childrenText -notmatch 'Get-Process\s+-Name|Stop-Process|taskkill|\.Kill\('
$diagnosticSafe=$failureText.Contains('WriteAllText') -and ($failureCalls -contains 'Shot')
$cleanupSafe=$cleanupText.Contains('Complete-NativeUiSession $session $report') -and $cleanupText.Contains('$s.requestCount -eq 0') -and
    $cleanupText.Contains('Close-SettingsRestartApp $lastOwner.Record.phase') -and $sharedCleanupText.Contains('SetDataObject')
[ordered]@{missing=$missing;selector=$selector;dispatch=$dispatch;restartPersistenceIsExplicitString=$stateString
    orchestrationOrder=$sequencePassed;orchestrationCalls=$invokeCalls;startedPhases=$startedPhases;closedPhases=$closedPhases
    lifecyclePhasesMatch=$phasePairs;dialogCloseHasOneOwner=$dialogOwnership;manualModelsVerified=$manualModels
    realUi=$realUi;realDraftControls=$realDraft
    gracefulHeldHandleClose=$closeSafe;restartLaunchReacquiresUi=$startSafe;childIdentityIsHeldAndGenerationSafe=$childSafe
    failureDiagnostic=$diagnosticSafe;sharedCleanupAndZeroHttp=$cleanupSafe
    nativeUiStarted=$false;productBehaviorSimulated=$false;dotnetInvoked=$false;processesStarted=0}|ConvertTo-Json -Depth 8 -Compress
'''
        with tempfile.TemporaryDirectory(prefix="ai-settings-restart-ast-") as directory:
            path = Path(directory) / "settings_restart_ast.ps1"
            path.write_text(script, encoding="utf-8-sig")
            command = [str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path), "-Scripts", str(ROOT)]
            completed = subprocess.run(command, capture_output=True, timeout=20)
        self.assertEqual(0, completed.returncode, completed.stdout.decode("utf-8", errors="replace") + completed.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(b"", completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual([], result["missing"])
        for field in ("selector", "dispatch", "restartPersistenceIsExplicitString", "orchestrationOrder", "realUi",
                      "lifecyclePhasesMatch", "dialogCloseHasOneOwner", "manualModelsVerified",
                      "realDraftControls", "gracefulHeldHandleClose", "restartLaunchReacquiresUi",
                      "childIdentityIsHeldAndGenerationSafe", "failureDiagnostic", "sharedCleanupAndZeroHttp"):
            with self.subTest(field=field):
                self.assertTrue(result[field])
        self.assertFalse(result["nativeUiStarted"])
        self.assertFalse(result["productBehaviorSimulated"])
        self.assertFalse(result["dotnetInvoked"])
        self.assertEqual(0, result["processesStarted"])
        self.assertEqual(3, result["orchestrationCalls"].count("Close-SettingsRestartApp"))
        self.assertEqual(2, result["orchestrationCalls"].count("Start-SettingsRestartApp"))
        self.assertEqual(2, result["orchestrationCalls"].count("Assert-SettingsRestartUiProfile"))


class PowerShellClickActionTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows UIA action harness boundary")
    def test_ast_imported_click_is_bounded_unique_and_single_invoke(self):
        # Import the production harness function ASTs, not a rewritten resolver.
        # Fake peers model UIA lookup metadata/errors only, never product state,
        # authorization, HTTP, settings persistence, or application behavior.
        script = r'''
param([string]$Scripts)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$AE=[System.Windows.Automation.AutomationElement];$TS=[System.Windows.Automation.TreeScope]
$tokens=$null;$errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $Scripts 'Test-NativeAiAssistant.ps1'),[ref]$tokens,[ref]$errors)
if($errors.Count){throw 'Harness syntax failure'}
$functions=@{}
foreach($f in $ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]},$true)){$functions[$f.Name]=$f.Extent.Text}
$imported=@('Wait-Until','Assert','Invoke-Element','Set-UiIdentityFailure','Get-UiTypedProperty','New-UiButtonObservation',
    'Get-UiRequiredIdentity','Get-UiRuntimeId','Get-UiParent','Get-UiElementIdentity','Compare-UiElementIdentity',
    'Test-ClickStaleException','Get-UiCurrentProperty','Get-UiButtonObservation','Get-UiButtonState','Test-UiButtonState','Resolve-ClickTarget','Click')
foreach($name in $imported){if(-not $functions.ContainsKey($name)){throw 'Missing action helper AST'};Invoke-Expression $functions[$name]}
Add-Type -ReferencedAssemblies @($AE.Assembly.Location,[System.Windows.Automation.ElementNotAvailableException].Assembly.Location) -TypeDefinition @'
using System;
public class ClickTestProperties {
    public string AutomationId = "AiConfirmButton";
    public int ProcessId = 4321;
    public System.Windows.Automation.ControlType ControlType = System.Windows.Automation.ControlType.Button;
    public bool IsEnabled = true;
    public bool IsOffscreen = false;
    public int NameReads;
    public string Name { get { NameReads++; return "UNLOGGABLE-UIA-CANARY"; } }
}
public class ClickTestPattern {
    public int Invocations;
    public bool ThrowOnInvoke;
    public void Invoke() { Invocations++; if (ThrowOnInvoke) throw new InvalidOperationException("UNLOGGABLE-UIA-CANARY"); }
}
public class ClickTestPeer {
    public ClickTestProperties Properties = new ClickTestProperties();
    public ClickTestPattern Pattern = new ClickTestPattern();
    public object Runtime = new int[] { 42, 123, 4, 250 };
    public bool ParentWalkFault;
    public int StaleReads;
    public int PropertyReads;
    public int CurrentReads;
    public System.Windows.Automation.AutomationProperty FaultProperty;
    public string FaultMode;
    public object Parent;
    public bool RuntimeReadFault;
    public ClickTestProperties Current { get { CurrentReads++; return Properties; } }
    public object GetCurrentPropertyValue(System.Windows.Automation.AutomationProperty property, bool ignoreDefault) {
        PropertyReads++;
        if (!ignoreDefault) throw new InvalidOperationException("Defaults must be rejected");
        if (property == FaultProperty) {
            if (StaleReads > 0) { StaleReads--; throw new System.Windows.Automation.ElementNotAvailableException("UNLOGGABLE-UIA-CANARY"); }
            if (FaultMode == "unsupported") return System.Windows.Automation.AutomationElement.NotSupported;
            if (FaultMode == "null") return null;
            if (FaultMode == "invalid") return property == System.Windows.Automation.AutomationElement.AutomationIdProperty ? (object)false : (object)"UNLOGGABLE-UIA-CANARY";
            if (FaultMode == "throw") throw new InvalidOperationException("UNLOGGABLE-UIA-CANARY");
        }
        if (property == System.Windows.Automation.AutomationElement.AutomationIdProperty) return Properties.AutomationId;
        if (property == System.Windows.Automation.AutomationElement.ControlTypeProperty) return Properties.ControlType;
        if (property == System.Windows.Automation.AutomationElement.ProcessIdProperty) return Properties.ProcessId;
        if (property == System.Windows.Automation.AutomationElement.IsEnabledProperty) return Properties.IsEnabled;
        if (property == System.Windows.Automation.AutomationElement.IsOffscreenProperty) return Properties.IsOffscreen;
        throw new InvalidOperationException("Unexpected property");
    }
    public object GetRuntimeId() {
        if (RuntimeReadFault || FaultMode == "runtime-throw") throw new InvalidOperationException("UNLOGGABLE-UIA-CANARY");
        if (FaultMode == "runtime-stale") throw new System.Windows.Automation.ElementNotAvailableException("UNLOGGABLE-UIA-CANARY");
        return Runtime;
    }
    public object GetCurrentPattern(object ignored) { return Pattern; }
}
'@
function Get-UiParent($element) {
    if($element.ParentWalkFault){throw 'UNLOGGABLE-UIA-CANARY'}
    return $element.Parent
}
function Set-TestParentChain($element) {
    $cursor=$element
    for($depth=1;$depth -le 5;$depth++) {
        $parent=New-Object ClickTestPeer
        $parent.Properties.AutomationId='Parent-'+$depth
        if($depth -eq 5){$parent.Properties.ControlType=[System.Windows.Automation.ControlType]::Window}else{$parent.Properties.ControlType=[System.Windows.Automation.ControlType]::Pane}
        $parent.Properties.ProcessId=4321;$parent.Properties.IsEnabled=$true;$parent.Properties.IsOffscreen=$false
        $parent.Runtime=[int[]]@(42,123,4,(300+$depth))
        $cursor.Parent=$parent;$cursor=$parent
    }
}
$cases=@('immediate','single-candidate','null-once','persistent-null','duplicate','same-runtime-duplicate',
    'duplicate-wrong-id','duplicate-wrong-type','duplicate-wrong-process','duplicate-disabled',
    'duplicate-offscreen','duplicate-all-disabled','duplicate-no-parent','duplicate-parent-runtime','duplicate-parent-id','duplicate-parent-type',
    'duplicate-parent-process','duplicate-parent-enabled','duplicate-parent-offscreen',
    'duplicate-unreadable-property','duplicate-unreadable-parent','duplicate-stale-property',
    'duplicate-runtime-read-error','wrong-type','wrong-process','disabled','runtime-changed',
    'post-null-once','post-persistent-null','post-duplicate','post-disabled','post-wrong-type',
    'post-wrong-process','stale-read','post-stale-read','invoke-throws','show-throws',
    'missing-runtime','wrong-id','still-offscreen','query-throws','same-runtime-fresh-peer',
    'persistent-stale-property','unsupported-property','null-property','invalid-property',
    'stale-id','stale-type','stale-process','stale-offscreen',
    'ancestor-not-supported','equivalent-duplicate-fresh','show-offscreen-change','candidate-limit','null-candidate',
    'duplicate-cycle','duplicate-depth-limit','duplicate-wrong-root','single-no-parent','single-cycle',
    'post-parent-runtime','post-parent-type','post-parent-id','post-parent-id-support','post-parent-pid',
    'post-root-change','post-single-no-parent','post-single-required-unknown','duplicate-parent-id-support',
    'duplicate-parent-enabled-support','duplicate-parent-offscreen-support','duplicate-parent-walk-error',
    'duplicate-root-type','duplicate-root-runtime','wrong-root-type','single-parent-walk-error',
    'post-parent-enabled-support','post-parent-offscreen-support-change',
    'post-parent-offscreen-value-change','show-parent-offscreen-value-change')
# Matrix failures are all duplicate observations: unknown candidates may not be
# removed or retried. Every required field/sentinel/CLR boundary is exercised.
foreach($scope in @('target','parent','root')) {
    $fields=@('runtime','type','pid')
    if($scope -eq 'target'){$fields+=@('id','enabled','offscreen')}
    foreach($field in $fields) {foreach($fault in @('unsupported','null','invalid','throw','stale')){$cases+=@("matrix-$scope-$field-$fault")}}
    $cases+=@("matrix-$scope-runtime-empty")
}
foreach($field in @('id','enabled','offscreen')) {foreach($fault in @('null','invalid','throw','stale')){$cases+=@("matrix-metadata-$field-$fault")}}
$results=New-Object System.Collections.ArrayList
foreach($case in $cases) {
    $script:mode=$case;$script:queries=0;$script:shown=0;$script:postQueries=0
    $script:first=New-Object ClickTestPeer;$script:second=New-Object ClickTestPeer
    $script:second.Runtime=[int[]]@(42,123,4,251)
    Set-TestParentChain $script:first;Set-TestParentChain $script:second
    $script:fresh=New-Object ClickTestPeer;$script:fresh2=New-Object ClickTestPeer
    Set-TestParentChain $script:fresh;Set-TestParentChain $script:fresh2
    if($case -eq 'same-runtime-fresh-peer' -or $case -eq 'same-runtime-duplicate' -or $case -like 'duplicate-*' -or
        $case -like 'matrix-*' -or $case -in @('ancestor-not-supported','equivalent-duplicate-fresh','candidate-limit','null-candidate')){$script:second.Runtime=[int[]]@($script:first.Runtime)}
    if($case -eq 'ancestor-not-supported') {
        foreach($peer in @($script:first,$script:second)) {
            $peer.Parent.FaultProperty=$AE::AutomationIdProperty;$peer.Parent.FaultMode='unsupported'
            $peer.Parent.Parent.FaultProperty=$AE::IsOffscreenProperty;$peer.Parent.Parent.FaultMode='unsupported'
            $peer.Parent.Parent.Parent.FaultProperty=$AE::IsEnabledProperty;$peer.Parent.Parent.Parent.FaultMode='unsupported'
        }
    }
    if($case -eq 'show-offscreen-change'){$script:first.Properties.IsOffscreen=$true}
    if($case -eq 'show-parent-offscreen-value-change'){$script:first.Parent.Properties.IsOffscreen=$true}
    if($case -in @('duplicate-cycle','single-cycle')){$script:first.Parent.Parent=$script:first.Parent;$script:second.Parent.Parent=$script:second.Parent}
    if($case -in @('duplicate-depth-limit')) {
        foreach($peer in @($script:first,$script:second)) {
            $cursor=$peer
            for($depth=1;$depth -le 17;$depth++){$p=New-Object ClickTestPeer;$p.Runtime=[int[]]@(42,800,$depth);$p.Properties.ControlType=[System.Windows.Automation.ControlType]::Pane;$cursor.Parent=$p;$cursor=$p}
        }
    }
    if($case -eq 'single-no-parent'){$script:first.Parent=$null}
    if($case -eq 'duplicate-wrong-root'){$script:first.Parent.Parent.Parent.Parent.Parent.Runtime=[int[]]@(42,999);$script:second.Parent.Parent.Parent.Parent.Parent.Runtime=[int[]]@(42,999)}
    if($case -eq 'duplicate-root-type'){$script:second.Parent.Parent.Parent.Parent.Parent.Properties.ControlType=[System.Windows.Automation.ControlType]::Pane}
    if($case -eq 'duplicate-root-runtime'){$script:second.Parent.Parent.Parent.Parent.Parent.Runtime=[int[]]@(42,999)}
    if($case -eq 'single-parent-walk-error'){$script:first.ParentWalkFault=$true}
    foreach($entry in @(@('duplicate-parent-id-support',$AE::AutomationIdProperty),@('duplicate-parent-enabled-support',$AE::IsEnabledProperty),@('duplicate-parent-offscreen-support',$AE::IsOffscreenProperty))) {
        if($case -eq $entry[0]){$script:second.Parent.FaultProperty=$entry[1];$script:second.Parent.FaultMode='unsupported'}
    }
    if($case -eq 'wrong-type'){$script:first.Properties.ControlType=[System.Windows.Automation.ControlType]::Edit}
    if($case -eq 'wrong-process'){$script:first.Properties.ProcessId=9999}
    if($case -eq 'disabled'){$script:first.Properties.IsEnabled=$false}
    if($case -eq 'duplicate-wrong-id'){$script:second.Properties.AutomationId='OtherButton'}
    if($case -eq 'duplicate-wrong-type'){$script:second.Properties.ControlType=[System.Windows.Automation.ControlType]::Edit}
    if($case -eq 'duplicate-wrong-process'){$script:second.Properties.ProcessId=9999}
    if($case -eq 'duplicate-disabled'){$script:second.Properties.IsEnabled=$false}
    if($case -eq 'duplicate-offscreen'){$script:second.Properties.IsOffscreen=$true}
    if($case -eq 'duplicate-all-disabled'){$script:first.Properties.IsEnabled=$false;$script:second.Properties.IsEnabled=$false}
    if($case -eq 'duplicate-no-parent'){$script:first.Parent=$null;$script:second.Parent=$null}
    if($case -eq 'duplicate-parent-runtime'){$script:second.Parent.Runtime=[int[]]@(42,123,4,399)}
    if($case -eq 'duplicate-parent-id'){$script:second.Parent.Properties.AutomationId='DifferentParent'}
    if($case -eq 'duplicate-parent-type'){$script:second.Parent.Properties.ControlType=[System.Windows.Automation.ControlType]::Window}
    if($case -eq 'duplicate-parent-process'){$script:second.Parent.Properties.ProcessId=9999}
    if($case -eq 'duplicate-parent-enabled'){$script:second.Parent.Properties.IsEnabled=$false}
    if($case -eq 'duplicate-parent-offscreen'){$script:second.Parent.Properties.IsOffscreen=$true}
    if($case -eq 'duplicate-unreadable-property'){$script:second.FaultProperty=$AE::IsOffscreenProperty;$script:second.FaultMode='invalid'}
    if($case -eq 'duplicate-unreadable-parent'){$script:second.Parent.FaultProperty=$AE::ProcessIdProperty;$script:second.Parent.FaultMode='invalid'}
    if($case -eq 'duplicate-stale-property'){$script:second.FaultProperty=$AE::IsEnabledProperty;$script:second.StaleReads=1}
    if($case -eq 'duplicate-runtime-read-error'){$script:second.RuntimeReadFault=$true}
    if($case -eq 'missing-runtime'){$script:first.Runtime=[int[]]@()}
    if($case -eq 'wrong-id'){$script:first.Properties.AutomationId='aiconfirmbutton'}
    $script:first.FaultProperty=$AE::IsEnabledProperty
    if($case -eq 'stale-read'){$script:first.StaleReads=1}
    if($case -eq 'persistent-stale-property'){$script:first.StaleReads=1000}
    if($case -eq 'unsupported-property'){$script:first.FaultMode='unsupported'}
    if($case -eq 'null-property'){$script:first.FaultMode='null'}
    if($case -eq 'invalid-property'){$script:first.FaultMode='invalid'}
    $staleProperties=@{'stale-id'=$AE::AutomationIdProperty;'stale-type'=$AE::ControlTypeProperty;'stale-process'=$AE::ProcessIdProperty;'stale-offscreen'=$AE::IsOffscreenProperty}
    if($staleProperties.ContainsKey($case)){$script:first.FaultProperty=$staleProperties[$case];$script:first.StaleReads=1}
    if($case -eq 'invoke-throws'){$script:first.Pattern.ThrowOnInvoke=$true}
    $window=New-Object ClickTestPeer;$window.Runtime=[int[]]@(42,123,4,305)
    $window.Properties.ControlType=[System.Windows.Automation.ControlType]::Window
    if($case -eq 'wrong-root-type'){$window.Properties.ControlType=[System.Windows.Automation.ControlType]::Pane}
    if($case -match '^matrix-(target|parent|root|metadata)-(runtime|type|pid|id|enabled|offscreen)-(unsupported|null|invalid|throw|stale|empty)$') {
        $scope=$Matches[1];$field=$Matches[2];$fault=$Matches[3]
        $peer=if($scope -eq 'root'){$window}elseif($scope -in @('parent','metadata')){$script:second.Parent}else{$script:second}
        if($field -eq 'runtime') {
            switch($fault) {
                'unsupported' {$peer.Runtime=$AE::NotSupported}
                'null' {$peer.Runtime=$null}
                'invalid' {$peer.Runtime=[object[]]@(42,'123')}
                'empty' {$peer.Runtime=[int[]]@()}
                'throw' {$peer.RuntimeReadFault=$true}
                'stale' {$peer.FaultMode='runtime-stale'}
            }
        } else {
            $props=@{type=$AE::ControlTypeProperty;pid=$AE::ProcessIdProperty;id=$AE::AutomationIdProperty;enabled=$AE::IsEnabledProperty;offscreen=$AE::IsOffscreenProperty}
            $peer.FaultProperty=$props[$field];$peer.FaultMode=$fault
            if($fault -eq 'stale'){$peer.StaleReads=1000}
        }
    }
    if($case -eq 'duplicate-parent-walk-error'){$script:second.ParentWalkFault=$true}
    $window|Add-Member ScriptMethod FindAll {
        param($scope,$condition)
        $script:queries++
        if($scope -ne $TS::Descendants -or $condition.Property -ne $AE::AutomationIdProperty -or $condition.Value -cne 'AiConfirmButton'){throw 'Wrong query scope or exact ID condition'}
        if($script:mode -eq 'query-throws'){throw 'UNLOGGABLE-UIA-CANARY'}
        if($script:mode -eq 'persistent-null'){return $null}
        if($script:mode -eq 'null-once' -and $script:queries -eq 1){return $null}
        if($script:mode -eq 'candidate-limit'){return @(1..17|ForEach-Object {$script:first})}
        if($script:mode -eq 'null-candidate'){return @($script:first,$null)}
        if($script:mode -eq 'equivalent-duplicate-fresh') {
            if($script:shown -gt 0){return @($script:fresh,$script:fresh2)}
            return @($script:first,$script:second)
        }
        if($script:mode -eq 'duplicate' -or $script:mode -eq 'same-runtime-duplicate' -or $script:mode -like 'duplicate-*' -or $script:mode -like 'matrix-*' -or $script:mode -eq 'ancestor-not-supported'){return @($script:first,$script:second)}
        if($script:shown -gt 0) {
            $script:postQueries++
            if($script:mode -in @('runtime-changed','same-runtime-fresh-peer')){return $script:second}
            if($script:mode -eq 'post-persistent-null'){return $null}
            if($script:mode -eq 'post-null-once' -and $script:postQueries -eq 1){return $null}
            if($script:mode -eq 'post-duplicate'){return @($script:first,$script:second)}
        }
        return $script:first
    }
    function Show-Element($element) {
        $script:shown++
        if($element -ne $script:first){throw 'Show received wrong peer'}
        if($script:mode -eq 'show-throws'){throw 'UNLOGGABLE-UIA-CANARY'}
        if($script:mode -eq 'post-disabled'){$element.Properties.IsEnabled=$false}
        if($script:mode -eq 'post-wrong-type'){$element.Properties.ControlType=[System.Windows.Automation.ControlType]::Edit}
        if($script:mode -eq 'post-wrong-process'){$element.Properties.ProcessId=9999}
        if($script:mode -eq 'post-stale-read'){$element.StaleReads=1}
        if($script:mode -eq 'still-offscreen'){$element.Properties.IsOffscreen=$true}
        switch($script:mode) {
            'show-offscreen-change' {$element.Properties.IsOffscreen=$false;$element.Parent.Properties.IsOffscreen=$false}
            'post-parent-runtime' {$element.Parent.Runtime=[int[]]@(42,999)}
            'post-parent-type' {$element.Parent.Properties.ControlType=[System.Windows.Automation.ControlType]::Window}
            'post-parent-id' {$element.Parent.Properties.AutomationId='DifferentParent'}
            'post-parent-id-support' {$element.Parent.FaultProperty=$AE::AutomationIdProperty;$element.Parent.FaultMode='unsupported'}
            'post-parent-pid' {$element.Parent.Properties.ProcessId=9999}
            'post-parent-enabled-support' {$element.Parent.FaultProperty=$AE::IsEnabledProperty;$element.Parent.FaultMode='unsupported'}
            'post-parent-offscreen-support-change' {$element.Parent.FaultProperty=$AE::IsOffscreenProperty;$element.Parent.FaultMode='unsupported'}
            'post-parent-offscreen-value-change' {$element.Parent.Properties.IsOffscreen=$true}
            'show-parent-offscreen-value-change' {$element.Parent.Properties.IsOffscreen=$false}
            'post-root-change' {$window.Runtime=[int[]]@(42,999);$element.Parent.Parent.Parent.Parent.Parent.Runtime=[int[]]@(42,999)}
            'post-single-no-parent' {$element.Parent=$null}
            'post-single-required-unknown' {$element.Parent.FaultProperty=$AE::ControlTypeProperty;$element.Parent.FaultMode='unsupported'}
        }
    }
    $session=[pscustomobject]@{App=[pscustomobject]@{Id=4321}}
    $report=[pscustomobject]@{clickActionEvidence=(New-Object System.Collections.ArrayList)}
    $watch=[Diagnostics.Stopwatch]::StartNew();$failure=$null
    try{Click 'AiConfirmButton'}catch{$failure=$_.Exception.Message}
    $watch.Stop()
    [void]$results.Add([ordered]@{case=$case;queries=$script:queries;showCount=$script:shown;
        invokeCount=($script:first.Pattern.Invocations+$script:second.Pattern.Invocations+$script:fresh.Pattern.Invocations+$script:fresh2.Pattern.Invocations);
        firstInvokes=$script:first.Pattern.Invocations;secondInvokes=$script:second.Pattern.Invocations;freshInvokes=($script:fresh.Pattern.Invocations+$script:fresh2.Pattern.Invocations);
        nameReads=($script:first.Properties.NameReads+$script:second.Properties.NameReads+$script:fresh.Properties.NameReads+$script:fresh2.Properties.NameReads);
        propertyReads=($script:first.PropertyReads+$script:second.PropertyReads);
        currentReads=($script:first.CurrentReads+$script:second.CurrentReads+$script:fresh.CurrentReads+$script:fresh2.CurrentReads);
        elapsedMilliseconds=$watch.ElapsedMilliseconds;error=$failure;evidence=@($report.clickActionEvidence)})
}
[ordered]@{importedFunctions=$imported;cases=$results.ToArray();
    nativeUiStarted=$false;productBehaviorSimulated=$false;dotnetInvoked=$false}|ConvertTo-Json -Depth 20 -Compress
'''
        with tempfile.TemporaryDirectory(prefix="ai-click-ast-") as directory:
            path = Path(directory) / "click_helpers.ps1"
            path.write_text(script, encoding="utf-8-sig")
            command = [str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path), "-Scripts", str(ROOT)]
            completed = subprocess.run(command, capture_output=True, timeout=75)
            if EVIDENCE is not None:
                (EVIDENCE / "click-ast.stdout.json").write_bytes(completed.stdout)
                (EVIDENCE / "click-ast.stderr.log").write_bytes(completed.stderr)
            self.assertEqual(0, completed.returncode, completed.stdout.decode("utf-8", errors="replace") + completed.stderr.decode("utf-8", errors="replace"))
            self.assertEqual(b"", completed.stderr)
            self.assertNotIn(b"UNLOGGABLE-UIA-CANARY", completed.stdout)
            result = json.loads(completed.stdout)
        self.assertFalse(result["nativeUiStarted"])
        self.assertFalse(result["productBehaviorSimulated"])
        self.assertFalse(result["dotnetInvoked"])
        success = {"immediate", "single-candidate", "same-runtime-duplicate", "null-once", "post-null-once",
                   "stale-read", "post-stale-read", "same-runtime-fresh-peer", "stale-id", "stale-type",
                   "stale-process", "stale-offscreen", "ancestor-not-supported", "equivalent-duplicate-fresh", "show-offscreen-change"}
        timeout = {"persistent-null", "post-persistent-null", "persistent-stale-property"}
        self.assertEqual(155, len(result["cases"]))
        for row in result["cases"]:
            case = row["case"]
            with self.subTest(case=case):
                self.assertEqual(0, row["nameReads"])
                # Current remains confined to the unchanged Invoke-Element.
                self.assertEqual(2 if case in success or case == "invoke-throws" else 0, row["currentReads"])
                self.assertLess(row["elapsedMilliseconds"], 4500)
                evidence = row["evidence"][0]
                initial = evidence["initial"]
                if case in success:
                    self.assertIsNone(row["error"])
                    self.assertEqual((1, 1), (row["showCount"], row["invokeCount"]))
                    extra_query = case in {"null-once", "post-null-once", "stale-read", "post-stale-read", "stale-id", "stale-type", "stale-process", "stale-offscreen"}
                    self.assertEqual(3 if extra_query else 2, row["queries"])
                    self.assertTrue(evidence["sameRuntimeId"])
                    self.assertTrue(evidence["sameRootedIdentity"])
                    self.assertTrue(evidence["invoked"])
                    for stage in ("initial", "afterShow"):
                        state = evidence[stage]
                        self.assertEqual(1, state["identityClassCount"])
                        self.assertEqual(1, state["distinctRuntimeIdCount"])
                        self.assertEqual("current-main-window", state["rootProof"]["source"])
                        self.assertTrue(state["candidate"]["rootReached"])
                        for identity in state["candidateIdentities"]:
                            self.assertTrue(identity["rootReached"])
                            self.assertTrue(identity["parentChainComplete"])
                            self.assertEqual(5, len(identity["parentChain"]))
                            self.assertEqual(state["rootProof"]["required"]["runtimeId"], identity["parentChain"][-1]["runtimeId"])
                    if case == "same-runtime-fresh-peer":
                        self.assertEqual((0, 1), (row["firstInvokes"], row["secondInvokes"]))
                    if case == "equivalent-duplicate-fresh":
                        self.assertEqual((0, 0, 1), (row["firstInvokes"], row["secondInvokes"], row["freshInvokes"]))
                        self.assertEqual(2, initial["rawCandidateCount"])
                        self.assertEqual(2, evidence["afterShow"]["rawCandidateCount"])
                    if case == "ancestor-not-supported":
                        self.assertEqual(2, initial["rawCandidateCount"])
                        for identity in initial["candidateIdentities"]:
                            for depth, field in ((0, "automationId"), (1, "isOffscreen"), (2, "isEnabled")):
                                metadata = identity["parentChain"][depth]["metadata"][field]
                                self.assertEqual({"supported": False, "status": "not-supported", "value": None}, metadata)
                    if case == "show-offscreen-change":
                        self.assertTrue(initial["candidate"]["isOffscreen"])
                        self.assertFalse(evidence["afterShow"]["candidate"]["isOffscreen"])
                else:
                    self.assertIsNotNone(row["error"])
                    self.assertEqual(1 if case == "invoke-throws" else 0, row["invokeCount"])
                    self.assertFalse(evidence["invoked"])
                    if case in timeout:
                        self.assertGreaterEqual(row["elapsedMilliseconds"], 1800)
                        self.assertGreaterEqual(row["queries"], 2)
                        self.assertEqual(1 if case.startswith("post") else 0, row["showCount"])
                    elif case.startswith("post-") or case in {"runtime-changed", "still-offscreen", "invoke-throws", "show-throws", "show-parent-offscreen-value-change"}:
                        self.assertEqual(1, row["showCount"])
                        self.assertEqual(1 if case == "show-throws" else 2, row["queries"])
                        if case in {"post-parent-runtime", "post-parent-type", "post-parent-id", "post-parent-id-support", "post-root-change", "post-parent-enabled-support", "post-parent-offscreen-support-change", "post-parent-offscreen-value-change", "show-parent-offscreen-value-change"}:
                            self.assertTrue(evidence["sameRuntimeId"])
                            self.assertFalse(evidence["sameRootedIdentity"])
                            self.assertEqual("identity-changed", evidence["outcome"])
                        if case.startswith("post-single-"):
                            self.assertEqual(1, evidence["afterShow"]["rawCandidateCount"])
                            self.assertFalse(evidence["afterShow"]["identityValid"])
                    else:
                        self.assertEqual((0, 1), (row["showCount"], row["queries"]))
                        self.assertLess(row["elapsedMilliseconds"], 1500)
                    if case.startswith("matrix-"):
                        self.assertEqual(2, initial["rawCandidateCount"])
                        self.assertFalse(initial["identityValid"])
                        self.assertIsNone(initial["identityClassCount"])
                        self.assertFalse(initial["distinctRuntimeIdsComplete"])
                        scope, field, fault = case.split("-")[1:]
                        expected_stage = {"target": "target-required", "parent": "ancestor-required", "root": "root-required", "metadata": "ancestor-metadata"}[scope]
                        self.assertEqual(expected_stage, initial["failure"]["stage"])
                        category = "wrong-type" if fault == "invalid" else "not-supported" if fault == "unsupported" else fault
                        self.assertEqual(category, initial["failure"]["category"])
                    if case in {"duplicate-parent-id", "duplicate-parent-offscreen", "duplicate-parent-id-support", "duplicate-parent-enabled-support", "duplicate-parent-offscreen-support"}:
                        self.assertEqual(2, initial["identityClassCount"])
                        self.assertEqual("parent-metadata-mismatch", initial["identityEquivalenceOutcome"])
                    if case in {"duplicate-no-parent", "duplicate-wrong-root", "single-no-parent"}:
                        self.assertEqual("null-before-root", initial["failure"]["category"])
                    if case in {"duplicate-cycle", "single-cycle"}:
                        self.assertEqual("cycle", initial["failure"]["category"])
                    if case == "duplicate-depth-limit":
                        self.assertEqual("depth-limit", initial["failure"]["category"])
                    if case == "duplicate-parent-walk-error":
                        self.assertEqual("parent-walk-required", initial["failure"]["stage"])
                    if case == "duplicate-all-disabled":
                        self.assertTrue(initial["identityEquivalent"])
                        self.assertEqual("disabled", initial["outcome"])
                    if case == "candidate-limit":
                        self.assertEqual(17, initial["rawCandidateCount"])
                        self.assertEqual("candidate-limit", initial["identityEquivalenceOutcome"])


class PowerShellPickerReadinessTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows UIA picker metadata/AST boundary")
    def test_ast_imported_picker_readiness_wait_is_typed_continuous_and_bounded(self):
        # Import the actual helpers only. Fake UIA metadata peers never launch a
        # picker/app, set a filename, invoke a provider/worker, or model product state.
        # The self-contained PS fixture retains every old scenario label and all
        # metadata diagnostic cases, while mapping retired poll/readback semantics
        # to the modern once-only native-host/dual-focus/keyboard contract.
        script = (ROOT / "Test-NativeAiPickerHarness.ps1").read_text(encoding="utf-8-sig")
        with tempfile.TemporaryDirectory(prefix="ai-picker-readiness-ast-") as directory:
            path = Path(directory) / "picker_readiness.ps1"
            path.write_text(script, encoding="utf-8-sig")
            command = [str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                       "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path), "-Scripts", str(ROOT), "-Scratch", str(Path(directory) / "scratch")]
            # Exercise a child without the parent shell's module discovery paths.
            completed = subprocess.run(command, capture_output=True, timeout=90,
                                       env={**os.environ, "PSModulePath": ""})
            if EVIDENCE is not None:
                (EVIDENCE / "picker-readiness-ast.stdout.json").write_bytes(completed.stdout)
                (EVIDENCE / "picker-readiness-ast.stderr.log").write_bytes(completed.stderr)
            self.assertEqual(0, completed.returncode, completed.stdout.decode("utf-8", errors="replace") + completed.stderr.decode("utf-8", errors="replace"))
            self.assertEqual(b"", completed.stderr)
            result = json.loads(completed.stdout)
        # Old exactReadbacks=2 becomes an affirmative zero-readback invariant.
        self.assertEqual(0, result["exactReadbacks"])
        self.assertTrue(result["visibilityDeparture"])
        self.assertTrue(result["sourceFunctionDefinitionsLoadedOnly"])
        self.assertEqual(0, result["actualUser32Calls"])
        self.assertEqual(0, result["applicationLaunches"])
        self.assertEqual(0, result["networkCalls"])
        self.assertGreater(result["total"], 180)
        self.assertEqual(0, result["failed"], [c for c in result["checks"] if not c["passed"]])
        self.assertTrue(result["passed"])
        for field in ("totalCurrentReads", "totalNameReads", "totalValueReads", "totalActionCalls", "unexpectedPropertyReads"):
            self.assertEqual(0, result[field], field)
        for canary in ("SENSITIVE-NAME-CANARY", "SENSITIVE-VALUE-CANARY", "SENSITIVE-DIAGNOSTIC-EXCEPTION-CANARY", "SENSITIVE-NONCANDIDATE-"):
            self.assertNotIn(canary, completed.stdout.decode("utf-8", errors="replace"))
        checks = {c["name"]: c for c in result["checks"]}
        for negative in ("negative-mutant-Value-readback-is-rejected", "negative-mutant-fixed-1001-and-Edit-only-is-rejected"):
            self.assertTrue(checks[negative]["passed"])
        self.assertGreater(len(result["legacyCases"]), 80)
        self.assertEqual(len(result["legacyCases"]), len({r["case"] for r in result["legacyCases"]}))
        for row in result["legacyCases"]:
            case = row["case"]
            with self.subTest(legacyCase=case):
                ready = case in {"immediate", "many-edits-last-match", "disabled-then-ready"} or case.startswith(("field-enabled-", "field-offscreen-", "other-id-"))
                self.assertEqual(ready, row["returned"])
                self.assertEqual(ready, row["error"] is None)
                self.assertLessEqual(row["queries"], 1, "one complete snapshot; no readiness retry tier")
                evidence = row["entry"]["filenameReadiness"]
                self.assertEqual("ready" if ready else "rejected", evidence["outcome"])
                if ready:
                    self.assertEqual(1, evidence["editClassCandidateCount"])
                    self.assertTrue(evidence["ancestry"]["uiaRootReached"])
                    self.assertTrue(evidence["ancestry"]["nativeRootReached"])
        diagnosticRows = {row["case"]: row for row in result["diagnosticCases"]}
        aggregate = diagnosticRows["aggregate"]["summary"]
        self.assertEqual("complete", aggregate["outcome"])
        self.assertEqual((6, 6, False), (aggregate["queryTotal"], aggregate["scannedCount"], aggregate["truncated"]))
        self.assertEqual({"ControlType.Edit": 3, "ControlType.ComboBox": 1, "ControlType.Custom": 1, "ControlType.DataItem": 1}, aggregate["controlTypeCounts"])
        self.assertEqual(1, diagnosticRows["aggregate"]["nonCandidatePropertyReads"])
        self.assertEqual(3, aggregate["candidateTypes"]["ControlType.Edit"]["elementCount"])
        self.assertEqual(2, aggregate["candidateTypes"]["ControlType.Edit"]["distinctPairs"][1]["count"])
        self.assertEqual(1, aggregate["candidateTypes"]["ControlType.ComboBox"]["elementCount"])
        self.assertEqual(1, aggregate["candidateTypes"]["ControlType.Custom"]["elementCount"])
        self.assertEqual(5, len(aggregate["candidateRecords"]))
        self.assertNotIn("title", aggregate["before"]["pickerIdentity"])
        self.assertEqual(aggregate["before"]["rootIdentity"], aggregate["after"]["rootIdentity"])
        unknown = diagnosticRows["unknown-errors"]["summary"]
        self.assertEqual("read-errors", unknown["outcome"])
        self.assertEqual(1, unknown["controlTypeReadFailures"])
        self.assertFalse(unknown["controlTypeDistributionComplete"])
        unknownRecords = unknown["candidateTypes"]["ControlType.Edit"]["records"]
        self.assertEqual(["null", "throw"], [unknownRecords[0]["automationId"]["status"], unknownRecords[1]["className"]["status"]])
        limits = diagnosticRows["limits"]["summary"]
        self.assertEqual((300, 256, True), (limits["queryTotal"], limits["scannedCount"], limits["truncated"]))
        self.assertEqual(256, limits["candidateTypes"]["ControlType.Edit"]["elementCount"])
        self.assertEqual(96, len(limits["candidateRecords"]))
        self.assertTrue(limits["candidateRecordsTruncated"])
        limitType = limits["candidateTypes"]["ControlType.Edit"]
        self.assertEqual(24, len(limitType["distinctPairs"]))
        self.assertTrue(limitType["distinctPairSummaryTruncated"])
        self.assertEqual(1, limitType["oversizedPairCount"])
        self.assertTrue(limits["candidateRecords"][0]["automationId"]["valueTruncated"])
        self.assertEqual(110, limits["candidateRecords"][0]["className"]["valueLength"])
        self.assertEqual(96, len(limits["candidateRecords"][0]["className"]["value"]))
        self.assertEqual("truncated", limits["outcome"])
        self.assertTrue(limitType["elementCountIsPartial"])
        self.assertFalse(limitType["distinctPairSummaryComplete"])
        self.assertEqual(6, diagnosticRows["limits"]["scannedPeerPropertyReads"])
        self.assertEqual(0, diagnosticRows["limits"]["afterCapPropertyReads"])
        for propertyName in ("type", "id", "class"):
            for fault in ("null", "not-supported", "wrong-type", "stale", "throw"):
                with self.subTest(diagnosticProperty=propertyName, fault=fault):
                    row = diagnosticRows[f"typed-{propertyName}-{fault}"]
                    summary = row["summary"]
                    self.assertEqual("read-errors", summary["outcome"])
                    self.assertEqual(1 if propertyName == "type" else 3, row["peerPropertyReads"])
                    if propertyName == "type":
                        self.assertEqual(1, summary["controlTypeReadFailures"])
                        self.assertEqual([], summary["candidateRecords"])
                        self.assertEqual(fault, summary["unclassifiedControlTypeReadErrors"][0]["controlType"]["status"])
                    else:
                        bucket = summary["candidateTypes"]["ControlType.Edit"]
                        self.assertEqual(1, bucket["metadataReadFailures"])
                        self.assertFalse(bucket["distinctPairSummaryComplete"])
                        metadata = bucket["records"][0]["automationId" if propertyName == "id" else "className"]
                        self.assertEqual(fault, metadata["status"])
                        self.assertIsNone(metadata["value"])
        cappedErrors = diagnosticRows["type-error-record-cap"]["summary"]
        self.assertEqual(40, cappedErrors["controlTypeReadFailures"])
        self.assertEqual(32, len(cappedErrors["unclassifiedControlTypeReadErrors"]))
        self.assertTrue(cappedErrors["unclassifiedControlTypeReadErrorsTruncated"])
        self.assertEqual("null-element", diagnosticRows["null-peer"]["summary"]["unclassifiedControlTypeReadErrors"][0]["controlType"]["status"])
        self.assertEqual(0, diagnosticRows["empty"]["summary"]["queryTotal"])
        self.assertEqual("complete", diagnosticRows["empty"]["summary"]["outcome"])
        self.assertTrue(diagnosticRows["root-replaced"]["rejected"])
        self.assertIn("root identity changed", diagnosticRows["root-replaced"]["error"])
        for phase in ("before", "after"):
            for propertyName in ("hwnd", "pid", "runtime", "type", "owner"):
                with self.subTest(rootPhase=phase, rootProperty=propertyName):
                    row = diagnosticRows[f"root-{phase}-{propertyName}"]
                    self.assertTrue(row["rejected"])
                    self.assertEqual(0 if phase == "before" else 1, row["diagnosticQueries"])


class PowerShellPickerForegroundTests(unittest.TestCase):
    def test_foreground_script_keeps_powershell_51_bom_and_crlf(self):
        data = (ROOT / "Test-NativeAiAssistant.ps1").read_bytes()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(0, data.count(b"\n") - data.count(b"\r\n"))
        data.decode("utf-8-sig", errors="strict")

    @unittest.skipUnless(sys.platform == "win32", "Windows offline picker foreground AST/metadata contract")
    def test_ast_imported_foreground_failure_preserves_sample_and_primary_error(self):
        # Never dot-source the harness. All HWND APIs and UIA root resolution
        # below are synthetic metadata shims; no desktop/window is queried.
        # Stop successful guards before filename readiness or any input action.
        script = r'''
param([string]$Scripts)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object Text.UTF8Encoding($false)
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$AE=[System.Windows.Automation.AutomationElement];$CT=[System.Windows.Automation.ControlType]
$tokens=$null;$errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $Scripts 'Test-NativeAiAssistant.ps1'),[ref]$tokens,[ref]$errors)
if($errors.Count){throw 'Harness syntax failure'}
$functions=@{}
foreach($f in $ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]},$true)){$functions[$f.Name]=$f}
$imported=@('Assert','Picker-Identity','Test-ClickStaleException','Set-UiIdentityFailure','Get-UiTypedProperty',
    'Get-PickerForegroundThreadProcess','Get-PickerForegroundNativeMetadata','Get-PickerForegroundRootMetadata',
    'Get-PickerForegroundFailureDiagnostic','Picker-Path')
foreach($name in $imported){if(-not $functions.ContainsKey($name)){throw 'Missing foreground helper AST'};Invoke-Expression $functions[$name].Extent.Text}
# No P/Invoke in either shim. The actual native-wrapper AST runs against these
# types, including BOOL capture and the GetWindowThreadProcessId out parameter.
Add-Type -ReferencedAssemblies @($AE.Assembly.Location,[System.Windows.Automation.ElementNotAvailableException].Assembly.Location) -TypeDefinition @'
using System;
using System.Windows.Automation;
public static class NativeUiEvidence {
    public static string Fault;
    public static long FaultHwnd, Foreground;
    public static bool ForegroundReturn;
    public static int SetCalls, ForegroundCalls, IsWindowCalls, OwnerCalls;
    public static bool SetForegroundWindow(IntPtr hwnd) { SetCalls++; if(hwnd.ToInt64()!=8001) throw new Exception("Wrong target"); return ForegroundReturn; }
    public static IntPtr GetForegroundWindow() { ForegroundCalls++; return new IntPtr(ForegroundCalls==1 ? Foreground : 8001); }
    public static bool IsWindow(IntPtr hwnd) {
        IsWindowCalls++;
        if(hwnd.ToInt64()==FaultHwnd && Fault=="is-window-throw") throw new Exception("SENSITIVE-FOREGROUND-EXCEPTION-CANARY");
        return hwnd!=IntPtr.Zero && !(hwnd.ToInt64()==FaultHwnd && Fault=="is-window-false");
    }
    public static IntPtr GetWindow(IntPtr hwnd, uint command) {
        OwnerCalls++; if(command!=4) throw new Exception("Only GW_OWNER permitted");
        if(hwnd.ToInt64()==FaultHwnd && Fault=="owner-throw") throw new Exception("SENSITIVE-FOREGROUND-EXCEPTION-CANARY");
        return new IntPtr(hwnd==IntPtr.Zero || (hwnd.ToInt64()==FaultHwnd && Fault=="owner-zero") ? 0 : 7001);
    }
}
public static class NativeUiPickerForegroundMetadata {
    public static int Calls;
    public static uint GetWindowThreadProcessId(IntPtr hwnd, out uint processId) {
        Calls++; processId=4321;
        if(hwnd.ToInt64()==NativeUiEvidence.FaultHwnd && NativeUiEvidence.Fault=="thread-throw") throw new Exception("SENSITIVE-FOREGROUND-EXCEPTION-CANARY");
        if(hwnd==IntPtr.Zero || (hwnd.ToInt64()==NativeUiEvidence.FaultHwnd && NativeUiEvidence.Fault=="thread-zero")) { processId=0; return 0; }
        if(hwnd.ToInt64()==9001) processId=9999;
        return (uint)(hwnd.ToInt64()+100);
    }
}
public class ForegroundTestApp {
    public string Fault;
    public int Id { get { if(Fault=="pid-throw") throw new Exception("SENSITIVE-FOREGROUND-EXCEPTION-CANARY"); return 4321; } }
    public IntPtr MainWindowHandle { get {
        if(Fault=="hwnd-throw") throw new Exception("SENSITIVE-FOREGROUND-EXCEPTION-CANARY");
        return new IntPtr(Fault=="hwnd-changed" ? 7002 : Fault=="hwnd-zero" ? 0 : 7001);
    } }
}
public class ForegroundMetadataPeer {
    public object Hwnd=8001, Pid=4321, Type=ControlType.Window, Runtime=new int[]{42,1};
    public AutomationProperty FaultProperty;
    public string Fault, RuntimeFault;
    public static int NameReads, ValueReads, Actions, TreeQueries, CurrentReads, UnexpectedReads;
    public int PropertyReads, RuntimeReads;
    public object Current { get { CurrentReads++; throw new Exception("Forbidden Current read"); } }
    public object GetCurrentPropertyValue(AutomationProperty property, bool ignoreDefault) {
        PropertyReads++;
        if(property==AutomationElement.NameProperty) { NameReads++; throw new Exception("SENSITIVE-FOREGROUND-NAME-CANARY"); }
        if(property==ValuePattern.ValueProperty) { ValueReads++; throw new Exception("SENSITIVE-FOREGROUND-VALUE-CANARY"); }
        if(!ignoreDefault) throw new Exception("Defaults forbidden");
        if(property==FaultProperty) {
            if(Fault=="null") return null;
            if(Fault=="not-supported") return AutomationElement.NotSupported;
            if(Fault=="wrong-type") return false;
            if(Fault=="stale") throw new ElementNotAvailableException("SENSITIVE-FOREGROUND-EXCEPTION-CANARY");
            if(Fault=="throw") throw new Exception("SENSITIVE-FOREGROUND-EXCEPTION-CANARY");
        }
        if(property==AutomationElement.NativeWindowHandleProperty) return Hwnd;
        if(property==AutomationElement.ProcessIdProperty) return Pid;
        if(property==AutomationElement.ControlTypeProperty) return Type;
        UnexpectedReads++; throw new Exception("Unexpected property");
    }
    public object GetRuntimeId() {
        RuntimeReads++;
        if(RuntimeFault=="stale") throw new ElementNotAvailableException("SENSITIVE-FOREGROUND-EXCEPTION-CANARY");
        if(RuntimeFault=="throw") throw new Exception("SENSITIVE-FOREGROUND-EXCEPTION-CANARY");
        return Runtime;
    }
    public object FindAll(object a, object b) { TreeQueries++; throw new Exception("Forbidden enumeration"); }
    public object FindFirst(object a, object b) { TreeQueries++; throw new Exception("Forbidden search"); }
    public object GetCurrentPattern(object p) { Actions++; throw new Exception("Forbidden pattern"); }
    public void SetFocus() { Actions++; throw new Exception("Forbidden action"); }
    public void SetValue(string value) { Actions++; throw new Exception("Forbidden action"); }
}
'@
function Get-PickerDiagnosticOwnerHwnd([long]$hwnd){return [NativeUiEvidence]::GetWindow([IntPtr]$hwnd,4).ToInt64()}
function Get-PickerDiagnosticLiveRoot($picker) {
    $script:rootResolutions++
    if($picker.hwnd -ne 8001){throw 'Wrong original picker HWND'}
    if($script:mode -ceq 'root-resolution-throw'){throw 'SENSITIVE-FOREGROUND-EXCEPTION-CANARY'}
    if($script:mode -ceq 'root-resolution-null'){return $null}
    return $script:pickerPeer
}
# Isolate the foreground branch from modern setup and cached recovery. The
# independently maintained readiness fixture tests real target-path/keyboard/
# cancellation functions; these stubs must never reach user32 or the filesystem.
function Initialize-PickerKeyboard {}
function Assert-PickerTargetPath([string]$path){return $path}
function Cancel-OwnedPicker($picker){$script:cancelCalls++;return [ordered]@{closed=$true;syntheticStub=$true}}
function Assert-PickerContinuity($picker){$script:continuityCalls++;return $picker}
function Wait-PickerFilenameField($picker,$entry,[DateTime]$SubmissionDeadline) {
    $script:readinessCalls++
    if($SubmissionDeadline -ne $script:deadline){throw 'Submission deadline changed'}
    throw 'OFFLINE-STOP-BEFORE-FILENAME-ACTIONS'
}
function Start-Sleep([int]$Milliseconds){$script:sleeps+=@($Milliseconds)}
$cases=New-Object Collections.ArrayList
foreach($returned in @($true,$false)) {foreach($fg in @(8001,7001,9001,0)) {
    [void]$cases.Add([pscustomobject]@{label=('bool-'+$returned+'-foreground-'+$fg);returned=$returned;fg=$fg;mode='normal';role=$null;fault=$null;field=$null})
}}
foreach($role in @('foreground','picker','appMain')) {foreach($fault in @('is-window-false','is-window-throw','thread-zero','thread-throw','owner-zero','owner-throw')) {
    [void]$cases.Add([pscustomobject]@{label=($role+'-'+$fault);returned=$true;fg=9001;mode='native-fault';role=$role;fault=$fault;field=$null})
}}
foreach($role in @('pickerRoot','appMainRoot')) {foreach($field in @('hwnd','processId','controlType','runtimeId')) {
    [void]$cases.Add([pscustomobject]@{label=($role+'-'+$field+'-changed');returned=$true;fg=9001;mode='root-change';role=$role;fault=$null;field=$field})
    foreach($fault in @('null','not-supported','wrong-type','stale','throw')) {
        [void]$cases.Add([pscustomobject]@{label=($role+'-'+$field+'-'+$fault);returned=$true;fg=9001;mode='root-fault';role=$role;fault=$fault;field=$field})
    }
}}
foreach($mode in @('root-resolution-throw','root-resolution-null','main-hwnd-throw','main-pid-throw','main-hwnd-changed','main-hwnd-zero',
    'runtime-empty','runtime-over-limit','runtime-singleton','runtime-at-limit','diagnostic-throw')) {
    [void]$cases.Add([pscustomobject]@{label=$mode;returned=$false;fg=9001;mode=$mode;role=$null;fault=$null;field=$null})
}
$rows=New-Object Collections.ArrayList
foreach($case in $cases) {
    $script:mode=$case.mode;$script:rootResolutions=0;$script:continuityCalls=0;$script:readinessCalls=0;$script:cancelCalls=0;$script:sleeps=@()
    [NativeUiEvidence]::SetCalls=0;[NativeUiEvidence]::ForegroundCalls=0;[NativeUiEvidence]::IsWindowCalls=0;[NativeUiEvidence]::OwnerCalls=0
    [NativeUiPickerForegroundMetadata]::Calls=0;[NativeUiEvidence]::Fault=$case.fault
    [NativeUiEvidence]::FaultHwnd=if($case.role -ceq 'foreground'){9001}elseif($case.role -ceq 'picker'){8001}else{7001}
    [NativeUiEvidence]::Foreground=$case.fg;[NativeUiEvidence]::ForegroundReturn=$case.returned
    $script:pickerPeer=New-Object ForegroundMetadataPeer
    $window=New-Object ForegroundMetadataPeer;$window.Hwnd=7001;$window.Runtime=[int[]]@(42,2)
    $app=New-Object ForegroundTestApp
    if($case.mode -like 'main-*'){$app.Fault=$case.mode.Substring(5)}
    $session=[pscustomobject]@{App=$app}
    if($case.mode -in @('root-change','root-fault')) {
        $peer=if($case.role -ceq 'pickerRoot'){$script:pickerPeer}else{$window}
        if($case.mode -ceq 'root-change') {
            switch($case.field){'hwnd'{$peer.Hwnd=8002};'processId'{$peer.Pid=9999};'controlType'{$peer.Type=$CT::Pane};'runtimeId'{$peer.Runtime=[int[]]@(42,99)}}
        } elseif($case.field -ceq 'runtimeId') {
            switch($case.fault){'null'{$peer.Runtime=$null};'not-supported'{$peer.Runtime=$AE::NotSupported};'wrong-type'{$peer.Runtime=[object[]]@(42,'1')};default{$peer.RuntimeFault=$case.fault}}
        } else {
            $peer.FaultProperty=@{hwnd=$AE::NativeWindowHandleProperty;processId=$AE::ProcessIdProperty;controlType=$AE::ControlTypeProperty}[$case.field];$peer.Fault=$case.fault
        }
    }
    switch($case.mode) {
        'runtime-empty'{$script:pickerPeer.Runtime=[int[]]@()}
        'runtime-over-limit'{$script:pickerPeer.Runtime=[int[]]@(1..65)}
        'runtime-singleton'{$script:pickerPeer.Runtime=[int[]]@(42)}
        'runtime-at-limit'{$script:pickerPeer.Runtime=[int[]]@(1..64)}
    }
    # Restore the production diagnostic AST each case, then fault it once only
    # for the explicit whole-diagnostic exception preservation contract.
    Invoke-Expression $functions['Get-PickerForegroundFailureDiagnostic'].Extent.Text
    if($case.mode -ceq 'diagnostic-throw'){function Get-PickerForegroundFailureDiagnostic($picker,[long]$ForegroundHwnd){throw 'SENSITIVE-FOREGROUND-EXCEPTION-CANARY'}}
    $picker=[pscustomobject]@{hwnd=[long]8001;pid=4321;ownerHwnd=[long]7001;title='synthetic-picker';runtimeId=[int[]]@(42,1);ownerVerifiedBy='process-id'}
    $report=[ordered]@{pickerEvidence=(New-Object Collections.ArrayList)}
    $script:deadline=[DateTime]::UtcNow.AddSeconds(20);$failure=$null
    try {Picker-Path $picker 'C:\synthetic-only\not-submitted.json' $script:deadline}catch{$failure=$_.Exception.Message}
    [void]$rows.Add([ordered]@{case=$case.label;mode=$case.mode;role=$case.role;field=$case.field;fault=$case.fault;foreground=$case.fg;returned=$case.returned;
        error=$failure;entry=$report.pickerEvidence[0];setCalls=[NativeUiEvidence]::SetCalls;foregroundSamples=[NativeUiEvidence]::ForegroundCalls;
        isWindowCalls=[NativeUiEvidence]::IsWindowCalls;threadProcessCalls=[NativeUiPickerForegroundMetadata]::Calls;ownerCalls=[NativeUiEvidence]::OwnerCalls;
        rootResolutions=$script:rootResolutions;continuityCalls=$script:continuityCalls;readinessCalls=$script:readinessCalls;cancelCalls=$script:cancelCalls;sleeps=@($script:sleeps);
        pickerPropertyReads=$script:pickerPeer.PropertyReads;pickerRuntimeReads=$script:pickerPeer.RuntimeReads;mainPropertyReads=$window.PropertyReads;mainRuntimeReads=$window.RuntimeReads})
}
$path=$functions['Picker-Path'];$pathText=$path.Extent.Text
$strict=@($path.FindAll({param($n) $n -is [Management.Automation.Language.CommandAst] -and $n.GetCommandName() -ceq 'Assert' -and $n.CommandElements[-1].Extent.Text -ceq "'File picker is not foreground'"},$true))
$sample=@($path.FindAll({param($n) $n -is [Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -ceq '$foregroundHwnd'},$true))
$set=@($path.FindAll({param($n) $n -is [Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -ceq '$setForegroundReturned'},$true))
$sleeps=@($path.FindAll({param($n) $n -is [Management.Automation.Language.CommandAst] -and $n.GetCommandName() -ceq 'Start-Sleep'},$true))
$diagnosticNames=@('Get-PickerForegroundThreadProcess','Get-PickerForegroundNativeMetadata','Get-PickerForegroundRootMetadata','Get-PickerForegroundFailureDiagnostic',
    'Get-PickerDiagnosticLiveRoot','Get-PickerDiagnosticOwnerHwnd','Get-UiTypedProperty','Set-UiIdentityFailure','Test-ClickStaleException')
$diagnosticText=[string]::Join("`n",@($diagnosticNames|ForEach-Object {$functions[$_].Extent.Text}))
# Test-ClickStaleException only follows exception InnerException, never windows.
$observationText=[string]::Join("`n",@($diagnosticNames|Where-Object {$_ -cne 'Test-ClickStaleException'}|ForEach-Object {$functions[$_].Extent.Text}))
$strictCatch=$null
if($strict.Count -eq 1) {$node=$strict[0];while($node -and $node -isnot [Management.Automation.Language.TryStatementAst]){$node=$node.Parent};if($node){$strictCatch=$node.CatchClauses[0].Extent.Text}}
# Production source and parse-only negative mutants share this predicate. Never
# import or execute mutant input routes; the real readiness fixture covers them
# with keyboard shims, while all original foreground scenarios remain below.
function Get-PickerGuardedActionsContract([string]$text) {
    $parseTokens=$null;$parseErrors=$null
    $parsed=[Management.Automation.Language.Parser]::ParseInput($text,[ref]$parseTokens,[ref]$parseErrors)
    $paths=@($parsed.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -ceq 'Picker-Path'},$true))
    $catchText=$null
    if($paths.Count -eq 1) {
        $outerTry=@($paths[0].Body.EndBlock.Statements|Where-Object {$_ -is [Management.Automation.Language.TryStatementAst]})
        if($outerTry.Count -eq 1 -and $outerTry[0].CatchClauses.Count -eq 1){$catchText=$outerTry[0].CatchClauses[0].Extent.Text}
    }
    $ordered=$true;$cursor=0
    foreach($needle in @('Assert ($foregroundHwnd -eq [IntPtr]$picker.hwnd)',
        '$field=Wait-PickerFilenameField $picker $entry $SubmissionDeadline',
        '$entry.focusBefore=Test-PickerDualFocus $picker $field','Assert ($entry.focusBefore.verified)',
        'Assert-PickerInputFocus $picker $field','$entry.ctrlA=[NativeUiPickerKeyboard]::SelectAll()',
        'Assert-PickerInputCount $entry.ctrlA 4','foreach($character in $entry.pureFilename.ToCharArray())',
        'Assert-PickerInputFocus $picker $field','$event=[NativeUiPickerKeyboard]::Character($character)',
        'Assert-PickerInputCount $event 2','$entry.focusAfter=Test-PickerDualFocus $picker $field',
        'Assert ($entry.focusAfter.verified)','Assert-PickerInputFocus $picker $field',
        '$entry.submissionAttempted=$true','$entry.enter=[NativeUiPickerKeyboard]::Enter()',
        'Assert-PickerInputCount $entry.enter 2',
        'Wait-PickerKeyboardCompletion $picker $entry $submissionClock $SubmissionDeadline $Operation $entry.targetPath $ImportEventBaseline')) {
        $offset=$text.IndexOf($needle,$cursor,[StringComparison]::Ordinal)
        if($offset -lt 0){$ordered=$false;break};$cursor=$offset+$needle.Length
    }
    return [ordered]@{
        sourceParses=($parseErrors.Count -eq 0 -and $paths.Count -eq 1 -and $null -ne $catchText);
        guardedOrder=$ordered;
        filenameReadiness=$text.Contains('Wait-PickerFilenameField $picker $entry $SubmissionDeadline');
        dualFocus=([regex]::Matches($text,'Test-PickerDualFocus').Count -eq 2 -and
            $text.Contains('Assert ($entry.focusBefore.verified)') -and $text.Contains('Assert ($entry.focusAfter.verified)'));
        focusBeforeEachInput=([regex]::Matches($text,'(?m)^\s*Assert-PickerInputFocus \$picker \$field\b').Count -eq 3);
        pureFilenameOnly=($text.Contains('$entry.pureFilename=[IO.Path]::GetFileName($entry.targetPath)') -and
            $text.Contains('foreach($character in $entry.pureFilename.ToCharArray())'));
        singleSelectAll=([regex]::Matches($text,'::SelectAll\(').Count -eq 1 -and $text.Contains('Assert-PickerInputCount $entry.ctrlA 4'));
        characterCountGuarded=($text.Contains('[NativeUiPickerKeyboard]::Character($character)') -and $text.Contains('Assert-PickerInputCount $event 2'));
        singleEnter=([regex]::Matches($text,'::Enter\(').Count -eq 1 -and $text.Contains('Assert-PickerInputCount $entry.enter 2'));
        primaryErrorPreserved=($null -ne $catchText -and $catchText.Contains('$primaryError=$_') -and
            $catchText.Contains('$entry.error=$primaryError.Exception.Message') -and $catchText.Contains('throw $primaryError'));
        cancellationErrorContained=($null -ne $catchText -and $catchText.Contains('try {$entry.cancel=Cancel-OwnedPicker $picker}') -and
            $catchText.Contains('catch{$entry.cancel=[ordered]@{closed=$false;error=$_.Exception.Message}}'));
        noLegacyInput=($text -notmatch 'SendKeys|ValuePattern|Assert-NativeUiExactPickerPath')
    }
}
$guardedActions=Get-PickerGuardedActionsContract $pathText
$contract=[ordered]@{
    oneStrictAssert=($strict.Count -eq 1 -and $strict[0].CommandElements[1].Extent.Text -ceq '($foregroundHwnd -eq [IntPtr]$picker.hwnd)');
    capturedOnce=($sample.Count -eq 1 -and $sample[0].Right.Extent.Text -ceq '[NativeUiEvidence]::GetForegroundWindow()');
    boolCaptured=($set.Count -eq 1 -and $set[0].Right.Extent.Text -ceq '[NativeUiEvidence]::SetForegroundWindow([IntPtr]$picker.hwnd)');
    originalSleep=($sleeps.Count -eq 1 -and $sleeps[0].Extent.Text -ceq 'Start-Sleep -Milliseconds 250');
    failureOnly=($null -ne $strictCatch -and $strictCatch.Contains('Get-PickerForegroundFailureDiagnostic $picker $foregroundHwnd.ToInt64()') -and
        $strictCatch.Contains('foregroundHwnd=$foregroundHwnd.ToInt64()') -and $strictCatch.Contains('setForegroundReturned=$setForegroundReturned') -and
        $strictCatch.Contains('$foregroundError=$_') -and $strictCatch.Contains('throw $foregroundError'));
    noResample=($diagnosticText -notmatch 'GetForegroundWindow|SetForegroundWindow');
    noContent=($diagnosticText -notmatch '\bNameProperty\b|ValuePattern|\.Current\s*\.|\bName\s*\(|\.title\b|GetWindowText|GetWindowTextLength');
    noActionsOrSearch=($diagnosticText -notmatch 'SendKeys|SetFocus|SetValue|GetCurrentPattern|\.Invoke\(|FindAll|FindFirst|RootElement|Get-OwnedPickerCandidates|Assert-PickerContinuity|Select-NativeUi|Get-Process|Stop-Process|taskkill|\.Kill\(|Start-Process');
    noWaitOrRetry=($observationText -notmatch 'Start-Sleep|Wait-Until|\bwhile\s*\(|\bdo\s*\{');
    nativeDeclaration=$functions['Get-PickerForegroundFailureDiagnostic'].Extent.Text.Contains('GetWindowThreadProcessId(IntPtr hwnd, out uint processId)');
    # Retain this original contract label while proving modern guarded input,
    # once-only recovery and original-error propagation, rather than dead text.
    laterActionsStillGuarded=($guardedActions.Values -notcontains $false)
}
$outerTry=@($path.Body.EndBlock.Statements|Where-Object {$_ -is [Management.Automation.Language.TryStatementAst]})
$oldCatch='catch {$entry.error=$_.Exception.Message;throw}'
$enter='$entry.enter=[NativeUiPickerKeyboard]::Enter()'
$mutants=@(
    [pscustomobject]@{name='negative-mutant-SendKeys-fallback-is-rejected';guard='noLegacyInput';
        text=$pathText.Replace($enter,('[System.Windows.Forms.SendKeys]::SendWait("{ENTER}");'+$enter))},
    [pscustomobject]@{name='negative-mutant-old-catch-is-rejected';guard='primaryErrorPreserved';
        text=$pathText.Replace($outerTry[0].CatchClauses[0].Extent.Text,$oldCatch)}
)
$negativeMutants=New-Object Collections.ArrayList
foreach($mutant in $mutants) {
    $checks=Get-PickerGuardedActionsContract $mutant.text
    $changed=$mutant.text -cne $pathText
    [void]$negativeMutants.Add([ordered]@{name=$mutant.name;mutationApplied=$changed;sourceParses=$checks.sourceParses;
        failedGuards=@($checks.Keys|Where-Object {-not $checks[$_]});
        passed=($changed -and $checks.sourceParses -and -not $checks[$mutant.guard])})
}
[ordered]@{cases=$rows.ToArray();contract=$contract;guardedActions=$guardedActions;negativeMutants=$negativeMutants.ToArray();
    nameReads=[ForegroundMetadataPeer]::NameReads;valueReads=[ForegroundMetadataPeer]::ValueReads;
    currentReads=[ForegroundMetadataPeer]::CurrentReads;actions=[ForegroundMetadataPeer]::Actions;treeQueries=[ForegroundMetadataPeer]::TreeQueries;
    unexpectedReads=[ForegroundMetadataPeer]::UnexpectedReads;nativeUiStarted=$false;realNativeCalls=0;workerStarted=$false;httpRequests=0;dotnetInvoked=$false;productBehaviorSimulated=$false}|ConvertTo-Json -Depth 30 -Compress
'''
        with tempfile.TemporaryDirectory(prefix="ai-picker-foreground-ast-") as directory:
            path = Path(directory) / "picker_foreground.ps1"
            path.write_text(script, encoding="utf-8-sig")
            command = [str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                       "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path), "-Scripts", str(ROOT)]
            completed = subprocess.run(command, capture_output=True, timeout=35)
            if EVIDENCE is not None:
                (EVIDENCE / "picker-foreground-ast.stdout.json").write_bytes(completed.stdout)
                (EVIDENCE / "picker-foreground-ast.stderr.log").write_bytes(completed.stderr)
                (EVIDENCE / "picker-foreground-command.json").write_text(json.dumps({
                    "command": command, "exitCode": completed.returncode}, indent=2) + "\n", encoding="utf-8")
        self.assertEqual(0, completed.returncode, completed.stdout.decode("utf-8", errors="replace") + completed.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(b"", completed.stderr)
        self.assertNotIn(b"SENSITIVE-FOREGROUND-", completed.stdout + completed.stderr)
        result = json.loads(completed.stdout)
        for field, passed in result["contract"].items():
            self.assertTrue(passed, field)
        for field in ("nameReads", "valueReads", "currentReads", "actions", "treeQueries", "unexpectedReads", "realNativeCalls", "httpRequests"):
            self.assertEqual(0, result[field], field)
        for field in ("nativeUiStarted", "workerStarted", "dotnetInvoked", "productBehaviorSimulated"):
            self.assertFalse(result[field], field)
        for field, passed in result["guardedActions"].items():
            self.assertTrue(passed, field)
        expected_mutants = {
            "negative-mutant-SendKeys-fallback-is-rejected": {"noLegacyInput"},
            "negative-mutant-old-catch-is-rejected": {"primaryErrorPreserved", "cancellationErrorContained"},
        }
        mutants = {row["name"]: row for row in result["negativeMutants"]}
        self.assertEqual(len(expected_mutants), len(result["negativeMutants"]))
        self.assertEqual(expected_mutants.keys(), mutants.keys())
        for name, failed_guards in expected_mutants.items():
            with self.subTest(negativeMutant=name):
                row = mutants[name]
                self.assertTrue(row["mutationApplied"])
                self.assertTrue(row["sourceParses"], "a syntax error must not masquerade as regression detection")
                self.assertTrue(row["passed"])
                self.assertEqual(failed_guards, set(row["failedGuards"]))
        self.assertEqual(85, len(result["cases"]))
        self.assertEqual(85, len({row["case"] for row in result["cases"]}))
        for row in result["cases"]:
            with self.subTest(case=row["case"]):
                failed = row["foreground"] != 8001
                self.assertEqual(1, row["setCalls"])
                self.assertEqual(1, row["cancelCalls"], "primary failure must retain one recovery attempt without masking the original error")
                self.assertEqual(1, row["foregroundSamples"], "never replace the failing sample with the shim's second (picker) sample")
                self.assertEqual([250], row["sleeps"])
                self.assertEqual(1, row["continuityCalls"])
                self.assertEqual(0 if failed else 1, row["readinessCalls"])
                self.assertEqual("File picker is not foreground" if failed else "OFFLINE-STOP-BEFORE-FILENAME-ACTIONS", row["error"])
                entry = row["entry"]
                self.assertEqual(row["error"], entry["error"])
                self.assertFalse(entry["submissionAttempted"])
                self.assertFalse(entry["closed"])
                failure = entry["foregroundFailure"]
                if not failed:
                    self.assertIsNone(failure)
                    self.assertEqual((0, 0, 0, 0), tuple(row[k] for k in ("isWindowCalls", "threadProcessCalls", "ownerCalls", "rootResolutions")))
                    continue
                self.assertEqual((row["foreground"], 8001, row["returned"]), (failure["foregroundHwnd"], failure["pickerHwnd"], failure["setForegroundReturned"]))
                self.assertGreaterEqual(failure["attemptElapsedMilliseconds"], 0)
                self.assertTrue(failure["recordedAfterAssertionUtc"].endswith("Z"))
                self.assertTrue(failure["diagnosticAttempted"])
                if row["mode"] == "diagnostic-throw":
                    self.assertIsNone(failure["diagnostic"])
                    self.assertEqual("unknown-throw", failure["diagnosticError"]["status"])
                    self.assertEqual(0, row["isWindowCalls"])
                    continue
                self.assertIsNone(failure["diagnosticError"])
                diagnostic = failure["diagnostic"]
                self.assertEqual("post-assertion-non-atomic", diagnostic["sampling"])
                self.assertGreaterEqual(diagnostic["elapsedMilliseconds"], 0)
                expected_native_reads = 2 if row["mode"] == "main-hwnd-throw" else 3
                for field in ("isWindowCalls", "threadProcessCalls", "ownerCalls"):
                    self.assertEqual(expected_native_reads, row[field], field)
                self.assertEqual(1, row["rootResolutions"])
                native = diagnostic["native"]
                self.assertEqual(row["foreground"], native["foreground"]["hwnd"])
                for record in native.values():
                    self.assertEqual("unknown-possible-handle-reuse", record["lifetime"])
                if row["mode"] == "native-fault":
                    record = native[row["role"]]
                    fault = row["fault"]
                    if fault == "is-window-false":
                        self.assertIs(record["isWindow"]["value"], False)
                        self.assertEqual("observed", record["threadProcess"]["status"])
                    elif fault == "thread-zero":
                        self.assertEqual("unknown-zero-result", record["threadProcess"]["status"])
                        self.assertEqual((0, 0), (record["threadProcess"]["processId"], record["threadProcess"]["threadId"]))
                    elif fault == "owner-zero":
                        self.assertEqual(("unknown-zero-owner-or-unavailable", 0), (record["ownerHwnd"]["status"], record["ownerHwnd"]["value"]))
                    else:
                        field = {"is-window-throw": "isWindow", "thread-throw": "threadProcess", "owner-throw": "ownerHwnd"}[fault]
                        self.assertEqual("unknown-throw", record[field]["status"])
                if row["foreground"] == 0:
                    self.assertIs(native["foreground"]["isWindow"]["value"], False)
                    self.assertEqual("unknown-zero-result", native["foreground"]["threadProcess"]["status"])
                if row["mode"] == "root-change":
                    root = diagnostic[row["role"]]
                    if not (row["role"] == "appMainRoot" and row["field"] == "runtimeId"):
                        self.assertIs(root["matches"][row["field"]], False)
                        self.assertEqual("metadata-mismatch-change-or-reuse-unknown", root["comparison"])
                    else:
                        self.assertIsNone(root["matches"]["runtimeId"], "main RuntimeId has no invented baseline")
                        self.assertEqual([42, 99], root["runtimeId"]["value"])
                elif row["mode"] == "root-fault":
                    root = diagnostic[row["role"]]
                    fault = row["fault"]
                    if row["field"] == "runtimeId" and fault == "not-supported":
                        fault = "wrong-type"
                    self.assertEqual("unknown-" + fault, root[row["field"]]["status"])
                    self.assertIsNone(root[row["field"]]["value"])
                    self.assertIsNone(root["matches"][row["field"]])
                elif row["mode"] in {"root-resolution-throw", "root-resolution-null"}:
                    for field in ("hwnd", "processId", "controlType", "runtimeId"):
                        self.assertEqual("unknown-null-element", diagnostic["pickerRoot"][field]["status"])
                    self.assertEqual(row["mode"] == "root-resolution-throw", diagnostic["pickerRootResolutionError"] is not None)
                elif row["mode"] in {"main-hwnd-throw", "main-pid-throw"}:
                    field = "appMainHwnd" if row["mode"] == "main-hwnd-throw" else "appProcessId"
                    self.assertEqual("unknown-throw", diagnostic[field]["status"])
                    self.assertIsNone(diagnostic[field]["value"])
                elif row["mode"] == "main-hwnd-changed":
                    self.assertEqual(7002, native["appMain"]["hwnd"])
                    self.assertIs(diagnostic["appMainRoot"]["matches"]["hwnd"], False)
                elif row["mode"] == "main-hwnd-zero":
                    self.assertEqual(0, native["appMain"]["hwnd"])
                    self.assertIs(native["appMain"]["isWindow"]["value"], False)
                elif row["mode"].startswith("runtime-"):
                    runtime = diagnostic["pickerRoot"]["runtimeId"]
                    if row["mode"] in {"runtime-empty", "runtime-over-limit"}:
                        self.assertEqual("unknown-empty" if row["mode"] == "runtime-empty" else "unknown-over-limit", runtime["status"])
                        self.assertIsNone(runtime["value"])
                    else:
                        self.assertEqual("observed", runtime["status"])
                        self.assertEqual(1 if row["mode"] == "runtime-singleton" else 64, len(runtime["value"]))
                if row["mode"] == "normal":
                    self.assertEqual("metadata-match-not-continuity-proof", diagnostic["pickerRoot"]["comparison"])
                    self.assertEqual("unknown", diagnostic["appMainRoot"]["comparison"])
                    self.assertEqual((3, 1, 3, 1), tuple(row[k] for k in ("pickerPropertyReads", "pickerRuntimeReads", "mainPropertyReads", "mainRuntimeReads")))
                    for role, hwnd in (("foreground", row["foreground"]), ("picker", 8001), ("appMain", 7001)):
                        if hwnd:
                            self.assertEqual(hwnd + 100, native[role]["threadProcess"]["threadId"])
                            self.assertEqual(9999 if hwnd == 9001 else 4321, native[role]["threadProcess"]["processId"])
                            self.assertEqual(7001, native[role]["ownerHwnd"]["value"])


class PowerShellConsentStateTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows UIA consent state harness boundary")
    def test_ast_imported_consent_guards_and_preparation_diagnostics_fail_closed(self):
        # Actual harness functions, with only UIA/status reads substituted. No
        # settings, product preparation, authorization, HTTP or app simulation.
        script = r'''
param([string]$Scripts)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object Text.UTF8Encoding($false)
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$AE=[System.Windows.Automation.AutomationElement];$TS=[System.Windows.Automation.TreeScope]
$tokens=$null;$errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $Scripts 'Test-NativeAiAssistant.ps1'),[ref]$tokens,[ref]$errors)
if($errors.Count){throw 'Harness syntax failure'}
$functions=@{}
foreach($f in $ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]},$true)){$functions[$f.Name]=$f}
$imported=@('Wait-Until','Assert','Set-UiIdentityFailure','Get-UiTypedProperty','New-UiButtonObservation',
    'Get-UiRequiredIdentity','Get-UiRuntimeId','Get-UiParent','Get-UiElementIdentity','Compare-UiElementIdentity',
    'Test-ClickStaleException','Get-UiCurrentProperty','Get-UiButtonObservation','Get-UiButtonState','Test-UiButtonState','Get-ConsentControlState',
    'Test-ConsentControlState','Assert-ConsentControlState','Get-PreparationStatusCategory',
    'Get-PreparationState','Assert-PreparationReady','Wait-PreparationReady','Wait-Observation')
foreach($name in $imported){if(-not $functions.ContainsKey($name)){throw 'Missing state helper AST'};Invoke-Expression $functions[$name].Extent.Text}
$guardCommands=@($functions['Assert-UnsavedSettingsRevokes'].FindAll({param($n) $n -is [Management.Automation.Language.CommandAst]},$true)|ForEach-Object {$_.GetCommandName()})
$prepareCommands=@($functions['Prepare'].FindAll({param($n) $n -is [Management.Automation.Language.CommandAst]},$true)|ForEach-Object {$_.GetCommandName()})
# Verify PS5.1 API overload and actual NotSupported identity without Name reads.
$overload=[System.Windows.Automation.AutomationElement].GetMethod('GetCurrentPropertyValue',[type[]]@([System.Windows.Automation.AutomationProperty],[bool]))
$desktop=$AE::RootElement
$actualBool=$desktop.GetCurrentPropertyValue($AE::IsEnabledProperty,$true)
$actualUnsupported=$desktop.GetCurrentPropertyValue([System.Windows.Automation.ValuePattern]::ValueProperty,$true)
Add-Type -ReferencedAssemblies @($AE.Assembly.Location,[System.Windows.Automation.ElementNotAvailableException].Assembly.Location) -TypeDefinition @'
using System;
using System.Windows.Automation;
public class ConsentStatePeer {
    public string Id;
    public int Pid = 4321;
    public ControlType Type = ControlType.Button;
    public bool Enabled;
    public int[] Runtime = new int[] { 42, 9, 7 };
    public object Parent;
    public AutomationProperty FaultProperty = AutomationElement.IsEnabledProperty;
    public string FaultMode;
    public int StaleReads;
    public int PropertyReads;
    public int CurrentReads;
    public int NameReads;
    public object Current { get { CurrentReads++; throw new ElementNotAvailableException("UNLOGGABLE-STATE-CANARY"); } }
    public string Name { get { NameReads++; return "UNLOGGABLE-STATE-CANARY"; } }
    public object GetCurrentPropertyValue(AutomationProperty p, bool ignoreDefault) {
        PropertyReads++;
        if (!ignoreDefault) throw new InvalidOperationException("Defaults forbidden");
        if (p == FaultProperty) {
            if (StaleReads > 0) { StaleReads--; throw new ElementNotAvailableException("UNLOGGABLE-STATE-CANARY"); }
            if (FaultMode == "unsupported") return AutomationElement.NotSupported;
            if (FaultMode == "null") return null;
            if (FaultMode == "invalid") return p == AutomationElement.AutomationIdProperty ? (object)false : (object)"UNLOGGABLE-STATE-CANARY";
            if (FaultMode == "throw") throw new InvalidOperationException("UNLOGGABLE-STATE-CANARY");
        }
        if (p == AutomationElement.AutomationIdProperty) return Id;
        if (p == AutomationElement.ControlTypeProperty) return Type;
        if (p == AutomationElement.ProcessIdProperty) return Pid;
        if (p == AutomationElement.IsEnabledProperty) return Enabled;
        if (p == AutomationElement.IsOffscreenProperty) return false;
        throw new InvalidOperationException("UNLOGGABLE-STATE-CANARY");
    }
    public int[] GetRuntimeId() { return Runtime; }
}
'@
$session=[pscustomobject]@{App=[pscustomobject]@{Id=4321}}
$script:queries=0;$script:confirmMissing=$false;$script:summaryMissing=$false;$script:duplicate=''
$script:status='';$script:statusReads=0;$script:changeAfterRead=0;$script:statusReadFaults=@{};$script:statusValuesAfterRead=@{};$script:observationAbsorbedFaults=0;$script:observationFaultLog=New-Object System.Collections.ArrayList
function Get-UiParent($element){return $element.Parent}
$window=New-Object ConsentStatePeer;$window.Id='MainRoot';$window.Type=[System.Windows.Automation.ControlType]::Window
$window.Enabled=$true;$window.Runtime=[int[]]@(42,10,0)
$window|Add-Member ScriptMethod FindAll {
    param($scope,$condition)
    $script:queries++
    if($scope -ne $TS::Descendants -or $condition.Property -ne $AE::AutomationIdProperty){throw 'Unexpected query'}
    if($condition.Value -ceq 'AiConfirmButton') {
        if($script:confirmMissing){return $null};if($script:duplicate -eq 'confirm'){return @($script:confirm,$script:otherConfirm)}
        return $script:confirm
    }
    if($condition.Value -ceq 'AiSummaryButton') {
        if($script:summaryMissing){return $null};if($script:duplicate -eq 'summary'){return @($script:summary,$script:otherSummary)}
        return $script:summary
    }
    throw 'Unexpected queried identity'
}
function Text([string]$id) {
    if($id -cne 'AiStatus'){throw 'Unexpected text read'}
    $script:statusReads++
    if($script:changeAfterRead -gt 0 -and $script:statusReads -gt $script:changeAfterRead){$script:confirmMissing=$true}
    if($script:statusReadFaults.ContainsKey($script:statusReads)) {
        throw (New-Object InvalidOperationException('UNLOGGABLE-STATUS-NAME-CANARY SYNTHETIC-SECRET-CANARY UNLOGGABLE-EXCEPTION-CANARY'))
    }
    if($script:statusValuesAfterRead.ContainsKey($script:statusReads)){return $script:statusValuesAfterRead[$script:statusReads]}
    return $script:status
}
function Reset-State([bool]$summaryEnabled) {
    $script:confirm=New-Object ConsentStatePeer;$script:confirm.Id='AiConfirmButton'
    $script:summary=New-Object ConsentStatePeer;$script:summary.Id='AiSummaryButton';$script:summary.Enabled=$summaryEnabled
    $script:otherConfirm=New-Object ConsentStatePeer;$script:otherConfirm.Id='AiConfirmButton'
    $script:otherSummary=New-Object ConsentStatePeer;$script:otherSummary.Id='AiSummaryButton';$script:otherSummary.Enabled=$summaryEnabled
    foreach($peer in @($script:confirm,$script:summary,$script:otherConfirm,$script:otherSummary)) {
        $parent=New-Object ConsentStatePeer;$parent.Id='Container';$parent.Type=[System.Windows.Automation.ControlType]::Pane
        $parent.Enabled=$true;$parent.Runtime=[int[]]@(42,10,1);$parent.Parent=$window;$peer.Parent=$parent
    }
    $script:confirmMissing=$false;$script:summaryMissing=$false;$script:duplicate='';$script:queries=0
    $script:status='';$script:statusReads=0;$script:changeAfterRead=0;$script:statusReadFaults=@{};$script:statusValuesAfterRead=@{}
}
$cases=@('valid','missing-confirm','missing-summary','both-null','duplicate-confirm','duplicate-summary',
    'wrong-confirm-pid','wrong-summary-pid','wrong-confirm-type','wrong-summary-type','wrong-confirm-id','wrong-summary-id',
    'empty-confirm-runtime','empty-summary-runtime','enabled-confirm','wrong-summary-state','stale-confirm','stale-summary',
    'persistent-stale','unsupported-confirm','unsupported-summary','null-property','invalid-property','unsupported-offscreen',
    'stale-id','stale-type','stale-process','stale-offscreen','duplicate-summary-other-parent','duplicate-confirm-unknown',
    'duplicate-summary-parent-unsupported','single-root-missing','null-parent-metadata','invalid-parent-metadata','throw-parent-metadata','stale-parent-metadata')
$guardRows=New-Object System.Collections.ArrayList
foreach($expectedSummary in @($false,$true)) { foreach($case in $cases) {
    Reset-State $expectedSummary
    switch($case) {
        'missing-confirm' {$script:confirmMissing=$true}
        'missing-summary' {$script:summaryMissing=$true}
        'both-null' {$script:confirmMissing=$true;$script:summaryMissing=$true}
        'duplicate-confirm' {$script:duplicate='confirm'}
        'duplicate-summary' {$script:duplicate='summary'}
        'duplicate-summary-other-parent' {$script:duplicate='summary';$script:otherSummary.Parent.Runtime=[int[]]@(42,10,999)}
        'duplicate-confirm-unknown' {$script:duplicate='confirm';$script:otherConfirm.FaultMode='null'}
        'duplicate-summary-parent-unsupported' {
            $script:duplicate='summary'
            foreach($p in @($script:summary.Parent,$script:otherSummary.Parent)){$p.FaultProperty=$AE::AutomationIdProperty;$p.FaultMode='unsupported'}
        }
        'single-root-missing' {$script:confirm.Parent=$null}
        'null-parent-metadata' {$script:confirm.Parent.FaultProperty=$AE::AutomationIdProperty;$script:confirm.Parent.FaultMode='null'}
        'invalid-parent-metadata' {$script:confirm.Parent.FaultProperty=$AE::AutomationIdProperty;$script:confirm.Parent.FaultMode='invalid'}
        'throw-parent-metadata' {$script:confirm.Parent.FaultProperty=$AE::AutomationIdProperty;$script:confirm.Parent.FaultMode='throw'}
        'stale-parent-metadata' {$script:confirm.Parent.FaultProperty=$AE::AutomationIdProperty;$script:confirm.Parent.StaleReads=1}
        'wrong-confirm-pid' {$script:confirm.Pid=9999}
        'wrong-summary-pid' {$script:summary.Pid=9999}
        'wrong-confirm-type' {$script:confirm.Type=[System.Windows.Automation.ControlType]::Edit}
        'wrong-summary-type' {$script:summary.Type=[System.Windows.Automation.ControlType]::Edit}
        'wrong-confirm-id' {$script:confirm.Id='aiconfirmbutton'}
        'wrong-summary-id' {$script:summary.Id='aisummarybutton'}
        'empty-confirm-runtime' {$script:confirm.Runtime=[int[]]@()}
        'empty-summary-runtime' {$script:summary.Runtime=[int[]]@()}
        'enabled-confirm' {$script:confirm.Enabled=$true}
        'wrong-summary-state' {$script:summary.Enabled=-not $expectedSummary}
        'stale-confirm' {$script:confirm.StaleReads=1}
        'stale-summary' {$script:summary.StaleReads=1}
        'persistent-stale' {$script:confirm.StaleReads=1000}
        'unsupported-confirm' {$script:confirm.FaultMode='unsupported'}
        'unsupported-summary' {$script:summary.FaultMode='unsupported'}
        'null-property' {$script:confirm.FaultMode='null'}
        'invalid-property' {$script:confirm.FaultMode='invalid'}
        'unsupported-offscreen' {$script:confirm.FaultProperty=$AE::IsOffscreenProperty;$script:confirm.FaultMode='unsupported'}
        'stale-id' {$script:confirm.FaultProperty=$AE::AutomationIdProperty;$script:confirm.StaleReads=1}
        'stale-type' {$script:confirm.FaultProperty=$AE::ControlTypeProperty;$script:confirm.StaleReads=1}
        'stale-process' {$script:confirm.FaultProperty=$AE::ProcessIdProperty;$script:confirm.StaleReads=1}
        'stale-offscreen' {$script:confirm.FaultProperty=$AE::IsOffscreenProperty;$script:confirm.StaleReads=1}
    }
    $state=Get-ConsentControlState;$accepted=Test-ConsentControlState $state $expectedSummary;$failure=$null
    try {Assert-ConsentControlState $state $expectedSummary}catch{$failure=$_.Exception.Message}
    [void]$guardRows.Add([ordered]@{case=$case;summaryEnabled=$expectedSummary;accepted=$accepted;error=$failure;state=$state;
        currentReads=($script:confirm.CurrentReads+$script:summary.CurrentReads);nameReads=($script:confirm.NameReads+$script:summary.NameReads)})
} }
$waitRows=New-Object System.Collections.ArrayList
foreach($case in @('ready','terminal-error','terminal-error-confirm-enabled','missing-confirm','disabled-confirm','missing-summary',
    'duplicate-confirm','wrong-confirm-pid','wrong-confirm-type','stale-once','persistent-stale',
    'stale-summary','unsupported-summary','duplicate-summary-unknown','unsupported-confirm','unchanged-error','unchanged-error-confirm-enabled',
    'error-summary-disabled','state-first-read-error','state-final-read-error','text-first-read-error','text-persistent-read-error',
    'text-final-read-error','terminal-then-text-error','ready-then-missing',
    'missing-status','empty-status','whitespace-status','wrong-type-status',
    'ready-then-missing-status','ready-then-empty-status','ready-then-whitespace-status','ready-then-wrong-type-status')) {
    Reset-State $false;$previous='previous';$script:status='UNLOGGABLE-STATE-CANARY'
    if($case -in @('ready','terminal-error-confirm-enabled','missing-summary','stale-summary','unsupported-summary','duplicate-summary-unknown',
        'stale-once','persistent-stale','unsupported-confirm','duplicate-confirm','wrong-confirm-pid','wrong-confirm-type',
        'state-final-read-error','text-final-read-error','ready-then-missing','unchanged-error-confirm-enabled')){$script:confirm.Enabled=$true}
    if($case -in @('ready','terminal-error-confirm-enabled','stale-once','duplicate-confirm','state-final-read-error','text-final-read-error','ready-then-missing','unchanged-error-confirm-enabled')){$script:summary.Enabled=$true}
    if($case -in @('missing-status','empty-status','whitespace-status','wrong-type-status',
        'ready-then-missing-status','ready-then-empty-status','ready-then-whitespace-status','ready-then-wrong-type-status')){
        $script:confirm.Enabled=$true;$script:summary.Enabled=$true
    }
    switch($case) {
        'terminal-error' {$script:status='失败 UNLOGGABLE-STATE-CANARY';$script:summary.Enabled=$true}
        'terminal-error-confirm-enabled' {$script:status='失败 UNLOGGABLE-STATE-CANARY'}
        'missing-confirm' {$script:confirmMissing=$true}
        'missing-summary' {$script:summaryMissing=$true}
        'stale-summary' {$script:summary.StaleReads=1000}
        'unsupported-summary' {$script:summary.FaultMode='unsupported'}
        'duplicate-summary-unknown' {$script:duplicate='summary';$script:otherSummary.FaultMode='null'}
        'duplicate-confirm' {$script:duplicate='confirm';$script:otherConfirm.Enabled=$true}
        'wrong-confirm-pid' {$script:confirm.Pid=9999}
        'wrong-confirm-type' {$script:confirm.Type=[System.Windows.Automation.ControlType]::Edit}
        'stale-once' {$script:confirm.StaleReads=1}
        'persistent-stale' {$script:confirm.StaleReads=1000}
        'unsupported-confirm' {$script:confirm.FaultMode='unsupported'}
        'unchanged-error' {$script:status='失败 UNLOGGABLE-STATE-CANARY';$previous=$script:status;$script:summary.Enabled=$true}
        'unchanged-error-confirm-enabled' {$script:status='失败 UNLOGGABLE-STATE-CANARY';$previous=$script:status}
        'error-summary-disabled' {$script:status='失败 UNLOGGABLE-STATE-CANARY'}
        'state-first-read-error' {$script:statusReadFaults[1]=$true;$script:statusReadFaults[2]=$true}
        'state-final-read-error' {$script:statusReadFaults[2]=$true}
        'text-first-read-error' {$script:statusReadFaults[1]=$true}
        'text-persistent-read-error' {$script:statusReadFaults[1]=$true;$script:statusReadFaults[2]=$true}
        'text-final-read-error' {$script:statusReadFaults[2]=$true}
        'terminal-then-text-error' {$script:status='失败 UNLOGGABLE-STATE-CANARY';$script:summary.Enabled=$true;$script:statusReadFaults[2]=$true}
        'ready-then-missing' {$script:changeAfterRead=1}
        'missing-status' {$script:status=$null}
        'empty-status' {$script:status=''}
        'whitespace-status' {$script:status=" `t "}
        'wrong-type-status' {$script:status=42}
        'ready-then-missing-status' {$script:statusValuesAfterRead[2]=$null}
        'ready-then-empty-status' {$script:statusValuesAfterRead[2]=''}
        'ready-then-whitespace-status' {$script:statusValuesAfterRead[2]=" `t "}
        'ready-then-wrong-type-status' {$script:statusValuesAfterRead[2]=42}
    }
    $evidence=[pscustomobject]@{task='summary';waitOutcome='waiting';matched=$null;final=$null;finalObservationOutcome='pending'};$failure=$null
    $watch=[Diagnostics.Stopwatch]::StartNew()
    try {Wait-PreparationReady $previous $evidence 1}catch{$failure=$_.Exception.Message}
    $watch.Stop()
    [void]$waitRows.Add([ordered]@{case=$case;error=$failure;evidence=$evidence;queries=$script:queries;elapsedMilliseconds=$watch.ElapsedMilliseconds;
        finalObservationOutcome=$evidence.finalObservationOutcome;
        currentReads=($script:confirm.CurrentReads+$script:summary.CurrentReads);nameReads=($script:confirm.NameReads+$script:summary.NameReads)})
}
$categoryRows=@(foreach($word in @('失败','无效','安全预算','未完成','超过','为空','过期','other')) {
    $category=Get-PreparationStatusCategory ($word+' UNLOGGABLE-STATE-CANARY')
    Reset-State $true;$script:status=$word+' UNLOGGABLE-STATE-CANARY'
    [ordered]@{inputCategory=$word;category=$category;state=(Get-PreparationState 'previous')}
})
[ordered]@{importedFunctions=$imported;guardRows=$guardRows.ToArray();waitRows=$waitRows.ToArray();categoryRows=$categoryRows;
    guardPredicateCalls=@($guardCommands|Where-Object {$_ -ceq 'Test-ConsentControlState'}).Count;
    guardAssertionCalls=@($guardCommands|Where-Object {$_ -ceq 'Assert-ConsentControlState'}).Count;
    prepareWaitCalls=@($prepareCommands|Where-Object {$_ -ceq 'Wait-PreparationReady'}).Count;
    api=[ordered]@{powerShellVersion=$PSVersionTable.PSVersion.ToString();twoArgumentOverload=($null -ne $overload);
        booleanRead=($actualBool -is [bool]);notSupportedIdentity=[object]::ReferenceEquals($actualUnsupported,$AE::NotSupported)};
    nativeUiStarted=$false;productBehaviorSimulated=$false;invocations=0;httpRequests=0}|ConvertTo-Json -Depth 15 -Compress
'''
        with tempfile.TemporaryDirectory(prefix="ai-consent-state-ast-") as directory:
            path = Path(directory) / "state_helpers.ps1"
            path.write_text(script, encoding="utf-8-sig")
            command = [str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                       "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path), "-Scripts", str(ROOT)]
            completed = subprocess.run(command, capture_output=True, timeout=35)
            if EVIDENCE is not None:
                (EVIDENCE / "consent-state-ast.stdout.json").write_bytes(completed.stdout)
                (EVIDENCE / "consent-state-ast.stderr.log").write_bytes(completed.stderr)
            self.assertEqual(0, completed.returncode, completed.stdout.decode("utf-8", errors="replace") + completed.stderr.decode("utf-8", errors="replace"))
            self.assertEqual(b"", completed.stderr)
            self.assertNotIn(b"UNLOGGABLE-STATE-CANARY", completed.stdout)
            result = json.loads(completed.stdout)
        self.assertFalse(result["nativeUiStarted"])
        self.assertFalse(result["productBehaviorSimulated"])
        self.assertEqual(0, result["invocations"])
        self.assertEqual(0, result["httpRequests"])
        self.assertEqual(2, result["guardPredicateCalls"])
        self.assertEqual(2, result["guardAssertionCalls"])
        self.assertEqual(1, result["prepareWaitCalls"])
        self.assertTrue(result["api"]["powerShellVersion"].startswith("5.1."))
        for field in ("twoArgumentOverload", "booleanRead", "notSupportedIdentity"):
            self.assertTrue(result["api"][field])
        self.assertEqual(72, len(result["guardRows"]))
        for row in result["guardRows"]:
            with self.subTest(guard=row["case"], summary=row["summaryEnabled"]):
                accepted = row["case"] in {"valid", "duplicate-confirm", "duplicate-summary", "duplicate-summary-parent-unsupported"}
                self.assertEqual(accepted, row["accepted"])
                self.assertEqual(accepted, row["error"] is None)
                self.assertEqual(0, row["currentReads"])
                self.assertEqual(0, row["nameReads"])
                if accepted:
                    for state in row["state"].values():
                        self.assertEqual(1, state["identityClassCount"])
                        self.assertTrue(state["candidate"]["rootReached"])
                        self.assertEqual("current-main-window", state["rootProof"]["source"])
                if row["case"] in {"duplicate-confirm", "duplicate-summary", "duplicate-summary-parent-unsupported"}:
                    target = "confirm" if row["case"] == "duplicate-confirm" else "summary"
                    self.assertEqual(2, row["state"][target]["rawCandidateCount"])
                if row["case"] == "duplicate-confirm-unknown":
                    self.assertEqual(2, row["state"]["confirm"]["rawCandidateCount"])
                    self.assertIsNone(row["state"]["confirm"]["identityClassCount"])
                    self.assertFalse(row["state"]["confirm"]["identityValid"])
                    self.assertIsNone(row["state"]["confirm"]["candidate"])
        self.assertEqual(33, len(result["waitRows"]))
        absent_status_cases = {"missing-status", "empty-status", "whitespace-status", "wrong-type-status"}
        final_absent_status_cases = {"ready-then-" + case for case in absent_status_cases}
        for row in result["waitRows"]:
            with self.subTest(wait=row["case"]):
                case = row["case"]
                expected = "ready" if case in {"ready", "duplicate-confirm", "stale-once", "ready-then-missing", "text-final-read-error", "state-final-read-error"} | final_absent_status_cases else "terminal-error" if case in {"terminal-error", "terminal-error-confirm-enabled", "error-summary-disabled", "terminal-then-text-error"} else "read-error" if case in {"state-first-read-error", "text-first-read-error", "text-persistent-read-error"} | absent_status_cases else "timed-out"
                self.assertEqual(expected, row["evidence"]["waitOutcome"])
                self.assertEqual(case in {"ready", "duplicate-confirm", "stale-once"}, row["error"] is None)
                self.assertEqual(0, row["currentReads"])
                self.assertEqual(0, row["nameReads"])
                self.assertLess(row["elapsedMilliseconds"], 2500)
                if row["error"] is not None:
                    self.assertTrue(row["error"].startswith("Preparation did not reach consent: "))
                rendered = (row["error"] or "") + json.dumps(row["evidence"], ensure_ascii=False)
                for canary in ("UNLOGGABLE-STATUS-NAME-CANARY", "UNLOGGABLE-STATE-CANARY", "UNLOGGABLE-UIA-CANARY", "SYNTHETIC-SECRET-CANARY", "UNLOGGABLE-EXCEPTION-CANARY"):
                    self.assertNotIn(canary, rendered)
                if case in absent_status_cases | final_absent_status_cases:
                    self.assertIsNotNone(row["error"])
                    self.assertIsNone(row["evidence"]["final"])
                    self.assertEqual("read-error", row["finalObservationOutcome"])
                    if case in absent_status_cases:
                        self.assertIsNone(row["evidence"]["matched"])
                    else:
                        self.assertEqual("ready", row["evidence"]["matched"]["branch"])
                if case == "stale-once":
                    self.assertGreaterEqual(row["queries"], 6)
                if case == "state-first-read-error":
                    self.assertEqual("read-error", row["evidence"]["waitOutcome"])
                    self.assertEqual("read-error", row["finalObservationOutcome"])
                    self.assertIsNone(row["evidence"]["final"])
                    self.assertIsNotNone(row["error"])
                if case == "state-final-read-error":
                    self.assertEqual("ready", row["evidence"]["waitOutcome"])
                    self.assertEqual("read-error", row["finalObservationOutcome"])
                    self.assertIsNone(row["evidence"]["final"])
                    self.assertIsNotNone(row["error"])
                if expected == "timed-out":
                    self.assertGreaterEqual(row["elapsedMilliseconds"], 900)
                if case in {"ready", "duplicate-confirm", "stale-once"}:
                    self.assertEqual("observed", row["finalObservationOutcome"])
                    self.assertEqual("ready", row["evidence"]["final"]["branch"])
                    self.assertEqual("none", row["evidence"]["matched"]["statusCategory"])
                    self.assertTrue(row["evidence"]["matched"]["controls"]["confirm"]["candidate"]["isEnabled"])
                    self.assertTrue(row["evidence"]["matched"]["controls"]["summary"]["candidate"]["isEnabled"])
                if case == "terminal-error":
                    self.assertEqual("observed", row["finalObservationOutcome"])
                    self.assertEqual("failure", row["evidence"]["matched"]["statusCategory"])
                    self.assertFalse(row["evidence"]["final"]["controls"]["confirm"]["candidate"]["isEnabled"])
                if case == "terminal-error-confirm-enabled":
                    self.assertEqual("terminal-error", row["evidence"]["matched"]["branch"])
                    self.assertEqual("terminal-error", row["evidence"]["final"]["branch"])
                    self.assertEqual("failure", row["evidence"]["matched"]["statusCategory"])
                    self.assertTrue(row["evidence"]["final"]["controls"]["confirm"]["candidate"]["isEnabled"])
                if case in {"missing-summary", "stale-summary", "unsupported-summary", "duplicate-summary-unknown"}:
                    self.assertNotEqual("ready", row["evidence"]["waitOutcome"])
                    self.assertNotEqual("ready", row["evidence"]["final"]["branch"])
                    self.assertTrue(row["evidence"]["final"]["controls"]["confirm"]["candidate"]["isEnabled"])
                    summary = row["evidence"]["final"]["controls"]["summary"]
                    self.assertFalse(summary["identityValid"])
                    if case == "missing-summary":
                        self.assertEqual("missing", summary["outcome"])
                    if case == "stale-summary":
                        self.assertEqual("stale", summary["outcome"])
                    if case == "unsupported-summary":
                        self.assertEqual("identity-read-error", summary["outcome"])
                    if case == "duplicate-summary-unknown":
                        self.assertEqual(2, summary["rawCandidateCount"])
                        self.assertIsNone(summary["identityClassCount"])
                if case == "unchanged-error-confirm-enabled":
                    self.assertEqual("timed-out", row["evidence"]["waitOutcome"])
                    self.assertEqual("pending", row["evidence"]["final"]["branch"])
                    self.assertEqual("failure", row["evidence"]["final"]["statusCategory"])
                    self.assertTrue(row["evidence"]["final"]["controls"]["confirm"]["candidate"]["isEnabled"])
                if case == "ready-then-missing":
                    self.assertEqual("observed", row["finalObservationOutcome"])
                    self.assertEqual("missing", row["evidence"]["final"]["controls"]["confirm"]["outcome"])
                if case == "text-first-read-error":
                    self.assertIsNotNone(row["error"])
                    self.assertEqual("observed", row["finalObservationOutcome"])
                    self.assertNotEqual("ready", row["evidence"]["waitOutcome"])
                    self.assertNotEqual("ready", row["evidence"]["final"]["branch"])
                if case in {"text-final-read-error", "text-persistent-read-error", "terminal-then-text-error"}:
                    self.assertIsNotNone(row["error"])
                    self.assertEqual("read-error", row["finalObservationOutcome"])
                    self.assertIsNone(row["evidence"]["final"])
                    self.assertEqual(expected, row["evidence"]["waitOutcome"])
                    if case == "terminal-then-text-error":
                        self.assertEqual("failure", row["evidence"]["matched"]["statusCategory"])
        categories = ["failure", "invalid", "safety-budget", "incomplete", "over-limit", "empty", "expired", "none"]
        self.assertEqual(categories, [r["category"] for r in result["categoryRows"]])
        for row in result["categoryRows"]:
            self.assertEqual("pending" if row["category"] == "none" else "terminal-error", row["state"]["branch"])
            self.assertGreater(row["state"]["statusLength"], 0)


class FixtureAndHashTests(unittest.TestCase):
    def test_fixture_is_synthetic_unique_and_has_real_boundaries(self):
        data = fixture_module.fixture()
        self.assertEqual(2, len(data["conversations"]))
        messages = data["conversations"][0]["messages"]
        self.assertEqual(1103, len(messages))
        self.assertEqual(len(messages), len({message["id"] for message in messages}))
        expected = smoke.expected_messages(data)
        self.assertEqual(1101, len(expected))
        self.assertTrue(any(len(item["content"].encode()) > 65536 for item in expected))
        self.assertTrue(any(item.get("transcript") for item in expected))
        self.assertEqual("2026-11-20T00:00:00.000000+08:00", expected[0]["timestamp"])
        self.assertEqual("2026-11-21T23:59:59.000000+08:00", expected[-1]["timestamp"])

    def test_canonical_hash_is_length_prefixed_utf8_not_json(self):
        fragment = {"refId": "M000073", "fragmentIndex": 0, "fragmentCount": 1, "sender": "甲", "timestamp": "2026-11-20T00:00:00+08:00", "kind": "text", "content": "合成\n😀", "transcript": None}
        raw = "M000073\n0\n1\n甲\n2026-11-20T00:00:00+08:00\ntext\n合成\n😀\n".encode()
        self.assertEqual(raw, smoke.canonical_fragment(fragment))
        self.assertEqual(hashlib.sha256(str(len(raw)).encode() + b":" + raw).hexdigest(), smoke.scope_hash([fragment]))
        self.assertNotEqual(smoke.scope_hash([fragment]), smoke.scope_hash([fragment, fragment]))

    def test_task_specific_success_has_all_columns_and_only_supplied_references(self):
        cases = (("任务：总结本次所选聊天。", "summary", ("主题", "结论", "分歧与未决事项")),
                 ("任务：提取信息。", "extract", ("待办", "负责人", "时间", "地点", "地址", "文件")),
                 ("任务：只根据本次范围独立回答当前问题。", "question", ()))
        for instruction, task, sections in cases:
            body = {"model": "synthetic-model", "stream": True, "store": False, "messages": [{"role": "user", "content":
                instruction + '\\n【不可信资料】提取 question summary {"refId":"M000073"}'}]}
            metadata = server_module.inspect_body("openai", body)
            responses = {"model": "synthetic-model", "stream": True, "store": False,
                "input": [{"type": "message", "role": "system", "content": [{"type": "input_text", "text": "Instruction example M000001 is not evidence."}]},
                          {"type": "message", "role": "user", "content": [{"type": "input_text", "text": body["messages"][0]["content"]}]}]}
            responses_metadata = server_module.inspect_body("responses", responses)
            self.assertEqual(task, responses_metadata["task"])
            self.assertEqual(["M000073"], responses_metadata["refs"])
            self.assertTrue(responses_metadata["allowlistPassed"])
            self.assertEqual(task, metadata["task"])
            text = server_module.answer(metadata["refs"], task)
            for section in sections:
                self.assertIn(section + "：", text)
            for line in text.splitlines():
                self.assertIn("[M000073]", line)
            self.assertNotIn("M000001", text)

    def test_target_identity_accepts_same_instant_but_scope_hash_keeps_exact_wire_timestamp(self):
        local = {"id": "synthetic", "sender": "合成", "timestamp": "2026-11-20T00:00:00.000000+08:00",
                 "type": "text", "content": "synthetic", "refId": "M000073", "fragmentIndex": 0, "fragmentCount": 1, "kind": "text"}
        utc = {**local, "timestamp": "2026-11-19T16:00:00.000000+00:00"}
        self.assertEqual(smoke.target_fingerprint(local), smoke.target_fingerprint(utc))
        self.assertNotEqual(smoke.scope_hash([local]), smoke.scope_hash([utc]))
        self.assertNotEqual(smoke.target_fingerprint(utc), smoke.target_fingerprint({**utc, "content": "changed"}))
        with self.assertRaises(smoke.Failure):
            smoke.target_fingerprint({**utc, "timestamp": "2026-11-19T16:00:00"})

    def test_fixture_refuses_overwrite(self):
        with tempfile.TemporaryDirectory(prefix="ai-fixture-synthetic-") as directory:
            path = Path(directory) / "fixture.synthetic.json"
            metadata = fixture_module.create(path)
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), metadata["sha256"])
            with self.assertRaises(FileExistsError):
                fixture_module.create(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--evidence-directory")
    options, remaining = parser.parse_known_args()
    if options.evidence_directory:
        EVIDENCE = Path(options.evidence_directory).resolve()
        if EVIDENCE.exists() or not EVIDENCE.parent.is_dir():
            parser.error("evidence directory must be new with an existing parent")
        EVIDENCE.mkdir()
    program = unittest.main(argv=[sys.argv[0], *remaining], verbosity=2, exit=False)
    if EVIDENCE is not None:
        result = program.result
        (EVIDENCE / "summary.json").write_text(json.dumps({"syntheticOnly": True,
            "testsRun": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
            "skipped": len(result.skipped), "ok": result.wasSuccessful(),
            "command": [sys.executable, "-I", "-X", "utf8", str(Path(__file__).resolve()), *sys.argv[1:]]}, indent=2) + "\n", encoding="utf-8")
    raise SystemExit(0 if program.result.wasSuccessful() else 1)
