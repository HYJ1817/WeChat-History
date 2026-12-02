"""Measure actual worker JSONL success envelopes, including escaping and newline."""
from __future__ import annotations

import dataclasses
import io
import json
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from test_ai_scopes import AiFixture
import worker
from wechat_memory.ai_scopes import AiScopeError, envelope_size, json_bytes


class AiProtocolTests(AiFixture):
    def serve_requests(self, requests):
        frames = [{"protocolVersion": 1, "requestId": request_id, "type": "request",
                   "command": command, "payload": body} for request_id, command, body in requests]
        incoming = io.BytesIO(b"".join(json_bytes(frame) + b"\n" for frame in frames))
        outgoing, diagnostic = io.BytesIO(), io.StringIO()
        with patch.object(worker, "Context", return_value=self.context), redirect_stderr(diagnostic):
            self.assertEqual(worker.serve(incoming, outgoing, "synthetic-only-unused"), 0)
        lines = outgoing.getvalue().splitlines(keepends=True)
        self.assertTrue(lines)
        for line in lines:
            self.assertLessEqual(len(line), 512 * 1024)
            self.assertTrue(line.endswith(b"\n"))
        self.assertEqual(diagnostic.getvalue(), "")
        return [json.loads(line) for line in lines]

    def test_real_jsonl_page_manifest_and_trimmed_context_have_full_envelope_budget(self):
        # Escaped controls/quotes + UTF-8 are deliberately not len(content).
        text = '\x01"中' * 25000
        base = self.source("offline", count=3, content=text)
        manifest = self.finish(base)["manifest"]
        request_id = "\x00" * 256
        responses = self.serve_requests([
            (request_id, "get_ai_scope_page", {**base, "scopeId": manifest["scopeId"], "cursor": None, "limit": 100}),
            ("context\\\"", "get_ai_message_context", {**base, "scopeId": manifest["scopeId"], "refId": "M000002", "before": 1, "after": 1}),
            ("manifest", "prepare_ai_scope", self.initial(base)),
            ("release", "release_ai_scope", {**base, "scopeId": manifest["scopeId"]}),
        ])
        self.assertTrue(all(response["ok"] for response in responses), responses)
        page = responses[0]["result"]
        self.assertEqual(responses[0]["requestId"], request_id)
        self.assertIsNotNone(page["nextCursor"])
        context = responses[1]["result"]
        self.assertEqual(context["items"][context["focusIndex"]]["content"], text)
        self.assertLess(len(context["items"]), 3)
        self.assertTrue(context["hasEarlier"] or context["hasLater"])
        self.assertEqual(responses[2]["result"]["status"], "ready")
        self.assertEqual(responses[3]["result"], {"released": True})

    def test_ready_checks_actual_escaped_request_id_not_only_result_length(self):
        base = self.source("offline", count=0)
        manager = self.context.ai_scopes
        ready = self.finish(base)
        limit = manager.limits.response_bytes
        baseline = len(json_bytes(ready))
        manager.clear()
        conversation = self.context.offline.conversations[0]
        title = "T" * (limit - baseline + len(conversation.title.encode("utf-8")) - 200)
        self.context.offline = dataclasses.replace(self.context.offline, conversations=(
            dataclasses.replace(conversation, title=title),))
        self.context.request_id = "\x00" * 256
        with self.assertRaises(AiScopeError) as caught:
            self.finish(base)
        self.assertEqual(caught.exception.code, "AI_BUDGET_EXCEEDED")
        self.assertFalse(manager.scopes)
        self.assertFalse(manager.preparations)
        self.assertEqual(manager.bytes_used, 0)

    def test_dispatch_final_guard_blocks_result_that_fits_without_its_envelope(self):
        base = self.source("offline", count=0)
        limit = self.context.ai_scopes.limits.response_bytes
        # Simulate a future handler regression: final dispatch must still refuse
        # a result below 512KiB whose actual envelope+escaped ID exceeds 512KiB.
        result = {"value": "X" * (limit - 700)}
        self.assertLess(len(json_bytes(result)), limit)
        self.assertGreater(envelope_size(result, "\x00" * 256), limit)
        with patch.dict(worker.HANDLERS, {"get_ai_scope_page": lambda body, context: result}):
            responses = self.serve_requests([("\x00" * 256, "get_ai_scope_page", base)])
        self.assertFalse(responses[0]["ok"])
        self.assertEqual(responses[0]["error"]["code"], "AI_BUDGET_EXCEEDED")
        self.assertNotIn("XXXXX", json.dumps(responses))

    def test_unexpected_ai_exception_has_fixed_code_no_details_or_stderr(self):
        base = self.source("offline", count=1)
        forbidden = "synthetic-private-path-and-chat-and-key"
        with patch.object(worker._MemoryAiSource, "read_batch", side_effect=RuntimeError(forbidden)):
            responses = self.serve_requests([("failure", "prepare_ai_scope", self.initial(base))])
        self.assertFalse(responses[0]["ok"])
        self.assertEqual(responses[0]["error"]["code"], "AI_SCOPE_READ_FAILED")
        self.assertNotIn(forbidden, json.dumps(responses))
        self.assertEqual(self.context.ai_scopes.bytes_used, 0)

    def test_ascii_control_request_id_never_evades_the_256_utf8_byte_limit(self):
        base = self.source("offline", count=0)
        responses = self.serve_requests([("中" * 86, "prepare_ai_scope", self.initial(base))])
        self.assertFalse(responses[0]["ok"])
        self.assertEqual(responses[0]["error"]["code"], "INVALID_ARGUMENT")


if __name__ == "__main__":
    unittest.main()
