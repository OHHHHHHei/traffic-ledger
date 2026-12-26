import datetime as dt
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mac_traffic_ledger import cli, database, ledger


class AgentQueries(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        data = patch.object(ledger, "DATA", Path(folder.name) / "test ledger")
        data.start()
        self.addCleanup(data.stop)
        self.now = dt.datetime(2026, 3, 12, 15, 4, 30)
        clock = patch(
            "mac_traffic_ledger.cli.time.time", return_value=self.now.timestamp()
        )
        clock.start()
        self.addCleanup(clock.stop)

    def seed(self):
        ledger.init()
        stamp = self.now.timestamp()
        c = ledger.Collector()
        self.addCleanup(c.close)
        c.ingest(
            {"connections": [], "uploadTotal": 0, "downloadTotal": 0}, {}, stamp - 300
        )
        rows = []
        for i, (host, size) in enumerate(
            [
                ("api.openai.com", 300),
                ("chatgpt.com", 25),
                ("example.test", 40),
                ("chatgpt.com", 10),
            ]
        ):
            rows.append(
                {
                    "id": str(i),
                    "upload": size * 1_000_000,
                    "download": 0,
                    "chains": ["DIRECT" if i == 3 else "Exit"],
                    "metadata": {
                        "process": "magpie" if i != 2 else "Other",
                        "processPath": f"/Applications/Test-{i}",
                        "host": host,
                        "sourceIP": "192.0.2.3",
                        "type": "Tun",
                    },
                }
            )
        c.ingest(
            {"connections": rows, "uploadTotal": 375_000_000, "downloadTotal": 0},
            {},
            stamp,
        )
        c.close()

    def invoke(self, *args, code=0):
        with (
            redirect_stdout(io.StringIO()) as out,
            redirect_stderr(io.StringIO()) as err,
        ):
            self.assertEqual(cli.main(list(args)), code, err.getvalue())
        self.assertFalse(out.getvalue() if code else err.getvalue())
        return json.loads(err.getvalue() if code else out.getvalue())

    def test_read_only_entry_never_initializes_or_creates_a_missing_ledger(self):
        self.assertEqual(self.invoke("status", code=1)["error"], "database_error")
        self.assertFalse(ledger.DATA.exists())
        self.seed()
        with (
            database.connect(ledger.DATA, readonly=True) as db,
            self.assertRaises(sqlite3.OperationalError),
        ):
            db.execute("DELETE FROM daily")
        data = self.invoke()
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["route"], "PROXY")
        self.assertEqual(data["total_mb"], 365)
        self.assertEqual(data["processes"][0]["total_mb"], 325)
        self.assertEqual(data["processes"][0]["role"], "relay")
        self.assertNotIn("/Applications/", json.dumps(data))
        self.assertNotIn("192.0.2.", json.dumps(data))
        self.assertNotIn("chatgpt.com", json.dumps(data))
        with ledger.connect() as db:
            self.assertEqual(
                db.execute("SELECT SUM(active) FROM connections").fetchone()[0], 4
            )

    def test_calendar_ranges_and_retained_daily_history(self):
        self.seed()
        hour = self.invoke("trend", "--range", "1h")
        self.assertEqual(
            dt.datetime.fromisoformat(hour["end_exclusive"])
            - dt.datetime.fromisoformat(hour["start"]),
            dt.timedelta(hours=1),
        )
        self.assertEqual(
            self.invoke("summary", "--range", "30d")["start"][:16], "2026-02-11T00:00"
        )
        self.assertTrue(self.invoke("summary", "--range", "7d")["partial"])
        self.assertFalse(self.invoke("status")["stale"])
        with patch(
            "mac_traffic_ledger.cli.time.time", return_value=self.now.timestamp() + 240
        ):
            self.assertTrue(self.invoke("status")["stale"])
        with ledger.connect() as db:
            db.execute(
                "INSERT INTO daily VALUES('2025-01-01','Old','/App','PROXY',2000000,0)"
            )
        period = ["--start", "2025-01-01", "--end", "2025-01-02"]
        self.assertEqual(
            self.invoke("daily", *period, "--by-process")["processes"][0]["total_mb"], 2
        )
        self.assertEqual(
            self.invoke("daily", "--process", "MAGPIE")["daily"][0]["total_mb"], 325
        )
        unmatched = self.invoke("daily", "--process", "Missing", *period)
        self.assertEqual(unmatched["days_recorded"], 1)
        self.assertEqual(unmatched["days_matching"], 0)
        self.assertFalse(unmatched["partial"])
        self.assertTrue(self.invoke("daily", "--by-process")["partial"])

    def test_full_week_excludes_today_across_daylight_saving(self):
        self.seed()
        result = self.invoke("compare", "--range", "7d-full")
        self.assertEqual(result["start"][:16], "2026-03-05T00:00")
        self.assertEqual(result["end_exclusive"][:16], "2026-03-12T00:00")
        self.assertFalse(result["current"]["ongoing"])
        self.assertEqual(result["current"]["days_expected"], 7)
        self.assertEqual(result["previous"]["days_expected"], 7)
        self.assertTrue(self.invoke("compare", "--range", "7d")["current"]["ongoing"])

    def test_services_paths_page_sizes_and_connection_details(self):
        self.seed()
        filters = ["--process", "MAGPIE", "--service", "ChatGPT"]
        self.assertEqual(
            self.invoke("services", *filters)["services"][0]["total_mb"], 325
        )
        self.assertEqual(
            self.invoke("hosts", *filters, "--route", "direct")["total_mb"], 10
        )
        self.assertEqual(
            len(self.invoke("processes", *filters, "--details")["processes"]), 2
        )
        self.assertEqual(
            self.invoke("summary", *filters, "--path", "/Applications/Test-0")[
                "total_mb"
            ],
            300,
        )
        first = self.invoke("connections", *filters, "--limit", "1")
        second = self.invoke(
            "connections", *filters, "--limit", "1", "--page", "2", "--details"
        )
        self.assertTrue(first["has_more"])
        self.assertNotIn("source", first["connections"][0])
        self.assertFalse(second["has_more"])
        self.assertEqual(second["connections"][0]["source"], "192.0.2.3")
        self.assertEqual(second["connections"][0]["total_mb"], 25)
        self.assertEqual(
            self.invoke("connections", *filters, "--limit", "2")["count"], 2
        )

    def test_anomaly_pagination_includes_events_beyond_dashboard_top_five(self):
        self.seed()
        with ledger.connect() as db:
            bucket, target = db.execute(
                "SELECT bucket, target FROM hourly WHERE path='/Applications/Test-0'"
            ).fetchone()
            db.executemany(
                "INSERT INTO hour_totals VALUES (?, ?, ?, 0, 1)",
                [
                    (bucket - i * 7200, target, (300 - i) * 1_000_000)
                    for i in range(1, 7)
                ],
            )
        first = self.invoke("anomalies", "--limit", "5")
        second = self.invoke("anomalies", "--limit", "5", "--page", "2")
        self.assertEqual(first["event_count"], 7)
        self.assertTrue(first["has_more"])
        self.assertEqual([e["up_mb"] for e in second["events"]], [295, 294])
        self.assertFalse(second["has_more"])

    def test_anomaly_drilldown_and_rates(self):
        self.seed()
        event = self.invoke("anomalies", "--details")["events"][0]
        details = self.invoke(
            "connections",
            "--start",
            event["start"],
            "--end",
            event["end_exclusive"],
            "--process",
            event["process"],
            "--path",
            event["path"],
        )
        self.assertEqual(details["count"], 1)
        self.assertEqual(details["connections"][0]["total_mb"], event["total_mb"])
        plan = self.invoke("budget", "--rates", '{"Exit":1.5}', "--quota-mb", "500")
        self.assertEqual(plan["actual_mb"], 365)
        self.assertEqual(plan["estimated_mb"], 547.5)
        self.assertEqual(plan["remaining_mb"], -47.5)
        self.assertNotIn("nodes", plan)

    def test_invalid_requests_are_structured_errors(self):
        self.seed()
        for args in [
            ["connections", "--page", "0"],
            ["daily", "--range", "1h"],
            ["hosts", "--path", "/Example"],
            ["summary", "--service", "Not a service"],
            ["budget", "--rates", "null"],
            ["budget", "--reset-day", "0"],
            ["summary", "--start", "2026-03-02", "--end", "2026-03-01"],
        ]:
            with self.subTest(args=args):
                self.assertEqual(
                    self.invoke(*args, code=2)["error"], "invalid_arguments"
                )
