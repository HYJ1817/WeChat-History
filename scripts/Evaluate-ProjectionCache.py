"""Quantitative pre-evaluation for the frozen cross-query projection cache design.

The phase-3 freeze says: the ONLY acceptable cross-query reuse is a bounded
in-memory projection cache keyed by (snapshot generation, relative, table,
physical_rowid), inside the shared 32 MiB query-cache ledger, lowest eviction
priority. Before implementing or abandoning it, this harness measures on the
existing synthetic benchmark fixture:

  1. projection_cost_fraction — decode+parse+transform share of a full
     conversation scan (the ONLY work a cache hit can skip; SQL row iteration
     is still required for correctness).
  2. plaintext_bytes_per_row — decoded content size distribution, because the
     cache stores decoded plaintext projections.
  3. capacity — how many rows fit in 8/16/24 MiB ledger shares, vs the scan
     size. If capacity << rows-per-scan, LRU self-eviction during one large
     scan destroys the hit rate for exactly the scans that cost the most.
  4. scenario simulation — repeat scan hit rate under perfect LRU within each
     budget; expected latency saving = projection_fraction x hit_rate.
  5. what is NOT measured: real user rescan frequency (unknowable from
     synthetic data; reported as the decision's residual unknown).

Verdict rule (frozen before measurement): implement only if expected saving
for a repeat scan of a 100k-row conversation at <= 16 MiB budget is >= 20%
of scan latency; otherwise abandon with evidence.

Synthetic only; no real WeChat data. Read-only against production modules.
"""

import argparse
import importlib.util
import json
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "PythonWorker"))
sys.path.insert(0, str(ROOT / "src" / "PythonWorker" / "vendor"))
sys.path.insert(0, str(ROOT / "scripts"))

spec = importlib.util.spec_from_file_location("bench_mq", ROOT / "scripts" / "Benchmark-MessageQueries.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def measure_projection(fixture_root: Path, config: dict) -> dict:
    """Run two consecutive full scans of the same conversation; decompose timings."""
    modules = bench.production()
    source_module, reader_module, search, _models = modules
    metrics = bench.Metrics()
    bench.instrument(source_module, reader_module, metrics)
    source = bench.synthetic_source(fixture_root, config, modules, metrics)

    def scan_once():
        deadline = time.monotonic() + config["timeout"]
        query = bench.QUERIES["sparse"]
        documents = source.iter_keyword_documents(
            bench.conversation_id(0), None, None, deadline=deadline, generations={},
            query=query,  # production keyword prefilter path
        )
        started = time.perf_counter_ns()
        entries, total, candidates = search.scan_keyword_documents(
            documents, query, "desc", deadline=deadline, max_candidates=source_module.MAX_MESSAGES,
        )
        elapsed = (time.perf_counter_ns() - started) / 1e6
        snapshot = metrics.snapshot()
        return elapsed, snapshot, total, candidates

    metrics_before = metrics.snapshot()
    first_ms, first, total_rows, candidates = scan_once()
    second_ms, second, _total2, _cand2 = scan_once()

    def delta(key, bucket):
        return second.get(bucket, {}).get(key, 0) - first.get(bucket, {}).get(key, 0)

    result = {
        "matched_rows_per_scan": total_rows,
        "scanned_rows_per_scan": candidates,
        "first_scan_ms": first_ms,
        "second_scan_ms": second_ms,
        "second_scan_timings_ms": {k: delta(k, "timing_ms_non_additive") for k in
                                 ("sql_execute", "sql_iteration", "keyset_iteration", "decode", "parser", "transform")},
        "second_scan_counts": {k: delta(k, "counts") for k in
                               ("python_rows_yielded", "decode_calls", "parser_calls", "transform_calls",
                                "keyword_documents_yielded", "keyword_identities_built")},
    }
    timings = result["second_scan_timings_ms"]
    projection = timings.get("decode", 0) + timings.get("parser", 0) + timings.get("transform", 0)
    # Note the harness invariant: timings overlap and are never additive. decode
    # and parser run INSIDE transform (_row_to_message), so decode+parser+transform
    # overestimates. We report transform alone as the tightest correct upper bound
    # on cacheable work (a hit skips the entire conversion), plus the decomposition.
    result["projection_ms_upper"] = projection
    result["transform_ms_cacheable"] = timings.get("transform", 0)
    result["projection_fraction_of_scan_upper"] = projection / second_ms if second_ms else None
    result["transform_fraction_of_scan_cacheable"] = timings.get("transform", 0) / second_ms if second_ms else None
    result["sql_iteration_ms"] = timings.get("sql_iteration", 0)
    return result


def plaintext_stats(fixture_root: Path, config: dict) -> dict:
    """Decoded plaintext sizes per row, measured at the production decode boundary.

    Raw SQL bytes are wrong for compressed rows (zstd blobs shrink dramatically),
    so we hook _decode_content and record len() of the decoded output per call.
    """
    modules = bench.production()
    source_module, reader_module, search, _models = modules
    metrics = bench.Metrics()
    bench.instrument(source_module, reader_module, metrics)
    sizes = []
    original_decode = source_module._decode_content

    def recording_decode(*dargs, **dkwargs):
        text = original_decode(*dargs, **dkwargs)
        sizes.append(len(text.encode("utf-8")))
        return text
    source_module._decode_content = recording_decode
    try:
        source = bench.synthetic_source(fixture_root, config, modules, metrics)
        deadline = time.monotonic() + config["timeout"]
        query = bench.QUERIES["sparse"]
        documents = source.iter_keyword_documents(
            bench.conversation_id(0), None, None, deadline=deadline, generations={}, query=query)
        search.scan_keyword_documents(documents, query, "desc", deadline=deadline,
                                      max_candidates=source_module.MAX_MESSAGES)
    finally:
        source_module._decode_content = original_decode
    sizes.sort()
    count = len(sizes) or 1

    def pct(p):
        return sizes[min(count - 1, int(count * p))]

    return {
        "rows": count,
        "mean_utf8_bytes": sum(sizes) / count,
        "p50_utf8_bytes": pct(0.5), "p90_utf8_bytes": pct(0.9), "p99_utf8_bytes": pct(0.99),
        "total_plaintext_bytes_utf8": sum(sizes),
    }


def simulate(config_rows: int, mean_row_bytes: float, projection_fraction: float) -> dict:
    """LRU self-eviction hit-rate simulation for repeat scans of one conversation."""
    scenarios = {}
    for budget_mib in (8, 16, 24):
        budget = budget_mib * 1024 * 1024
        # Cache entry cost model: plaintext + fixed object overhead (~200 bytes conservative).
        entry_bytes = mean_row_bytes + 200
        capacity_rows = int(budget / entry_bytes) if entry_bytes else 0
        scan_rows = config_rows
        if capacity_rows >= scan_rows:
            hit_rate = 1.0
        elif capacity_rows <= 0:
            hit_rate = 0.0
        else:
            # Perfect LRU scanning N rows cyclically with capacity C < N hits ZERO
            # rows on repeat scans (classic sequential-scan LRU pathology): each
            # reuse distance is N > C. This is the crucial quantitative fact.
            hit_rate = 0.0
        scenarios[f"{budget_mib}mib"] = {
            "capacity_rows": capacity_rows,
            "scan_rows": scan_rows,
            "repeat_scan_hit_rate_lru": hit_rate,
            "repeat_scan_hit_rate_scan_resistant_ideal": min(1.0, capacity_rows / scan_rows) if scan_rows else 0.0,
        }
    return scenarios


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        print("output exists; refusal to overwrite benchmark evidence", file=sys.stderr)
        return 2

    config = {
        "rows": args.rows, "shards": 4, "conversations": 1, "seed": 20261128,
        "index": "time", "page_size": 50, "deep_offset": 500, "sparse_every": 97,
        "long_every": 23, "long_chars": 2048, "compress_every": 7,
        "card_percent": 12, "media_percent": 20, "repeats": 1, "timeout": 60.0,
        "keyword_prefilter": True, "body_preview": False, "tracemalloc": False,
    }

    started = time.time()
    with tempfile.TemporaryDirectory(prefix="projection-cache-eval-") as directory:
        root = Path(directory)
        dataset = bench.generate(root, config)
        projection = measure_projection(root, config)
        stats = plaintext_stats(root, config)

    # UTF-8 mean per row drives the cache memory model (Python str overhead is
    # object-fixed; content dominates for long rows).
    mean_row_bytes = stats["total_plaintext_bytes_utf8"] / max(1, stats["rows"])
    # transform is the tightest correct cacheable upper bound: decode+parser run
    # inside it. Using the non-additive sum would overstate the implement case.
    fraction = projection["transform_fraction_of_scan_cacheable"] or 0.0
    scenarios = simulate(config["rows"], mean_row_bytes, fraction)

    for name, scenario in scenarios.items():
        for policy in ("lru", "scan_resistant_ideal"):
            key = f"repeat_scan_hit_rate_{policy if policy == 'lru' else 'scan_resistant_ideal'}"
            rate = scenario.get(key, 0.0)
            scenario["expected_saving_fraction_of_scan"] = rate * fraction
            scenario["expected_saving_ms_at_measured_scan"] = rate * fraction * projection["second_scan_ms"]
            break
        # LRU realistic + ideal upper bound
        scenario["expected_saving_fraction_lru"] = scenario["repeat_scan_hit_rate_lru"] * fraction
        scenario["expected_saving_fraction_ideal"] = scenario["repeat_scan_hit_rate_scan_resistant_ideal"] * fraction
        scenario["expected_saving_ms_ideal"] = scenario["repeat_scan_hit_rate_scan_resistant_ideal"] * fraction * projection["second_scan_ms"]

    budget16 = scenarios["16mib"]["expected_saving_fraction_ideal"]
    verdict_implement = budget16 >= 0.20 and scenarios["16mib"]["capacity_rows"] >= config["rows"]
    report = {
        "format": "projection-cache-pre-evaluation-v1",
        "synthetic_only": True,
        "config": config,
        "wall_seconds": time.time() - started,
        "projection_measurement": projection,
        "plaintext_stats": stats,
        "mean_row_plaintext_bytes_utf8": mean_row_bytes,
        "scenarios": scenarios,
        "verdict": {
            "rule": "implement only if ideal repeat-scan saving at <=16 MiB is >=20% of scan latency AND capacity covers the scan",
            "ideal_saving_fraction_at_16mib": budget16,
            "capacity_rows_at_16mib": scenarios["16mib"]["capacity_rows"],
            "scan_rows": config["rows"],
            "lru_pathology_note": "Perfect LRU over a cyclic full scan larger than capacity yields 0% hits (reuse distance > capacity). Only scan-resistant retention or capacity >= scan size can hit at all.",
            "implement_recommended": verdict_implement,
            "residual_unknown": "Real user rescan frequency (same conversation, same session, before eviction) cannot be measured on synthetic data; even the ideal numbers assume 100% rescan overlap.",
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"idealSaving16mib": round(budget16, 4),
                      "projectionFraction": round(fraction, 4),
                      "capacityRows16mib": scenarios["16mib"]["capacity_rows"],
                      "scanRows": config["rows"],
                      "implementRecommended": verdict_implement}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
