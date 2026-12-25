import datetime as dt
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from mac_traffic_ledger import aggregation, database, ledger, periods


def stamp(iso):
    return int(dt.datetime.fromisoformat(iso).timestamp())


class PeriodTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(database.SCHEMA)
        aggregation.initialize(self.db)

    def add(self, day, name, service, up, down, route="PROXY", path=""):
        self.db.execute(
            "INSERT INTO daily VALUES(?,?,?,?,?,?)", (day, name, path, route, up, down)
        )
        if service:
            self.db.execute(
                """INSERT INTO service_daily VALUES(?,?,?,?,?)
                   ON CONFLICT(day,service,route) DO UPDATE SET
                   up=up+excluded.up,down=down+excluded.down""",
                (day, service, route, up, down),
            )

    def test_minute_coverage_includes_idle_time_and_all_gap_positions(self):
        self.db.executemany(
            "INSERT INTO health(bucket,core_up,core_down) VALUES(?,0,0)",
            [(i * 60,) for i in (1, 2, 6, 7, 10)],
        )
        result = periods.coverage(self.db, 0, 600, now=900)
        self.assertEqual(
            result,
            {
                "expected_minutes": 10,
                "recorded_minutes": 4,
                "missing_minutes": 6,
                "longest_gap_minutes": 3,
                "partial": True,
            },
        )
        self.assertFalse(periods.coverage(self.db, 60, 180, now=900)["partial"])
        empty = periods.coverage(self.db, 180, 360, now=900)
        self.assertEqual(empty["recorded_minutes"], 0)
        self.assertEqual(empty["longest_gap_minutes"], 3)

    def test_current_minute_and_commit_grace(self):
        for first in (600, 660):
            empty = periods.coverage(self.db, first, first + 60, now=605)
            self.assertTrue(empty["partial"])
            self.assertEqual(empty["expected_minutes"], 0)
            self.assertEqual(empty["missing_minutes"], 0)
        self.db.execute("INSERT INTO health(bucket) VALUES(480)")
        data = periods.coverage(self.db, 480, 660, now=605)
        self.assertEqual(data["expected_minutes"], 1)
        self.assertFalse(data["partial"])
        data = periods.coverage(self.db, 480, 660, now=615)
        self.assertEqual(data["missing_minutes"], 1)
        self.db.execute("INSERT INTO health(bucket) VALUES(600)")
        data = periods.coverage(self.db, 480, 900, now=615)
        self.assertEqual(data["recorded_minutes"], 2)
        self.assertEqual(data["expected_minutes"], 3)

    def test_periods_merge_paths_and_use_both_sides_before_ranking(self):
        self.add("2026-02-27", "Tool", "GitHub", 20, 40)
        self.add("2026-02-28", "Old", "Google", 400, 0)
        self.add("2026-03-01", "Tool", "GitHub", 100, 20, path="/one")
        self.add("2026-03-01", "Tool", "GitHub", 200, 0, path="/two")
        self.add("2026-03-01", "Direct", "Google", 1000, 0, "DIRECT")
        self.add("2026-03-02", "New", "Apple", 25, 0)
        self.add("2026-03-03", "Outside", "Apple", 5000, 0)
        start, end = stamp("2026-03-01"), stamp("2026-03-03")
        result = periods.compare(self.db, start, end, "PROXY", limit=2)
        self.assertEqual(result["previous"]["start"], stamp("2026-02-27"))
        self.assertEqual(result["previous"]["end"], start)
        self.assertEqual(result["current"]["days_recorded"], 2)
        self.assertEqual(result["current"]["up"], 325)
        self.assertFalse(result["services_partial"])
        self.assertEqual(
            result["processes"],
            [
                {"process": "Old", "current": 0, "previous": 400, "delta": -400},
                {"process": "Tool", "current": 320, "previous": 60, "delta": 260},
            ],
        )
        self.assertEqual(result["services"][0]["service"], "Google")
        all_routes = periods.compare(self.db, start, end, "ALL")
        self.assertEqual(all_routes["services"][0]["delta"], 600)
        direct = periods.compare(self.db, start, end, "DIRECT")
        self.assertFalse(direct["previous"]["partial"])
        self.assertEqual(direct["services"][0]["previous"], 0)
        ranked = periods.service_days(self.db, start, end, "PROXY", limit=1)
        self.assertEqual(
            ranked["services"], [{"service": "GitHub", "up": 300, "down": 20}]
        )

    def test_ongoing_period_follows_local_dates_over_spring_clock_change(self):
        self.add("2026-03-08", "Tool", "GitHub", 10, 0)
        self.add("2026-03-09", "Tool", "GitHub", 12, 0)
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, TZ="America/Los_Angeles"):
            time.tzset()
            start, now = stamp("2026-03-09"), stamp("2026-03-09T11:09:02")
            with patch("mac_traffic_ledger.periods.time.time", return_value=now):
                result = periods.compare(self.db, start, stamp("2026-03-10"), "PROXY")
            self.assertEqual(result["previous"]["start"], stamp("2026-03-08"))
            self.assertEqual(start - result["previous"]["start"], 23 * 3600)
            self.assertFalse(result["previous"]["ongoing"])
            self.assertTrue(result["current"]["ongoing"])
            self.assertEqual(result["current"]["end"], stamp("2026-03-09T11:10"))
            self.assertEqual(result["services"][0]["delta"], 2)

    def test_upgrade_keeps_daily_and_marks_the_partial_boundary_after_pruning(self):
        db = self.db
        db.executescript("""
            DROP TABLE service_daily;
            DELETE FROM meta WHERE key='service_daily_ready';
            INSERT INTO targets VALUES(1,'App','','PROXY','api.openai.com','','Node',0);
            INSERT INTO targets VALUES(2,'App','','DIRECT','chatgpt.com','','',0);
        """)
        self.add("2025-12-31", "App", None, 500, 0)
        self.add("2026-01-01", "App", None, 300, 10)
        self.add("2026-01-02", "App", None, 7, 8)
        self.add("2026-01-02", "App", None, 30, 4, "DIRECT")
        start, end = stamp("2026-01-02"), stamp("2026-01-03")
        db.executemany(
            "INSERT INTO hour_totals VALUES(?,?,?,?,1)",
            [
                (stamp("2026-01-01T14:00"), 1, 100, 10),
                (start, 1, 7, 8),
                (start, 2, 30, 4),
            ],
        )
        legacy = periods.compare(db, start, end, "PROXY")
        self.assertIsNone(legacy["first_service_date"])
        self.assertTrue(legacy["services_partial"])
        before = list(db.execute("SELECT * FROM daily ORDER BY day,route"))
        aggregation.initialize(db)
        aggregation.initialize(db)
        aggregation.prune(db, stamp("2026-03-01"))
        aggregation.initialize(db)
        self.assertEqual(
            before, list(db.execute("SELECT * FROM daily ORDER BY day,route"))
        )
        self.assertEqual(db.execute("SELECT COUNT(*) FROM hourly").fetchone()[0], 0)
        result = periods.compare(db, start, end, "PROXY")
        self.assertFalse(result["previous"]["partial"])
        self.assertTrue(result["previous"]["services_partial"])
        self.assertFalse(result["current"]["services_partial"])
        self.assertEqual(result["services"], [])
        self.assertEqual(result["processes"][0]["delta"], -295)
        days = periods.service_days(db, stamp("2025-12-31"), end, "ALL")
        self.assertEqual(days["first_service_date"], "2026-01-01")
        self.assertTrue(days["first_day_partial"])
        self.assertEqual(days["days_recorded"], 2)
        self.assertTrue(days["partial"])
        self.assertEqual(
            days["services"],
            [
                {"service": "ChatGPT / OpenAI", "up": 137, "down": 22},
            ],
        )

    def test_missing_period_is_not_a_zero_baseline(self):
        start, end = stamp("2026-01-02"), stamp("2026-01-03")
        self.add("2026-01-02", "Tool", "GitHub", 12, 0)
        result = periods.compare(self.db, start, end, "PROXY")
        self.assertTrue(result["previous"]["partial"])
        self.assertEqual(result["processes"], [])
        self.assertEqual(result["services"], [])
        self.db.execute("INSERT INTO health(bucket) VALUES(?)", (stamp("2026-01-01"),))
        idle = periods.compare(self.db, start, end, "PROXY")
        self.assertEqual(idle["previous"]["days_recorded"], 1)
        self.assertEqual(idle["processes"][0]["delta"], 12)

    def test_no_transfers_and_incomplete_first_collection_day(self):
        start, end = stamp("2026-01-02"), stamp("2026-01-03")
        self.db.execute("INSERT INTO health(bucket) VALUES(?)", (start,))
        idle = periods.service_days(self.db, start, end, "ALL")
        self.assertFalse(idle["partial"])
        self.assertEqual(idle["services"], [])
        self.db.execute("INSERT INTO meta VALUES('created',?)", (start + 60,))
        self.add("2026-01-02", "Tool", "GitHub", 12, 0)
        data = periods.service_days(self.db, start, end, "ALL")
        self.assertTrue(data["partial"])
        self.assertTrue(data["first_day_partial"])
        self.assertEqual(data["days_recorded"], 1)

    def test_live_rollups_cross_midnight_and_survive_rollback_and_pruning(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        directory = patch.object(ledger, "DATA", Path(folder.name))
        directory.start()
        self.addCleanup(directory.stop)
        ledger.init()
        collector = ledger.Collector(flush_interval=10)
        self.addCleanup(collector.close)
        start = stamp("2026-01-01T23:59:55")

        def send(offset, amount):
            rows = [
                {
                    "id": host,
                    "upload": amount,
                    "download": 2 * amount,
                    "chains": [route],
                    "metadata": {"host": host, "process": "Tool"},
                }
                for host, route in [
                    ("api.openai.com", "Node"),
                    ("chatgpt.com", "Node"),
                    ("github.com", "DIRECT"),
                ]
            ]
            collector.ingest(
                {
                    "connections": rows,
                    "uploadTotal": amount * 3,
                    "downloadTotal": amount * 6,
                },
                {},
                start + offset,
            )

        send(0, 0)
        send(1, 10)
        send(6, 20)
        collector.flush(start + 6)
        send(7, 21)
        with self.assertRaises(KeyError):
            collector.ingest({"connections": [{}]}, {}, start + 8)
        send(9, 22)
        send(33 * 86400, 22)
        collector.close()
        with ledger.connect() as db:
            fields = [row[1] for row in db.execute("PRAGMA table_info(service_daily)")]
            self.assertEqual(fields, ["day", "service", "route", "up", "down"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM hourly").fetchone()[0], 0)
            self.assertEqual(
                list(
                    map(
                        tuple,
                        db.execute("SELECT * FROM service_daily ORDER BY day,route"),
                    )
                ),
                [
                    ("2026-01-01", "GitHub", "DIRECT", 10, 20),
                    ("2026-01-01", "ChatGPT / OpenAI", "PROXY", 20, 40),
                    ("2026-01-02", "GitHub", "DIRECT", 12, 24),
                    ("2026-01-02", "ChatGPT / OpenAI", "PROXY", 24, 48),
                ],
            )
