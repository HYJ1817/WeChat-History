#!/usr/bin/env python3
"""Narrow NSIS identity regression; NOT compiler/package/installer acceptance.

Use the project Python with -I -B -X utf8 and explicit fresh --evidence-directory
and --compiler-path. Only the approved compiler's /VERSION probe is executed,
exactly once; all negative/mutation cases are mocks, never altered binaries.
No compile, app, worker, installer, GUI, provider, network or user settings access.
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("nsis_identity_tool_under_test", HERE / "release_tooling.py")
TOOL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TOOL)
APPROVED_BYTES = 467968
APPROVED_SHA256 = "be8265b2c6705c6451c899c37c49f1f4a6d4592007fbbc420e1e488b57b48b8a"
APPROVED_VERSION = b"v3.10"
# Source-contract baselines captured before the authorized compiler-only fix.
STRICT_FUNCTION_SHA256 = {
    "windows_file_version": "f2e324830c4e9818b858532f65e9f380c82bf62f813b18759e2637b20efe7bd0",
    "assert_binary_version": "f23bde3690b50144a5f0904c479f874e14e18f5cf90d8e7734266f057ec95cb2",
}
EVIDENCE = None
COMPILER = None
ACTUAL_PROBE = None
REAL_RUN = subprocess.run


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def approved_record():
    return {"path": "makensis.exe", "bytes": APPROVED_BYTES, "sha256": APPROVED_SHA256}


def response(*, stdout=APPROVED_VERSION, stderr=b"", returncode=0):
    return subprocess.CompletedProcess(["SYNTHETIC-NOT-EXECUTED", "/VERSION"], returncode, stdout, stderr)


class MockCompilerIdentityTests(unittest.TestCase):
    def setUp(self):
        # No mock file or executable is created at this path.
        self.path = EVIDENCE / "MOCK-NOT-PRESENT" / "makensis.exe"
        self.pe = {"format": "PE32", "machine": "0x14c"}

    def test_approved_constants_are_exact(self):
        self.assertEqual(TOOL.NSIS_COMPILER_BYTES, APPROVED_BYTES)
        self.assertEqual(TOOL.NSIS_COMPILER_SHA256, APPROVED_SHA256)
        self.assertEqual(TOOL.NSIS_COMPILER_VERSION, APPROVED_VERSION)

    def test_approved_identity_has_explicit_absence_and_exact_operation_order(self):
        events = []

        def pe(path):
            self.assertEqual(path, self.path)
            events.append("pe")
            return dict(self.pe)

        def record(path):
            self.assertEqual(path, self.path)
            events.append("file-record")
            return approved_record()

        def probe(*args, **kwargs):
            events.append("version")
            self.assertEqual(args, ([str(self.path), "/VERSION"],))
            self.assertEqual(kwargs, {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "check": False})
            return response()

        with mock.patch.object(TOOL, "check_pe", side_effect=pe), \
                mock.patch.object(TOOL, "file_record", side_effect=record), \
                mock.patch.object(TOOL.subprocess, "run", side_effect=probe) as run, \
                mock.patch.object(TOOL, "windows_file_version", side_effect=AssertionError("Must not borrow generic PE version policy")):
            identity = TOOL.nsis_compiler_identity(self.path)
        self.assertEqual(events, ["pe", "file-record", "version", "file-record"])
        run.assert_called_once()
        self.assertEqual(identity, {**approved_record(), **self.pe,
                         "identityKind": "pinned-sha256-and-cli-version", "versionResponse": "v3.10",
                         "windowsVersionInfo": {"status": "absent", "basis": "approved-exact-binary"}})
        self.assertNotIn("fileVersion", identity)
        self.assertNotIn("productVersion", identity)

    def test_wrong_size_refused_before_version_probe(self):
        for size in (0, APPROVED_BYTES - 1, APPROVED_BYTES + 1):
            with self.subTest(size=size), \
                    mock.patch.object(TOOL, "check_pe", return_value=self.pe), \
                    mock.patch.object(TOOL, "file_record", return_value={**approved_record(), "bytes": size}), \
                    mock.patch.object(TOOL.subprocess, "run", side_effect=AssertionError("No version probe before pin")) as run:
                with self.assertRaisesRegex(TOOL.ReleaseError, "size/SHA256"):
                    TOOL.nsis_compiler_identity(self.path)
                run.assert_not_called()

    def test_wrong_hash_refused_before_version_probe(self):
        for value in ("0" * 64, APPROVED_SHA256[:-1] + "0", APPROVED_SHA256.upper()):
            with self.subTest(sha256=value), \
                    mock.patch.object(TOOL, "check_pe", return_value=self.pe), \
                    mock.patch.object(TOOL, "file_record", return_value={**approved_record(), "sha256": value}), \
                    mock.patch.object(TOOL.subprocess, "run", side_effect=AssertionError("No version probe before pin")) as run:
                with self.assertRaisesRegex(TOOL.ReleaseError, "size/SHA256"):
                    TOOL.nsis_compiler_identity(self.path)
                run.assert_not_called()

    def test_pe_failure_refused_before_hash_or_version_probe(self):
        with mock.patch.object(TOOL, "check_pe", side_effect=TOOL.ReleaseError("SYNTHETIC_INVALID_PE")), \
                mock.patch.object(TOOL, "file_record", side_effect=AssertionError("PE must fail first")) as record, \
                mock.patch.object(TOOL.subprocess, "run", side_effect=AssertionError("No invalid PE execution")) as run:
            with self.assertRaisesRegex(TOOL.ReleaseError, "SYNTHETIC_INVALID_PE"):
                TOOL.nsis_compiler_identity(self.path)
            record.assert_not_called()
            run.assert_not_called()

    def test_file_record_failure_refused_before_version_probe(self):
        with mock.patch.object(TOOL, "check_pe", return_value=self.pe), \
                mock.patch.object(TOOL, "file_record", side_effect=TOOL.ReleaseError("SYNTHETIC_NON_REGULAR_FILE")), \
                mock.patch.object(TOOL.subprocess, "run", side_effect=AssertionError("No unreadable file execution")) as run:
            with self.assertRaisesRegex(TOOL.ReleaseError, "SYNTHETIC_NON_REGULAR_FILE"):
                TOOL.nsis_compiler_identity(self.path)
            run.assert_not_called()

    def test_wrong_stdout_refused_without_normalization_or_prefix_acceptance(self):
        values = (b"", b"v3.1", b"v3.10\n", b"v3.10\r\n", b" v3.10", b"v3.10 ",
                  b"v3.10-unreviewed", b"\xef\xbb\xbfv3.10", "v3.10", None)
        for stdout in values:
            with self.subTest(stdout=repr(stdout)), \
                    mock.patch.object(TOOL, "check_pe", return_value=self.pe), \
                    mock.patch.object(TOOL, "file_record", return_value=approved_record()) as record, \
                    mock.patch.object(TOOL.subprocess, "run", return_value=response(stdout=stdout)) as run:
                with self.assertRaisesRegex(TOOL.ReleaseError, "/VERSION"):
                    TOOL.nsis_compiler_identity(self.path)
                run.assert_called_once()
                record.assert_called_once()

    def test_nonempty_or_unknown_stderr_refused(self):
        for stderr in (b"warning", b"\n", None):
            with self.subTest(stderr=repr(stderr)), \
                    mock.patch.object(TOOL, "check_pe", return_value=self.pe), \
                    mock.patch.object(TOOL, "file_record", return_value=approved_record()), \
                    mock.patch.object(TOOL.subprocess, "run", return_value=response(stderr=stderr)) as run:
                with self.assertRaisesRegex(TOOL.ReleaseError, "/VERSION"):
                    TOOL.nsis_compiler_identity(self.path)
                run.assert_called_once()

    def test_nonzero_version_exit_refused(self):
        for code in (-1, 1, 2, 255):
            with self.subTest(returncode=code), \
                    mock.patch.object(TOOL, "check_pe", return_value=self.pe), \
                    mock.patch.object(TOOL, "file_record", return_value=approved_record()), \
                    mock.patch.object(TOOL.subprocess, "run", return_value=response(returncode=code)) as run:
                with self.assertRaisesRegex(TOOL.ReleaseError, "/VERSION"):
                    TOOL.nsis_compiler_identity(self.path)
                run.assert_called_once()

    def test_file_mutation_during_probe_refused(self):
        changed = ({**approved_record(), "sha256": "0" * 64},
                   {**approved_record(), "bytes": APPROVED_BYTES + 1})
        for after in changed:
            with self.subTest(after=after), \
                    mock.patch.object(TOOL, "check_pe", return_value=self.pe), \
                    mock.patch.object(TOOL, "file_record", side_effect=[approved_record(), after]) as record, \
                    mock.patch.object(TOOL.subprocess, "run", return_value=response()) as run:
                with self.assertRaisesRegex(TOOL.ReleaseError, "changed during identity"):
                    TOOL.nsis_compiler_identity(self.path)
                self.assertEqual(record.call_count, 2)
                run.assert_called_once()

    def test_probe_start_failure_is_not_success_or_absence_fallback(self):
        with mock.patch.object(TOOL, "check_pe", return_value=self.pe), \
                mock.patch.object(TOOL, "file_record", return_value=approved_record()), \
                mock.patch.object(TOOL.subprocess, "run", side_effect=OSError("SYNTHETIC_PROBE_START_FAILURE")):
            with self.assertRaisesRegex(OSError, "SYNTHETIC_PROBE_START_FAILURE"):
                TOOL.nsis_compiler_identity(self.path)


class StrictProductVersionPolicyTests(unittest.TestCase):
    def test_strict_function_source_contracts_unchanged(self):
        source = (HERE / "release_tooling.py").read_text(encoding="utf-8-sig")
        functions = {node.name: ast.get_source_segment(source, node) for node in ast.parse(source).body
                     if isinstance(node, ast.FunctionDef)}
        for name, expected in STRICT_FUNCTION_SHA256.items():
            with self.subTest(function=name):
                self.assertIn(name, functions)
                self.assertEqual(digest(functions[name].encode("utf-8")), expected)

    def test_product_or_installer_missing_version_still_refused(self):
        for name in ("SYNTHETIC-app.exe", "SYNTHETIC-setup.exe"):
            with self.subTest(name=name), \
                    mock.patch.object(TOOL, "check_pe", return_value={}), \
                    mock.patch.object(TOOL, "windows_file_version", side_effect=TOOL.ReleaseError("Missing Windows version resource")) as version, \
                    mock.patch.object(TOOL.subprocess, "run", side_effect=AssertionError("Product must never execute")) as run:
                path = EVIDENCE / name
                with self.assertRaisesRegex(TOOL.ReleaseError, "Missing Windows version resource"):
                    TOOL.assert_binary_version(path, "0.4.0", machine=None)
                version.assert_called_once_with(path)
                run.assert_not_called()

    def test_product_or_installer_wrong_version_still_refused(self):
        for name in ("SYNTHETIC-app.exe", "SYNTHETIC-setup.exe"):
            with self.subTest(name=name), \
                    mock.patch.object(TOOL, "check_pe", return_value={}), \
                    mock.patch.object(TOOL, "windows_file_version", return_value={"fileVersion": "0.3.0.0", "productVersion": "0.3.0.0"}), \
                    mock.patch.object(TOOL.subprocess, "run", side_effect=AssertionError("Product must never execute")) as run:
                with self.assertRaisesRegex(TOOL.ReleaseError, "version mismatch"):
                    TOOL.assert_binary_version(EVIDENCE / name, "0.4.0", machine=None)
                run.assert_not_called()


class ActualApprovedCompilerProbeTests(unittest.TestCase):
    def test_approved_actual_binary_version_probe_only(self):
        global ACTUAL_PROBE
        before = TOOL.file_record(COMPILER)
        self.assertEqual(before["bytes"], APPROVED_BYTES)
        self.assertEqual(before["sha256"], APPROVED_SHA256)
        # Read-only Windows inspection demonstrates why this separate policy is needed.
        with self.assertRaisesRegex(TOOL.ReleaseError, "Missing Windows version resource"):
            TOOL.windows_file_version(COMPILER)
        probes = []

        def version_only(arguments, **kwargs):
            self.assertEqual(arguments, [str(COMPILER), "/VERSION"])
            self.assertEqual(kwargs, {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "check": False})
            started = datetime.now(timezone.utc).isoformat()
            result = REAL_RUN(arguments, **kwargs)
            record = {"command": arguments, "startedUtc": started,
                      "completedUtc": datetime.now(timezone.utc).isoformat(), "exitCode": result.returncode}
            for stream, raw in (("stdout", result.stdout), ("stderr", result.stderr)):
                with (EVIDENCE / ("actual-version-" + stream + ".raw")).open("xb") as output:
                    output.write(raw)
                record[stream + "Bytes"] = len(raw)
                record[stream + "Sha256"] = digest(raw)
            probes.append(record)
            TOOL.write_new_json(EVIDENCE / "actual-version-command.json", record)
            return result

        with mock.patch.object(TOOL.subprocess, "run", side_effect=version_only) as run:
            identity = TOOL.nsis_compiler_identity(COMPILER)
        run.assert_called_once()
        self.assertEqual(len(probes), 1)
        self.assertEqual(identity["versionResponse"], "v3.10")
        self.assertEqual(identity["windowsVersionInfo"], {"status": "absent", "basis": "approved-exact-binary"})
        self.assertEqual(TOOL.file_record(COMPILER), before)
        self.assertEqual(identity["format"], "PE32")
        self.assertEqual(identity["machine"], "0x14c")
        ACTUAL_PROBE = {"identity": identity, "unchangedAfterProbe": True, "command": probes[0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-directory", type=Path, required=True)
    parser.add_argument("--compiler-path", type=Path, required=True)
    args = parser.parse_args()
    global EVIDENCE, COMPILER
    EVIDENCE = args.evidence_directory.absolute()
    if not EVIDENCE.parent.is_dir() or TOOL.is_reparse(EVIDENCE.parent):
        parser.error("Evidence requires an existing non-reparse parent directory.")
    EVIDENCE.mkdir()  # Never overwrite/reuse test evidence or erase a failed run.
    if not args.compiler_path.is_absolute() or args.compiler_path.name.casefold() != "makensis.exe":
        parser.error("An explicit absolute makensis.exe path is required.")
    COMPILER = args.compiler_path
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    output = io.StringIO()
    result = unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
    transcript = output.getvalue()
    with (EVIDENCE / "tests.txt").open("x", encoding="utf-8") as stream:
        stream.write(transcript)
    summary = {"schemaVersion": 1, "scope": "Compiler identity only; not compilation/package/installer acceptance.",
               "testsRun": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
               "skipped": len(result.skipped), "successful": result.wasSuccessful(),
               "compilerPath": str(COMPILER), "actualProbe": ACTUAL_PROBE,
               "mockNegativeCasesNeverExecuteFiles": True, "actualCompilerModified": False,
               "compilerInvokedForVersionOnly": ACTUAL_PROBE is not None,
               "compilationInvoked": False, "packagingInvoked": False, "appExecuted": False,
               "workerExecuted": False, "installerExecuted": False, "guiExecuted": False,
               "providerInvoked": False, "wechatContacted": False, "userSettingsRead": False,
               "limitations": ["Mutation/invalid compiler/response branches use mocks; no executable is modified.",
                               "Strict-function hashes are source contracts, not product/installer runtime acceptance.",
                               "No fresh package/build is produced; the source change requires fresh provenance."]}
    TOOL.write_new_json(EVIDENCE / "summary.json", summary)
    print(transcript, end="")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if result.wasSuccessful() and ACTUAL_PROBE is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
