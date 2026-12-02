"""Synthetic loopback server privacy-contract regression, not product acceptance."""
from __future__ import annotations

import argparse
import http.client
import importlib.util
import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "scripts" / "ai_test_server.py"
spec = importlib.util.spec_from_file_location("ai_synthetic_store_contract", SERVER)
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
EVIDENCE = None
CANARY = "SYNTHETIC-BODY-MUST-NOT-BE-RETAINED"


def body(protocol):
    value = {"model": server.MODEL, "stream": True, "store": False}
    if protocol == "openai":
        value.update(messages=[{"role": "user", "content": "任务：总结 " + CANARY}],
                     max_completion_tokens=128, stream_options={"include_usage": True})
    else:
        value.update(input=[{"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "任务：总结 " + CANARY}]}], max_output_tokens=128)
    return value


class AiSyntheticStoreContractTests(unittest.TestCase):
    def test_positive_allowlist_requires_literal_false_for_both_openai_apis(self):
        for protocol in ("openai", "responses"):
            with self.subTest(protocol=protocol):
                self.assertTrue(server.inspect_body(protocol, body(protocol))["allowlistPassed"])
                for invalid in (True, None, 0, "false", [], {}):
                    with self.assertRaises(ValueError):
                        server.inspect_body(protocol, {**body(protocol), "store": invalid})
                missing = body(protocol)
                del missing["store"]
                with self.assertRaises(ValueError):
                    server.inspect_body(protocol, missing)
                for field in ("unknown_field", "metadata", "tools", "previous_response_id", "background", "conversation"):
                    with self.assertRaises(ValueError):
                        server.inspect_body(protocol, {**body(protocol), field: None})
                history = body(protocol)
                history["messages" if protocol == "openai" else "input"] = [{"role": "assistant", "content": CANARY}]
                with self.assertRaises(ValueError):
                    server.inspect_body(protocol, history)

    def test_http_enforces_storage_and_reports_only_safe_metadata(self):
        with tempfile.TemporaryDirectory(prefix="ai-store-contract-") as temporary:
            directory = Path(temporary)
            report = directory / "report.json"
            process = subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8", str(SERVER),
                "--report", str(report)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            events, ready_queue = [], queue.Queue()
            def read_stdout():
                for line in process.stdout:
                    events.append(line)
                    ready_queue.put(json.loads(line))
            reader = threading.Thread(target=read_stdout, daemon=True)
            reader.start()
            forced = False
            try:
                ready = ready_queue.get(timeout=10)
                self.assertEqual("ready", ready["type"])
                self.assertEqual("127.0.0.1", ready["host"])
                expected = []
                for protocol, path in (("openai", "/v1/chat/completions"), ("responses", "/v1/responses")):
                    missing = body(protocol)
                    del missing["store"]
                    cases = [(body(protocol), 200), ({**body(protocol), "store": True}, 400),
                             (missing, 400), ({**body(protocol), "unknown_field": CANARY}, 400)]
                    for value, status in cases:
                        connection = http.client.HTTPConnection("127.0.0.1", ready["port"], timeout=5)
                        try:
                            connection.request("POST", path, server.json_bytes(value),
                                {"Content-Type": "application/json", "Authorization": "Bearer " + server.CREDENTIAL})
                            response = connection.getresponse()
                            self.assertEqual(status, response.status)
                            response.read()
                        finally:
                            connection.close()
                        expected.append(status == 200)
                process.stdin.write(b'{"command":"shutdown"}\n')
                process.stdin.flush()
                process.stdin.close()
                process.wait(timeout=15)
                reader.join(timeout=5)
                stderr = process.stderr.read()
                self.assertEqual(0, process.returncode)
                self.assertEqual(b"", stderr)
                final = json.loads(report.read_text(encoding="utf-8"))
                self.assertTrue(final["stopped"])
                self.assertEqual(0, final["activeRequests"])
                self.assertEqual((8, 6, 0, []), (final["requestCount"], final["rejectedCount"],
                                               final["controlErrorCount"], final["controlErrors"]))
                self.assertEqual(expected, [r["allowlistPassed"] for r in final["requests"]])
                self.assertEqual(expected, [r["storeDisabled"] for r in final["requests"]])
                for request, accepted in zip(final["requests"], expected):
                    self.assertEqual(accepted, request["historyAbsent"])
                    self.assertEqual(accepted, request["terminalSent"])
                    if accepted:
                        self.assertIn("store", request["allowedFields"])
                        self.assertGreater(request["bodyBytes"], 0)
                        self.assertRegex(request["bodySha256"], "^[a-f0-9]{64}$")
                safe_bytes = report.read_bytes() + b"".join(events) + stderr
                for private in (CANARY, server.CREDENTIAL):
                    self.assertNotIn(private.encode(), safe_bytes)
                if EVIDENCE is not None:
                    (EVIDENCE / "server-report.json").write_bytes(report.read_bytes())
                    (EVIDENCE / "server-stdout.jsonl").write_bytes(b"".join(events))
                    (EVIDENCE / "server-stderr.log").write_bytes(stderr)
            finally:
                if process.poll() is None:
                    try:
                        process.stdin.write(b'{"command":"shutdown"}\n')
                        process.stdin.flush()
                        process.stdin.close()
                        process.wait(timeout=15)
                    except (OSError, ValueError, subprocess.TimeoutExpired):
                        forced = True
                        process.kill()  # Only the Popen handle created by this test.
                        process.wait(timeout=5)
                reader.join(timeout=5)
                for stream in (process.stdin, process.stdout, process.stderr):
                    stream.close()
                if EVIDENCE is not None:
                    if report.exists() and not (EVIDENCE / "server-report.json").exists():
                        (EVIDENCE / "server-report.json").write_bytes(report.read_bytes())
                    (EVIDENCE / "lifecycle.json").write_text(json.dumps({"exitCode": process.returncode,
                        "forcedTermination": forced, "remainingOwnedProcesses": int(process.poll() is None)}, indent=2) + "\n", encoding="utf-8")
                self.assertFalse(forced)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--evidence-directory")
    options, remaining = parser.parse_known_args()
    if options.evidence_directory:
        EVIDENCE = Path(options.evidence_directory).resolve()
        EVIDENCE.mkdir(exist_ok=False)
    result = unittest.main(argv=[sys.argv[0], *remaining], verbosity=2, exit=False).result
    if EVIDENCE is not None:
        (EVIDENCE / "summary.json").write_text(json.dumps({"testsRun": result.testsRun,
            "failures": len(result.failures), "errors": len(result.errors), "ok": result.wasSuccessful(),
            "syntheticOnly": True, "productAcceptance": False}, indent=2) + "\n", encoding="utf-8")
    raise SystemExit(0 if result.wasSuccessful() else 1)
