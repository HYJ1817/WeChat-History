#!/usr/bin/env python3
"""Offline synthetic/static release tooling checks; NOT app/installer acceptance.

All fixtures are tiny authored synthetic inputs, retained in a fresh
explicit evidence directory. No build, compiler, UI, installer, provider, user
settings, WeChat, real app artifact or network access is used by these tests.
"""
from __future__ import annotations

import argparse
import ast
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("release_tooling_under_test", HERE / "release_tooling.py")
TOOL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TOOL)
EVIDENCE = None


class NegativeReleaseTests(unittest.TestCase):
    def setUp(self):
        self.root = EVIDENCE / self.id().split(".")[-1]
        self.root.mkdir()

    def put(self, name, data=b"SYNTHETIC INVALID NEGATIVE FIXTURE\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def simple_info(self, **changes):
        value = {"schemaVersion": 1, "application": "WeChat-History", "version": "0.4.0", "fileVersion": "0.4.0.0",
                 "source": {"headCommit": "1" * 40, "headTree": "2" * 40,
                            "dirty": True, "snapshotCommitted": False, "identityKind": "dirty-working-tree"}}
        value.update(changes)
        self.put("app/BUILD-INFO.json", json.dumps(value).encode())
        self.put("app/BUILD-SOURCE-MANIFEST.json", b"{}")
        return self.root / "app"

    def source_commands(self, path, data, *, status=b" M source.cs\0", ignored=b"", flags=b"H source.cs\0"):
        """No real Git writes/commits: controlled read-only Git response fixture."""
        def fake_git(root, *args):
            key = args[0]
            if key == "rev-parse":
                return {"--show-toplevel": (str(path) + "\n").encode(), "HEAD": b"1" * 40 + b"\n", "HEAD^{tree}": b"2" * 40 + b"\n"}[args[1]]
            if key == "status":
                return status
            if key == "ls-tree":
                return b"source.cs\0"
            if key == "ls-files":
                if "-v" in args:
                    return flags
                if "--stage" in args:
                    return b"100644 " + b"3" * 40 + b" 0\tsource.cs\0"
                if "--ignored" in args:
                    return ignored
                return b"source.cs\0"
            raise AssertionError(args)
        return mock.patch.object(TOOL, "git", side_effect=fake_git)

    def test_plaintext_exe_refused_without_execution(self):
        path = self.put("plaintext.exe")
        with mock.patch.object(TOOL.subprocess, "run", side_effect=AssertionError("must not execute")):
            with self.assertRaisesRegex(TOOL.ReleaseError, "PE executable"):
                TOOL.check_pe(path)

    def test_mz_only_exe_refused(self):
        path = self.put("mz.exe", b"MZ" + bytes(62))
        with self.assertRaisesRegex(TOOL.ReleaseError, "header offset"):
            TOOL.check_pe(path)

    def test_forged_pe_with_missing_section_refused(self):
        data = bytearray(512)
        data[:2] = b"MZ"
        struct.pack_into("<I", data, 60, 64)
        data[64:68] = b"PE\0\0"
        struct.pack_into("<HHIIIHH", data, 68, 0x8664, 1, 0, 0, 0, 112, 2)
        struct.pack_into("<H", data, 88, 0x20B)
        struct.pack_into("<I", data, 104, 4096)
        section = 88 + 112
        struct.pack_into("<IIII", data, section + 8, 256, 4096, 256, 512)
        struct.pack_into("<I", data, section + 36, 0x60000020)
        path = self.put("truncated.exe", data)
        with self.assertRaisesRegex(TOOL.ReleaseError, "truncated/overlapping"):
            TOOL.check_pe(path)

    def test_wrong_machine_exe_refused(self):
        data = bytearray(128)
        data[:2] = b"MZ"
        struct.pack_into("<I", data, 60, 64)
        data[64:68] = b"PE\0\0"
        struct.pack_into("<HHIIIHH", data, 68, 0x14C, 1, 0, 0, 0, 112, 2)
        path = self.put("wrong-machine.exe", data)
        with self.assertRaisesRegex(TOOL.ReleaseError, "architecture"):
            TOOL.check_pe(path, machine=0x8664)

    def test_binary_version_mismatch_refused(self):
        with mock.patch.object(TOOL, "check_pe", return_value={}), mock.patch.object(TOOL, "windows_file_version", return_value={"fileVersion": "0.3.0.0", "productVersion": "0.3.0.0"}):
            with self.assertRaisesRegex(TOOL.ReleaseError, "version mismatch"):
                TOOL.assert_binary_version(self.root / "not-executed.exe", "0.4.0")

    def test_missing_provenance_refused_before_pe_or_compiler(self):
        app = self.root / "app"
        app.mkdir()
        with mock.patch.object(TOOL, "check_pe", side_effect=AssertionError("must fail earlier")), mock.patch.object(TOOL.subprocess, "run", side_effect=AssertionError("must not execute")):
            with self.assertRaisesRegex(TOOL.ReleaseError, "BUILD-INFO"):
                TOOL.validate_app(app, "0.4.0")

    def test_build_version_mismatch_refused(self):
        app = self.simple_info(version="0.3.0")
        with self.assertRaisesRegex(TOOL.ReleaseError, "version/schema mismatch"):
            TOOL.validate_app(app, "0.4.0", allow_dirty=True)

    def test_dirty_claiming_committed_refused(self):
        app = self.simple_info()
        value = TOOL.load_json(app / "BUILD-INFO.json")
        value["source"]["snapshotCommitted"] = True
        (app / "BUILD-INFO.json").write_text(json.dumps(value), encoding="utf-8")
        with self.assertRaisesRegex(TOOL.ReleaseError, "contradictory source identity"):
            TOOL.validate_app(app, "0.4.0", allow_dirty=True)

    def test_dirty_build_requires_explicit_candidate_optin(self):
        app = self.simple_info()
        with self.assertRaisesRegex(TOOL.ReleaseError, "candidate-only"):
            TOOL.validate_app(app, "0.4.0")

    def test_tinyasr_evaluation_cannot_be_packaged_even_with_dirty_optin(self):
        from types import SimpleNamespace
        app = self.root / "app"
        app.mkdir()
        (app / "TINYASR-EVALUATION.json").write_text("{}", encoding="utf-8")
        args = SimpleNamespace(accepted_app_directory=app, output_root=self.root / "out",
                               project_root=self.root, version="0.4.1", allow_dirty_candidate=True)
        with mock.patch.object(TOOL, "validate_app", side_effect=AssertionError("before release checks")):
            with self.assertRaisesRegex(TOOL.ReleaseError, "TinyASR.*local evaluation"):
                TOOL.package(args)
        self.assertFalse((self.root / "out").exists())

    def test_manifest_hash_tampering_refused(self):
        app = self.simple_info(sourceManifest={"path": "BUILD-SOURCE-MANIFEST.json", "bytes": 2, "sha256": "0" * 64})
        with self.assertRaisesRegex(TOOL.ReleaseError, "no longer matches"):
            TOOL.validate_app(app, "0.4.0", allow_dirty=True)

    def test_added_payload_not_silently_ignored(self):
        self.put("app/README.md", b"tiny synthetic placeholder")
        before = TOOL.inventory(self.root / "app")
        self.put("app/unexpected.txt", b"negative mutation")
        self.assertNotEqual(before, TOOL.inventory(self.root / "app"))

    def test_private_files_rejected_before_content_read(self):
        # Only directory names are authored; no actual settings/secrets are used.
        for relative in ("settings/ai-settings.json", "logs/output.log", "worker/fixtures/data.json", "smoke-data/state.txt", "worker-build/worker.spec", "makensis.exe"):
            with self.subTest(relative=relative), self.assertRaises(TOOL.ReleaseError):
                TOOL.assert_payload_name(relative)
        self.put("app/settings/ai-settings.json", b"NOT USER DATA; SYNTHETIC NEGATIVE")
        with mock.patch.object(TOOL, "file_record", side_effect=AssertionError("private bytes must never be read")):
            with self.assertRaisesRegex(TOOL.ReleaseError, "private payload"):
                TOOL.inventory(self.root / "app")

    def test_path_traversal_and_case_collision_manifests_refused(self):
        for relative in ("../evil", "/root", "C:/root", "a\\evil", "a//evil", "a/./evil", "a/../evil"):
            with self.subTest(relative=relative), self.assertRaises(TOOL.ReleaseError):
                TOOL.safe_relative(relative)
        records = [{"path": name, "bytes": 1, "sha256": "0" * 64} for name in ("App.dll", "app.dll")]
        with self.assertRaisesRegex(TOOL.ReleaseError, "duplicate"):
            TOOL.indexed_records(records)

    def license_tree(self, entries):
        """Author a tiny synthetic LICENSES/nuget tree; returns (root, records)."""
        for relative, data in entries.items():
            path = self.root / "LICENSES" / "nuget" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return self.root

    def test_nuget_license_provenance_accepts_exact_bytes_and_rejects_line_ending_conversion(self):
        payload = b"synthetic license text\nwith lf only\n"
        digest = __import__("hashlib").sha256(payload).hexdigest()
        index = {"package": "synthetic/1.0.0", "files": [
            {"file": "LICENSES/nuget/synthetic/1.0.0/LICENSE.txt", "source": "synthetic-cache", "bytes": len(payload), "sha256": digest},
        ]}
        self.license_tree({"synthetic/1.0.0/LICENSE.txt": payload,
                           "synthetic/1.0.0/SOURCES.json": json.dumps(index).encode()})
        report = TOOL.verify_nuget_license_provenance(self.root)
        self.assertEqual((report["files"], report["problems"]), (1, []))
        # CRLF conversion is exactly the provenance corruption class being guarded.
        converted = payload.replace(b"\n", b"\r\n")
        (self.root / "LICENSES/nuget/synthetic/1.0.0/LICENSE.txt").write_bytes(converted)
        with self.assertRaisesRegex(TOOL.ReleaseError, "bytes changed"):
            TOOL.verify_nuget_license_provenance(self.root)

    def test_nuget_license_provenance_rejects_missing_truncated_and_escaping_records(self):
        payload = b"synthetic bytes"
        digest = __import__("hashlib").sha256(payload).hexdigest()
        base = {"package": "synthetic/1.0.0", "files": [
            {"file": "LICENSES/nuget/synthetic/1.0.0/LICENSE.txt", "source": "synthetic-cache", "bytes": len(payload), "sha256": digest},
        ]}
        for label, mutate in (
            ("missing", lambda: (self.root / "LICENSES/nuget/synthetic/1.0.0/LICENSE.txt").unlink()),
            ("truncated", lambda: (self.root / "LICENSES/nuget/synthetic/1.0.0/LICENSE.txt").write_bytes(payload[:-1])),
        ):
            with self.subTest(label=label):
                self.license_tree({"synthetic/1.0.0/LICENSE.txt": payload,
                                   "synthetic/1.0.0/SOURCES.json": json.dumps(base).encode()})
                mutate()
                with self.assertRaises(TOOL.ReleaseError):
                    TOOL.verify_nuget_license_provenance(self.root)
        escaping = json.loads(json.dumps(base))
        escaping["files"][0]["file"] = "LICENSES/other.txt"
        self.license_tree({"synthetic/1.0.0/LICENSE.txt": payload,
                           "synthetic/1.0.0/SOURCES.json": json.dumps(escaping).encode()})
        with self.assertRaisesRegex(TOOL.ReleaseError, "escapes"):
            TOOL.verify_nuget_license_provenance(self.root)

    def test_output_reuse_and_nested_output_refused(self):
        app = self.root / "app"
        app.mkdir()
        existing = self.root / "existing"
        existing.mkdir()
        for output in (existing, app / "nested", self.root):
            with self.subTest(output=output), self.assertRaises(TOOL.ReleaseError):
                TOOL.assert_disjoint_output(app, output)

    def test_output_file_write_never_overwrites(self):
        path = self.put("existing.json", b"keep failed evidence")
        with self.assertRaises(FileExistsError):
            TOOL.write_new_json(path, {"overwrite": True})
        self.assertEqual(path.read_bytes(), b"keep failed evidence")

    def test_changed_dirty_source_detected_even_if_status_unchanged(self):
        source = self.put("source.cs", b"synthetic source BEFORE")
        with self.source_commands(self.root, b""):
            snapshot = TOOL.source_snapshot(self.root)
            source.write_bytes(b"synthetic source AFTER")
            with self.assertRaisesRegex(TOOL.ReleaseError, "source changed"):
                TOOL.assert_source_unchanged(self.root, snapshot)
        self.assertTrue(snapshot["dirty"])
        self.assertFalse(snapshot["snapshotCommitted"])

    def test_ignored_build_input_is_not_claimed_committed(self):
        self.put("source.cs", b"synthetic source")
        self.put("src/ignored.cs", b"synthetic ignored compile input")
        with self.source_commands(self.root, b"", status=b"", ignored=b"src/ignored.cs\0"):
            snapshot = TOOL.source_snapshot(self.root)
        self.assertTrue(snapshot["dirty"])
        self.assertFalse(snapshot["snapshotCommitted"])
        self.assertEqual(snapshot["ignoredBuildInputPaths"], ["src/ignored.cs"])

    def test_edit_revert_or_touch_source_is_also_detected(self):
        source = self.put("source.cs", b"synthetic unchanged final bytes")
        with self.source_commands(self.root, b""):
            snapshot = TOOL.source_snapshot(self.root)
            stamp = source.stat()
            os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
            with self.assertRaisesRegex(TOOL.ReleaseError, "source changed"):
                TOOL.assert_source_unchanged(self.root, snapshot)

    def test_external_ffmpeg_plaintext_size_and_hash_refused(self):
        path = self.put("external-ffmpeg.exe", b"SYNTHETIC NEGATIVE NOT FFMPEG")
        with mock.patch.object(TOOL.subprocess, "run", side_effect=AssertionError("must not execute FFmpeg")):
            with self.assertRaisesRegex(TOOL.ReleaseError, "size/SHA256"):
                TOOL.validate_ffmpeg(path)
        with mock.patch.object(TOOL, "file_record", return_value={"path": TOOL.FFMPEG_PAYLOAD, "bytes": TOOL.FFMPEG_BYTES, "sha256": "0" * 64}):
            with self.assertRaisesRegex(TOOL.ReleaseError, "size/SHA256"):
                TOOL.validate_ffmpeg(path)

    def test_external_ffmpeg_regular_pe_is_required_in_addition_to_identity(self):
        path = self.put("plaintext-identity-mocked.exe")
        record = {"path": TOOL.FFMPEG_PAYLOAD, "bytes": TOOL.FFMPEG_BYTES, "sha256": TOOL.FFMPEG_SHA256}
        with mock.patch.object(TOOL, "file_record", return_value=record):
            with self.assertRaisesRegex(TOOL.ReleaseError, "PE executable"):
                TOOL.validate_ffmpeg(path)

    def test_ambient_and_duplicate_worker_ffmpeg_refused_before_smoke(self):
        for number, relative in enumerate(("_internal/imageio_ffmpeg/entry.py", "_internal/imageio-ffmpeg.dist-info/METADATA", "_internal/ffmpeg-win64.exe", "other/ffmpeg.exe")):
            app = self.root / f"app-{number}"
            path = app / "worker" / relative
            path.parent.mkdir(parents=True)
            path.write_bytes(b"SYNTHETIC INVALID NEGATIVE")
            with self.subTest(relative=relative), self.assertRaises(TOOL.ReleaseError):
                TOOL.validate_worker_ffmpeg(app)
        app = self.root / "empty-ambient"
        (app / "worker/_internal/imageio_ffmpeg").mkdir(parents=True)
        # The shared payload-name guard now rejects even empty directories first.
        with self.assertRaisesRegex(TOOL.ReleaseError, "Forbidden imageio_ffmpeg payload"):
            TOOL.validate_worker_ffmpeg(app)

    def test_forbidden_distribution_paths_rejected_across_entire_payload(self):
        for relative in (
            "LICENSES/python-runtime/imageio_ffmpeg-0.8.1.dist-info/LICENSE",
            "LICENSES/python-runtime/imageio-ffmpeg-0.8.1.dist-info/licenses/COPYING",
            "LICENSES/python-runtime/IMAGEIO.FFMPEG-0.8.1.dist-info/NOTICE",
            "docs/ImageIO__--..FFmpeg/README.md",
            "worker/_internal/imageio_ffmpeg/__init__.py",
            "worker/_internal/imageio-ffmpeg.dist-info/METADATA",
            "imageio_ffmpeg.py",
        ):
            with self.subTest(relative=relative), self.assertRaisesRegex(TOOL.ReleaseError, "Forbidden imageio_ffmpeg payload"):
                TOOL.assert_payload_name(relative)

    def test_inventory_rejects_forbidden_metadata_and_empty_directories_before_reads(self):
        for number, relative in enumerate((
            "LICENSES/python-runtime/imageio_ffmpeg-0.8.1.dist-info/LICENSE",
            "LICENSES/python-runtime/imageio-ffmpeg-0.8.1.dist-info/licenses/COPYING",
            "docs/IMAGEIO.FFMPEG-0.8.1.dist-info/NOTICE",
            "worker/_internal/imageio__--ffmpeg/entry.py",
        )):
            app = self.root / f"app-{number}"
            self.put(f"app-{number}/{relative}")
            with self.subTest(relative=relative), mock.patch.object(TOOL, "file_record", side_effect=AssertionError("forbidden bytes must never be read")):
                with self.assertRaisesRegex(TOOL.ReleaseError, "Forbidden imageio_ffmpeg payload"):
                    TOOL.inventory(app)
        app = self.root / "empty-forbidden"
        (app / "LICENSES/python-runtime/ImageIO__FFmpeg-0.8.1.dist-info").mkdir(parents=True)
        with self.assertRaisesRegex(TOOL.ReleaseError, "Forbidden imageio_ffmpeg payload"):
            TOOL.inventory(app)

    def test_missing_explicit_worker_ffmpeg_refused(self):
        self.put("app/worker/synthetic.txt")
        with self.assertRaisesRegex(TOOL.ReleaseError, "is missing"):
            TOOL.validate_worker_ffmpeg(self.root / "app")

    def test_ai_license_index_keeps_old_build_as_historical_only(self):
        index = json.loads((HERE.parent / "LICENSES/AI-RESOLVED-SOURCES.json").read_text(encoding="utf-8"))
        self.assertEqual(index["schemaVersion"], 2)
        self.assertIn("BUILD-SOURCE-MANIFEST.json", index["snapshotPolicy"])
        self.assertNotIn("currentSnapshot", index)
        self.assertEqual(index["candidateSnapshots"], [])
        self.assertEqual(len(index["historicalSnapshots"]), 1)
        old = index["historicalSnapshots"][0]
        self.assertEqual(old["snapshotId"], "ai-continuation-publish-20261129-04")
        self.assertEqual(old["status"], "historical_frozen_candidate")
        self.assertEqual(old["acceptance"], "not_asserted")
        self.assertEqual(old["candidatePath"], "artifacts/ai-continuation-publish-20261129-04/微信记忆App")

    def test_source_asset_pin_and_release_name_match_current_notice_manifest(self):
        manifest = json.loads((HERE.parent / "LICENSES/ffmpeg/SOURCES.json").read_text(encoding="utf-8"))
        bundle = manifest["sourceBundle"]
        self.assertEqual(bundle["bytes"], TOOL.FFMPEG_SOURCE_BYTES)
        self.assertEqual(bundle["sha256"], TOOL.FFMPEG_SOURCE_SHA256)
        self.assertEqual(bundle["filename"], TOOL.FFMPEG_SOURCE_FILENAME)
        self.assertIn("public-sanitized", TOOL.FFMPEG_SOURCE_FILENAME)
        # A matching identity must retain the manifest's distribution name.
        record = {"path": TOOL.FFMPEG_SOURCE_FILENAME, "bytes": TOOL.FFMPEG_SOURCE_BYTES, "sha256": TOOL.FFMPEG_SOURCE_SHA256}
        with mock.patch.object(TOOL, "file_record", return_value=record) as read:
            self.assertEqual(TOOL.validate_ffmpeg_source(self.root / "not-opened.zip"), record)
            self.assertEqual(read.call_args.args[1], bundle["filename"])

    def test_source_archive_mismatch_and_worker_embedding_refused(self):
        archive = self.put("unrelated-source.zip", b"SYNTHETIC INVALID SOURCE ZIP")
        with self.assertRaisesRegex(TOOL.ReleaseError, "source ZIP size/SHA256"):
            TOOL.validate_ffmpeg_source(archive)
        with self.assertRaisesRegex(TOOL.ReleaseError, "separate release asset"):
            TOOL.assert_payload_name("worker/ffmpeg-source.zip")

    def test_hidden_git_index_flags_refused(self):
        for flags in (b"h source.cs\0", b"S source.cs\0"):
            with self.subTest(flags=flags), self.source_commands(self.root, b"", flags=flags), self.assertRaisesRegex(TOOL.ReleaseError, "index visibility"):
                TOOL.source_snapshot(self.root)

    def test_dirty_begin_has_no_completion_marker(self):
        source = {"dirty": True}
        args = argparse.Namespace(project_root=self.root, state_file=self.root / "state.json", allow_dirty_source=False, check_only=False)
        with mock.patch.object(TOOL, "source_snapshot", return_value=source):
            with self.assertRaisesRegex(TOOL.ReleaseError, "committed release"):
                TOOL.begin(args)
        self.assertFalse(args.state_file.exists())
        self.assertFalse((self.root / TOOL.BUILD_INFO).exists())

    def test_changed_source_finalize_writes_no_build_info(self):
        app = self.root / "app"
        app.mkdir()
        state = {"source": {"dirty": True}}
        state_path = self.put("state.json", json.dumps(state).encode())
        env_path = self.put("environment.json", b"{}")
        args = argparse.Namespace(app_directory=app, state_file=state_path, environment_file=env_path, project_root=self.root)
        with mock.patch.object(TOOL, "assert_source_unchanged", side_effect=TOOL.ReleaseError("source changed")):
            with self.assertRaisesRegex(TOOL.ReleaseError, "source changed"):
                TOOL.finalize(args)
        self.assertFalse((app / TOOL.BUILD_INFO).exists())

    def test_source_version_disagreement_refused(self):
        project = b"<Project><PropertyGroup><Version>0.4.0</Version><FileVersion>0.3.0.0</FileVersion><AssemblyVersion>0.4.0.0</AssemblyVersion></PropertyGroup></Project>"
        self.put("src/NativeApp/WeChat-History.csproj", project)
        with self.assertRaisesRegex(TOOL.ReleaseError, "disagree"):
            TOOL.project_version(self.root)

    def test_invalid_package_input_cannot_start_compiler_or_create_output(self):
        app = self.root / "app"
        app.mkdir()
        args = argparse.Namespace(accepted_app_directory=app, output_root=self.root / "fresh-final",
                                  project_root=self.root, version="0.4.0", makensis_path=self.root / "fake-compiler.exe", allow_dirty_candidate=False)
        with mock.patch.object(TOOL.subprocess, "run", side_effect=AssertionError("compiler must not execute")):
            with self.assertRaisesRegex(TOOL.ReleaseError, "BUILD-INFO"):
                TOOL.package(args)
        self.assertFalse(args.output_root.exists())

    def test_nsis_uninstall_path_injection_refused(self):
        invalid = ("../outside", "/root", "C:/root", "a/*.dll", "a/question?.txt", 'a/quote".txt',
                   "a/$INSTDIR.txt", "a/!include.txt", "a/line\nbreak", "a/line\rbreak", "a/nul.txt", "a/end.", "a/end ", "Uninstall.exe", "UNINSTALL.EXE")
        for relative in invalid:
            with self.subTest(relative=relative), self.assertRaises(TOOL.ReleaseError):
                TOOL.nsis_relative(relative)

    def test_uninstall_include_rejects_empty_payload(self):
        app = self.root / "empty"
        app.mkdir()
        with self.assertRaisesRegex(TOOL.ReleaseError, "empty payload"):
            TOOL.write_uninstall_include(app, self.root / "unsafe.nsh")
        self.assertFalse((self.root / "unsafe.nsh").exists())

    def test_uninstall_manifest_is_exact_not_recursive_for_arbitrary_install_dir(self):
        # Synthetic *negative-safety* fixture: a sibling unrelated file must never
        # appear in Delete directives. Nothing is compiled, installed or deleted.
        self.put("payload/dir/app.dll")
        self.put("payload/license.txt")
        unrelated = self.put("user-documents/keep-me.txt", b"UNRELATED SYNTHETIC NEGATIVE SENTINEL")
        include = self.root / "UNINSTALL-PAYLOAD.nsh"
        TOOL.write_uninstall_include(self.root / "payload", include)
        lines = [line for line in include.read_text(encoding="utf-8-sig").splitlines() if line and not line.startswith(";")]
        self.assertEqual(lines, ['Delete "$INSTDIR\\dir\\app.dll"', 'Delete "$INSTDIR\\license.txt"',
                                 'Delete "$INSTDIR\\Uninstall.exe"', 'RMDir "$INSTDIR\\dir"', 'RMDir "$INSTDIR"'])
        self.assertNotIn("keep-me", include.read_text(encoding="utf-8-sig"))
        self.assertEqual(unrelated.read_bytes(), b"UNRELATED SYNTHETIC NEGATIVE SENTINEL")


class PythonLicenseCopyTests(unittest.TestCase):
    """Execute only the source collector block against authored offline inputs."""

    def setUp(self):
        self.root = EVIDENCE / self.id().split(".")[-1]
        self.root.mkdir()

    def put(self, case, relative, data=b"SYNTHETIC LICENSE FIXTURE\n"):
        path = self.root / case / "site-packages" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def junction(self, link, target):
        link.parent.mkdir(parents=True, exist_ok=True)
        target.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        self.assertEqual(0, result.returncode, result.stderr.decode(errors="replace"))

    def collect(self, case, synthetic_reparse_leaf=None):
        directory = self.root / case
        output = directory / "copied"
        script = directory / "collector-probe.ps1"
        script.write_text(r'''param([string]$SourceScript,[string]$SitePackages,[string]$OutputDirectory,[string]$SyntheticReparseLeaf)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
if ($SyntheticReparseLeaf) {
    # A branch fixture, not a claim that this ordinary file is a real symlink.
    function Get-ChildItem {
        param([string]$LiteralPath,[switch]$Force,[switch]$Directory,[string]$Filter,[switch]$File,[switch]$Recurse,[string]$ErrorAction)
        foreach ($entry in @(Microsoft.PowerShell.Management\Get-ChildItem @PSBoundParameters)) {
            if ($entry.FullName -eq $SyntheticReparseLeaf) {
                [pscustomobject]@{FullName=$entry.FullName;Name=$entry.Name;BaseName=$entry.BaseName;Extension=$entry.Extension;PSIsContainer=$false;Attributes=[IO.FileAttributes]::ReparsePoint}
            } else { $entry }
        }
    }
}
$source = [IO.File]::ReadAllText($SourceScript)
$tokens = $null; $parseErrors = $null
$null = [System.Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$parseErrors)
if (@($parseErrors).Count -ne 0) { throw 'Source parse failed.' }
$start = $source.IndexOf('$forbiddenPythonDistributions =', [StringComparison]::Ordinal)
$end = $source.IndexOf('# Resolve exact versions', $start, [StringComparison]::Ordinal)
if ($start -lt 0 -or $end -le $start) { throw 'Collector block not unique/found.' }
$sitePackages = $SitePackages
$pythonLicenseTarget = $OutputDirectory
try {
    & ([scriptblock]::Create($source.Substring($start, $end - $start)))
    'LICENSE_PROBE:' + (@{rejected=$false;appExecuted=$false;buildExecuted=$false} | ConvertTo-Json -Compress)
    exit 0
} catch {
    'LICENSE_PROBE:' + (@{rejected=$true;reason=$_.Exception.Message;appExecuted=$false;buildExecuted=$false} | ConvertTo-Json -Compress)
    exit 4
}
''', encoding="utf-8-sig")
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                   str(HERE / "Publish.ps1"), str(directory / "site-packages"), str(output)]
        if synthetic_reparse_leaf is not None:
            command.extend(["-SyntheticReparseLeaf", str(synthetic_reparse_leaf)])
        result = subprocess.run(command, capture_output=True)
        (directory / "stdout.log").write_bytes(result.stdout)
        (directory / "stderr.log").write_bytes(result.stderr)
        lines = [line[len("LICENSE_PROBE:"):] for line in result.stdout.decode("utf-8-sig").splitlines()
                 if line.startswith("LICENSE_PROBE:")]
        self.assertEqual(1, len(lines), result.stdout.decode(errors="replace"))
        observation = {"command": command, "exitCode": result.returncode, "result": json.loads(lines[0]),
                       "outputExists": output.exists(),
                       "copiedFiles": sorted(path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file()) if output.exists() else []}
        (directory / "observation.json").write_text(json.dumps(observation, indent=2) + "\n", encoding="utf-8")
        self.assertEqual(b"", result.stderr)
        return result, output, observation

    def assert_rejected_before_output(self, case, synthetic_reparse_leaf=None):
        result, output, observation = self.collect(case, synthetic_reparse_leaf)
        self.assertEqual(4, result.returncode, observation)
        self.assertTrue(observation["result"]["rejected"])
        self.assertIn("reparse", observation["result"]["reason"].lower())
        self.assertFalse(output.exists(), observation)

    def test_python_license_copy_filters_bytecode_at_both_copy_roots(self):
        case = "ordinary"
        for relative in ("ordinary-1.0.dist-info/LICENSE.txt", "ordinary-1.0.dist-info/licenses/LICENSE",
                         "ordinary-1.0.dist-info/licenses/nested/NOTICE"):
            self.put(case, relative)
        for relative in ("ordinary-1.0.dist-info/LICENSE.pyc", "ordinary-1.0.dist-info/COPYING.PYO",
                         "ordinary-1.0.dist-info/NOTICE.PYC", "ordinary-1.0.dist-info/AUTHORS.pyo",
                         "ordinary-1.0.dist-info/__pycache__/LICENSE.txt",
                         "ordinary-1.0.dist-info/licenses/nested/cached.pyc", "ordinary-1.0.dist-info/licenses/cached.PYO",
                         "ordinary-1.0.dist-info/licenses/__PYCACHE__/not-bytecode.txt"):
            self.put(case, relative, b"SYNTHETIC GENERATED BYTECODE/CACHE\n")
        (self.root / case / "site-packages/ordinary-1.0.dist-info/licenses/empty/__pycache__").mkdir(parents=True)
        result, output, observation = self.collect(case)
        self.assertEqual(0, result.returncode, observation)
        self.assertEqual(observation["copiedFiles"], ["ordinary-1.0.dist-info/LICENSE", "ordinary-1.0.dist-info/LICENSE.txt",
                                                    "ordinary-1.0.dist-info/nested/NOTICE"])
        self.assertEqual(3, len(TOOL.inventory(output)))

    def test_python_license_copy_skips_normalized_forbidden_and_empty_cache_directories(self):
        case = "normalized"
        self.put(case, "ordinary-1.0.dist-info/LICENSE")
        for variant in ("imageio_ffmpeg", "imageio-ffmpeg", "IMAGEIO.FFMPEG", "ImageIO__--..FFmpeg"):
            self.put(case, variant + "-0.8.1.dist-info/LICENSE")
            self.put(case, variant + "-0.8.1.dist-info/licenses/COPYING")
        (self.root / case / "site-packages/ordinary-1.0.dist-info/licenses/__pycache__").mkdir(parents=True)
        result, _, observation = self.collect(case)
        self.assertEqual(0, result.returncode, observation)
        self.assertEqual(["ordinary-1.0.dist-info/LICENSE"], observation["copiedFiles"])

    def test_python_license_copy_rejects_directory_reparse_before_any_destination_write(self):
        for case in ("metadata-root", "licenses-root", "nested-directory", "empty-directory", "cache-directory"):
            with self.subTest(case=case):
                # A valid earlier distribution must not be copied before the bad one is rejected.
                self.put(case, "aa-ordinary-1.0.dist-info/LICENSE")
                base = self.root / case
                target = base / "outside-license-root"
                target.mkdir()
                if case != "empty-directory":
                    (target / "UNRELATED-SYNTHETIC.txt").write_bytes(b"NOT A LICENSE INPUT\n")
                if case == "metadata-root":
                    (target / "LICENSE").write_bytes(b"SYNTHETIC ROOT OUTSIDE METADATA\n")
                    link = base / "site-packages/zz-linked-1.0.dist-info"
                elif case == "licenses-root":
                    link = base / "site-packages/zz-linked-1.0.dist-info/licenses"
                else:
                    self.put(case, "zz-linked-1.0.dist-info/licenses/LICENSE")
                    name = "__pycache__" if case == "cache-directory" else "nested"
                    link = base / "site-packages/zz-linked-1.0.dist-info/licenses" / name
                self.junction(link, target)
                self.assert_rejected_before_output(case)

    def test_python_license_copy_rejects_simulated_file_reparse_before_any_write(self):
        for case, relative in (("top-notice", "NOTICE.txt"), ("nested-notice", "licenses/nested/NOTICE.txt"),
                               ("bytecode-leaf", "licenses/COPYING.pyc")):
            with self.subTest(case=case):
                self.put(case, "aa-ordinary-1.0.dist-info/LICENSE")
                leaf = self.put(case, "zz-linked-1.0.dist-info/" + relative, b"SYNTHETIC REPARSE ATTRIBUTE FIXTURE\n")
                self.assert_rejected_before_output(case, synthetic_reparse_leaf=leaf)

    def test_python_license_copy_rejects_file_reparse_before_notice_or_bytecode_copy(self):
        for case, relative in (("top-notice", "NOTICE.txt"), ("nested-notice", "licenses/nested/NOTICE.txt"),
                               ("bytecode-leaf", "licenses/COPYING.pyc")):
            with self.subTest(case=case):
                self.put(case, "aa-ordinary-1.0.dist-info/LICENSE")
                base = self.root / case
                target = base / "UNRELATED-SYNTHETIC.txt"
                target.write_bytes(b"NOT A LICENSE INPUT\n")
                link = base / "site-packages/zz-linked-1.0.dist-info" / relative
                link.parent.mkdir(parents=True, exist_ok=True)
                try:
                    link.symlink_to(target)
                except OSError as error:
                    if getattr(error, "winerror", None) == 1314:
                        self.skipTest("File-symlink creation requires a privilege unavailable to this test process.")
                    raise
                self.assert_rejected_before_output(case)


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell 5.1 native-command contract")
class PowerShellInvokeCheckedTests(unittest.TestCase):
    """Run only Invoke-Checked plus authored Python diagnostics; never a build."""

    def setUp(self):
        self.root = EVIDENCE / self.id().split(".")[-1]
        self.root.mkdir()

    def observe(self, mode="success-stderr", *, preference="Stop", initial_exit=0,
                arguments=(), missing=False, spaced_executable=False):
        probe = self.root / "synthetic native probe 路径.py"
        probe.write_text('''import json
from pathlib import Path
import sys
mode, marker, argv_path, *arguments = sys.argv[1:]
with Path(marker).open("a", encoding="utf-8") as stream:
    stream.write("invoked once\\n")
Path(argv_path).write_text(json.dumps(arguments, ensure_ascii=False), encoding="utf-8")
print("SYNTHETIC STDOUT BEFORE", flush=True)
if mode.endswith("stderr"):
    for line in ("258 INFO: PyInstaller: SYNTHETIC diagnostic only",
                 "SYNTHETIC STDERR SECOND LINE", "SYNTHETIC STDERR FINAL LINE"):
        print(line, file=sys.stderr, flush=True)
print("SYNTHETIC STDOUT AFTER", flush=True)
sys.exit(23 if mode == "nonzero-stderr" else 17 if mode == "nonzero-stdout" else 0)
''', encoding="utf-8")
        marker = self.root / "invocations.txt"
        argv_path = self.root / "observed arguments.json"
        argument_input = self.root / "input arguments.json"
        argument_input.write_text(json.dumps({"arguments": list(arguments)}, ensure_ascii=False), encoding="utf-8")
        executable = sys.executable
        if spaced_executable:
            # Existing directory + .. components exercises an executable path
            # containing spaces/Unicode without copying or fabricating an EXE.
            prefix = self.root / "native executable 路径"
            prefix.mkdir()
            executable = str(prefix / os.path.relpath(sys.executable, prefix))
        if missing:
            executable = str(self.root / "does not exist.exe")
        script = self.root / "invoke-checked-probe.ps1"
        script.write_text(r'''param([string]$Common,[string]$NativeFile,[string]$Probe,[string]$Marker,[string]$ArgvPath,[string]$ArgumentInput,[string]$Observation,[string]$CombinedLog,[string]$Preference,[int]$InitialExit,[string]$Mode)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$tokens=$null; $parseErrors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile($Common,[ref]$tokens,[ref]$parseErrors)
if (@($parseErrors).Count) { throw 'Common.ps1 parse failed' }
$functions=@($ast.FindAll({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Invoke-Checked'},$true))
if ($functions.Count -ne 1) { throw 'Expected exactly one Invoke-Checked definition' }
$definition=$functions[0]
. ([scriptblock]::Create($definition.Extent.Text))
$nativeCalls=@($definition.FindAll({param($node) $node -is [Management.Automation.Language.CommandAst] -and $node.InvocationOperator -eq 'Ampersand'},$true))
$loops=@($definition.FindAll({param($node) $node -is [Management.Automation.Language.LoopStatementAst]},$true))
$nativeArguments=@('-I','-B','-X','utf8',$Probe,$Mode,$Marker,$ArgvPath)
$inputArguments=[IO.File]::ReadAllText($ArgumentInput) | ConvertFrom-Json
$nativeArguments+=@($inputArguments.arguments)
$outputTypes=New-Object 'System.Collections.Generic.List[string]'
$ErrorActionPreference=$Preference
$global:LASTEXITCODE=$InitialExit
$result=[ordered]@{succeeded=$false;error='';errorId='';preferenceBefore=$ErrorActionPreference.ToString();nativeFile=$NativeFile;nativeArguments=$nativeArguments;powerShellVersion=$PSVersionTable.PSVersion.ToString();nativeCallCount=$nativeCalls.Count;loopCount=$loops.Count}
if ($nativeCalls.Count -eq 1) {
    $result.fileVariable=$nativeCalls[0].CommandElements[0].VariablePath.UserPath
    $result.argumentVariable=$nativeCalls[0].CommandElements[1].VariablePath.UserPath
    $result.argumentsSplatted=$nativeCalls[0].CommandElements[1].Splatted
}
try {
    Invoke-Checked $NativeFile $nativeArguments 2>&1 | ForEach-Object {
        $outputTypes.Add($_.GetType().FullName)
        $_
    } | Tee-Object -FilePath $CombinedLog
    $result.succeeded=$true
} catch {
    $result.error=$_.Exception.Message
    $result.errorId=$_.FullyQualifiedErrorId
}
$result.preferenceAfter=$ErrorActionPreference.ToString()
$result.nativeExitCode=$LASTEXITCODE
$result.outputTypes=@($outputTypes.ToArray())
[IO.File]::WriteAllText($Observation,($result | ConvertTo-Json -Depth 8),(New-Object System.Text.UTF8Encoding($false)))
if (-not $result.succeeded) { exit 4 }
exit 0
''', encoding="utf-8-sig")
        observation_path = self.root / "observation.json"
        combined_log = self.root / "combined.log"
        powershell = str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        command = [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                   "-Common", str(HERE / "Common.ps1"), "-NativeFile", executable, "-Probe", str(probe),
                   "-Marker", str(marker), "-ArgvPath", str(argv_path), "-ArgumentInput", str(argument_input),
                   "-Observation", str(observation_path), "-CombinedLog", str(combined_log),
                   "-Preference", preference, "-InitialExit", str(initial_exit), "-Mode", mode]
        result = subprocess.run(command, capture_output=True, timeout=30)
        (self.root / "stdout.log").write_bytes(result.stdout)
        (self.root / "stderr.log").write_bytes(result.stderr)
        (self.root / "command.json").write_text(json.dumps({"command": command, "exitCode": result.returncode}, indent=2), encoding="utf-8")
        self.assertTrue(observation_path.is_file(), result.stderr.decode(errors="replace"))
        observation = json.loads(observation_path.read_text(encoding="utf-8"))
        observation["combined"] = combined_log.read_text(encoding="utf-16") if combined_log.exists() else ""
        self.assertEqual(preference, observation["preferenceAfter"], observation)
        self.assertEqual([] if missing else ["invoked once"],
                         marker.read_text(encoding="utf-8").splitlines() if marker.exists() else [], observation)
        if not missing:
            self.assertEqual(list(arguments), json.loads(argv_path.read_text(encoding="utf-8")), observation)
        return result, observation

    def assert_output_retained(self, observation, *, stderr=True):
        for text in ("SYNTHETIC STDOUT BEFORE", "SYNTHETIC STDOUT AFTER"):
            self.assertEqual(1, observation["combined"].count(text), observation)
        if stderr:
            for text in ("258 INFO: PyInstaller: SYNTHETIC diagnostic only",
                         "SYNTHETIC STDERR SECOND LINE", "SYNTHETIC STDERR FINAL LINE"):
                self.assertEqual(1, observation["combined"].count(text), observation)
        self.assertEqual({"System.String"}, set(observation["outputTypes"]), observation)

    def test_successful_native_stderr_survives_stop_and_tee(self):
        result, observation = self.observe()
        self.assertEqual(0, result.returncode, observation)
        self.assertTrue(observation["succeeded"], observation)
        self.assertEqual(0, observation["nativeExitCode"], observation)
        self.assert_output_retained(observation)

    def test_stderr_with_continue_preserves_caller_preference(self):
        result, observation = self.observe(preference="Continue")
        self.assertEqual(0, result.returncode, observation)
        self.assert_output_retained(observation)

    def test_nonzero_with_stderr_fails_on_actual_exit_code(self):
        result, observation = self.observe("nonzero-stderr")
        self.assertEqual(4, result.returncode, observation)
        self.assertFalse(observation["succeeded"], observation)
        self.assertIn("Command failed (exit 23):", observation["error"])
        self.assertEqual(23, observation["nativeExitCode"], observation)
        self.assert_output_retained(observation)

    def test_nonzero_without_stderr_fails_on_actual_exit_code(self):
        result, observation = self.observe("nonzero-stdout")
        self.assertEqual(4, result.returncode, observation)
        self.assertFalse(observation["succeeded"], observation)
        self.assertIn("Command failed (exit 17):", observation["error"])
        self.assertEqual(17, observation["nativeExitCode"], observation)
        self.assert_output_retained(observation, stderr=False)

    def test_stdout_only_succeeds_even_after_stale_nonzero(self):
        result, observation = self.observe("success-stdout", initial_exit=91)
        self.assertEqual(0, result.returncode, observation)
        self.assertEqual(0, observation["nativeExitCode"], observation)
        self.assert_output_retained(observation, stderr=False)

    def test_arguments_and_spaced_unicode_paths_are_not_reparsed(self):
        arguments = ["plain", "two words", "路径空格/数据 file.json", "single'quote",
                     "$notExpanded; & | < > (literal)", "--flag=value with spaces"]
        result, observation = self.observe(arguments=arguments, spaced_executable=True)
        self.assertEqual(0, result.returncode, observation)
        self.assertIn("native executable 路径", observation["nativeFile"])
        self.assert_output_retained(observation)

    def test_missing_executable_fails_without_stale_success_or_retry(self):
        result, observation = self.observe(missing=True, initial_exit=0)
        self.assertEqual(4, result.returncode, observation)
        self.assertFalse(observation["succeeded"], observation)
        self.assertIn("does not exist.exe", observation["error"])

    def test_single_direct_native_invocation_has_no_retry_loop(self):
        result, observation = self.observe("success-stdout")
        self.assertEqual(0, result.returncode, observation)
        self.assertEqual(1, observation["nativeCallCount"], observation)
        self.assertEqual(0, observation["loopCount"], observation)
        self.assertEqual("File", observation["fileVariable"])
        self.assertEqual("Arguments", observation["argumentVariable"])
        self.assertTrue(observation["argumentsSplatted"], observation)


class StaticReleaseTests(unittest.TestCase):
    def test_v050_has_matching_versioned_release_templates(self):
        paths = ["scripts/Start-Portable-v0.5.0.cmd", "scripts/wechat-memory-setup-v0.5.0.nsi",
                 "scripts/Package-Release.ps1", "scripts/release_tooling.py"]
        root = HERE.parent
        records = [{**TOOL.file_record(root / path), "path": path} for path in paths]
        actual = TOOL.check_packaging_sources(root, {"files": records}, "0.5.0")
        self.assertEqual(set(actual.values()), set(paths))
        self.assertEqual((HERE / "Start-Portable-v0.5.0.cmd").read_bytes(),
                         (HERE / "Start-Portable-v0.4.1.cmd").read_bytes())
        self.assertEqual((HERE / "wechat-memory-setup-v0.5.0.nsi").read_bytes(),
                         (HERE / "wechat-memory-setup-v0.4.1.nsi").read_bytes().replace(b"0.4.1", b"0.5.0"))

    def test_python_is_parseable_and_no_application_execution(self):
        tree = ast.parse((HERE / "release_tooling.py").read_text(encoding="utf-8-sig"))
        # This does not prove runtime acceptance; it prevents accidental direct
        # launch of payloads in the authored script's subprocess argument lists.
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {"Popen", "run"}:
                rendered = ast.unparse(node)
                self.assertNotIn("shell=True", rendered)
                self.assertNotIn("--demo", rendered)
                self.assertNotIn("WeChat-History.exe", rendered)
                self.assertNotIn("WechatMemory.Worker.exe", rendered)

    def test_nsis_requires_generated_manifest_and_has_no_recursive_uninstall(self):
        text = (HERE / "wechat-memory-setup-v0.4.0.nsi").read_text(encoding="utf-8-sig")
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(";"))
        self.assertIn("!ifndef UNINSTALL_INCLUDE", code)
        self.assertIn('!include "${UNINSTALL_INCLUDE}"', code)
        self.assertNotRegex(code, r"(?im)^\s*RMDir\s+/r\b")
        self.assertNotRegex(code, r'(?im)^\s*Delete\s+"\$INSTDIR[^"\n]*[?*]')
        uninstall = code.split('Section "Uninstall"', 1)[1]
        self.assertNotRegex(uninstall, r"(?im)^\s*DeleteRegKey\s+HKCU")
        self.assertIn('StrCmp $0 "$INSTDIR"', uninstall)
        install_owner = uninstall.index('StrCmp $0 "$INSTDIR"')
        uninstall_owner = uninstall.index(r"""StrCmp $0 '$\"$INSTDIR\Uninstall.exe$\"' 0 uninstall_done""")
        payload_deletes = uninstall.index('!include "${UNINSTALL_INCLUDE}"')
        self.assertLess(install_owner, payload_deletes)
        self.assertLess(uninstall_owner, payload_deletes)
        self.assertIn("DeleteRegKey /ifempty HKCU", uninstall)
        self.assertIn('Function .onInit', code)
        self.assertIn('IfSilent silent_install', code)
        self.assertIn('!insertmacro MUI_PAGE_LICENSE "${SDK_LICENSE}"', code)
        self.assertIn('!insertmacro MUI_PAGE_LICENSE "${WINAPPSDK_LICENSE}"', code)

    def test_publish_preserves_isolated_guard_and_marks_provenance_last(self):
        text = (HERE / "Publish.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("OutputRoot already exists; choose a new directory.", text)
        self.assertIn("[switch]$AllowDirtySource", text)
        self.assertIn("'--allow-dirty-source'", text)
        self.assertLess(text.index("'--check-only'"), text.index("Remove-Item"))
        self.assertLess(text.index("'begin'"), text.index("'publish', $project"))
        self.assertLess(text.index("'environment'"), text.index("'publish', $project"))
        self.assertLess(text.index("Test-AiPackagedWorker.py"), text.index("'finalize'"))
        self.assertIn("'-I', '-B', '-X', 'utf8', $provenanceTool", text)

    def test_publish_filters_generated_bytecode_from_python_license_assets(self):
        text = (HERE / "Publish.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("$components -contains '__pycache__'", text)
        self.assertIn("$licenseFile.Extension -in @('.pyc','.pyo')", text)
        self.assertIn("[IO.FileAttributes]::ReparsePoint", text)
        self.assertNotIn("Copy-Item -LiteralPath $licenses -Destination $target -Recurse -Force", text)

    def test_publish_skips_stale_forbidden_distribution_before_copying_any_notices(self):
        text = (HERE / "Publish.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("$forbiddenPythonDistributions = @('imageio-ffmpeg')", text)
        loop = text.split("foreach ($info in @(", 1)[1].split("# Resolve exact versions", 1)[0]
        self.assertIn("$distributionName = $info.Name -replace '\\.dist-info$', '' -replace '-[0-9].*$', ''", loop)
        self.assertIn("$normalizedDistribution = ($distributionName -replace '[-_.]+', '-').ToLowerInvariant()", loop)
        guard = "if ($normalizedDistribution -in $forbiddenPythonDistributions) {"
        self.assertIn(guard, loop)
        guard_start = loop.index(guard)
        guard_end = loop.index("}", guard_start)
        self.assertIn("continue", loop[guard_start:guard_end])
        self.assertIn("Skipping forbidden/stale Python distribution license metadata:", loop[guard_start:guard_end])
        for operation in ("$licenses =", "$target =", "Copy-Item"):
            self.assertLess(guard_end, loop.index(operation))
        self.assertIn("'--exclude-module', 'imageio_ffmpeg'", text)
        self.assertNotIn("'--hidden-import', 'imageio_ffmpeg'", text)
        self.assertNotIn("'--collect-all', 'imageio_ffmpeg'", text)

    def test_publish_ffmpeg_guard_precedes_all_writes_and_ambient_package_is_excluded(self):
        text = (HERE / "Publish.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("[string]$FfmpegPath", text)
        for write_or_build in ("Remove-Item", "New-Item", "'install'", "'publish', $project"):
            self.assertLess(text.index("'check-ffmpeg'"), text.index(write_or_build))
        self.assertIn("'--exclude-module', 'imageio_ffmpeg'", text)
        self.assertNotIn("'--hidden-import', 'imageio_ffmpeg'", text)
        self.assertNotIn("'--collect-all', 'imageio_ffmpeg'", text)
        self.assertLess(text.index("Copy-Item -Path (Join-Path $workerDist"), text.index("Copy-Item -LiteralPath $ffmpegInput"))
        self.assertLess(text.index("'check-worker-ffmpeg'"), text.index("if (-not $SkipSmokeTest)"))

    def test_explicit_packaging_wrapper_does_not_infer_acceptance(self):
        text = (HERE / "Package-Release.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("[Parameter(Mandatory = $true)][string]$AcceptedAppDirectory", text)
        self.assertIn("[Parameter(Mandatory = $true)][string]$OutputRoot", text)
        self.assertIn("[Parameter(Mandatory = $true)][string]$MakensisPath", text)
        self.assertIn("[Parameter(Mandatory = $true)][string]$FfmpegSourceArchivePath", text)
        self.assertIn("'-I', '-B', '-X', 'utf8'", text)
        self.assertIn("No acceptance is inferred", text)
        self.assertNotIn("Start-Process", text)


class NsisEntryStubMachine:
    """Interpret the exact authored NSIS entry functions; all Win32/Exec are stubs.

    This deliberately does not execute an installer or claim MUI/UI acceptance.
    Unknown instructions fail the test instead of silently approximating them.
    """
    def __init__(self, source, raw, *, exedir=r"C:\合成 !&%^ 路径", silent=False):
        import re
        self.re = re
        self.raw, self.silent = raw, silent
        self.variables = {"EXEDIR": exedir, "INSTDIR": r"C:\Synthetic install", "DemoMode": "0"}
        self.functions = {}
        name = None
        for line in source.splitlines():
            line = line.strip()
            if line.startswith("Function "):
                name = line.split()[1]
                self.functions[name] = []
            elif line == "FunctionEnd":
                name = None
            elif name and line and not line.startswith(";"):
                self.functions[name].append(line)
        self.error = False
        self.exit_code = 0
        self.aborted = False
        self.execs, self.messages, self.observations = [], [], []
        self.attributes = {}
        self.raw_api_fails = self.copy_truncates = self.type_api_fails = self.exec_fails = False
        self.fixture_json = "[]"
        self.fixture = exedir + r"\release-acceptance\conversations.json"
        self.attributes[self.fixture] = 0x80
        path = self.fixture
        import ntpath
        while True:
            path = ntpath.dirname(path)
            self.attributes[path] = 0x10
            if len(path) == 3:
                break

    def tokens(self, text):
        result, index = [], 0
        while index < len(text):
            if text[index].isspace():
                index += 1
                continue
            start = index
            if text[index] in "\"'":
                quote = text[index]
                index += 1
                start = index
                while index < len(text):
                    if text[index:index + 2] == "$\\":
                        index += 3
                    elif text[index] == quote:
                        break
                    else:
                        index += 1
                if index >= len(text):
                    raise AssertionError("Unterminated NSIS source token: " + text)
                result.append(text[start:index])
                index += 1
            else:
                while index < len(text) and not text[index].isspace():
                    index += 1
                result.append(text[start:index])
        return result

    def value(self, text):
        text = text.replace("${NSIS_MAX_STRLEN}", "1024").replace("${APP_EXE}", "WeChat-History.exe")
        text = text.replace('$\\"', '"').replace("$\\t", "\t").replace("$\\r", "\r").replace("$\\n", "\n")
        return self.re.sub(r"\$([A-Za-z_][A-Za-z_0-9]*|[0-9]+)", lambda match: self.variables.get(match[1], ""), text)

    def system(self, call):
        if call == "kernel32::GetCommandLineW() p.r0":
            self.variables["0"] = "0" if self.raw_api_fails else "1"
        elif call == "kernel32::lstrlenW(p r0) i.r1":
            self.variables["1"] = str(len(self.raw.encode("utf-16-le")) // 2)
        elif call == "*$0(&w${NSIS_MAX_STRLEN} .r1)":
            self.variables["1"] = self.raw[:-1] if self.copy_truncates else self.raw
        elif call == "kernel32::GetStringTypeW(i 1, w r1, i 1, *i .r2) i.r3":
            char = self.variables["1"]
            self.variables["2"] = str(0x20 if ord(char) < 32 or 0x7f <= ord(char) <= 0x9f else 0)
            self.variables["3"] = "0" if self.type_api_fails else "1"
        elif call == "kernel32::GetDriveTypeW(w r1) i.r2":
            self.variables["2"] = "3" if self.re.fullmatch(r"[A-Za-z]:\\", self.variables["1"]) else "1"
        elif call in {"kernel32::GetFileAttributesW(w r0) i.r1", "kernel32::GetFileAttributesW(w r3) i.r1"}:
            register = "0" if "r0" in call else "3"
            self.variables["1"] = str(self.attributes.get(self.variables[register], -1))
        else:
            raise AssertionError("Unimplemented NSIS stub: " + call)

    def run(self, name):
        lines = self.functions[name]
        labels = {line[:-1]: index for index, line in enumerate(lines) if line.endswith(":")}
        index, count = 0, 0
        while index < len(lines) and not self.aborted:
            count += 1
            if count > 100000:
                raise AssertionError("NSIS entry did not terminate")
            line = lines[index]
            index += 1
            if line.endswith(":"):
                continue
            command, *arguments = self.tokens(line)
            values = [self.value(arg) for arg in arguments]
            jump = None
            if command == "StrCpy":
                text = values[1]
                offset = int(values[3]) if len(values) > 3 else 0
                if offset < 0:
                    offset += len(text)
                text = text[max(0, offset):]
                if len(values) > 2 and values[2] not in {"", "0"}:
                    text = text[:int(values[2])]
                self.variables[arguments[0][1:]] = text
            elif command == "StrLen":
                self.variables[arguments[0][1:]] = str(len(values[1]))
            elif command in {"StrCmp", "StrCmpS"}:
                left, right = values[:2]
                equal = left == right if command == "StrCmpS" else left.casefold() == right.casefold()
                jump = arguments[2] if equal else arguments[3] if len(arguments) > 3 else None
            elif command == "IntCmp":
                left, right = map(int, values[:2])
                branch = 2 if left == right else 3 if left < right else 4
                jump = arguments[branch] if len(arguments) > branch else None
            elif command == "IntOp":
                left, right = int(values[1]), int(values[3], 0)
                operator = values[2]
                self.variables[arguments[0][1:]] = str({"+": lambda: left + right, "-": lambda: left - right,
                                                      "&": lambda: left & right}[operator]())
            elif command == "System::Call":
                self.system(arguments[0])
            elif command in {"ClearErrors", "SetErrors"}:
                self.error = command == "SetErrors"
            elif command == "IfErrors":
                jump = arguments[0] if self.error else arguments[1] if len(arguments) > 1 else None
            elif command == "IfSilent":
                jump = arguments[0] if self.silent else arguments[1] if len(arguments) > 1 else None
            elif command == "Goto":
                jump = arguments[0]
            elif command == "Call":
                self.run(arguments[0])
            elif command == "SetErrorLevel":
                self.exit_code = int(values[0])
            elif command == "MessageBox":
                self.messages.append(values[1])
            elif command == "Exec":
                import ctypes
                from ctypes import wintypes
                api = ctypes.WinDLL("shell32").CommandLineToArgvW
                api.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
                api.restype = ctypes.POINTER(wintypes.LPWSTR)
                size = ctypes.c_int()
                pointer = api(values[0], ctypes.byref(size))
                try:
                    argv = [pointer[item] for item in range(size.value)]
                finally:
                    free = ctypes.WinDLL("kernel32").LocalFree
                    free.argtypes = [ctypes.c_void_p]
                    free.restype = ctypes.c_void_p
                    free(pointer)
                self.execs.append(argv)
                self.error = self.exec_fails
                if len(argv) > 1:
                    try:
                        json.loads(self.fixture_json)
                        self.observations.append("synthetic-only")
                    except json.JSONDecodeError:
                        self.observations.append("synthetic-error-no-fallback")
                else:
                    self.observations.append("ordinary-stub-not-executed")
            elif command == "Return":
                return
            elif command == "Abort":
                self.aborted = True
            else:
                raise AssertionError("Unimplemented NSIS instruction: " + command)
            if jump and jump != "0":
                if jump not in labels:
                    raise AssertionError("Unknown NSIS label: " + jump)
                index = labels[jump] + 1


@unittest.skipUnless(sys.platform == "win32", "Windows argv parser used only for fake Exec")
class NsisSyntheticEntryTests(unittest.TestCase):
    def setUp(self):
        self.source = (HERE / "wechat-memory-setup-v0.4.0.nsi").read_text(encoding="utf-8-sig")
        self.root = EVIDENCE / self.id().split(".")[-1]
        self.root.mkdir()
        self.records = []

    def tearDown(self):
        (self.root / "stub-observations.json").write_text(json.dumps(self.records, ensure_ascii=False, indent=2), encoding="utf-8")

    def machine(self, tail="", **options):
        machine = NsisEntryStubMachine(self.source, '"C:\\合成 !&%^ 路径\\setup.exe"' + tail, **options)
        self.records.append({"raw": machine.raw, "kind": "source-interpreter-all-effects-stubbed"})
        return machine

    def initialize(self, machine):
        machine.run(".onInit")
        self.records[-1].update(exitCode=machine.exit_code, aborted=machine.aborted,
                                mode=machine.variables["DemoMode"], installDirectory=machine.variables["INSTDIR"])

    def finish(self, machine, action="checked"):
        if not machine.aborted and action == "checked":
            machine.run("LaunchFromFinish")
        self.records[-1].update(finish=action, exitCode=machine.exit_code, execs=machine.execs,
                                messages=machine.messages, appObservations=machine.observations)

    def test_nsis_normal_and_exact_explicit_modes(self):
        for tail in ("", " ", " /DEMO", " /D=C:\\合成 空格 !&%^", " /DEMO /D=C:\\合成 空格 !&%^"):
            with self.subTest(tail=tail):
                machine = self.machine(tail)
                self.initialize(machine)
                self.assertFalse(machine.aborted)
                self.finish(machine)
                expected = [machine.variables["INSTDIR"] + r"\WeChat-History.exe"]
                if "/DEMO" in tail:
                    expected += ["--demo", machine.fixture]
                self.assertEqual([expected], machine.execs)
                self.assertEqual(0, machine.exit_code)

    def test_nsis_unknown_quotes_control_injection_and_swallowed_switches_rejected(self):
        tails = (" /demo", " /DEMo", " /DEMO=", " /DEMO=x", " /DEMO /DEMO", " /DEMO extra",
                 ' ""', ' "/DEMO"', " --demo", " /NCRC", " /S", " /D=", " /D=relative",
                 ' /D="C:\\qa"', " /D=\\\\server\\share", " /D=C:/qa", " /D=C:\\qa:stream",
                 " /D=C:\\qa /DEMO", " /D=C:\\qa --demo", " /D=C:\\qa /S", " /D=C:\\qa /NCRC",
                 " /D=C:\\qa -token", " /D=C:\\qa  -token", " /DEMO /D=C:\\qa /DEMO",
                 " /DEMO /D=C:\\qa --demo", ' /DEMO "', ' /D=C:\\qa"',
                 ' /DEMO & echo INJECT', ' x"=="x" echo INJECT & rem "',
                 " /DEMO | anything", " /DEMO > sentinel", " /DEMO (extra)", " /DEMO %PATH%", " /DEMO !^=")
        tails += tuple(" /DEMO" + chr(value) for value in (*range(0, 32), 127))
        for tail in tails:
            with self.subTest(tail=repr(tail)):
                machine = self.machine(tail)
                self.initialize(machine)
                self.finish(machine)
                self.assertTrue(machine.aborted)
                self.assertEqual(1, machine.exit_code)
                self.assertEqual([], machine.execs)

    def test_nsis_raw_length_truncation_and_api_failure_fail_closed(self):
        for change in ("long", "raw_api_fails", "copy_truncates", "type_api_fails", "empty", "unclosed", "empty-executable"):
            with self.subTest(change=change):
                machine = self.machine(" /DEMO")
                if change == "long":
                    machine.raw = '"C:\\setup.exe" /D=C:\\' + "a" * 1100
                elif change == "empty":
                    machine.raw = ""
                elif change == "unclosed":
                    machine.raw = '"C:\\setup.exe /DEMO'
                elif change == "empty-executable":
                    machine.raw = '"" /DEMO'
                else:
                    setattr(machine, change, True)
                self.initialize(machine)
                self.assertTrue(machine.aborted)
                self.assertEqual(1, machine.exit_code)
                self.assertEqual([], machine.execs)
        for length in (1023, 1024):
            machine = self.machine()
            prefix = '"C:\\setup.exe" /D=C:\\'
            machine.raw = prefix + "a" * (length - len(prefix))
            self.initialize(machine)
            self.assertEqual(length == 1024, machine.aborted)

    def test_nsis_fixture_missing_directory_reparse_and_finish_race(self):
        for fault in ("missing", "directory", "leaf-reparse", "parent-reparse", "root-reparse", "finish-removed", "finish-directory", "finish-reparse"):
            with self.subTest(fault=fault):
                machine = self.machine(" /DEMO")
                if not fault.startswith("finish-"):
                    if fault == "missing": machine.attributes.pop(machine.fixture)
                    if fault == "directory": machine.attributes[machine.fixture] = 0x10
                    if fault == "leaf-reparse": machine.attributes[machine.fixture] = 0x480
                    if fault == "parent-reparse": machine.attributes[machine.variables["EXEDIR"]] = 0x410
                    if fault == "root-reparse": machine.attributes["C:\\"] = 0x410
                self.initialize(machine)
                if fault.startswith("finish-"):
                    self.assertFalse(machine.aborted)
                    if fault == "finish-removed": machine.attributes.pop(machine.fixture)
                    if fault == "finish-directory": machine.attributes[machine.fixture] = 0x10
                    if fault == "finish-reparse": machine.attributes[machine.variables["EXEDIR"]] = 0x410
                self.finish(machine)
                self.assertEqual(2, machine.exit_code)
                self.assertEqual([], machine.execs)

    def test_nsis_silent_and_finish_checkbox_cancel_or_exit_do_not_launch(self):
        for tail in ("", " /DEMO"):
            for action in ("unchecked", "cancel", "exit"):
                machine = self.machine(tail)
                self.initialize(machine)
                self.finish(machine, action)
                self.assertEqual([], machine.execs)
        machine = self.machine(" /S", silent=True)
        self.initialize(machine)
        self.assertEqual(2, machine.exit_code)
        self.assertTrue(machine.aborted)
        self.assertEqual([], machine.messages)
        self.assertEqual([], machine.execs)

    def test_nsis_launch_errors_and_bad_json_never_retry_ordinary(self):
        for tail in ("", " /DEMO"):
            machine = self.machine(tail)
            self.initialize(machine)
            machine.exec_fails = True
            self.finish(machine)
            self.assertEqual(3, machine.exit_code)
            self.assertEqual(1, len(machine.execs))
        machine = self.machine(" /DEMO")
        self.initialize(machine)
        machine.fixture_json = "{INVALID AUTHORED JSON"
        self.finish(machine)
        self.assertEqual([[machine.variables["INSTDIR"] + r"\WeChat-History.exe", "--demo", machine.fixture]], machine.execs)
        self.assertEqual(["synthetic-error-no-fallback"], machine.observations)

    def test_external_sidecar_does_not_enter_zip_or_exact_uninstall_list(self):
        import zipfile
        staging = self.root / "staging"
        payload = staging / "app"
        payload.mkdir(parents=True)
        (payload / "WeChat-History.exe").write_bytes(b"AUTHORED PLAINTEXT NEVER EXECUTED\n")
        (staging / "Start-Portable-v0.4.0.cmd").write_bytes((HERE / "Start-Portable-v0.4.0.cmd").read_bytes())
        external = self.root / "release-acceptance/conversations.json"
        external.parent.mkdir()
        external.write_text("[]", encoding="utf-8")
        archive = self.root / "synthetic-not-a-release.zip"
        TOOL.zip_tree(staging, archive)
        with zipfile.ZipFile(archive) as opened:
            self.assertEqual(["Start-Portable-v0.4.0.cmd", "app/WeChat-History.exe"], sorted(opened.namelist()))
            self.assertFalse(any("release-acceptance" in name.casefold() for name in opened.namelist()))
        include = self.root / "UNINSTALL-PAYLOAD.nsh"
        TOOL.write_uninstall_include(payload, include)
        self.assertNotIn("release-acceptance", include.read_text(encoding="utf-8-sig"))
        self.assertEqual("[]", external.read_text(encoding="utf-8"))

    def test_nsis_default_links_registration_and_payload_do_not_persist_demo(self):
        lines = [line.strip() for line in self.source.splitlines()]
        self.assertIn("!define MUI_FINISHPAGE_RUN", lines)
        self.assertIn("!define MUI_FINISHPAGE_RUN_FUNCTION LaunchFromFinish", lines)
        self.assertEqual(0, sum(line == "Call LaunchFromFinish" for line in lines))
        self.assertIn('File /r "${SOURCE_DIR}\\*.*"', lines)
        for line in lines:
            if line.startswith(("CreateShortCut ", "WriteReg", "File ", "Delete ", "RMDir ")):
                self.assertNotIn("demo", line.casefold())
                self.assertNotIn("release-acceptance", line.casefold())
        self.assertEqual(2, sum(line.startswith("!insertmacro MUI_PAGE_LICENSE ") for line in lines))
        self.assertNotIn("ExecShell", self.source)
        self.assertNotIn("GetOptions", self.source)
        self.assertNotIn("GetParameters", self.source)
        self.assertIn("GetCommandLineW", self.source)


# Historical authored compatibility oracle; always START/choice-stubbed.
PORTABLE_PREVIOUS_NO_ARGUMENT_ENTRY = r"""@echo off
setlocal
set "APPDIR="
set "APP_CANDIDATE_DIR="
set "APP_CANDIDATE="
set "APP_CANDIDATE_ATTR="
set "MULTIPLE_APPDIR="
for /D %%D in ("%~dp0*") do if exist "%%~fD\WeChat-History.exe" (
  set "APP_CANDIDATE_DIR=%%~fD"
  set "APP_CANDIDATE=%%~fD\WeChat-History.exe"
  call :ConsiderCandidate
)
if defined MULTIPLE_APPDIR (
  echo Multiple portable applications found. Extract one release ZIP at a time.
  exit /b 2
)
if not defined APPDIR (
  echo Cannot find the complete portable application. Extract the entire ZIP first.
  exit /b 2
)
set "APP=%APPDIR%\WeChat-History.exe"
set "SDK_LICENSE=%APPDIR%\LICENSES\microsoft-windows-sdk\sdk_license.rtf"
set "APP_SDK_LICENSE=%APPDIR%\LICENSES\native-runtime\microsoft.windowsappsdk.winui\2.7.0\license.txt"
if not exist "%SDK_LICENSE%" (
  echo Cannot find the Microsoft Windows SDK license terms.
  exit /b 2
)
set "CHECK_PATH=%SDK_LICENSE%"
call :ReadPathAttributes
if "%CHECK_PATH_ATTR:~0,1%"=="d" (
  echo The Microsoft Windows SDK license path is not a file.
  exit /b 2
)
if not exist "%APP_SDK_LICENSE%" (
  echo Cannot find the Microsoft Windows App SDK license terms.
  exit /b 2
)
set "CHECK_PATH=%APP_SDK_LICENSE%"
call :ReadPathAttributes
if "%CHECK_PATH_ATTR:~0,1%"=="d" (
  echo The Microsoft Windows App SDK license path is not a file.
  exit /b 2
)
echo Opening the two Microsoft license agreements. Review both before continuing.
start "" "%SDK_LICENSE%"
if errorlevel 1 (
  echo Cannot open the Microsoft Windows SDK license terms.
  exit /b 2
)
start "" "%APP_SDK_LICENSE%"
if errorlevel 1 (
  echo Cannot open the Microsoft Windows App SDK license terms.
  exit /b 2
)
echo.
choice /C YN /N /M "After reviewing both agreements, do you agree to them and continue? [Y/N] "
if errorlevel 2 exit /b 1
if errorlevel 1 (
  start "" "%APP%"
  if errorlevel 1 exit /b 3
  exit /b 0
)
echo No affirmative license choice was received. Refusing to continue.
exit /b 1

:ConsiderCandidate
for %%F in ("%APP_CANDIDATE%") do set "APP_CANDIDATE_ATTR=%%~aF"
if "%APP_CANDIDATE_ATTR:~0,1%"=="d" exit /b 0
if defined APPDIR (
  set "MULTIPLE_APPDIR=1"
) else (
  set "APPDIR=%APP_CANDIDATE_DIR%"
)
exit /b 0

:ReadPathAttributes
set "CHECK_PATH_ATTR="
for %%F in ("%CHECK_PATH%") do set "CHECK_PATH_ATTR=%%~aF"
exit /b 0
"""

@unittest.skipUnless(sys.platform == "win32", "Windows cmd/PowerShell raw-line contract")
class PortableSyntheticEntryTests(unittest.TestCase):
    """Run only scratch copies with every choice/START replaced by argv stubs."""
    def setUp(self):
        self.root = EVIDENCE / self.id().split(".")[-1]
        self.root.mkdir()
        self.number = 0
        self.records = []

    def tearDown(self):
        (self.root / "stub-observations.json").write_text(json.dumps(self.records, ensure_ascii=False, indent=2), encoding="utf-8")

    def prepare(self, *, fixture=True, baseline=False, special=False, **changes):
        self.number += 1
        root = self.root / (str(self.number) + (" 中文 空格 !&%^" if special else " case"))
        root.mkdir()
        source = (HERE / "Start-Portable-v0.4.0.cmd").read_text(encoding="utf-8-sig")
        if baseline:
            source = PORTABLE_PREVIOUS_NO_ARGUMENT_ENTRY
        executable = root / "application 路径/WeChat-History.exe"
        executable.parent.mkdir()
        executable.write_bytes(b"AUTHORED PLAINTEXT; NEVER EXECUTED\n")
        for name in ("LICENSES/microsoft-windows-sdk/sdk_license.rtf", "LICENSES/native-runtime/microsoft.windowsappsdk.winui/2.7.0/license.txt"):
            path = executable.parent / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"AUTHORED TERMS STUB; NOT MICROSOFT LICENSE\n")
        fixed = root / "release-acceptance/conversations.json"
        if fixture:
            fixed.parent.mkdir()
            fixed.write_text("[]", encoding="utf-8")
        stub = root / "argv-stub.py"
        stub.write_text('''from pathlib import Path
import json, os, sys
kind,*arguments=sys.argv[1:]
record={"kind":kind,"argv":arguments}
if kind=="choice":
    if os.environ.get("STUB_REMOVE_FIXTURE")=="1":
        Path(os.environ["FIXTURE"]).unlink()
    if os.environ.get("STUB_DIRECTORY_FIXTURE")=="1":
        Path(os.environ["FIXTURE"]).unlink()
        Path(os.environ["FIXTURE"]).mkdir()
    code=int(os.environ.get("STUB_CHOICE","1"))
else:
    target=arguments[1]
    if target.lower().endswith(".exe"):
        code=int(os.environ.get("STUB_LAUNCH_ERROR","0"))
        if len(arguments)>2:
            try:
                json.loads(Path(arguments[3]).read_text(encoding="utf-8"))
                record["source"]="synthetic-only"
            except (OSError,json.JSONDecodeError):
                record["source"]="synthetic-error-no-fallback"
        else: record["source"]="ordinary-stub-not-executed"
    else:
        failure=os.environ.get("STUB_LICENSE_ERROR","")
        code=1 if failure and failure in target else 0
record["exitCode"]=code
with Path(os.environ["STUB_LOG"]).open("a",encoding="utf-8") as stream:
    stream.write(json.dumps(record,ensure_ascii=False)+"\\n")
sys.exit(code)
''', encoding="utf-8")
        prefix = '"%STUB_PYTHON%" -I -B -X utf8 "%STUB_SCRIPT%" '
        transformed = []
        for line in source.splitlines():
            if line.lstrip().startswith("start "):
                line = line[:len(line) - len(line.lstrip())] + prefix + line.lstrip()
            elif line.lstrip().startswith("choice "):
                line = line[:len(line) - len(line.lstrip())] + prefix + line.lstrip()
            transformed.append(line)
        entry = root / "entry.cmd"
        entry.write_bytes(("\r\n".join(transformed) + "\r\n").encode("utf-8"))
        environment = dict(os.environ, STUB_PYTHON=sys.executable, STUB_SCRIPT=str(stub),
                           STUB_LOG=str(root / "argv.jsonl"), FIXTURE=str(fixed))
        # Windows PowerShell Add-Type uses the legacy C# compiler's temporary
        # files. Deep method/case paths can fail there before argument parsing.
        # Keep each invocation isolated and retained under EVIDENCE, but do not
        # nest compiler TEMP beneath the long test-method and fixture paths.
        import tempfile
        temp = Path(tempfile.mkdtemp(prefix="portable-tmp-", dir=EVIDENCE))
        environment.update(TEMP=str(temp), TMP=str(temp))
        environment.update({key: str(value) for key, value in changes.items()})
        return entry, fixed, environment

    def observe(self, tail="", *, context="direct", **options):
        entry, fixture, environment = self.prepare(**options)
        sentinel = entry.parent / "SENTINEL.txt"
        tail = tail.replace("SENTINELFILE", sentinel.name)
        if context == "direct":
            command = 'cmd.exe /d /v:off /s /c ""' + str(entry) + '"' + tail + '"'
            input_data = None
        elif context == "relative":
            command = 'cmd.exe /d /v:off /s /c .\\entry.cmd' + tail
            input_data = None
        elif context == "explorer":
            command = 'cmd.exe /c ""' + str(entry) + '"' + tail + '"'
            input_data = None
        elif context == "interactive":
            command = 'cmd.exe /d /q /v:off'
            input_data = ('"' + str(entry) + '"' + tail + '\r\nexit /b %errorlevel%\r\n').encode("utf-8")
        elif context == "call":
            caller = entry.parent / "caller.cmd"
            caller.write_bytes(('@echo off\r\ncall "' + str(entry) + '"' + tail + '\r\nexit /b %errorlevel%\r\n').encode("utf-8"))
            command = 'cmd.exe /d /v:off /s /c ""' + str(caller) + '""'
            input_data = None
        elif context == "start":
            command = 'cmd.exe /d /v:off /s /c start "" /b /wait cmd.exe /d /v:off /s /c ""' + str(entry) + '"' + tail + '"'
            input_data = None
        else:
            raise AssertionError(context)
        result = subprocess.run(command, input=input_data, env=environment, capture_output=True,
                                timeout=40, cwd=entry.parent)
        rows = [json.loads(line) for line in Path(environment["STUB_LOG"]).read_text(encoding="utf-8").splitlines()] if Path(environment["STUB_LOG"]).exists() else []
        observation = {"context": context, "command": command, "exitCode": result.returncode,
                       "sentinel": sentinel.exists(), "argv": rows, "stdout": result.stdout.decode("utf-8", "replace"),
                       "stderr": result.stderr.decode("utf-8", "replace"), "entry": str(entry), "fixture": str(fixture)}
        self.records.append(observation)
        (entry.parent / "stdout.log").write_bytes(result.stdout)
        (entry.parent / "stderr.log").write_bytes(result.stderr)
        return observation

    def assert_no_launch(self, observation, code=1):
        self.assertEqual(code, observation["exitCode"], observation)
        self.assertFalse(observation["sentinel"], observation)
        self.assertEqual([], observation["argv"], observation)

    def test_portable_fixed_argv_normal_with_or_without_fixture_and_demo(self):
        for fixture, tail in ((False, ""), (True, ""), (True, "   "), (True, " --demo"), (True, " --demo   ")):
            with self.subTest(fixture=fixture, tail=tail):
                observation = self.observe(tail, fixture=fixture)
                self.assertEqual(0, observation["exitCode"], observation)
                self.assertEqual(["start", "start", "choice", "start"], [row["kind"] for row in observation["argv"]], observation)
                arguments = observation["argv"][-1]["argv"]
                expected = ["", str(Path(observation["entry"]).parent / "application 路径/WeChat-History.exe")]
                if tail.strip() == "--demo":
                    expected += ["--demo", observation["fixture"]]
                self.assertEqual(expected, arguments)
                self.assertFalse(observation["sentinel"])

    def test_portable_unknown_empty_values_quotes_control_and_injection_fail_closed(self):
        tails = (" --DEMO", " --dem", " --demo=", " --demo=x", " --demo --demo", " --demo extra", ' ""',
                 ' "--demo"', ' --demo ""', " /DEMO", " =", " ==", ' "unterminated',
                 ' "a&b"', ' "a|b"', ' "a>b"', ' "a<b"', ' "a(b)"', ' "a!%^=b"',
                 ' x"=="x" echo INJECTED>SENTINELFILE & rem "',
                 ' x^"==^"x^" echo INJECTED^>SENTINELFILE ^& rem ^"',
                 ' x" & echo INJECTED>SENTINELFILE & rem "',
                 ' "&echo INJECTED>SENTINELFILE&"', " " + "x" * 7000)
        tails += tuple(" --demo" + chr(value) for value in (*range(1, 32), 127))
        for tail in tails:
            with self.subTest(tail=repr(tail[:120])):
                self.assert_no_launch(self.observe(tail))

    def test_portable_context_matrix_no_args_and_demo(self):
        for context in ("explorer", "direct", "relative", "interactive", "call", "start"):
            for tail in ("", " --demo"):
                with self.subTest(context=context, tail=tail):
                    observation = self.observe(tail, context=context)
                    if context in {"interactive", "call"}:
                        self.assert_no_launch(observation)
                    else:
                        self.assertEqual(0, observation["exitCode"], observation)
                        self.assertEqual(4, len(observation["argv"]), observation)

    def test_portable_special_root_preserves_literal_fixed_paths(self):
        for tail in ("", " --demo"):
            observation = self.observe(tail, special=True)
            self.assertEqual(0, observation["exitCode"], observation)
            self.assertIn("!&%^", observation["argv"][-1]["argv"][1], observation)
            if tail:
                self.assertEqual(observation["fixture"], observation["argv"][-1]["argv"][-1])

    def test_portable_fixture_missing_directory_race_and_bad_json(self):
        self.assert_no_launch(self.observe(" --demo", fixture=False), 2)
        for change in ("STUB_REMOVE_FIXTURE", "STUB_DIRECTORY_FIXTURE"):
            observation = self.observe(" --demo", **{change: "1"})
            self.assertEqual(2, observation["exitCode"], observation)
            self.assertEqual(["start", "start", "choice"], [row["kind"] for row in observation["argv"]], observation)
        entry, fixture, environment = self.prepare()
        fixture.unlink()
        fixture.mkdir()
        command = 'cmd.exe /d /v:off /s /c ""' + str(entry) + '" --demo"'
        result = subprocess.run(command, env=environment, capture_output=True, timeout=40)
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertFalse(Path(environment["STUB_LOG"]).exists())
        entry, fixture, environment = self.prepare()
        fixture.write_text("{INVALID AUTHORED JSON", encoding="utf-8")
        command = 'cmd.exe /d /v:off /s /c ""' + str(entry) + '" --demo"'
        result = subprocess.run(command, env=environment, capture_output=True, timeout=40)
        rows = [json.loads(line) for line in Path(environment["STUB_LOG"]).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(0, result.returncode)
        self.assertEqual("synthetic-error-no-fallback", rows[-1]["source"])
        self.assertEqual(["--demo", str(fixture)], rows[-1]["argv"][2:])

    def run_prepared(self, entry, fixture, environment, tail=" --demo"):
        command = 'cmd.exe /d /v:off /s /c ""' + str(entry) + '"' + tail + '"'
        result = subprocess.run(command, env=environment, capture_output=True, timeout=40, cwd=entry.parent)
        rows = [json.loads(line) for line in Path(environment["STUB_LOG"]).read_text(encoding="utf-8").splitlines()] if Path(environment["STUB_LOG"]).exists() else []
        self.records.append({"command": command, "exitCode": result.returncode, "argv": rows,
                             "stdout": result.stdout.decode("utf-8", "replace"), "stderr": result.stderr.decode("utf-8", "replace")})
        return result, rows

    def test_portable_real_ancestor_and_root_junctions_are_rejected(self):
        for fault in ("sidecar-parent", "entry-root"):
            entry, fixture, environment = self.prepare()
            if fault == "sidecar-parent":
                target = entry.parent / "authored-junction-target"
                target.mkdir()
                (target / "conversations.json").write_text("[]", encoding="utf-8")
                fixture.unlink()
                fixture.parent.rmdir()
                link = fixture.parent
            else:
                target = entry.parent
                link = entry.parent.parent / (entry.parent.name + " alias")
            linked = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
            self.assertEqual(0, linked.returncode, linked.stderr)
            if fault == "entry-root":
                entry = link / entry.name
                fixture = link / "release-acceptance/conversations.json"
            result, rows = self.run_prepared(entry, fixture, environment)
            self.assertEqual(2, result.returncode, (fault, result.stdout, result.stderr))
            self.assertEqual([], rows)

    def test_portable_real_leaf_reparse_is_rejected_when_symlinks_supported(self):
        entry, fixture, environment = self.prepare()
        target = entry.parent / "authored-file-target.json"
        target.write_text("[]", encoding="utf-8")
        fixture.unlink()
        try:
            fixture.symlink_to(target)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                self.skipTest("File symlink creation privilege is unavailable; real junctions are tested separately.")
            raise
        result, rows = self.run_prepared(entry, fixture, environment)
        self.assertEqual(2, result.returncode)
        self.assertEqual([], rows)

    def test_portable_missing_or_directory_prerequisites_preserve_exit_two(self):
        for fault in ("application", "multiple-applications", "sdk-license", "sdk-directory", "appsdk-license", "appsdk-directory"):
            entry, fixture, environment = self.prepare()
            app = entry.parent / "application 路径"
            if fault == "application":
                (app / "WeChat-History.exe").unlink()
            elif fault == "multiple-applications":
                other = entry.parent / "other-app"
                other.mkdir()
                (other / "WeChat-History.exe").write_bytes(b"AUTHORED NEVER EXECUTED\n")
            else:
                relative = "LICENSES/microsoft-windows-sdk/sdk_license.rtf" if fault.startswith("sdk-") else "LICENSES/native-runtime/microsoft.windowsappsdk.winui/2.7.0/license.txt"
                path = app / relative
                path.unlink()
                if fault.endswith("directory"):
                    path.mkdir()
            result, rows = self.run_prepared(entry, fixture, environment, "")
            self.assertEqual(2, result.returncode, (fault, result.stdout, result.stderr))
            self.assertEqual([], rows)

    def test_portable_has_no_argument_interpolation_or_shell_forwarding(self):
        source = (HERE / "Start-Portable-v0.4.0.cmd").read_text(encoding="utf-8-sig")
        batch, validator = source.split("# RELEASE_ENTRY_VALIDATOR_BEGIN", 1)
        self.assertIn("setlocal DisableDelayedExpansion", batch)
        self.assertNotIn("%*", source)
        self.assertNotIn("%1", source)
        self.assertNotIn("%~1", source)
        self.assertIn('start "" "%APP%" --demo "%F%"', batch)
        self.assertIn("NtQueryInformationProcess", validator)
        self.assertNotIn("Get-CimInstance", validator)
        self.assertNotIn("Win32_Process", validator)
        for line in batch.splitlines():
            if line.strip().lower().startswith("call "):
                self.assertNotIn("%", line)
        self.assertNotIn("EnableDelayedExpansion", source)
        self.assertNotIn("%errorlevel%", source.casefold())

    def test_portable_shadowed_errorlevel_cannot_forge_acceptance_or_inject(self):
        for spoof in ("0", "1", "10", '0" & echo INJECTED>SENTINEL.txt & rem "'):
            self.assert_no_launch(self.observe(" --demo=unexpected", ERRORLEVEL=spoof))
        for tail in ("", " --demo"):
            for spoof in ("0", "1", "10"):
                with self.subTest(tail=tail, ERRORLEVEL=spoof):
                    observation = self.observe(tail, ERRORLEVEL=spoof)
                    self.assertEqual(0, observation["exitCode"], observation)
                    self.assertEqual(4, len(observation["argv"]), observation)
                    expected = ["--demo", observation["fixture"]] if tail else []
                    self.assertEqual(expected, observation["argv"][-1]["argv"][2:])

    def test_portable_license_choice_exit_matrix_matches_previous_no_argument_entry(self):
        variants = (({}, 0), ({"STUB_CHOICE": 2}, 1), ({"STUB_CHOICE": 0}, 1),
                    ({"STUB_CHOICE": 255}, 1), ({"STUB_LICENSE_ERROR": "microsoft-windows-sdk"}, 2),
                    ({"STUB_LICENSE_ERROR": "microsoft.windowsappsdk.winui"}, 2), ({"STUB_LAUNCH_ERROR": 1}, 3))
        for changes, code in variants:
            old = self.observe(baseline=True, **changes)
            new = self.observe(**changes)
            # Some cmd hosts mask the old in-block EXIT /B 3 with its
            # later EXIT /B 0. Record that legacy quirk; require 3 now.
            if changes.get("STUB_LAUNCH_ERROR"):
                self.assertIn(old["exitCode"], (0, 3), old)
            else:
                self.assertEqual(code, old["exitCode"], old)
            self.assertEqual(code, new["exitCode"], new)
            self.assertEqual([row["kind"] for row in old["argv"]], [row["kind"] for row in new["argv"]])
        observation = self.observe(" --demo", STUB_LAUNCH_ERROR=1)
        self.assertEqual(3, observation["exitCode"], observation)
        self.assertEqual(["--demo", observation["fixture"]], observation["argv"][-1]["argv"][2:])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-directory", required=True, type=Path)
    args = parser.parse_args()
    global EVIDENCE
    EVIDENCE = args.evidence_directory.resolve()
    EVIDENCE.mkdir()  # No overwrite/reuse; failures and tiny fixtures are retained.
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    output = io.StringIO()
    result = unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
    transcript = output.getvalue()
    (EVIDENCE / "negative-static-tests.txt").write_text(transcript, encoding="utf-8")
    summary = {"schemaVersion": 1, "scope": "Authored tiny synthetic inputs + static checks + offline license-copy fixtures; NOT product/installer acceptance.",
               "testsRun": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
               "skipped": len(result.skipped), "skipReasons": [reason for _, reason in result.skipped],
               "successful": result.wasSuccessful(), "appBuilt": False, "appExecuted": False,
               "installerExecuted": False, "compilerInvoked": False, "providerInvoked": False, "wechatContacted": False,
               "userSettingsRead": False, "fixturePolicy": "Retain authored tiny synthetic evidence; no real release input inspected."}
    TOOL.write_new_json(EVIDENCE / "negative-static-summary.json", summary)
    print(transcript, end="")
    print(json.dumps(summary, indent=2))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
