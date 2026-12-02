#!/usr/bin/env python3
"""Synthetic-only loopback SDK SSE fixture. Not imported by the app or worker.

Run with Python -I. Own its redirected stdin: status/mode/shutdown are JSONL;
EOF stops it. stdout/report never contain requests, headers, keys or exceptions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import select
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

MODES = ("success", "delayed", "no-usage", "output-limit", "refusal", "stream-error", "disconnect", "redirect")
CREDENTIAL = "synthetic-only-not-a-secret"
MODEL = "synthetic-model"
ALTERNATE_MODEL = "synthetic-model-alternate"
MODELS = (MODEL, ALTERNATE_MODEL)
CUSTOM_HEADER = "X-Ai-Test"
CUSTOM_HEADER_VALUE = "synthetic-header"
PROFILE_HEADER = "X-Ai-Profile"
PROFILE_HEADER_VALUES = {"openai": "openai-synthetic-profile", "anthropic": "anthropic-synthetic-profile"}
MAX_BODY = 20 * 1024 * 1024
MAX_REQUESTS = 256
MAX_CONTROL_ERROR_DETAILS = 32
PATHS = {"/v1/chat/completions": "openai", "/v1/responses": "responses", "/v1/messages": "anthropic"}
APIS = {"openai": "chat-completions", "responses": "responses", "anthropic": "messages"}
ALLOWED = {
    "openai": {"model", "stream", "messages", "max_completion_tokens", "max_tokens", "stream_options", "store"},
    # A positive allowlist also rejects tools, previous_response_id, background,
    # conversation, file/image input, metadata and provider-side persistence.
    "responses": {"model", "stream", "input", "instructions", "max_output_tokens", "store"},
    "anthropic": {"model", "stream", "messages", "system", "max_tokens"},
}


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    # Windows readers without FILE_SHARE_DELETE (e.g. Framework ReadAllText)
    # temporarily deny rename even after this writer closed its own file. Retry
    # only sharing/access conflicts; never rewrite/truncate the committed JSON.
    deadline = time.monotonic() + 2.0
    while True:
        try:
            os.replace(temporary, path)
            return
        except OSError as error:
            if getattr(error, "winerror", None) not in {5, 32, 33} or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def text_content(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list) or not content:
        raise ValueError("text-only")
    parts = []
    for part in content:
        if not isinstance(part, dict) or set(part) != {"type", "text"} or part["type"] != "text" or not isinstance(part["text"], str):
            raise ValueError("text-only")
        parts.append(part["text"])
    return "\n".join(parts)


def inspect_body(protocol, body):
    """Return safe metadata, never retain body/content in the report."""
    if not isinstance(body, dict) or set(body) - ALLOWED[protocol]:
        raise ValueError("fields")
    if body.get("model") not in MODELS or body.get("stream") is not True:
        raise ValueError("synthetic-only")
    # Both OpenAI SDK paths must explicitly opt out. Missing, null, zero and
    # truthy values are not equivalent to the JSON boolean false.
    if protocol in {"openai", "responses"} and body.get("store") is not False:
        raise ValueError("store-disabled-required")
    parts = []
    supplied_text = []
    if protocol == "responses":
        messages = body.get("input")
        if isinstance(messages, str):
            messages = [{"role": "user", "content": messages}]
        if not isinstance(messages, list) or not 1 <= len(messages) <= 8:
            raise ValueError("input")
        for message in messages:
            if (not isinstance(message, dict) or set(message) not in ({"role", "content"}, {"type", "role", "content"})
                    or message.get("type", "message") != "message"
                    or message["role"] not in {"system", "developer", "user"}):
                raise ValueError("input")
            content = message["content"]
            if isinstance(content, list):
                if not content or any(not isinstance(part, dict) or set(part) != {"type", "text"}
                        or part["type"] != "input_text" or not isinstance(part["text"], str) for part in content):
                    raise ValueError("text-only")
                value = "\n".join(part["text"] for part in content)
            elif isinstance(content, str):
                value = content
            else:
                raise ValueError("text-only")
            parts.append(value)
            if message["role"] not in {"system", "developer"}:
                supplied_text.append(value)
        if "instructions" in body:
            if not isinstance(body["instructions"], str):
                raise ValueError("instructions")
            parts.append(body["instructions"])
    else:
        messages = body.get("messages")
        if not isinstance(messages, list) or not 1 <= len(messages) <= 8:
            raise ValueError("messages")
        for message in messages:
            if not isinstance(message, dict) or set(message) != {"role", "content"} or message["role"] not in {"system", "user"}:
                raise ValueError("messages")
            value = text_content(message["content"])
            parts.append(value)
            if message["role"] != "system":
                supplied_text.append(value)
        if "system" in body:
            parts.append(text_content(body["system"]))
    if "stream_options" in body and body["stream_options"] != {"include_usage": True}:
        raise ValueError("stream-options")
    for field in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
        if field in body and (type(body[field]) is not int or not 1 <= body[field] <= 100000):
            raise ValueError("output-budget")
    text = "\n".join(parts)
    # Prefer structured evidence refId fields. Never invent a default reference.
    evidence_text = "\n".join(supplied_text)
    refs = sorted(set(re.findall(r'"refId"\s*:\s*"(M[0-9]{6})"', evidence_text)))
    if not refs:
        refs = sorted(set(re.findall(r'(?<![A-Za-z0-9])M[0-9]{6}(?![A-Za-z0-9])', evidence_text)))
    refs = refs[:256]
    task = "unknown"
    # Production workflow starts its user prompt with an explicit task instruction.
    # Do not let an instruction-like word embedded in synthetic evidence choose a different task.
    instruction = supplied_text[0] if supplied_text else ""
    for prefix, name in (("任务：总结", "summary"), ("任务：提取", "extract"), ("任务：只根据本次范围独立回答", "question")):
        if instruction.startswith(prefix):
            task = name
            break
    if task == "unknown":
        for name, markers in (("extract", ("提取", "extract")), ("question", ("提问", "question", "问答")), ("summary", ("总结", "summary", "summarize")), ("connection", ("connectivity", "connection test", "连通性"))):
            if any(marker in text.lower() for marker in markers):
                task = name
                break
    return {"allowedFields": sorted(body), "allowlistPassed": True, "historyAbsent": True, "refs": refs, "task": task}


def answer(refs, task="unknown"):
    citations = " " + " ".join("[" + ref + "]" for ref in refs[:3]) if refs else "（未提供引用，不创建引用。）"
    if task == "summary":
        return "\n".join(("主题：合成资料核对。" + citations,
                          "结论：未明确；这是固定合成验收输出。" + citations,
                          "分歧与未决事项：未明确。" + citations))
    if task == "extract":
        return "\n".join(section + "：未明确；这是固定合成验收输出。" + citations
                         for section in ("待办", "负责人", "时间", "地点", "地址", "文件"))
    return "合成验收结果：仅处理本次请求提供的合成资料。" + citations


def sse_event(event, fields):
    return b"event: " + event.encode("ascii") + b"\ndata: " + json_bytes({**fields, "type": event}) + b"\n\n"


def models_body(protocol, query):
    """Deterministic two-page Anthropic catalog; no prompt or arbitrary IDs."""
    if len(query) > 1024:
        raise ValueError("query")
    values = parse_qs(query, keep_blank_values=True, strict_parsing=True)
    allowed = {"after_id", "limit"} if protocol == "anthropic" else set()
    if set(values) - allowed or any(len(value) != 1 for value in values.values()):
        raise ValueError("query")
    if "limit" in values and (not values["limit"][0].isascii() or not values["limit"][0].isdecimal()
            or not 1 <= int(values["limit"][0]) <= 1000):
        raise ValueError("limit")
    limit = int(values["limit"][0]) if "limit" in values else 100
    if protocol == "openai":
        return {"object": "list", "data": [{"id": model, "object": "model", "created": 0, "owned_by": "synthetic-only"}
            for model in (MODEL, ALTERNATE_MODEL, MODEL)]}, False
    after = values.get("after_id", [None])[0]
    if after is None:
        ids, has_more = [MODEL], True
    elif after == MODEL:
        # Overlapping pages deliberately exercise consumer ID deduplication.
        ids = [ALTERNATE_MODEL] if limit == 1 else [MODEL, ALTERNATE_MODEL]
        has_more = False
    elif after == ALTERNATE_MODEL:
        ids, has_more = [], False
    else:
        raise ValueError("cursor")
    data = [{"id": model, "type": "model", "display_name": model, "created_at": "2026-01-01T00:00:00Z"} for model in ids]
    return {"data": data, "has_more": has_more, "first_id": ids[0] if ids else None, "last_id": ids[-1] if ids else None}, after is not None


def response_events(mode, refs, task, model):
    """Responses typed SSE, not Chat Completions chunks or a [DONE] shim."""
    sequence = 0
    def event(kind, **fields):
        nonlocal sequence
        value = sse_event(kind, {"sequence_number": sequence, **fields})
        sequence += 1
        return value
    def response(status, output, error=None):
        value = {"id": "resp_synthetic", "object": "response", "created_at": 0, "status": status,
            "model": model, "output": output, "error": error,
            "incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None,
            "store": False, "tools": [], "parallel_tool_calls": False}
        if mode != "no-usage" and status != "in_progress":
            value["usage"] = {"input_tokens": 8, "output_tokens": 2, "total_tokens": 10,
                "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}
        return value
    text = answer(refs, task)
    location = {"item_id": "msg_synthetic", "output_index": 0, "content_index": 0}
    item = {"id": "msg_synthetic", "type": "message", "role": "assistant", "status": "in_progress", "content": []}
    part = {"type": "output_text", "text": "", "annotations": [], "logprobs": []}
    yield event("response.created", response=response("in_progress", []))
    yield event("response.in_progress", response=response("in_progress", []))
    yield event("response.output_item.added", output_index=0, item=item)
    yield event("response.content_part.added", **location, part=part)
    yield event("response.output_text.delta", **location, delta=text, logprobs=[])
    if mode == "disconnect":
        return
    if mode == "stream-error":
        yield event("response.failed", response=response("failed", [],
            error={"code": "rate_limit_exceeded", "message": "Synthetic stream failure."}))
        return
    part = {**part, "text": text}
    yield event("response.output_text.done", **location, text=text, logprobs=[])
    yield event("response.content_part.done", **location, part=part)
    content = [part]
    if mode == "refusal":
        refusal_location = {**location, "content_index": 1}
        yield event("response.content_part.added", **refusal_location, part={"type": "refusal", "refusal": ""})
        yield event("response.refusal.delta", **refusal_location, delta="Synthetic refusal.")
        yield event("response.refusal.done", **refusal_location, refusal="Synthetic refusal.")
        refusal = {"type": "refusal", "refusal": "Synthetic refusal."}
        yield event("response.content_part.done", **refusal_location, part=refusal)
        content.append(refusal)
    status = "incomplete" if mode == "output-limit" else "completed"
    item = {**item, "status": status, "content": content}
    yield event("response.output_item.done", output_index=0, item=item)
    terminal = "response.incomplete" if mode == "output-limit" else "response.completed"
    yield event(terminal, response=response(status, [item]))


def openai_chunk(delta, finish=None, model=MODEL):
    return b"data: " + json_bytes({"id": "synthetic-message", "object": "chat.completion.chunk", "created": 0, "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + b"\n\n"


def wire_events(protocol, mode, refs, task="unknown", model=MODEL):
    text = answer(refs, task)
    if protocol == "responses":
        yield from response_events(mode, refs, task, model)
    elif protocol == "openai":
        yield openai_chunk({"role": "assistant"}, model=model)
        yield openai_chunk({"content": text}, model=model)
        if mode == "disconnect":
            return
        if mode == "stream-error":
            yield sse_event("error", {"error": {"type": "rate_limit_error", "message": "Synthetic stream failure."}})
            return
        if mode == "refusal":
            yield openai_chunk({"refusal": "Synthetic refusal."}, model=model)
        yield openai_chunk({}, "length" if mode == "output-limit" else "content_filter" if mode == "refusal" else "stop", model=model)
        if mode != "no-usage":
            yield b"data: " + json_bytes({"id": "synthetic-message", "object": "chat.completion.chunk", "created": 0, "model": model,
                "choices": [], "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}}) + b"\n\n"
        yield b"data: [DONE]\n\n"
    else:
        message = {"id": "synthetic-message", "type": "message", "role": "assistant", "model": model,
            "content": [], "stop_reason": None, "stop_sequence": None}
        if mode != "no-usage":
            message["usage"] = {"input_tokens": 8, "output_tokens": 0}
        yield sse_event("message_start", {"message": message})
        yield sse_event("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}})
        yield sse_event("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": text}})
        if mode == "disconnect":
            return
        if mode == "stream-error":
            yield sse_event("error", {"error": {"type": "rate_limit_error", "message": "Synthetic stream failure."}})
            return
        yield sse_event("content_block_stop", {"index": 0})
        delta = {"delta": {"stop_reason": "max_tokens" if mode == "output-limit" else "refusal" if mode == "refusal" else "end_turn", "stop_sequence": None}}
        if mode != "no-usage":
            delta["usage"] = {"output_tokens": 2}
        yield sse_event("message_delta", delta)
        yield sse_event("message_stop", {})


class State:
    def __init__(self, report, mode, delay):
        self.report = Path(report)
        self.lock = threading.RLock()
        self.mode = mode
        self.delay = delay
        self.stopping = threading.Event()
        self.data = {"schemaVersion": 1, "syntheticOnly": True, "pid": os.getpid(), "host": "127.0.0.1", "port": None,
            "mode": mode, "configurationCount": 0, "controlCount": 0, "controlErrorCount": 0, "controlErrors": [],
            "stopped": False, "requestCount": 0, "activeRequests": 0, "redirectTargetCount": 0,
            "rejectedCount": 0, "unknownPathCount": 0, "peerDisconnectedCount": 0,
            "modelListRequestCount": 0, "modelGenerationRequestCount": 0, "requests": []}

    def save(self):
        with self.lock:
            atomic_json(self.report, self.data)

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self.data))

    def update(self, request, **values):
        with self.lock:
            request.update(values)
            self.save()

    def record_control_error(self, context, error):
        # Context contains only counters, fixed enums and a BOM flag, never the
        # control text, arbitrary keys/values, exception message or file paths.
        kind = ("json" if isinstance(error, json.JSONDecodeError) else
                "recursion" if isinstance(error, RecursionError) else
                "io" if isinstance(error, OSError) else
                "type" if isinstance(error, TypeError) else
                "value" if isinstance(error, ValueError) else "other")
        with self.lock:
            self.data["controlErrorCount"] += 1
            detail = {"number": self.data["controlErrorCount"], **context, "errorKind": kind}
            if isinstance(error, json.JSONDecodeError):
                detail["jsonPosition"] = error.pos
            if isinstance(error, OSError):
                detail["errno"] = error.errno
                detail["winerror"] = getattr(error, "winerror", None)
            # Keep the exact total and every stdout event, but bound report size.
            if len(self.data["controlErrors"]) < MAX_CONTROL_ERROR_DETAILS:
                self.data["controlErrors"].append(detail)
            return detail


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def handle_error(self, request, client_address):
        # Base class prints tracebacks and potentially user-supplied content.
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    @property
    def state(self):
        return self.server.state

    def simple(self, status, data=b"", location=None):
        self.send_response(status)
        if data:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        if location:
            self.send_header("Location", location)
        self.end_headers()
        if data:
            self.wfile.write(data)
        self.close_connection = True

    def do_GET(self):
        self.do_POST()

    def do_POST(self):
        self.connection.settimeout(10)
        state = self.state
        target = urlsplit(self.path)
        if target.path == "/redirect-target":
            with state.lock:
                state.data["redirectTargetCount"] += 1
                state.save()
            self.simple(409)
            return
        is_models = target.path == "/v1/models"
        protocol = ("anthropic" if self.headers.get("anthropic-version") is not None or self.headers.get("x-api-key") is not None
            else "openai") if is_models else PATHS.get(target.path)
        if protocol is None:
            with state.lock:
                state.data["unknownPathCount"] += 1
                state.save()
            self.simple(404)
            return
        with state.lock:
            if state.data["requestCount"] >= MAX_REQUESTS:
                self.simple(429)
                return
            state.data["requestCount"] += 1
            state.data["activeRequests"] += 1
            mode = state.mode
            state.data["modelListRequestCount" if is_models else "modelGenerationRequestCount"] += 1
            request = {"number": state.data["requestCount"], "protocol": "openai" if protocol == "responses" else protocol,
                "api": "models" if is_models else APIS[protocol], "method": self.command, "path": target.path, "mode": mode,
                "customHeaderPresent": self.headers.get(CUSTOM_HEADER) is not None,
                "customHeaderMatched": self.headers.get_all(CUSTOM_HEADER) == [CUSTOM_HEADER_VALUE],
                "profileHeaderPresent": self.headers.get(PROFILE_HEADER) is not None,
                "profileHeaderMatched": self.headers.get_all(PROFILE_HEADER) == [PROFILE_HEADER_VALUES["openai" if protocol == "responses" else protocol]],
                "historyAbsent": False,
                "allowlistPassed": False, "authenticationPassed": False, "bodySha256": None, "bodyBytes": 0,
                "allowedFields": [], "refs": [], "task": "models" if is_models else "unknown", "storeDisabled": False,
                "modelPageContinuation": False, "modelListCount": 0,
                "terminalSent": False, "peerDisconnected": False, "outcome": "accepted"}
            state.data["requests"].append(request)
        try:
            state.save()
            # Pinned Anthropic 13.14.0 ClientOptions.ApiKey is documented in its
            # package XML as Authorization: Bearer. Also accept the native
            # x-api-key form for a synthetic direct HTTP client, never real keys.
            expected = self.headers.get("Authorization") == "Bearer " + CREDENTIAL
            if protocol == "anthropic":
                expected = expected or self.headers.get("x-api-key") == CREDENTIAL
            if not expected:
                state.update(request, outcome="authentication-rejected")
                self.simple(401)
                return
            state.update(request, authenticationPassed=True)
            length = self.headers.get("Content-Length", "")
            if is_models:
                # No body is read or echoed for catalog requests. A request that
                # could carry chat content is rejected before catalog handling.
                if self.command != "GET" or length not in {"", "0"} or self.headers.get("Transfer-Encoding"):
                    raise ValueError("models-no-body")
                catalog, continuation = models_body(protocol, target.query)
                state.update(request, allowlistPassed=True, modelPageContinuation=continuation, modelListCount=len(catalog["data"]))
                self.simple(200, json_bytes(catalog))
                state.update(request, terminalSent=True, outcome="models")
                return
            if target.query or self.command != "POST" or not length.isdecimal() or not 0 < int(length) <= MAX_BODY or self.headers.get("Transfer-Encoding"):
                state.update(request, outcome="request-rejected")
                self.simple(400)
                return
            raw = self.rfile.read(int(length))
            if len(raw) != int(length):
                raise ValueError("body-length")
            body = json.loads(raw)
            metadata = inspect_body(protocol, body)
            state.update(request, **metadata, bodySha256=hashlib.sha256(raw).hexdigest(), bodyBytes=len(raw),
                storeDisabled=protocol in {"openai", "responses"} and body["store"] is False)
            if mode == "redirect":
                self.simple(307, location="http://127.0.0.1:" + str(self.server.server_port) + "/redirect-target")
                state.update(request, outcome="redirect")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            for index, event in enumerate(wire_events(protocol, mode, metadata["refs"], metadata["task"], body["model"])):
                self.wfile.write(event)
                self.wfile.flush()
                # Observe closure after the first text delta, before any terminal.
                if mode == "delayed" and index == {"openai": 1, "responses": 4, "anthropic": 2}[protocol]:
                    deadline = time.monotonic() + state.delay
                    while time.monotonic() < deadline and not state.stopping.is_set():
                        readable, _, _ = select.select([self.connection], [], [], min(0.05, max(0, deadline-time.monotonic())))
                        if readable and self.connection.recv(1, socket.MSG_PEEK) == b"":
                            raise ConnectionResetError()
                    if state.stopping.is_set():
                        state.update(request, outcome="server-shutdown")
                        return
            state.update(request, terminalSent=mode not in {"disconnect", "stream-error"}, outcome=mode)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout):
            with state.lock:
                state.data["peerDisconnectedCount"] += 1
                state.update(request, peerDisconnected=True, outcome="peer-disconnected")
        except (ValueError, UnicodeError, TypeError, RecursionError):
            state.update(request, outcome="request-rejected")
            try:
                self.simple(400)
            except OSError:
                pass
        except OSError:
            state.update(request, outcome="transport-error")
        finally:
            self.close_connection = True
            with state.lock:
                state.data["activeRequests"] -= 1
                if request["outcome"].endswith("rejected"):
                    state.data["rejectedCount"] += 1
                state.save()


def emit(value):
    sys.stdout.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True)
    parser.add_argument("--ready-file")
    parser.add_argument("--mode", choices=MODES, default="success")
    parser.add_argument("--delay-seconds", type=float, default=3.0)
    args = parser.parse_args(argv)
    if not 0.1 <= args.delay_seconds <= 60:
        parser.error("delay must be 0.1..60 seconds")
    for target in [args.report, args.ready_file]:
        if target and (Path(target).exists() or not Path(target).parent.is_dir()):
            parser.error("report/ready must be new files in an existing test directory")
    server = None
    state = None
    thread = None
    control_context = None
    exit_code = 0
    try:
        state = State(args.report, args.mode, args.delay_seconds)
        server = Server(("127.0.0.1", 0), Handler)
        server.state = state
        state.data["port"] = server.server_port
        state.save()
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        origin = "http://127.0.0.1:" + str(server.server_port)
        ready = {"type": "ready", "schemaVersion": 1, "pid": os.getpid(), "host": "127.0.0.1", "port": server.server_port,
            "openAiBase": origin + "/v1", "anthropicBase": origin}
        if args.ready_file:
            atomic_json(args.ready_file, ready)
        emit(ready)
        for number, line in enumerate(sys.stdin, 1):
            with state.lock:
                state.data["controlCount"] = number
            control_context = {"controlNumber": number, "stage": "parse", "category": "invalid-json", "command": None,
                "lineCharacters": len(line), "leadingBom": line.startswith("﻿")}
            try:
                control = json.loads(line)
                control_context.update(stage="validate", category="object-required")
                if not isinstance(control, dict):
                    raise ValueError()
                command = control.get("command")
                known_command = command in ("shutdown", "status", "mode")
                control_context.update(command=command if known_command else "unrecognized", category="unknown-command")
                if not known_command:
                    raise ValueError()
                control_context["category"] = "invalid-fields"
                if set(control) != ({"command", "mode"} if command == "mode" else {"command"}):
                    raise ValueError()
                if command == "mode":
                    control_context["category"] = "invalid-mode"
                    if control["mode"] not in MODES:
                        raise ValueError()
                if command == "shutdown":
                    control_context = None
                    break
                control_context.update(stage="apply", category="status-response-failed")
                if command == "status":
                    emit({"type": "status", "report": state.snapshot()})
                else:
                    control_context["category"] = "report-write-failed"
                    with state.lock:
                        state.mode = control["mode"]
                        state.data["mode"] = state.mode
                        state.data["configurationCount"] += 1
                        state.save()
                    control_context["category"] = "control-response-failed"
                    emit({"type": "configured", "mode": state.mode})
            except (ValueError, TypeError) as error:
                detail = state.record_control_error(control_context, error)
                emit({"type": "control-error", "code": "INVALID_CONTROL", "control": detail})
                control_context = {**control_context, "stage": "apply", "category": "error-evidence-write-failed"}
                state.save()
            control_context = None
    except Exception as error:
        # Intentionally no traceback/path/body/environment exception logging.
        event = {"type": "error", "code": "SYNTHETIC_SERVER_FAILURE"}
        if state and control_context is not None:
            event["control"] = state.record_control_error(control_context, error)
        emit(event)
        exit_code = 1
    finally:
        # Failure must reap the serving thread too. Closing its socket while it
        # still runs used to race Python interpreter shutdown on Windows.
        if state:
            state.stopping.set()
        try:
            if server:
                if thread and thread.is_alive():
                    server.shutdown()
                    thread.join(timeout=2)
                server.server_close()
            if state:
                # Join own handlers logically via a bounded count, not PID scans.
                deadline = time.monotonic() + 11
                while state.snapshot()["activeRequests"] and time.monotonic() < deadline:
                    time.sleep(0.02)
                with state.lock:
                    state.data["stopped"] = True
                    state.save()
                active = state.snapshot()["activeRequests"]
                emit({"type": "stopped", "activeRequests": active})
                if active:
                    exit_code = 1
        except Exception:
            emit({"type": "error", "code": "SYNTHETIC_SERVER_CLEANUP_FAILURE"})
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
