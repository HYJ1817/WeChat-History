"""Synthetic voice RPC fixture; never loads an ASR library or user data."""
import json
import hashlib
import os
import sys
import time
from pathlib import Path

scenario, folder = sys.argv[1:]
root = Path(folder)
transcription_count = 0

for line in sys.stdin:
    req = json.loads(line)
    with (root / "requests.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(req) + "\n")
    command, payload = req["command"], req.get("payload", {})
    if command == "hello":
        result = {"protocolVersion": 1, "timezone": "UTC+08:00", "capabilities": ["wechat4", "voice_transcribe"] +
                  ([] if scenario == "legacy" else ["voice_model_selection"]) +
                  (["voice_batch_v2", "voice_cancel_v1", "voice_search_transcripts", "global_message_search", "message_context"]
                   if scenario in ("batch", "cancel", "ui") else []),
                  "source": "demo", "sourceSessionId": "voice-session"}
    elif command == "list_accounts":
        result = {"items": [{"token": "synthetic-account", "label": "合成账户", "lastUsed": "", "recent": True}]}
    elif command == "connect":
        result = {"connected": True, "source": "wechat4", "accountLabel": "合成账户", "conversationCount": 1,
                  "messageTableCount": 1, "voiceAvailable": True, "imageKeyAvailable": False, "capabilities": [],
                  "sourceSessionId": "voice-connected"}
    elif command == "list_conversations":
        result = {"items": [{"id": "c", "title": "合成会话", "kind": "direct", "messageCount": 1}]}
    elif command == "get_messages":
        result = {"conversation": {"id": "c", "title": "合成会话", "kind": "direct"},
                  "items": [{"id": "m", "sender": "合成", "timestamp": "2026-12-29T09:00:00+08:00",
                                "content": "[语音]", "kind": "voice"}], "total": 1, "nextOffset": None}
    elif command in ("list_jobs", "list_scenes"):
        result = {"items": []}
    elif command == "voice_status":
        if scenario == "delayed":
            time.sleep(0.04)
        model = payload.get("model", "whisper-small")
        result = {"model": model, "modelId": model, "installed": True, "componentAvailable": True,
                  "requiresDownload": False, "connectedVoice": True}
    elif command == "prepare_voice_model":
        result = {"ready": True, "model": payload.get("model", "small")}
    elif command == "transcribe_messages":
        transcription_count += 1
        stopping = scenario == "cancel" or (scenario == "ui" and transcription_count > 1)
        if stopping:
            marker = Path(os.environ["WECHAT_MEMORY_TEMP_ROOT"]) / "voice-cancel" / hashlib.sha256(req["requestId"].encode()).hexdigest()
            print(json.dumps({"protocolVersion": 1, "requestId": req["requestId"], "type": "progress",
                              "current": 1, "total": 3, "label": "正在处理合成语音"}), flush=True)
            deadline = time.monotonic() + 5
            while not marker.is_file() and time.monotonic() < deadline:
                time.sleep(0.005)
        if scenario in ("batch", "cancel", "ui"):
            failed = 0 if stopping else 1
            result = {"total": 3, "transcribed": 1, "voiceTotal": 3, "cached": 0, "succeeded": 1,
                      "failed": failed, "empty": 0, "unavailable": 0, "unprocessed": 2 - failed,
                      "cancelled": True, "retryToken": "synthetic-retry", "modelId": payload.get("model", "whisper-small"),
                      "failures": [{"index": 2, "code": "TRANSCRIBE_FAILED"}] if failed else [],
                      "failureDetailsTruncated": False}
        else:
            result = {"total": 1, "transcribed": 1}
    elif command == "retry_voice_transcription":
        result = {"total": 2, "transcribed": 2, "voiceTotal": 2, "cached": 0, "succeeded": 2, "failed": 0,
                  "empty": 0, "unavailable": 0, "unprocessed": 0, "cancelled": False, "retryToken": None,
                  "modelId": "whisper-small", "failures": [], "failureDetailsTruncated": False}
    elif command == "search_messages":
        result = {"searchId": "synthetic-search", "sourceSessionId": "voice-connected", "items": [], "total": 0,
                  "resultLimit": 1000, "truncated": False, "nextOffset": None,
                  "coverage": {"complete": True, "scannedMessages": 1, "partialMessages": 0, "warnings": []}}
    elif command == "shutdown":
        result = {"shutdown": True}
    else:
        result = {}
    print(json.dumps({"protocolVersion": 1, "requestId": req["requestId"], "type": "response", "ok": True, "result": result}), flush=True)
    if command == "shutdown":
        break
