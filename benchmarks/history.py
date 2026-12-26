"""Opt-in 30-day synthetic regression test. Run from the root with PYTHONPATH=src."""

import json
import statistics
import tempfile
import time
from pathlib import Path

from collector import peak_rss_mb, stored_bytes

from mac_traffic_ledger import ledger

HOURS = 30 * 24
WIDTH = 24


def seed(start):
    collector = ledger.Collector(flush_interval=10)
    try:
        collector.ingest(
            {"connections": [], "uploadTotal": 0, "downloadTotal": 0}, {}, start
        )
        for hour in range(HOURS):
            rows = [
                {
                    "id": f"{hour}-{i}",
                    "metadata": {
                        "process": "magpie" if i % 3 == 0 else "App " + str(i),
                        "type": "Tun",
                        "host": "api.openai.com"
                        if i % 3 == 0
                        else f"service-{hour % 50}.example.test",
                    },
                    "upload": 1000,
                    "download": 2_000_000,
                    "chains": ["Example"],
                }
                for i in range(WIDTH)
            ]
            n = (hour + 1) * WIDTH
            collector.ingest(
                {
                    "connections": rows,
                    "uploadTotal": 1000 * n,
                    "downloadTotal": 2_000_000 * n,
                },
                {},
                start + hour * 3600 + 1,
            )
    finally:
        collector.close()


def run():
    with tempfile.TemporaryDirectory() as folder:
        ledger.DATA = Path(folder)
        ledger.init()
        end = int(time.time()) // 3600 * 3600
        start = end - HOURS * 3600
        initial = stored_bytes(ledger.DATA)
        cpu = time.process_time()
        seed(start)
        cpu_ms = (time.process_time() - cpu) * 1000
        timings = {}
        for view in (
            "overview",
            "connections",
            "compare",
            "audit",
            "explain",
            "budget",
        ):
            q = {"start": [start], "end": [end - 1], "view": [view], "paths": ["0"]}
            if view == "budget":
                q["review"] = ["1"]
            durations = []
            for _ in range(3):
                then = time.perf_counter()
                reply = ledger.query(q)
                durations.append((time.perf_counter() - then) * 1000)
            timings[view] = round(statistics.median(durations), 2)
            if view == "overview":
                assert reply["summary"]["connections"] == WIDTH * HOURS
            if view == "audit":
                assert reply["raw_bytes"] == WIDTH * HOURS * 2_001_000
                assert reply["suspected_bytes"] == 0
                assert reply["inner"]["status"] == "unobserved"
            if view == "budget":
                assert reply["review"]["estimated"] == reply["estimated"]
            if view == "explain":
                assert reply["connections"] == WIDTH * HOURS // 3

        print(
            json.dumps(
                {
                    "synthetic_connections": HOURS * WIDTH,
                    "write_cpu_ms": round(cpu_ms, 2),
                    "storage_growth_bytes": stored_bytes(ledger.DATA) - initial,
                    "peak_rss_mb": peak_rss_mb(),
                    "median_query_ms": timings,
                }
            )
        )
        if max(timings.values()) >= 1000:
            raise SystemExit("A synthetic median query reached one second")


if __name__ == "__main__":
    run()
