"""Small synthetic regression test for the production paging benchmark."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import platform
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


class BenchmarkMessageQueriesTests(unittest.TestCase):
    def test_system_metadata_never_attempts_a_process_or_platform_fallback(self) -> None:
        script = Path(__file__).resolve().parents[2] / "scripts" / "Benchmark-MessageQueries.py"
        collect = runpy.run_path(str(script))["system_metadata"]

        class WindowsVersion:
            major, minor, build, service_pack_major, service_pack_minor = 10, 0, 26200, 0, 0
            platform_version, suite_mask, product_type = (10, 0, 26100), 256, 1

            def __iter__(self):
                return iter((self.major, self.minor, self.build, 2, ""))

        uname = SimpleNamespace(sysname="Linux", release="6.1", version="native build", machine="aarch64")
        attempts = []

        def forbidden(*args, **kwargs):
            attempts.append((args, kwargs))
            raise AssertionError("metadata attempted a process/platform fallback")

        with ExitStack() as stack:
            for name in ("platform", "machine", "processor", "uname", "system", "version", "release", "win32_ver"):
                stack.enter_context(patch.object(platform, name, side_effect=forbidden))
            for name in ("Popen", "run", "call", "check_call", "check_output", "getoutput", "getstatusoutput"):
                stack.enter_context(patch.object(subprocess, name, side_effect=forbidden))
            for name in ("system", "popen", "fork", "forkpty", "posix_spawn", "posix_spawnp",
                         "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe"):
                if hasattr(os, name):
                    stack.enter_context(patch.object(os, name, side_effect=forbidden))
            actual = collect()
            self.assertTrue(all(isinstance(actual[name], str) for name in ("platform", "machine", "processor")))
            for environment, expected_machine, source in (
                ({"PROCESSOR_ARCHITEW6432": "ARM64", "PROCESSOR_ARCHITECTURE": "x86",
                  "PROCESSOR_IDENTIFIER": "synthetic CPU"}, "ARM64", "os.environ.PROCESSOR_ARCHITEW6432"),
                ({"PROCESSOR_ARCHITECTURE": "AMD64"}, "AMD64", "os.environ.PROCESSOR_ARCHITECTURE"),
                ({}, "", "unavailable"),
            ):
                with self.subTest(environment=environment), patch.object(sys, "platform", "win32"), \
                        patch.dict(os.environ, environment, clear=True), \
                        patch.object(sys, "getwindowsversion", return_value=WindowsVersion(), create=True):
                    metadata = collect()
                    self.assertEqual(metadata["platform"], "Windows-10.0.26200-SP0")
                    self.assertEqual(metadata["windows_version"]["reported"], [10, 0, 26200, 2, ""])
                    self.assertEqual(metadata["windows_version"]["platform_version"], [10, 0, 26100])
                    self.assertEqual(metadata["machine"], expected_machine)
                    self.assertEqual(metadata["processor"], environment.get("PROCESSOR_IDENTIFIER", ""))
                    self.assertEqual(metadata["system_metadata_sources"]["machine"], source)
            for failure in (AttributeError("API unavailable"), OSError("native version unavailable")):
                with self.subTest(failure=failure), patch.object(sys, "platform", "win32"), \
                        patch.dict(os.environ, {}, clear=True), \
                        patch.object(sys, "getwindowsversion", side_effect=failure, create=True):
                    self.assertEqual(collect(), {
                        "platform": "win32", "machine": "", "processor": "",
                        "system_metadata_sources": {"platform": "sys.platform", "machine": "unavailable", "processor": "unavailable"},
                    })
            with patch.object(sys, "platform", "linux"), patch.object(os, "uname", return_value=uname, create=True):
                metadata = collect()
                self.assertEqual(metadata["platform"], "Linux-6.1-native build-aarch64")
                self.assertEqual(metadata["machine"], "aarch64")
                self.assertEqual(metadata["processor"], "")
                self.assertEqual(metadata["system_metadata_sources"]["processor"], "unavailable")
            for failure in (AttributeError("API unavailable"), OSError("native uname unavailable")):
                with self.subTest(failure=failure), patch.object(sys, "platform", "other"), \
                        patch.object(os, "uname", side_effect=failure, create=True):
                    self.assertEqual(collect()["platform"], "other")
        self.assertEqual(attempts, [])

    def test_small_synthetic_b2_b3_and_legacy_contracts(self) -> None:
        script = Path(__file__).resolve().parents[2] / "scripts" / "Benchmark-MessageQueries.py"
        completed = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(script), "--self-test", "--no-tracemalloc"],
            capture_output=True, text=True, encoding="utf-8", timeout=180, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertTrue(report["checks"]["passed"], report["checks"]["failures"])
        self.assertTrue(report["fixtures_unchanged"])
        self.assertEqual(report["source_files_changed_during_run"], [])
        results = {item["case"]: item for item in report["results"]}
        self.assertTrue({
            "b2_first", "b2_deep", "b2_reverse", "b3_keyword_first",
            "b3_keyword_dense_first", "b3_keyword_none_first", "b3_keyword_continuation",
            "b3_keyword_multiple_sessions", "b3_keyword_ttl", "b3_cache_near", "b3_cache_overflow",
            "global_sparse", "parser_sample",
        }.issubset(results))
        for name in (
            "b2_first", "b2_deep", "b2_reverse", "b3_keyword_first", "b3_keyword_dense_first",
            "b3_keyword_none_first", "b3_keyword_continuation", "b3_keyword_multiple_sessions",
            "b3_keyword_ttl", "b3_cache_near", "b3_cache_overflow",
        ):
            self.assertEqual(results[name]["status"], "ok", name)
        budget = 32 * 1024 * 1024
        near = results["b3_cache_near"]["runs"][0]["benchmark_details"]
        self.assertEqual(near["cache_budget_bytes"], budget)
        self.assertGreaterEqual(near["actual_cache_accounted_bytes"], int(budget * 0.95))
        self.assertLessEqual(near["actual_cache_accounted_bytes"], budget)
        near_run = results["b3_cache_near"]["runs"][0]
        if os.name == "nt":
            self.assertEqual(near_run["process_memory_measurement"], "Win32 PSAPI PeakWorkingSetSize")
            self.assertGreater(near_run["process_high_water_working_set_bytes"], 0)
        overflow = results["b3_cache_overflow"]["runs"][0]["benchmark_details"]
        self.assertEqual(overflow["cache_budget_bytes"], budget)
        self.assertEqual(overflow["failure_stage"], "scan_keyword_documents")
        self.assertEqual(overflow["failure_code"], "SEARCH_CACHE_LIMIT")
        self.assertEqual(overflow["cache_bytes_after_failure"], 0)
        self.assertEqual(overflow["retry_total"], 1)
        self.assertEqual(overflow["cache_bytes_after_final_clear"], 0)
        continuation = results["b3_keyword_continuation"]["runs"][0]
        self.assertGreater(continuation["continuation_direct_latency_including_response_serialization_ms"], 0)
        self.assertEqual(continuation["counts"]["keyword_documents_yielded"], 0)
        self.assertEqual(continuation["counts"]["database_acquisitions"], 0)
        self.assertEqual(continuation["counts"]["sql_statements"], 0)
        multiple = results["b3_keyword_multiple_sessions"]["runs"][0]["benchmark_details"]
        self.assertTrue(multiple["all_sessions_retained_together"])
        self.assertEqual(set(multiple["queries"]), {"sparse", "dense"})
        self.assertEqual(multiple["combined_cache_accounted_bytes"], multiple["shared_ledger_bytes"])
        ttl = results["b3_keyword_ttl"]["runs"][0]["benchmark_details"]
        self.assertEqual(ttl["expired_code"], "PAGE_EXPIRED")
        self.assertEqual(ttl["cache_bytes_after_expiry"], 0)

    def test_json_output_is_created_once_and_existing_report_is_refused(self) -> None:
        script = Path(__file__).resolve().parents[2] / "scripts" / "Benchmark-MessageQueries.py"
        with tempfile.TemporaryDirectory(prefix="synthetic-benchmark-report-test-") as directory:
            report_path = Path(directory) / "report.json"
            command = [
                sys.executable, "-I", "-B", "-X", "utf8", str(script),
                "--rows", "20", "--shards", "1", "--conversations", "1",
                "--repeats", "1", "--no-tracemalloc", "--cases", "b3_keyword_none_first",
                "--output", str(report_path),
            ]
            completed = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8", timeout=180, check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertTrue(report["checks"]["passed"], report["checks"]["failures"])
            self.assertIsNone(report["not_measured"]["physical_sql_rows_scanned"])
            self.assertIn("--output", report["invocation"]["argv"])
            original = report_path.read_bytes()
            refused = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
            )
            self.assertEqual(refused.returncode, 2)
            self.assertEqual(report_path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
