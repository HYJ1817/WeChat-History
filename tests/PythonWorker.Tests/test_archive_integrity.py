"""Regression cases for archive identity, export ownership and atomic publication."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src/PythonWorker"), str(ROOT / "src/PythonWorker/vendor")]

from PIL import Image
from wechat_context_exporter.models import Conversation, Message, MessageType
from wechat_memory import exporters
from wechat_memory.offline_import import OfflineImportError, load_json_file
import worker


class ArchiveIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="wechat-archive-integrity-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.conversation = Conversation("synthetic", "Synthetic")

    def message(self, identifier="same", kind=MessageType.TEXT, content="Synthetic"):
        return Message(identifier, self.conversation.id, "Synthetic",
                       datetime(2026, 1, 1, tzinfo=timezone.utc), kind, content)

    def image(self, name="image.png", color="blue"):
        path = self.root / name
        with Image.new("RGB", (24, 18), color) as image:
            image.save(path)
        return path

    def test_other_format_export_cannot_delete_or_replace_json_assets(self):
        source = self.image()
        message = self.message(kind=MessageType.IMAGE, content=str(source))
        archive = self.root / "chat.json"
        exporters.export_conversation(self.conversation, [message], archive, "json")
        entry = json.loads(archive.read_text(encoding="utf-8"))["conversations"][0]["messages"][0]
        asset = self.root / entry["content"]
        original = asset.read_bytes()
        exporters.export_conversation(self.conversation, [message], self.root / "chat.md",
                                      "markdown", materialize_media=False)
        self.assertTrue(asset.is_file())
        self.assertEqual(asset.read_bytes(), original)
        red = self.image("other.png", "red")
        exporters.export_conversation(self.conversation,
                                      [self.message(kind=MessageType.IMAGE, content=str(red))],
                                      self.root / "chat.md", "markdown", overwrite=True)
        self.assertEqual(asset.read_bytes(), original)

    def test_no_overwrite_is_enforced_at_commit_and_rolls_back_assets(self):
        output = self.root / "race.json"
        stage = exporters._stage_text

        def concurrent_writer(destination, text):
            staged = stage(destination, text)
            destination.write_bytes(b"OTHER_WRITER")
            return staged

        with patch.object(exporters, "_stage_text", side_effect=concurrent_writer):
            with self.assertRaises(exporters.ExportError) as error:
                exporters.export_conversation(self.conversation,
                    [self.message(kind=MessageType.IMAGE, content=str(self.image()))], output, "json")
        self.assertEqual(error.exception.code, "OUTPUT_EXISTS")
        self.assertEqual(output.read_bytes(), b"OTHER_WRITER")
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["image.png", "race.json"])

    def test_duplicate_public_ids_roundtrip_without_deduplication(self):
        output = self.root / "duplicates.json"
        messages = [self.message(content="first"), self.message(content="second"),
                    self.message("archive-000001", content="third")]
        exporters.export_conversation(self.conversation, messages, output, "json", materialize_media=False)
        wire = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(wire["version"], 2)
        entries = wire["conversations"][0]["messages"]
        self.assertEqual(len({item["archive_id"] for item in entries}), 3)
        imported = load_json_file(output)
        self.assertEqual(imported.schema, "wechat-memory-json-v2")
        self.assertEqual([m.id for m in imported.conversations[0].messages], [m.id for m in messages])
        self.assertEqual([m.content for m in imported.conversations[0].messages], [m.content for m in messages])

    def test_unique_public_ids_keep_v1_compatibility(self):
        output = self.root / "v1.json"
        exporters.export_conversation(self.conversation, [self.message()], output, "json")
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["version"], 1)
        self.assertEqual(load_json_file(output).schema, "wechat-memory-json-v1")

    def test_v2_requires_unique_archive_ids_but_keeps_v1_duplicate_rejection(self):
        entry = {"id": "same", "sender": "Synthetic", "timestamp": "2026-01-01T00:00:00Z",
                 "type": "text", "content": "first"}
        for version, entries in [(1, [entry, entry]), (2, [entry]),
                                  (2, [dict(entry, archive_id="a"), dict(entry, archive_id="a")])]:
            with self.subTest(version=version, entries=len(entries)):
                output = self.root / "invalid.json"
                output.write_text(json.dumps({"version": version, "conversations": [
                    {"id": "synthetic", "name": "Synthetic", "messages": entries}]}), encoding="utf-8")
                with self.assertRaises(OfflineImportError) as error:
                    load_json_file(output)
                self.assertEqual(error.exception.code, "SOURCE_INVALID")

    def test_duplicate_public_ids_preserve_each_pdf_image(self):
        blue, red = self.image(), self.image("red.png", "red")
        messages = [self.message(kind=MessageType.IMAGE, content=str(blue)),
                    self.message(kind=MessageType.IMAGE, content=str(red)), self.message()]
        observed = []
        original = exporters.ImagePageRenderer.render

        def render(renderer, conversation, message, position, total):
            observed.append((message.content, position, total))
            return original(renderer, conversation, message, position, total)

        def pdf_temp():
            return Path(tempfile.mkdtemp(prefix="pdf-", dir=self.root))

        with patch.object(exporters, "_create_pdf_temp_dir", side_effect=pdf_temp), \
             patch.object(exporters.ImagePageRenderer, "render", new=render):
            result = exporters.export_conversation(self.conversation, messages,
                                                   self.root / "duplicates.pdf", "pdf")
        self.assertEqual(result.image_page_count, 2)
        self.assertEqual(observed, [(str(blue), 1, 2), (str(red), 2, 2)])


class StrictEnvelopeTests(unittest.TestCase):
    def exchange(self, raw):
        output = io.BytesIO()
        code = worker.serve(io.BytesIO(raw), output, "unused-synthetic.json")
        self.assertEqual(code, 0)
        return [json.loads(line) for line in output.getvalue().splitlines()]

    def test_invalid_unicode_id_returns_one_error_then_keeps_connection_usable(self):
        invalid = b'{"protocolVersion":1,"requestId":"\\ud800","type":"request","command":"hello"}\n'
        valid = b'{"protocolVersion":1,"requestId":"next","type":"request","command":"hello"}\n'
        responses = self.exchange(invalid + valid)
        self.assertEqual(len(responses), 2)
        self.assertFalse(responses[0]["ok"])
        self.assertIsNone(responses[0]["requestId"])
        self.assertTrue(responses[1]["ok"])

    def test_boolean_version_and_duplicate_fields_are_rejected(self):
        for raw in [b'{"protocolVersion":true,"requestId":"x","type":"request","command":"hello"}\n',
                    b'{"protocolVersion":1,"requestId":"x","type":"request","command":"shutdown","command":"hello"}\n']:
            with self.subTest(raw=raw):
                response = self.exchange(raw)[0]
                self.assertFalse(response["ok"])


class UnicodeSnippetTests(unittest.TestCase):
    def test_expanding_casefold_keeps_the_real_match_in_the_snippet(self):
        from wechat_memory.global_search import _snippet
        for prefix, query in [("ß" * 500, "needle"), ("ﬃ" * 500, "strasse"), ("😀" * 500, "needle")]:
            with self.subTest(prefix=prefix[0]):
                content = prefix + ("Straße" if query == "strasse" else query) + "z" * 500
                self.assertIn(query, _snippet(content, query).casefold())


if __name__ == "__main__":
    unittest.main()
