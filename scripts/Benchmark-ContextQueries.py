#!/usr/bin/env python3
"""Compare context-query implementations on one immutable synthetic dataset.

No account discovery, decryption, real media, provider, worker stdio or UI.
The baseline context method is loaded from git; both use the current reader
and synthetic adapter. Schema preparation is separately reported, never hidden
inside a purported first-ever query. Run without concurrent regression jobs.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import textwrap
import time

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rows', type=int, default=100_000)
    parser.add_argument('--repeats', type=int, default=7)
    parser.add_argument('--baseline-ref', default='95639ce')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not 100 <= args.rows <= 2_000_000 or not 3 <= args.repeats <= 20:
        parser.error('rows must be 100..2000000; repeats must be 3..20')
    if args.output and (args.output.exists() or not args.output.parent.is_dir()):
        parser.error('output must be a new file in an existing directory')
    spec = importlib.util.spec_from_file_location('context_bench_support', ROOT / 'scripts/Benchmark-MessageQueries.py')
    support = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = support
    spec.loader.exec_module(support)
    modules = support.production()
    source_module, reader_module, _search, _models = modules
    baseline_source = subprocess.check_output(['git', 'show', args.baseline_ref + ':src/PythonWorker/wechat_memory/wechat4_source.py'], cwd=ROOT).decode('utf-8-sig')
    node = next(node for node in ast.walk(ast.parse(baseline_source))
                if isinstance(node, ast.FunctionDef) and node.name == 'get_verified_context')
    method_source = textwrap.dedent(ast.get_source_segment(baseline_source, node))
    namespace = dict(source_module.__dict__)
    exec(compile(method_source, '<baseline-context>', 'exec'), namespace)
    baseline = namespace['get_verified_context']
    metrics = support.Metrics()
    support.instrument(source_module, reader_module, metrics)
    config = dict(rows=args.rows, shards=4, conversations=1, seed=20261128, index='time',
                  page_size=50, deep_offset=500, sparse_every=97, long_every=0,
                  long_chars=2048, compress_every=0, card_percent=0, media_percent=0,
                  repeats=1, timeout=20.0, tracemalloc=False)
    results = []
    with tempfile.TemporaryDirectory(prefix='wechat-context-comparison-') as temporary:
        directory = Path(temporary)
        dataset = support.generate(directory, config)
        source = support.synthetic_source(directory, config, modules, metrics)
        versions = {name: source._databases.get_snapshot(name) for name in source._databases.paths}
        table = support.table_name(0)
        preparation_start = time.perf_counter()
        # A source search/AI preparation verifies these tables before context
        # requests. Bind the same snapshot versions used in every comparison.
        for relative, snapshot in versions.items():
            with reader_module.SQLiteShardReader(snapshot.path) as reader:
                source._verified_schema(reader, relative, table, snapshot)
        schema_preparation_ms = (time.perf_counter() - preparation_start) * 1000
        relative = next(iter(versions))
        with reader_module.SQLiteShardReader(versions[relative].path) as reader:
            schema = source._verified_schema(reader, relative, table, versions[relative])
            row = next(reader.iter_rows(table, schema, None, None, precise=True,
                                       physical_rowid=max(1, args.rows // 8)))
            identity = source._search_document(source._conversations[0], relative, table, row,
                                               reader.own_sender_id(source._own_wxid))
        for radius in (0, 10):
            case = {'radius': radius, 'same_output': True}
            oracle = None
            samples = {'baseline': [], 'current': []}
            methods = {'baseline': lambda: baseline(source, identity, versions, radius, radius),
                       'current': lambda: source.get_verified_context(identity, versions, radius, radius)}
            # Alternate implementations to limit order/CPU/cache bias.
            for repeat in range(args.repeats):
                order = ('baseline', 'current') if repeat % 2 == 0 else ('current', 'baseline')
                for name in order:
                    metrics.counts.clear()
                    metrics.times.clear()
                    started = time.perf_counter()
                    response = methods[name]()
                    samples[name].append((time.perf_counter() - started) * 1000)
                    if oracle is None:
                        oracle = response
                    if response != oracle:
                        raise AssertionError('Context result differs from baseline')
                    case[name + '_last_counts'] = dict(metrics.counts)
            for name, values in samples.items():
                case[name] = {'samples_ms': values, 'median_ms': statistics.median(values),
                              'max_ms': max(values)}
            case['median_speedup'] = case['baseline']['median_ms'] / case['current']['median_ms']
            results.append(case)
        unchanged = all(support.file_hash(directory / name) == digest for name, digest in dataset['files'].items())
        if not unchanged:
            raise AssertionError('Synthetic fixture changed')
    report = {'format': 'wechat-context-comparison-v1', 'synthetic_only': True,
              'config': config, 'repeats': args.repeats, 'schema_preparation_ms': schema_preparation_ms,
              'baseline_ref': args.baseline_ref,
              'baseline_context_sha256': hashlib.sha256(method_source.encode()).hexdigest(),
              'current_context_source_sha256': support.file_hash(ROOT / 'src/PythonWorker/wechat_memory/wechat4_source.py'),
              'reader_source_sha256': support.file_hash(ROOT / 'src/PythonWorker/wechat_memory/message_reader.py'),
              'environment': {'python': sys.version, 'sqlite': __import__('sqlite3').sqlite_version},
              'fixtures_unchanged': unchanged, 'fixtures_retained': False, 'results': results,
              'limitations': ['baseline method with current reader dependencies; not full baseline application',
                              'post-source-preparation helper latency; no OS-cold guarantee',
                              'no account, decrypt, media, network, stdio, or WinUI measurement']}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open('x', encoding='utf-8') as stream:
            stream.write(text + '\n')
    print(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
