"""Test-only JSONL peer for adversarial Native pipeline integration tests."""
import json
import sys
import time
from pathlib import Path

scenario, root_arg = sys.argv[1:3]
root = Path(root_arg)
assert root.is_dir()
source = "demo"
source_session = "source-demo-1"
page_number = 0
search_number = 0
import_number = 0
failed = set()
total = 120
stamp = "2026-11-25T12:00:00+08:00"
conversations = [
    {"id": "conv-1", "title": "Synthetic group", "kind": "group", "messageCount": total},
    {"id": "conv-2", "title": "Synthetic direct", "kind": "direct", "messageCount": 2},
]


def respond(req, result=None, error=None):
    envelope = {
        "protocolVersion": 1,
        "requestId": req["requestId"],
        "type": "response",
        "ok": error is None,
    }
    if error is None:
        envelope["result"] = result if result is not None else {}
    else:
        envelope["error"] = {"code": error, "message": "synthetic worker error: " + error, "retryable": True}
    print(json.dumps(envelope, ensure_ascii=False), flush=True)


def signal_and_wait(req):
    print(json.dumps({
        "protocolVersion": 1,
        "requestId": req["requestId"],
        "type": "progress",
        "current": 0,
        "total": 1,
        "label": "fixture_paused",
    }), flush=True)
    deadline = time.monotonic() + 20
    while not (root / "release").exists() and time.monotonic() < deadline:
        time.sleep(0.01)


def message(index, content=None):
    return {
        "id": "m-" + str(index),
        "sender": "Synthetic sender",
        "timestamp": stamp,
        "kind": "text",
        "content": content if content is not None else "row-" + str(index),
    }


def page_result(session, start, limit):
    end = min(total, start + limit)
    return {
        "pageSessionId": session,
        "sortVersion": "precise-v1",
        "total": total,
        "previousCursor": "p:" + str(start) if start > 0 else None,
        "nextCursor": "n:" + str(end) if end < total else None,
        "items": [message(index) for index in range(start, end)],
    }


def hit(hit_number, query):
    return {
        "hitId": "hit-" + str(hit_number),
        "conversationId": "conv-1",
        "conversationTitle": "Synthetic group",
        "conversationKind": "group",
        "messageId": "m-" + str(hit_number),
        "sender": "Synthetic sender",
        "timestamp": stamp,
        "kind": "text",
        "snippet": query + " row-" + str(hit_number),
        "matchedFields": ["content"],
    }


for line in sys.stdin:
    req = json.loads(line)
    command, payload = req["command"], req.get("payload", {})
    with (root / "requests.jsonl").open("a", encoding="utf-8") as output:
        output.write(json.dumps({"command": command, "payload": payload}, ensure_ascii=False) + "\n")

    if command == "hello":
        baseline = ["demo", "wechat4", "offline_json", "accounts", "message_search", "message_pagination"]
        if scenario == "legacy":
            capabilities = baseline
        else:
            capabilities = baseline + ["message_cursor_pagination", "message_keyword_pagination",
                                       "global_message_search", "message_context"]
        hello = {
            "protocolVersion": 1,
            "timezone": "UTC+08:00",
            "capabilities": capabilities,
            "source": source,
            "sourceSessionId": source_session,
        }
        # Published v1 workers predate all source identity fields, not just
        # the new capabilities. Keep the legacy envelope genuinely old-shaped.
        if scenario == "legacy":
            hello.pop("source")
            hello.pop("sourceSessionId")
        # Deliberately omit sourceCapabilities in both legacy and flat-list modes.
        if scenario not in {"legacy", "flat-capabilities"}:
            hello["sourceCapabilities"] = {
                "demo": ["message_cursor_pagination", "message_keyword_pagination"],
                "offline": ["message_cursor_pagination", "message_keyword_pagination"],
                "wechat4": [],
            }
        respond(req, hello)

    elif command == "list_conversations":
        result = {"items": conversations}
        if scenario != "legacy":
            result["sourceSessionId"] = source_session
        respond(req, result)

    elif command == "get_messages_page":
        if "pageSessionId" not in payload:
            page_number += 1
            if scenario == "too-large-first" and payload["limit"] > 12:
                respond(req, error="PAGE_RESPONSE_TOO_LARGE")
                continue
            session = "page-" + str(page_number)
            respond(req, page_result(session, 0, payload["limit"]))
            continue

        if scenario == "page-budget" and scenario not in failed:
            failed.add(scenario)
            respond(req, error="PAGE_BUDGET_EXCEEDED")
            continue
        if scenario == "page-expired" and scenario not in failed:
            failed.add(scenario)
            respond(req, error="PAGE_EXPIRED")
            continue
        if scenario == "page-generation" and scenario not in failed:
            failed.add(scenario)
            respond(req, error="PAGE_SOURCE_CHANGED")
            continue
        if scenario == "source-session-changed" and scenario not in failed:
            failed.add(scenario)
            respond(req, error="SOURCE_SESSION_CHANGED")
            continue
        if scenario in {"pause-page-success", "pause-page-error"} and scenario not in failed:
            failed.add(scenario)
            signal_and_wait(req)
            if scenario == "pause-page-error":
                respond(req, error="PAGE_BUDGET_EXCEEDED")
                continue

        cursor = payload["cursor"]
        direction, boundary = cursor.split(":", 1)
        boundary = int(boundary)
        limit = payload["limit"]
        start = max(0, boundary - limit) if direction == "p" else boundary
        respond(req, page_result(payload["pageSessionId"], start, limit))

    elif command == "get_messages":
        offset = payload.get("offset", 0)
        limit = payload.get("limit", 50)
        end = min(total, offset + limit)
        respond(req, {"items": [message(index) for index in range(offset, end)],
                      "total": total, "nextOffset": end if end < total else None})

    elif command == "search_messages":
        query = payload.get("query", "needle")
        if query in {"pause-success", "pause-error"} and query not in failed:
            failed.add(query)
            signal_and_wait(req)
            if query == "pause-error":
                respond(req, error="SEARCH_BUDGET_EXCEEDED")
                continue
        if "searchId" in payload and scenario == "search-expired" and scenario not in failed:
            failed.add(scenario)
            respond(req, error="SEARCH_EXPIRED")
            continue
        if "searchId" in payload and scenario == "search-generation" and scenario not in failed:
            failed.add(scenario)
            respond(req, error="SEARCH_SOURCE_CHANGED")
            continue

        if "searchId" not in payload:
            search_number += 1
            search_id = "search-" + str(search_number)
        else:
            search_id = payload["searchId"]
        offset = payload.get("offset", 0)
        if offset == 0:
            items = [hit(search_number * 2 - 1, query)]
            next_offset = 1
        else:
            items = [hit(search_number * 2, query)]
            next_offset = None
        respond(req, {
            "searchId": search_id,
            "sourceSessionId": source_session,
            "items": items,
            "total": 2,
            "resultLimit": 1000,
            "truncated": False,
            "nextOffset": next_offset,
            "coverage": {"complete": True, "scannedMessages": 2, "partialMessages": 0,
                         "truncatedMessages": 0, "warnings": []},
        })

    elif command == "get_message_context":
        number = int(payload["hitId"].split("-")[-1])
        target = message(number, "needle row-" + str(number))
        respond(req, {
            "conversation": conversations[0],
            "items": [message(max(0, number - 1)), target, message(number + 1)],
            "focusIndex": 1,
            "hasEarlier": number > 0,
            "hasLater": True,
        })

    elif command == "import_json":
        import_number += 1
        source = "offline"
        source_session = "source-offline-" + str(import_number)
        page_number = 0
        failed.clear()
        respond(req, {"source": "offline", "schema": "wechat-memory-json-v1", "sourceSessionId": source_session,
                      "conversationCount": 2, "messageCount": total + 2})

    elif command in {"list_scenes", "list_jobs"}:
        respond(req, {"items": []})

    elif command == "voice_status":
        respond(req, error="CAPABILITY_UNAVAILABLE")

    elif command == "shutdown":
        respond(req)
        break

    elif command == "disconnect":
        source = "demo"
        source_session = "source-disconnected"
        respond(req, {"connected": False, "sourceSessionId": source_session})

    else:
        respond(req)
