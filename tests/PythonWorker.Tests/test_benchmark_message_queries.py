"""Small synthetic regression test for the production paging benchmark."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class BenchmarkMessageQueriesTests(unittest.TestCase):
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
