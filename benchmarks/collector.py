"""Synthetic benchmark; no Clash connection or user traffic required.

PYTHONPATH=src python benchmarks/collector.py [path/to/previous_ledger.py]
"""

import importlib.util
import json
import pathlib
import resource
import sys
import tempfile
import time
from contextlib import contextmanager

from mac_traffic_ledger import ledger


def peak_rss_mb():
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak * (1 if sys.platform == "darwin" else 1024) / 1e6, 2)


def stored_bytes(directory):
    return sum(path.stat().st_size for path in directory.glob("*.sqlite3*"))


def snapshot(tick):
    return {
        "uploadTotal": 200 * tick * 100,
        "downloadTotal": 200 * tick * 200,
        "connections": [
            {
                "id": str(i),
                "start": "synthetic",
                "upload": tick * 100,
                "download": tick * 200,
                "metadata": {
                    "process": "Example",
                    "processPath": "/Applications/Example.app/run",
                    "host": "example.test",
                },
                "chains": ["Example node"],
                "rule": "MATCH",
            }
            for i in range(200)
        ],
    }


def measure(module, version):
    buffered = hasattr(module.Collector, "flush")
    with tempfile.TemporaryDirectory() as folder:
        module.DATA = pathlib.Path(folder)
        module.init()
        commits = []
        original = module.connect

        @contextmanager
        def counted():
            with original() as db:
                db.set_trace_callback(
                    lambda sql: commits.append(sql) if sql == "COMMIT" else None
                )
                yield db

        module.connect = counted
        collector = (
            module.Collector(flush_interval=10) if buffered else module.Collector()
        )
        now = 1800000000
        collector.ingest(snapshot(0), {}, now)
        baseline = stored_bytes(module.DATA)
        commits.clear()
        if buffered:
            collector.db.set_trace_callback(
                lambda sql: commits.append(sql) if sql == "COMMIT" else None
            )
        start = time.perf_counter()
        cpu = time.process_time()
        for tick in range(1, 61):
            collector.ingest(snapshot(tick), {}, now + tick)
        elapsed = time.perf_counter() - start
        cpu = time.process_time() - cpu
        if buffered:
            collector.flush(now + 60)
        result = module.query({"start": [str(now)], "end": [str(now + 120)]})
        print(
            json.dumps(
                {
                    "version": version,
                    "snapshots": 60,
                    "connections": 200,
                    "commits": len(commits),
                    "wall_ms": round(elapsed * 1000, 2),
                    "cpu_ms": round(cpu * 1000, 2),
                    "peak_rss_mb": peak_rss_mb(),
                    "storage_growth_bytes": stored_bytes(module.DATA) - baseline,
                    "overview_bytes": len(json.dumps(result).encode()),
                    "up": result["summary"]["up"],
                    "down": result["summary"]["down"],
                }
            )
        )
        if buffered:
            collector.close()
        module.connect = original


if __name__ == "__main__":
    if len(sys.argv) > 1:
        spec = importlib.util.spec_from_file_location("previous", sys.argv[1])
        previous = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(previous)
        measure(previous, "previous")
    measure(ledger, "current")
