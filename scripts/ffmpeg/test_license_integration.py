"""Synthetic-only recovery tests; no decoder/compiler/app or network execution."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location("ffmpeg_license_integration", Path(__file__).with_name("integrate-license-assets.py"))
TOOL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TOOL)


class LicenseRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="wechat-ffmpeg-license-recovery-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.license = self.root / "licenses"
        self.license.mkdir()
        self.history = self.license / "historical"
        self.old = {name: ("synthetic old " + name).encode() for name in TOOL.HISTORICAL_HASHES}
        self.hashes = {name: hashlib.sha256(data).hexdigest() for name, data in self.old.items()}
        for name, data in self.old.items():
            (self.license / name).write_bytes(data)
        self.patches = mock.patch.multiple(TOOL, LICENSE_DIR=self.license, HISTORICAL_DIR=self.history, HISTORICAL_HASHES=self.hashes)
        self.patches.start()
        self.addCleanup(self.patches.stop)

    def test_initial_preservation_removes_only_old_gpl_notice(self):
        self.assertEqual(TOOL.preserve_historical_records(), self.hashes)
        for name, data in self.old.items():
            self.assertEqual((self.history / name).read_bytes(), data)
            if name != "COPYING.GPLv3.txt":
                self.assertEqual((self.license / name).read_bytes(), data)
        self.assertFalse((self.license / "COPYING.GPLv3.txt").exists())

    def test_interrupted_recovery_does_not_require_deleted_current_names(self):
        TOOL.preserve_historical_records()
        for name in ("BINARY-LICENSE.txt", "SOURCE.txt", "SOURCES.json"):
            (self.license / name).unlink()
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.history.iterdir()}
        self.assertEqual(TOOL.preserve_historical_records(), self.hashes)
        self.assertEqual(before, {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.history.iterdir()})

    def test_recovery_preserves_new_current_files(self):
        TOOL.preserve_historical_records()
        current = {name: ("synthetic current " + name).encode() for name in ("BINARY-LICENSE.txt", "SOURCE.txt", "SOURCES.json")}
        for name, data in current.items():
            (self.license / name).write_bytes(data)
        TOOL.preserve_historical_records()
        for name, data in current.items():
            self.assertEqual((self.license / name).read_bytes(), data)

    def test_corrupt_history_is_refused_without_overwrite(self):
        TOOL.preserve_historical_records()
        path = self.history / "SOURCES.json"
        path.write_bytes(b"synthetic corrupted history")
        with self.assertRaisesRegex(RuntimeError, "pinned bytes"):
            TOOL.preserve_historical_records()
        self.assertEqual(path.read_bytes(), b"synthetic corrupted history")

    def test_missing_history_member_is_refused(self):
        TOOL.preserve_historical_records()
        (self.history / "SOURCE.txt").unlink()
        with self.assertRaisesRegex(RuntimeError, "member set"):
            TOOL.preserve_historical_records()

    def test_unrecognized_root_gpl_notice_is_not_removed(self):
        TOOL.preserve_historical_records()
        path = self.license / "COPYING.GPLv3.txt"
        path.write_bytes(b"synthetic unexpected root notice")
        with self.assertRaisesRegex(RuntimeError, "unrecognized"):
            TOOL.preserve_historical_records()
        self.assertEqual(path.read_bytes(), b"synthetic unexpected root notice")


if __name__ == "__main__":
    unittest.main(verbosity=2)
