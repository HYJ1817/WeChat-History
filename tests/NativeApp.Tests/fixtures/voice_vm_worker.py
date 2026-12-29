"""Synthetic voice RPC fixture; never loads an ASR library or user data."""
import json
import sys
import time
from pathlib import Path

scenario, folder = sys.argv[1:]
root = Path(folder)

for line in sys.stdin:
    req = json.loads(line)
    with (root / "requests.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(req) + "\n")
    command, payload = req["command"], req.get("payload", {})
    if command == "hello":
        result = {"protocolVersion": 1, "timezone": "UTC+08:00", "capabilities": ["wechat4", "voice_transcribe"] +
                  ([] if scenario == "legacy" else ["voice_model_selection"]), "source": "demo"}
    elif command == "list_accounts":
        result = {"items": [{"token": "synthetic-account", "label": "合成账户", "lastUsed": "", "recent": True}]}
    elif command == "connect":
        result = {"connected": True, "source": "wechat4", "accountLabel": "合成账户", "conversationCount": 1,
                  "messageTableCount": 1, "voiceAvailable": True, "imageKeyAvailable": False, "capabilities": []}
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
        result = {"total": 1, "transcribed": 1}
    elif command == "shutdown":
        result = {"shutdown": True}
    else:
        result = {}
    print(json.dumps({"protocolVersion": 1, "requestId": req["requestId"], "type": "response", "ok": True, "result": result}), flush=True)
    if command == "shutdown":
        break
