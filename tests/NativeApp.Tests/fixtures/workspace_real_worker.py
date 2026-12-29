"""Production dispatcher with authored plaintext SQLite and SILK silence.

Account discovery and connect are explicitly replaced. No real WeChat connection,
process injection, encrypted database or user recording is accessed.
"""
import io
import json
import sys
from pathlib import Path

project, root = map(Path, sys.argv[1:3])
sys.path[:0] = [str(project / "src/PythonWorker"), str(project / "tests/PythonWorker.Tests")]
import worker
import pysilk
from synthetic_messages import SyntheticSourceFactory
from wechat_context_exporter.voice import VoiceTranscriptCache
from wechat_memory.transcript_index import TranscriptIndex
from unittest.mock import Mock

base_context = worker.Context


class SyntheticContext(base_context):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        factory = SyntheticSourceFactory(root)
        factory.add_shard("message_0.db", {"c": [
            {"create_time": 1795478400 + i, "local_id": i + 1, "server_id": 7, "local_type": 34,
             "content": '<msg><voicemsg voicelength="1000"/></msg>'} for i in range(2)]})
        source = self.wechat = factory.source()
        source._transcripts = cache = VoiceTranscriptCache(root / "transcripts", correction_namespace="authored-native")
        source._transcript_index = TranscriptIndex(cache.root, "authored-native")
        source.voice_available = True
        paths = []
        for i in range(2):
            path = root / f"authored-silence-{i}.silk"
            with path.open("wb") as stream:
                pysilk.encode(io.BytesIO(b"\0\0" * (16000 + 320 * i)), stream, 16000, 24000)
            paths.append(path)
            cache.save(path, f"合成模型原文{i}", "small")
        source._voices = Mock()
        source._voices.resolve.side_effect = lambda database, conversation, local, server: paths[local - 1]


def connect(payload, context):
    worker._activate_source(context, "wechat4", force=True)
    return {"connected": True, "source": "wechat4", "accountLabel": "明确合成账户",
            "conversationCount": 1, "messageTableCount": 1, "imageKeyAvailable": False, "voiceAvailable": True,
            "sourceSessionId": context.source_session_id}


worker.Context = SyntheticContext
worker.HANDLERS["list_accounts"] = lambda payload, context: {"items": [
    {"token": "authored-account", "label": "明确合成账户", "lastUsed": "", "recent": True}]}
worker.HANDLERS["connect"] = connect

for name, operation in list(worker.HANDLERS.items()):
    def logged(payload, context, name=name, operation=operation):
        with (root / "requests.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"command": name, "payload": payload}, ensure_ascii=False) + "\n")
        result = operation(payload, context)
        if name in worker.message_workspace.COMMANDS:
            with (root / "responses.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"command": name, "result": result}, ensure_ascii=False) + "\n")
        return result
    worker.HANDLERS[name] = logged

protocol_out = sys.stdout.buffer
sys.stdout = sys.stderr
raise SystemExit(worker.serve(sys.stdin.buffer, protocol_out, str(project / "demo/conversations.json"),
                             str(root / "jobs"), str(root / "scenes.json"), str(root / "models")))
