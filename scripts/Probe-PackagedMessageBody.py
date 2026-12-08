"""Packaging acceptance probe: verify the PACKAGED worker executable implements
the bounded-reading get_message_body protocol end to end.

This exercises the shipped WechatMemory.Worker.exe in demo mode over the real
stdio wire envelope (protocolVersion/requestId/type). A PyInstaller bundle that
silently lost wechat_memory.message_bodies (or any of its dependencies) would
fail here even though ordinary paging still works, because plain demo paging
never imports the chunking module paths this command requires.

Checks:
  1. hello advertises message_body_chunks and returns sourceSessionId
  2. demo conversation listing + paging work in the bundle
  3. get_message_body reconstructs a >24 KB body exactly across multiple chunks
     (nextOffset chaining until null), with totalCharacters accurate
  4. a wrong bodyHash is rejected with MESSAGE_BODY_CHANGED
  5. a tampered rowToken is rejected with MESSAGE_REFERENCE_*
  6. an out-of-range offset is a clean INVALID_ARGUMENT, never a crash
  7. an unknown command is rejected with UNKNOWN_COMMAND (strict dispatcher)

Usage: python -I -B -X utf8 scripts/Probe-PackagedMessageBody.py
    --worker-exe <path> --test-directory <fresh dir>
"""

import argparse
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

BODY = "长正文验收探针正文。" * 2400  # ~21600 Unicode scalars, spans several 8192 chunks
CONVERSATION = "probe-packaged-body"
LIMIT = 512 * 1024


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker-exe", required=True, type=Path)
    parser.add_argument("--test-directory", required=True, type=Path)
    args = parser.parse_args()

    root = args.test_directory.resolve()
    if root.exists():
        print("test directory must not already exist; evidence is retained", file=sys.stderr)
        return 2
    root.mkdir(parents=True)
    for child in ("temp", "local", "roaming", "home"):
        (root / child).mkdir()

    report = {"schemaVersion": 1, "passed": False, "checks": []}
    checks = report["checks"]

    def check(name, ok, detail=""):
        checks.append({"id": name, "status": "passed" if ok else "failed", "detail": detail})
        if not ok:
            raise AssertionError(name + (": " + detail if detail else ""))

    demo = {
        "version": 1,
        "conversations": [{
            "id": CONVERSATION,
            "name": "打包正文探针会话",
            "kind": "direct",
            "messages": [
                {"id": "m1", "sender": "甲", "timestamp": "2026-12-01T09:00:00+08:00",
                 "content": "短消息", "type": "text"},
                {"id": "m2", "sender": "乙", "timestamp": "2026-12-01T09:01:00+08:00",
                 "content": BODY, "type": "text"},
            ],
        }],
    }
    demo_path = root / "demo.json"
    demo_path.write_text(json.dumps(demo, ensure_ascii=False), encoding="utf-8")

    # Minimal OS-inherited environment, mirroring the release smoke harness.
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "COMSPEC") if key in os.environ}
    for key, child in (("TEMP", "temp"), ("TMP", "temp"), ("LOCALAPPDATA", "local"),
                       ("APPDATA", "roaming"), ("USERPROFILE", "home"), ("HOME", "home")):
        env[key] = str(root / child)
    env["WECHAT_MEMORY_TEMP_ROOT"] = str(root / "temp" / "worker-owned")

    process = subprocess.Popen([str(args.worker_exe.resolve()), "--demo", str(demo_path)],
                               cwd=root, env=env, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    lines, stderr_chunks = queue.Queue(), []
    threading.Thread(target=lambda: [lines.put(line) for line in process.stdout] or lines.put(None), daemon=True).start()
    threading.Thread(target=lambda: stderr_chunks.extend(iter(lambda: process.stderr.read(4096), b"")), daemon=True).start()

    sequence = 0

    def read_response(identifier, timeout=30):
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = lines.get(timeout=max(0.001, deadline - time.monotonic()))
            except queue.Empty:
                raise AssertionError("RPC_TIMEOUT; stderr tail: " + b"".join(stderr_chunks)[-800:].decode("utf-8", "replace"))
            if not line:
                raise AssertionError("STDOUT_EOF; stderr tail: " + b"".join(stderr_chunks)[-800:].decode("utf-8", "replace"))
            value = json.loads(line)
            if value.get("type") == "event" or value.get("requestId") != identifier:
                continue
            return value

    def call(command, payload=None, expected_ok=True):
        nonlocal sequence
        sequence += 1
        identifier = f"probe-{sequence}"
        raw = (json.dumps({"protocolVersion": 1, "requestId": identifier, "type": "request",
                           "command": command, "payload": payload or {}},
                          ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(raw) > LIMIT:
            raise AssertionError("request over 512K")
        process.stdin.write(raw)
        process.stdin.flush()
        response = read_response(identifier)
        if expected_ok and not response.get("ok"):
            raise AssertionError(f"{command} rejected: {json.dumps(response.get('error'), ensure_ascii=False)[:400]}")
        return response

    try:
        hello = call("hello")["result"]
        check("hello-capabilities", "message_body_chunks" in hello.get("capabilities", []),
              str(sorted(hello.get("capabilities", [])))[:300])
        session = hello.get("sourceSessionId")
        check("source-session-present", isinstance(session, str) and bool(session))

        listing = call("list_conversations", {"source": "demo"})["result"]
        check("conversation-listed", any(item["id"] == CONVERSATION for item in listing["items"]))

        page = call("get_messages", {"source": "demo", "conversationId": CONVERSATION,
                                     "offset": 0, "limit": 10})["result"]
        item = next((x for x in page["items"] if x["id"] == "m2"), None)
        check("long-item-present", item is not None)
        check("wire-content-full", item.get("content") == BODY,
              f"len={len(item.get('content') or '')}")  # plain paging carries full content by contract; chunking governs UI projection
        token = item.get("rowToken")
        check("row-token-present", isinstance(token, str) and bool(token))

        expected_hash = hashlib.sha256(BODY.encode("utf-8")).hexdigest()

        # Reconstruct across chunks via nextOffset chaining.
        chunks, offset, total = [], 0, None
        while True:
            piece = call("get_message_body", {
                "source": "demo", "sourceSessionId": session, "rowToken": token,
                "field": "content", "bodyHash": expected_hash, "offset": offset, "limit": 8192,
            })["result"]
            chunks.append(piece["text"])
            total = piece["totalCharacters"]
            if piece.get("nextOffset") is None:
                break
            if piece["nextOffset"] <= offset or len(chunks) > 64:
                raise AssertionError("chunk chaining did not progress")
            offset = piece["nextOffset"]
        reconstructed = "".join(chunks)
        check("body-roundtrip-exact", reconstructed == BODY,
              f"reconstructed={len(reconstructed)} expected={len(BODY)} chunks={len(chunks)}")
        check("total-accurate", total == len(BODY), f"totalCharacters={total}")
        check("multi-chunk", len(chunks) >= 2, f"chunks={len(chunks)}")

        # Tampered hash must be refused before any slicing.
        bad = call("get_message_body", {"source": "demo", "sourceSessionId": session, "rowToken": token,
                                        "field": "content", "bodyHash": "0" * 64, "offset": 0, "limit": 100},
                   expected_ok=False)
        check("wrong-hash-rejected", bad.get("error", {}).get("code") == "MESSAGE_BODY_CHANGED",
              json.dumps(bad.get("error", {}), ensure_ascii=False)[:200])

        # Tampered token must be refused.
        tampered = token[:-1] + ("0" if token[-1] != "0" else "1")
        bad2 = call("get_message_body", {"source": "demo", "sourceSessionId": session, "rowToken": tampered,
                                         "field": "content", "bodyHash": expected_hash, "offset": 0, "limit": 100},
                    expected_ok=False)
        check("tampered-token-rejected", bad2.get("error", {}).get("code", "").startswith("MESSAGE_REFERENCE"),
              json.dumps(bad2.get("error", {}), ensure_ascii=False)[:200])

        # Out-of-range offset: clean argument error, no crash.
        beyond = call("get_message_body", {"source": "demo", "sourceSessionId": session, "rowToken": token,
                                           "field": "content", "bodyHash": expected_hash,
                                           "offset": len(BODY) + 5, "limit": 10}, expected_ok=False)
        check("offset-beyond-end-invalid", beyond.get("error", {}).get("code") == "INVALID_ARGUMENT",
              json.dumps(beyond.get("error", {}), ensure_ascii=False)[:200])

        # Missing bodyHash must be a validation error (contract requires it).
        missing = call("get_message_body", {"source": "demo", "sourceSessionId": session, "rowToken": token,
                                            "field": "content", "offset": 0, "limit": 10}, expected_ok=False)
        check("missing-hash-rejected", missing.get("error", {}).get("code") in ("INVALID_ARGUMENT", "MESSAGE_BODY_CHANGED"),
              json.dumps(missing.get("error", {}), ensure_ascii=False)[:200])

        # Foreign payload keys (path smuggling) must be refused.
        smuggle = call("get_message_body", {"source": "demo", "sourceSessionId": session, "rowToken": token,
                                            "field": "content", "bodyHash": expected_hash, "offset": 0, "limit": 10,
                                            "path": "C:/Windows/win.ini"}, expected_ok=False)
        check("path-smuggling-rejected", smuggle.get("error", {}).get("code") == "INVALID_ARGUMENT",
              json.dumps(smuggle.get("error", {}), ensure_ascii=False)[:200])

        unknown = call("definitely_not_a_command", {}, expected_ok=False)
        check("unknown-command-rejected", unknown.get("error", {}).get("code") == "UNKNOWN_COMMAND",
              json.dumps(unknown.get("error", {}), ensure_ascii=False)[:200])

        # Clean shutdown proves the packaged process exits naturally.
        shutdown = call("shutdown", {})
        check("shutdown-acknowledged", shutdown.get("result", {}).get("shutdown") is True)
        process.stdin.close()
        try:
            process.wait(timeout=15)
            check("natural-exit", process.returncode == 0, f"exit={process.returncode}")
        except subprocess.TimeoutExpired:
            check("natural-exit", False, "did not exit within 15s after shutdown")

        report["passed"] = True
        print(json.dumps({"ok": True, "passed": True, "checks": len(checks)}, ensure_ascii=False))
        return 0
    except AssertionError as error:
        report["error"] = str(error)[:1200]
        print(json.dumps({"ok": False, "error": report["error"][:500]}, ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        try:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
        except Exception:
            pass
        (root / "probe-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
