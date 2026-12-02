"""Synthetic-only AI UI peer. No WeChat imports, networking, media, environment keys or real chat."""
import hashlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

scenario, root_arg = sys.argv[1:3]
root = Path(root_arg)
assert root.is_dir()
source_session = "synthetic-source-1"
source_name = "demo"
serial = 0
scopes = {}
total = 1151 if scenario == "many" else 201 if scenario == "medium" else 3
stamp = "2026-11-25T04:00:00Z"
conversations = [{"id": "conv-1", "title": "合成会话一", "kind": "direct", "messageCount": total},
                 {"id": "conv-2", "title": "合成会话二", "kind": "direct", "messageCount": total}]


def respond(req, result=None, error=None):
    value = {"protocolVersion": 1, "requestId": req["requestId"], "type": "response", "ok": error is None}
    if error:
        value["error"] = {"code": error, "message": "SECRET-RAW-WORKER-BODY synthetic exception", "retryable": False}
    else:
        value["result"] = result or {}
    print(json.dumps(value, ensure_ascii=False), flush=True)


def pause(req):
    print(json.dumps({"protocolVersion": 1, "requestId": req["requestId"], "type": "progress", "current": 0,
                      "total": 1, "label": "fixture_paused"}), flush=True)
    deadline = time.monotonic() + 10
    while not (root / "release").exists() and time.monotonic() < deadline:
        time.sleep(.01)


def message(index, token=True):
    result = {"id": "duplicate-public-id", "sender": "合成成员", "timestamp": stamp, "kind": "text",
              "content": "合成正文 row-" + str(index), "isOutgoing": False}
    if token:
        result["rowToken"] = "synthetic-row-" + str(index)
    return result


def freeze(payload):
    global serial
    serial += 1
    if payload["mode"] == "selection":
        indexes = sorted(int(token.rsplit("-", 1)[1]) for token in payload["rowTokens"])
    else:
        indexes = list(range(0 if scenario == "empty" else total))
    fragments = []
    digest = hashlib.sha256()
    for i, row in enumerate(indexes):
        msg = message(row, False)
        f = {"refId": f"M{i+1:06d}", "fragmentIndex": 0, "fragmentCount": 1, "sender": msg["sender"],
             "timestamp": stamp, "kind": "text", "content": msg["content"]}
        canonical = "\n".join([f["refId"], "0", "1", f["sender"], stamp, "text", f["content"], ""]).encode("utf-8")
        digest.update(str(len(canonical)).encode("ascii") + b":" + canonical)
        fragments.append(f)
    now = datetime.now(timezone.utc)
    manifest = {"scopeId": f"synthetic-scope-{serial}", "sourceSessionId": source_session,
                "source": source_name, "conversation": next(c for c in conversations if c["id"] == payload["conversationId"]),
                "mode": payload["mode"], "startDate": payload["startDate"], "endDate": payload["endDate"],
                "totalMessages": len(fragments), "totalFragments": len(fragments),
                "textBytes": sum(len(f["content"].encode("utf-8")) for f in fragments), "scopeHash": digest.hexdigest(),
                "rangeComplete": True, "coverage": {"complete": scenario != "partial", "partialMessages": 1 if scenario == "partial" else 0, "warnings": []},
                "createdAt": now.isoformat(), "expiresAt": (now + timedelta(hours=2)).isoformat(),
                "includeTranscripts": payload["includeTranscripts"]}
    manifest["conversation"] = {k: v for k, v in manifest["conversation"].items() if k != "messageCount"}
    scopes[manifest["scopeId"]] = (manifest, fragments)
    return {"status": "ready", "prepareId": f"synthetic-prepare-{serial}", "manifest": manifest}


for line in sys.stdin:
    req = json.loads(line)
    cmd, p = req["command"], req.get("payload", {})
    with (root / "requests.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps({"command": cmd, "payload": p}, ensure_ascii=False) + "\n")
    if cmd == "hello":
        caps = ["message_cursor_pagination", "global_message_search", "message_context", "ai_scope_v1", "message_row_refs_v1"]
        if scenario == "unsupported-global":
            caps.remove("ai_scope_v1")
        hello = {"protocolVersion": 1, "timezone": "UTC+08:00", "sourceSessionId": source_session,
                 "capabilities": caps, "sourceCapabilities": {"demo": [] if scenario == "unsupported-source" else caps,
                 "offline": caps, "wechat4": caps}}
        if scenario == "missing-source-capabilities":
            hello.pop("sourceCapabilities")
        respond(req, hello)
    elif cmd == "list_conversations":
        respond(req, {"items": conversations, "sourceSessionId": source_session})
    elif cmd == "get_messages_page":
        start = int(p.get("cursor", "0"))
        end = min(total, start + p["limit"])
        respond(req, {"pageSessionId": "synthetic-page", "sourceSessionId": source_session, "sortVersion": "precise-v1",
                      "items": [message(i) for i in range(start, end)], "total": total,
                      "previousCursor": str(max(0, start - p["limit"])) if start else None,
                      "nextCursor": str(end) if end < total else None})
    elif cmd == "get_messages":
        respond(req, {"items": [message(i) for i in range(min(total, 50))], "total": total,
                      "nextOffset": 50 if total > 50 else None})
    elif cmd == "prepare_ai_scope":
        if scenario == "read-failed":
            respond(req, error="AI_SCOPE_READ_FAILED")
        elif scenario == "selection-expired":
            respond(req, error="AI_SELECTION_EXPIRED")
        else:
            if scenario == "pause-prepare":
                pause(req)
            respond(req, freeze(p))
    elif cmd == "get_ai_scope_page":
        manifest, fragments = scopes[p["scopeId"]]
        if "refIds" in p:
            if (root / "evidence-error").exists():
                respond(req, error=(root / "evidence-error").read_text(encoding="utf-8"))
                continue
            fragments = [f for f in fragments if f["refId"] in p["refIds"]]
        start = int(p.get("cursor") or "0")
        end = min(len(fragments), start + p["limit"])
        respond(req, {"scopeId": p["scopeId"], "sourceSessionId": source_session, "items": fragments[start:end],
                      "nextCursor": str(end) if end < len(fragments) else None})
    elif cmd == "get_ai_message_context":
        if (root / "context-error").exists():
            respond(req, error=(root / "context-error").read_text(encoding="utf-8"))
            continue
        manifest, fragments = scopes[p["scopeId"]]
        f = next(f for f in fragments if f["refId"] == p["refId"])
        focus = {"id": "duplicate-public-id", "sender": f["sender"], "timestamp": stamp, "kind": "text", "content": f["content"]}
        items = [focus] if p["before"] == 0 else [message(999, False), focus, message(998, False)]
        respond(req, {"scopeId": p["scopeId"], "sourceSessionId": source_session, "refId": p["refId"],
                      "conversation": manifest["conversation"], "items": items, "focusIndex": 0 if p["before"] == 0 else 1,
                      "hasEarlier": False, "hasLater": False})
    elif cmd == "release_ai_scope":
        scopes.pop(p.get("scopeId"), None)
        respond(req, {"released": True})
    elif cmd == "import_json":
        if scenario == "pause-import":
            pause(req)
        source_session = "synthetic-offline-2"
        source_name = "offline"
        scopes.clear()
        respond(req, {"source": "offline", "schema": "wechat-memory-json-v1", "sourceSessionId": source_session,
                      "conversationCount": 2, "messageCount": total * 2})
    elif cmd in {"recover_jobs", "list_jobs", "list_scenes"}:
        respond(req, {"items": []})
    elif cmd == "voice_status":
        respond(req, {"model": "synthetic", "installed": False, "componentAvailable": False,
                      "requiresDownload": False, "connectedVoice": False})
    elif cmd == "search_messages":
        respond(req, {"searchId": "synthetic-search", "sourceSessionId": source_session, "items": [], "total": 0,
                      "resultLimit": 1000, "truncated": False, "nextOffset": None, "coverage": {"complete": True}})
    elif cmd == "shutdown":
        respond(req, {"shutdown": True})
        break
    else:
        respond(req, error="CAPABILITY_UNAVAILABLE")
