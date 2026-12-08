"""Delivery checks and independent-process scene writers, using synthetic state."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from test_tasks import TaskTestCase
from wechat_context_exporter.delivery import base as delivery
from wechat_context_exporter.scenes import SceneStore


class DeliveryIntegrityTests(TaskTestCase):
    def test_changed_artifact_is_rejected_before_any_delivery_output(self):
        exported = self.export()
        job_id = exported["job"]["jobId"]
        archive = self.jobs_root / "Ready" / job_id / "files"
        (archive / "chat.md").write_text("Changed synthetic text", encoding="utf-8")
        output = self.temp_dir / "delivery"
        output.mkdir()
        result = self.service.deliver_job(job_id, {"kind": "folder", "root": str(output)})
        self.assertEqual(result["delivery"]["status"], "failed")
        self.assertEqual(list(output.iterdir()), [])

    def test_artifact_changed_between_validation_and_copy_is_rejected(self):
        exported = self.export()
        job_id = exported["job"]["jobId"]
        stage = delivery._stage_artifact

        def change_then_copy(source, staged, artifact):
            source.write_bytes(b"changed after validation")
            return stage(source, staged, artifact)

        output = self.temp_dir / "delivery"
        output.mkdir()
        with patch.object(delivery, "_stage_artifact", side_effect=change_then_copy):
            result = self.service.deliver_job(job_id, {"kind": "folder", "root": str(output)})
        self.assertEqual(result["delivery"]["status"], "failed")
        self.assertEqual(list(output.iterdir()), [])

    def test_new_and_legacy_asset_directories_both_travel(self):
        def writer(files, formats):
            paths = self.write_export(files, formats)
            for name in ("chat.md_assets", "chat.json_assets", "chat_assets"):
                (files / name).mkdir()
                (files / name / "synthetic.png").write_bytes(b"synthetic image bytes")
            return paths

        exported = self.export(export_fn=writer)
        result = self.service.deliver_job(exported["job"]["jobId"],
                                         {"kind": "folder", "root": str(self.temp_dir / "delivery")})
        self.assertEqual(result["delivery"]["status"], "delivered")
        destination = Path(result["delivery"]["destination"])
        for name in ("chat.md_assets", "chat.json_assets", "chat_assets"):
            self.assertEqual((destination / name / "synthetic.png").read_bytes(), b"synthetic image bytes")

    def test_existing_destination_payload_is_never_replaced(self):
        exported = self.export()
        record = self.service._load_record(exported["job"]["jobId"])
        destination = self.temp_dir / "existing"
        destination.mkdir()
        sentinel = destination / "chat.md"
        sentinel.write_bytes(b"USER_CONTENT")
        with self.assertRaises(delivery.DeliveryError):
            delivery.copy_artifacts(record, destination)
        self.assertEqual(sentinel.read_bytes(), b"USER_CONTENT")
        self.assertFalse((destination / "chat.json").exists())

    def test_existing_prompt_is_never_overwritten(self):
        from wechat_context_exporter.delivery.folder import FolderDelivery, PROMPT_FILENAME
        from wechat_context_exporter.delivery.base import DeliveryRequest
        exported = self.export(prompt="Synthetic prompt")
        record = self.service._load_record(exported["job"]["jobId"])
        target = FolderDelivery(self.temp_dir / "delivery")
        request = DeliveryRequest(record, prompt="Synthetic prompt")
        destination = target.destination_for(request)
        destination.mkdir(parents=True)
        (destination / PROMPT_FILENAME).write_bytes(b"USER_PROMPT")
        with self.assertRaises(delivery.DeliveryError):
            target.deliver(request)
        self.assertEqual((destination / PROMPT_FILENAME).read_bytes(), b"USER_PROMPT")

    def test_identical_destination_can_be_retried_without_losing_user_files(self):
        exported = self.export()
        record = self.service._load_record(exported["job"]["jobId"])
        destination = self.temp_dir / "existing"
        delivery.copy_artifacts(record, destination)
        (destination / "notes.txt").write_bytes(b"USER_CONTENT")
        delivery.copy_artifacts(record, destination)
        self.assertEqual((destination / "notes.txt").read_bytes(), b"USER_CONTENT")


class SceneWriterTests(TaskTestCase):
    def test_independent_process_saves_do_not_lose_updates(self):
        source = str(Path(__file__).resolve().parents[2] / "src/PythonWorker/vendor")
        script = """import sys
sys.path.insert(0, sys.argv[1])
from wechat_context_exporter.scenes import Scene, SceneStore
import time
store = SceneStore(sys.argv[2])
original_load = store._load
def slow_load():
    snapshot = original_load()
    time.sleep(0.01)
    return snapshot
store._load = slow_load
for i in range(20):
    store.save(Scene(id=sys.argv[3]+str(i), name='Synthetic'))
"""
        processes = [subprocess.Popen([sys.executable, "-I", "-B", "-c", script,
                                      source, str(self.scenes_file), prefix],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                     for prefix in ("a", "b")]
        try:
            for process in processes:
                output, error = process.communicate(timeout=20)
                self.assertEqual(process.returncode, 0, error.decode("utf-8", errors="replace"))
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
        scenes = SceneStore(self.scenes_file)._load()
        self.assertEqual({s.id for s in scenes}, {prefix + str(i) for prefix in ("a", "b") for i in range(20)})
        self.assertEqual(list(self.temp_dir.glob("*.tmp")), [])
