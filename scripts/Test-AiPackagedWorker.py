#!/usr/bin/env python3
"""Fail-closed, synthetic stdio acceptance for an explicitly selected worker.

Default: require <publish-directory>/worker/WechatMemory.Worker.exe and app EXE.
No src/.venv fallback. --source-worker/--python is a separately labelled diagnostic.
No real WeChat, API traffic, media, exports or imported user files are accessed.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time

LIMIT = 512 * 1024
UTC8 = timezone(timedelta(hours=8))
STAGES = ["capabilities", "demo-preview-row-token", "offline-import", "normal-preview-row-tokens", "cursor-preview-row-token",
          "prepare-continuations", "full-pages-counts-hash", "evidence-all-fragments", "context-target-fingerprint",
          "invalid-reference-rejected", "selection-from-normal-tokens", "release-idempotent", "release-preparing",
          "source-switch-invalidation", "shutdown-natural-exit"]


class Failure(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def need(condition, code):
    if not condition:
        raise Failure(code)


def sha_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_fragment(fragment):
    # Independently implemented from the frozen wire spec, NOT worker import.
    return (fragment["refId"] + "\n" + str(fragment["fragmentIndex"]) + "\n" + str(fragment["fragmentCount"]) + "\n" +
        fragment["sender"] + "\n" + fragment["timestamp"] + "\n" + fragment["kind"] + "\n" + fragment["content"] + "\n" +
        (fragment.get("transcript") or "")).encode("utf-8")


def scope_hash(fragments):
    digest = hashlib.sha256()
    for fragment in fragments:
        raw = canonical_fragment(fragment)
        digest.update(str(len(raw)).encode("ascii") + b":" + raw)
    return digest.hexdigest()


def target_fingerprint(item):
    # Worker identity fields, independently checked against our generated fixture.
    digest = hashlib.sha256()
    stamp = datetime.fromisoformat(item["timestamp"])
    need(stamp.utcoffset() is not None, "NAIVE_TARGET_TIMESTAMP")
    for value in (item["id"], item["sender"], stamp.astimezone(timezone.utc).isoformat(), item.get("kind", item.get("type")), item["content"], item.get("transcript"), item.get("replyTo", item.get("reply_to"))):
        raw = b"N" if value is None else (type(value).__name__ + ":" + str(value)).encode("utf-8", errors="replace")
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
    return digest.hexdigest()


def fixture_module():
    path = Path(__file__).with_name("New-AiSyntheticFixture.py")
    spec = importlib.util.spec_from_file_location("ai_synthetic_fixture", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def expected_messages(data):
    result = []
    for original in data["conversations"][0]["messages"]:
        item = dict(original)
        stamp = datetime.fromisoformat(item["timestamp"]).astimezone(UTC8)
        # Search/AI wire emits a fixed microsecond timestamp; hash it verbatim.
        item["timestamp"] = stamp.isoformat(timespec="microseconds")
        if "2026-11-20" <= stamp.date().isoformat() <= "2026-11-21":
            result.append(item)
    return sorted(result, key=lambda item: datetime.fromisoformat(item["timestamp"]))


class Rpc:
    def __init__(self, command, directory, report, timeout):
        self.timeout = timeout
        self.report = report
        self.sequence = 0
        self.lines = queue.Queue(maxsize=128)
        self.stderr_digest = hashlib.sha256()
        self.stderr_bytes = 0
        # Only OS bootstrapping variables are inherited, no provider/user config.
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "COMSPEC") if key in os.environ}
        for key, child in (("TEMP", "temp"), ("TMP", "temp"), ("LOCALAPPDATA", "local"), ("APPDATA", "roaming"), ("USERPROFILE", "home"), ("HOME", "home")):
            env[key] = str(directory / child)
        env["WECHAT_MEMORY_TEMP_ROOT"] = str(directory / "temp" / "worker-owned")
        self.process = subprocess.Popen(command, cwd=directory, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        report["workerPid"] = self.process.pid
        report["workerStartedUtc"] = datetime.now(timezone.utc).isoformat()
        self.stdout_thread = threading.Thread(target=self._stdout, daemon=True)
        self.stderr_thread = threading.Thread(target=self._stderr, daemon=True)
        self.stdout_thread.start()
        self.stderr_thread.start()

    def _stdout(self):
        try:
            while True:
                line = self.process.stdout.readline(LIMIT + 1)
                self.lines.put(line, timeout=5)
                if not line or len(line) > LIMIT:
                    return
        except (OSError, queue.Full):
            pass

    def _stderr(self):
        try:
            while True:
                raw = self.process.stderr.read(65536)
                if not raw:
                    break
                self.stderr_bytes += len(raw)
                self.stderr_digest.update(raw)
        except OSError:
            pass

    def call(self, command, payload, expected_error=None):
        need(self.process.poll() is None, "WORKER_EXITED_EARLY")
        self.sequence += 1
        identifier = "ai-smoke-" + str(self.sequence)
        raw = (json.dumps({"protocolVersion": 1, "requestId": identifier, "type": "request", "command": command, "payload": payload}, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        need(len(raw) <= LIMIT, "REQUEST_OVER_512K")
        try:
            self.process.stdin.write(raw)
            self.process.stdin.flush()
        except OSError:
            raise Failure("STDIN_CLOSED") from None
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                line = self.lines.get(timeout=max(0.001, deadline-time.monotonic()))
            except queue.Empty:
                raise Failure("RPC_TIMEOUT") from None
            need(bool(line), "STDOUT_EOF")
            self.report["maximumJsonlBytes"] = max(self.report["maximumJsonlBytes"], len(line))
            need(len(line) <= LIMIT and line.endswith(b"\n"), "RESPONSE_OVER_512K_OR_PARTIAL")
            try:
                value = json.loads(line)
            except (ValueError, UnicodeError):
                raise Failure("INVALID_JSONL") from None
            need(value.get("protocolVersion") == 1 and value.get("requestId") == identifier, "RESPONSE_ID_OR_VERSION")
            if value.get("type") == "event":
                need(time.monotonic() < deadline, "RPC_TIMEOUT")
                continue
            need(value.get("type") == "response" and type(value.get("ok")) is bool, "RESPONSE_ENVELOPE")
            self.report["rpcCount"] = self.sequence
            code = value.get("error", {}).get("code", "")
            if expected_error is not None:
                need(not value["ok"] and code in expected_error, "EXPECTED_REJECTION_NOT_OBSERVED")
                return code
            if not value["ok"]:
                # Log only bounded known-safe error code syntax, never error.message.
                raise Failure("WORKER_" + code if isinstance(code, str) and re.fullmatch(r"[A-Z_]{1,64}", code) else "WORKER_REJECTED")
            return value["result"]

    def cleanup(self):
        p = self.process
        clean = self.report["cleanup"]
        if p.poll() is None:
            try:
                result = self.call("shutdown", {})
                clean["shutdownAcknowledged"] = result.get("shutdown") is True
            except Exception:
                clean["shutdownAcknowledged"] = False
        try:
            if p.stdin and not p.stdin.closed:
                p.stdin.close()
            p.wait(timeout=15)
            clean["naturalExit"] = True
        except subprocess.TimeoutExpired:
            clean["forcedTermination"] = True
            p.kill()  # Only this Popen handle, never name/PID scans or process-tree kill.
            p.wait(timeout=5)
        self.stdout_thread.join(timeout=2)
        self.stderr_thread.join(timeout=2)
        clean["exitCode"] = p.returncode
        clean["remainingOwnedProcesses"] = 0 if p.poll() is not None else 1
        clean["stderrBytes"] = self.stderr_bytes
        clean["stderrSha256"] = self.stderr_digest.hexdigest()
        clean["passed"] = clean["shutdownAcknowledged"] and clean["naturalExit"] and not clean["forcedTermination"] and clean["exitCode"] == 0 and clean["remainingOwnedProcesses"] == 0
        for pipe in (p.stdout, p.stderr):
            pipe.close()


class Suite:
    def __init__(self, rpc, report, fixture, data):
        self.rpc, self.report, self.fixture, self.data = rpc, report, fixture, data
        self.current = None

    def stage(self, name):
        self.current = next(check for check in self.report["tests"] if check["id"] == name)
        self.current["status"] = "running"

    def passed(self, **evidence):
        self.current.update(status="passed", evidence=evidence)

    def prepare(self, base, **selection):
        value = self.rpc.call("prepare_ai_scope", {**base, "conversationId": "ai-synthetic-main", "mode": "selection" if selection else "conversation",
            "startDate": None if selection else "2026-11-20", "endDate": None if selection else "2026-11-21", "includeTranscripts": True, **selection})
        steps = 1
        while value.get("status") == "preparing":
            need(steps < 100, "PREPARE_CONTINUATION_LIMIT")
            value = self.rpc.call("prepare_ai_scope", {**base, "prepareId": value["prepareId"], "continuationToken": value["continuationToken"]})
            steps += 1
        need(value.get("status") == "ready" and isinstance(value.get("manifest"), dict), "PREPARE_NOT_READY")
        return value["manifest"], steps

    def pages(self, base, scope, refs=None, limit=100):
        items, seen, cursor, count = [], set(), None, 0
        while True:
            payload = {**base, "scopeId": scope, "limit": limit, "cursor": cursor}
            if refs is not None:
                payload["refIds"] = refs
            page = self.rpc.call("get_ai_scope_page", payload)
            need(page.get("scopeId") == scope and page.get("sourceSessionId") == base["sourceSessionId"], "PAGE_SCOPE_BINDING")
            need(isinstance(page.get("items"), list) and len(page["items"]) <= limit, "PAGE_ITEMS")
            items.extend(page["items"])
            count += 1
            need(count <= 10000, "PAGE_COUNT_LIMIT")
            cursor = page.get("nextCursor")
            if cursor is None:
                break
            need(bool(page["items"]) and cursor not in seen, "EMPTY_OR_REPEATED_PAGE")
            seen.add(cursor)
        return items, count

    def run(self):
        rpc, report = self.rpc, self.report
        self.stage("capabilities")
        hello = rpc.call("hello", {})
        capabilities = {"ai_scope_v1", "message_row_refs_v1"}
        need(hello.get("protocolVersion") == 1 and capabilities <= set(hello.get("capabilities", [])), "MISSING_GLOBAL_CAPABILITIES")
        for source in ("demo", "offline"):
            need(capabilities <= set(hello.get("sourceCapabilities", {}).get(source, [])), "MISSING_SOURCE_CAPABILITIES")
        self.passed(sources=["demo", "offline"])

        self.stage("demo-preview-row-token")
        listing = rpc.call("list_conversations", {"source": "demo"})
        preview = rpc.call("get_messages", {"source": "demo", "conversationId": "ai-synthetic-main", "offset": 0, "limit": 2})
        need(len(preview["items"]) == 2 and all(isinstance(item.get("rowToken"), str) and item["rowToken"] for item in preview["items"]), "DEMO_PREVIEW_ROW_TOKEN")
        self.passed(count=2)

        self.stage("offline-import")
        imported = rpc.call("import_json", {"path": str(self.fixture)})
        need(imported.get("source") == "offline" and imported.get("messageCount") == 1104 and imported.get("conversationCount") == 2, "IMPORT_COUNTS")
        base = {"source": "offline", "sourceSessionId": imported["sourceSessionId"]}
        self.passed(conversations=2, messages=1104)

        self.stage("normal-preview-row-tokens")
        preview = rpc.call("get_messages", {"source": "offline", "conversationId": "ai-synthetic-main", "startDate": "2026-11-20", "endDate": "2026-11-21", "offset": 0, "limit": 50})
        need(preview.get("total") == 1101 and len(preview["items"]) == 50, "NORMAL_PREVIEW_COUNTS")
        tokens = [item.get("rowToken") for item in preview["items"]]
        need(all(isinstance(token, str) and token for token in tokens) and len(set(tokens)) == 50, "NORMAL_PREVIEW_ROW_TOKENS")
        self.passed(count=50, total=1101)

        self.stage("cursor-preview-row-token")
        cursor_page = rpc.call("get_messages_page", {**base, "conversationId": "ai-synthetic-main", "startDate": "2026-11-20", "endDate": "2026-11-21", "order": "asc", "limit": 50})
        need(len(cursor_page["items"]) == 50 and all(item.get("rowToken") for item in cursor_page["items"]), "CURSOR_PREVIEW_ROW_TOKEN")
        self.passed(count=50)

        self.stage("prepare-continuations")
        manifest, steps = self.prepare(base)
        scope = manifest["scopeId"]
        need(steps > 1 and manifest.get("rangeComplete") is True and manifest.get("totalMessages") == 1101 and manifest.get("sourceSessionId") == base["sourceSessionId"], "PREPARE_COUNTS_OR_CONTINUATIONS")
        need(manifest.get("source") == "offline" and manifest.get("mode") == "conversation" and manifest.get("conversation", {}).get("id") == "ai-synthetic-main", "MANIFEST_BINDING")
        need(manifest.get("coverage", {}).get("complete") is True and manifest["coverage"].get("partialMessages") == 0, "SYNTHETIC_COVERAGE")
        self.passed(steps=steps, totalMessages=manifest["totalMessages"], totalFragments=manifest["totalFragments"])

        self.stage("full-pages-counts-hash")
        fragments, pages = self.pages(base, scope)
        need(len(fragments) == manifest["totalFragments"] and len(fragments) > manifest["totalMessages"], "FRAGMENT_COUNT_OR_LONG_SPLIT")
        expected = expected_messages(self.data)
        grouped = {}
        allowed = {"refId", "fragmentIndex", "fragmentCount", "sender", "timestamp", "kind", "content", "transcript"}
        for fragment in fragments:
            need(set(fragment) <= allowed and re.fullmatch(r"M[0-9]{6}", fragment["refId"]) is not None, "FRAGMENT_ALLOWLIST")
            grouped.setdefault(fragment["refId"], []).append(fragment)
        need(list(grouped) == [f"M{i:06d}" for i in range(1, 1102)], "REFERENCE_ORDER_OR_COUNTS")
        expected_hash_fragments = []
        for message, parts in zip(expected, grouped.values()):
            need([part["fragmentIndex"] for part in parts] == list(range(len(parts))) and all(part["fragmentCount"] == len(parts) for part in parts), "FRAGMENT_SEQUENCE")
            need("".join(part["content"] for part in parts) == message["content"] and "".join(part.get("transcript") or "" for part in parts) == (message.get("transcript") or ""), "FRAGMENT_CONTENT_LOSS_OR_RANGE")
            for part in parts:
                differences = [field for field, expected_value in (("sender", message["sender"]), ("kind", message["type"])) if part[field] != expected_value]
                # Source identity uses the same timezone-aware instant; wire spelling may be
                # UTC rather than the fixture's UTC+08. Hashing below still uses exact wire text.
                if datetime.fromisoformat(part["timestamp"]) != datetime.fromisoformat(message["timestamp"]):
                    differences.append("timestamp")
                if differences:
                    self.current["failureDetails"] = {"messageOrdinal": len(expected_hash_fragments) + 1, "differentFields": differences,
                        "timestampSameInstant": datetime.fromisoformat(part["timestamp"]) == datetime.fromisoformat(message["timestamp"])}
                    raise Failure("FRAGMENT_METADATA")
            # Build expected canonical bytes from generated message + observed split boundaries.
            # Boundary sizes may vary; counts, exact concatenation, indexes and metadata cannot.
            content_pos = transcript_pos = 0
            for part in parts:
                expected_part = {"refId": part["refId"], "fragmentIndex": part["fragmentIndex"], "fragmentCount": len(parts),
                    "sender": message["sender"], "timestamp": part["timestamp"], "kind": message["type"],
                    "content": message["content"][content_pos:content_pos+len(part["content"])],
                    "transcript": (message.get("transcript") or "")[transcript_pos:transcript_pos+len(part.get("transcript") or "")]}
                content_pos += len(part["content"])
                transcript_pos += len(part.get("transcript") or "")
                expected_hash_fragments.append(expected_part)
        computed = scope_hash(fragments)
        need(re.fullmatch(r"[0-9a-f]{64}", manifest["scopeHash"]) is not None and computed == manifest["scopeHash"] == scope_hash(expected_hash_fragments), "FROZEN_SCOPE_HASH")
        text_bytes = sum(len(part["content"].encode("utf-8")) + len((part.get("transcript") or "").encode("utf-8")) for part in fragments)
        need(text_bytes == manifest["textBytes"], "FROZEN_TEXT_BYTES")
        self.passed(messages=len(grouped), fragments=len(fragments), pages=pages, textBytes=text_bytes, scopeHash=computed)

        self.stage("evidence-all-fragments")
        long_ref = next(ref for ref, parts in grouped.items() if len(parts) > 1)
        refs = [next(iter(grouped)), long_ref, next(reversed(grouped))]
        evidence, evidence_pages = self.pages(base, scope, refs, limit=1)
        expected_evidence = [part for part in fragments if part["refId"] in refs]
        need(evidence == expected_evidence and evidence_pages == len(evidence), "EVIDENCE_MISSING_OR_EXTRA_FRAGMENTS")
        self.passed(referenceCount=3, fragments=len(evidence), pages=evidence_pages, evidenceHash=scope_hash(evidence))

        self.stage("context-target-fingerprint")
        index = 73
        ref = f"M{index+1:06d}"
        context = rpc.call("get_ai_message_context", {**base, "scopeId": scope, "refId": ref, "before": 2, "after": 2})
        need(context.get("scopeId") == scope and context.get("refId") == ref and context.get("sourceSessionId") == base["sourceSessionId"], "CONTEXT_BINDING")
        focus = context.get("focusIndex")
        need(type(focus) is int and 0 <= focus < len(context["items"]), "CONTEXT_FOCUS")
        actual = context["items"][focus]
        expected_target = expected[index]
        need(target_fingerprint(actual) == target_fingerprint(expected_target), "CONTEXT_TARGET_FINGERPRINT")
        need(len(context["items"]) == 5, "CONTEXT_NEIGHBOURS")
        self.passed(targetFingerprint=target_fingerprint(actual), neighbours=4,
            boundary="Immutable offline reread/fingerprint path + independent target equality; mutable live database tamper is not exercised.")

        self.stage("invalid-reference-rejected")
        code = rpc.call("get_ai_message_context", {**base, "scopeId": scope, "refId": "M999999", "before": 0, "after": 0}, {"AI_INVALID_REFERENCE"})
        self.passed(code=code)

        self.stage("selection-from-normal-tokens")
        selected_indices = [0, 10, 49]
        selected_manifest, _ = self.prepare(base, rowTokens=[tokens[index] for index in selected_indices])
        selected, _ = self.pages(base, selected_manifest["scopeId"])
        need(selected_manifest["totalMessages"] == 3 and len(selected) == 3, "SELECTION_COUNTS")
        need([item["content"] for item in selected] == [expected[index]["content"] for index in selected_indices], "SELECTION_TARGETS")
        self.passed(messages=3, scopeHash=scope_hash(selected))

        self.stage("release-idempotent")
        for _ in range(2):
            released = rpc.call("release_ai_scope", {**base, "scopeId": selected_manifest["scopeId"]})
            need(released.get("released") is True, "RELEASE_NOT_TRUE")
        code = rpc.call("get_ai_scope_page", {**base, "scopeId": selected_manifest["scopeId"], "cursor": None, "limit": 1}, {"AI_SCOPE_EXPIRED"})
        self.passed(releases=2, subsequentReadError=code)

        self.stage("release-preparing")
        preparing = rpc.call("prepare_ai_scope", {**base, "conversationId": "ai-synthetic-main", "mode": "conversation", "startDate": None, "endDate": None, "includeTranscripts": False})
        need(preparing.get("status") == "preparing", "CANCELLABLE_PREPARE_NOT_OBSERVED")
        for _ in range(2):
            need(rpc.call("release_ai_scope", {**base, "prepareId": preparing["prepareId"]}).get("released") is True, "PREPARATION_RELEASE")
        code = rpc.call("prepare_ai_scope", {**base, "prepareId": preparing["prepareId"], "continuationToken": preparing["continuationToken"]}, {"AI_SCOPE_EXPIRED"})
        self.passed(releases=2, continuationError=code)

        self.stage("source-switch-invalidation")
        switched = rpc.call("import_json", {"path": str(self.fixture)})
        need(switched["sourceSessionId"] != base["sourceSessionId"], "SOURCE_EPOCH_NOT_CHANGED")
        errors = []
        errors.append(rpc.call("get_ai_scope_page", {**base, "scopeId": scope, "cursor": None, "limit": 1}, {"SOURCE_SESSION_CHANGED", "AI_SCOPE_STALE"}))
        new_base = {"source": "offline", "sourceSessionId": switched["sourceSessionId"]}
        errors.append(rpc.call("get_ai_message_context", {**new_base, "scopeId": scope, "refId": ref, "before": 0, "after": 0}, {"AI_SCOPE_EXPIRED", "AI_SCOPE_STALE"}))
        for _ in range(2):
            need(rpc.call("release_ai_scope", {**base, "scopeId": scope}).get("released") is True, "STALE_RELEASE_NOT_SAFE")
        errors.append(rpc.call("prepare_ai_scope", {**new_base, "conversationId": "ai-synthetic-main", "mode": "selection", "startDate": None, "endDate": None, "includeTranscripts": False, "rowTokens": [tokens[0]]}, {"AI_SELECTION_EXPIRED", "AI_SCOPE_STALE"}))
        self.passed(rejectedOperations=3, codes=errors, staleReleaseIdempotent=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--publish-directory")
    mode.add_argument("--source-worker", help="explicit source-only diagnostic, NEVER packaged acceptance")
    parser.add_argument("--python", help="required only with --source-worker")
    parser.add_argument("--test-directory", required=True, help="must not exist")
    parser.add_argument("--timeout-seconds", type=float, default=30)
    args = parser.parse_args(argv)
    directory = Path(args.test_directory).resolve()
    if directory.exists() or not directory.parent.is_dir():
        parser.error("test directory must be new with an existing parent")
    if not 1 <= args.timeout_seconds <= 120 or (bool(args.source_worker) != bool(args.python)):
        parser.error("source requires explicit python; timeout must be 1..120 seconds")
    directory.mkdir()
    for child in ("temp", "local", "roaming", "home"):
        (directory / child).mkdir()
    report = {"schemaVersion": 1, "syntheticOnly": True, "mode": "packaged" if args.publish_directory else "source-only-diagnostic",
        "ok": False, "packagedPassed": False, "startedUtc": datetime.now(timezone.utc).isoformat(), "workerPath": None, "workerSha256": None,
        "appPath": None, "appSha256": None, "workerPid": None, "rpcCount": 0, "maximumJsonlBytes": 0,
        "tests": [{"id": stage, "status": "unverified"} for stage in STAGES],
        "cleanup": {"shutdownAcknowledged": False, "naturalExit": False, "forcedTermination": False, "passed": False},
        "unverified": ["Native UI/provider HTTP integration", "real services / real WeChat / credentials / DPAPI", "mutable live database fingerprint tamper", "clean machine / installer / signatures", "physical memory erasure"]}
    rpc = suite = None
    try:
        module = fixture_module()
        fixture_path = directory / "chat.synthetic.json"
        metadata = module.create(fixture_path)
        data = module.fixture()
        report["fixtureSha256"] = metadata["sha256"]
        if args.publish_directory:
            publish = Path(args.publish_directory).resolve(strict=True)
            need(not ({"src", ".venv"} & set(publish.parts)), "SOURCE_LAYOUT_NOT_A_PACKAGE")
            worker = (publish / "worker" / "WechatMemory.Worker.exe").resolve(strict=True)
            app = (publish / "WeChat-History.exe").resolve(strict=True)
            need(worker.is_relative_to(publish) and app.is_relative_to(publish), "PACKAGE_PATH_ESCAPE")
            report.update(appPath=str(app), appSha256=sha_file(app))
            command = [str(worker), "--demo", str(fixture_path)]
            for artifact in ("README.md", "THIRD_PARTY_NOTICES.md", "LICENSE", "LICENSES", "docs", "使用说明.md"):
                need((publish / artifact).exists(), "PACKAGE_DOCUMENTATION_MISSING")
        else:
            worker = Path(args.source_worker).resolve(strict=True)
            python = Path(args.python).resolve(strict=True)
            command = [str(python), "-I", "-X", "utf8", str(worker), "--demo", str(fixture_path)]
        report.update(workerPath=str(worker), workerSha256=sha_file(worker), commandKind="direct-packaged-executable" if args.publish_directory else "explicit-python-isolated-source")
        rpc = Rpc(command, directory, report, args.timeout_seconds)
        suite = Suite(rpc, report, fixture_path, data)
        suite.run()
    except Failure as error:
        report["failureCode"] = error.code
        if suite and suite.current:
            suite.current.update(status="failed", code=error.code)
    except Exception:
        report["failureCode"] = "SMOKE_INFRASTRUCTURE_FAILURE"
        if suite and suite.current:
            suite.current.update(status="failed", code="SMOKE_INFRASTRUCTURE_FAILURE")
    finally:
        if rpc:
            try:
                rpc.cleanup()
            except Exception:
                report["cleanup"]["passed"] = False
                report["cleanup"]["errorCode"] = "OWNED_PROCESS_CLEANUP_FAILED"
            shutdown = next(check for check in report["tests"] if check["id"] == "shutdown-natural-exit")
            shutdown.update(status="passed" if report["cleanup"]["passed"] else "failed", evidence=report["cleanup"])
        report["ok"] = all(check["status"] == "passed" for check in report["tests"]) and report["cleanup"]["passed"] and "failureCode" not in report
        report["packagedPassed"] = report["ok"] and report["mode"] == "packaged"
        report["scriptExitCode"] = 0 if report["ok"] else 1
        report["completedUtc"] = datetime.now(timezone.utc).isoformat()
        path = directory / "report.json"
        with path.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        print(json.dumps({"ok": report["ok"], "mode": report["mode"], "packagedPassed": report["packagedPassed"], "report": str(path), "scriptExitCode": report["scriptExitCode"]}, ensure_ascii=False))
    return report["scriptExitCode"]


if __name__ == "__main__":
    raise SystemExit(main())
