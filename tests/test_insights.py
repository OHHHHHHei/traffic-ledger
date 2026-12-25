import datetime as dt
import sqlite3
import unittest

from mac_traffic_ledger.insights import MB, analyze, budget


def timestamp(day):
    return int(dt.datetime.fromisoformat(day).timestamp())


class InsightsTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE daily(day, process, path, route, up, down);
            CREATE TABLE node_daily(day, node, up, down);
            CREATE TABLE hourly(bucket, process, path, route, host, node, up, down);
            CREATE TABLE meta(key, value);
        """)
        self.start = timestamp("2026-01-08")
        self.end = timestamp("2026-01-09")

    def hour(self, offset, up, down, host="example.test", route="PROXY"):
        self.db.execute(
            "INSERT INTO hourly VALUES(?, 'App', '/App', ?, ?, 'N', ?, ?)",
            (self.start + offset * 3600, route, host, up * MB, down * MB),
        )

    def day(self, day, total, route="PROXY"):
        self.db.execute(
            "INSERT INTO daily VALUES(?, 'App', '/App', ?, ?, 0)",
            (f"2026-01-{day:02d}", route, total * MB),
        )

    def events(self, route="PROXY"):
        return analyze(self.db, self.start, self.end, route)["events"]

    def test_budget_weights_only_known_nodes_and_clamps_overage(self):
        self.day(1, 500)
        self.day(2, 100)
        self.day(3, 900)
        self.day(1, 1000, "DIRECT")
        self.day(1, 2000, "INTERNAL")
        self.db.executemany(
            "INSERT INTO node_daily VALUES('2026-01-01', ?, ?, 0)",
            [("paid", 400 * MB), ("free", 50 * MB), ("regular", 50 * MB)],
        )
        usage = budget(
            self.db, timestamp("2026-01-02T12:00"), 700, 1, {"paid": 1.5, "free": 0}
        )
        self.assertEqual(usage["actual"], 600 * MB)
        self.assertEqual(usage["estimated"], 750 * MB)
        self.assertEqual(usage["remaining"], -50 * MB)
        self.assertEqual(usage["uncovered"], 100 * MB)
        self.assertEqual(usage["daily_allowance"], 0)
        self.assertEqual(usage["days_left"], 30)
        self.assertEqual(usage["forecast"], 15500 * MB)
        self.assertFalse(usage["partial"])

    def test_budget_incomplete_history_and_partial_first_day(self):
        self.day(1, 100)
        self.assertIsNone(budget(self.db, timestamp("2026-01-01T20:00"))["forecast"])
        self.db.execute(
            "INSERT INTO meta VALUES('created', ?)", (timestamp("2026-01-01T12:00"),)
        )
        usage = budget(self.db, timestamp("2026-01-02"))
        self.assertTrue(usage["partial"])
        self.assertIsNone(usage["forecast"])
        self.assertEqual(usage["daily_allowance"], 299900 * MB // 30)
        self.db.execute("DELETE FROM meta")
        self.assertTrue(budget(self.db, timestamp("2026-01-03"))["partial"])

    def test_short_month_reset_does_not_change_next_reset_date(self):
        for date, start, end in [
            ("2028-02-28", "2028-01-31", "2028-02-29"),
            ("2028-02-29", "2028-02-29", "2028-03-31"),
            ("2026-02-28", "2026-02-28", "2026-03-31"),
            ("2026-01-01", "2025-12-31", "2026-01-31"),
        ]:
            cycle = budget(self.db, timestamp(date), reset_day=31)
            self.assertEqual(
                (cycle["start"], cycle["end"]), (timestamp(start), timestamp(end))
            )

    def test_invalid_settings(self):
        for settings in [
            {"quota_mb": float("nan")},
            {"quota_mb": -1},
            {"reset_day": 32},
            {"rates": {"node": -1}},
            {"rates": {"node": float("inf")}},
            {"rates": {"node": True}},
            {"rates": []},
        ]:
            with self.assertRaises(ValueError):
                budget(self.db, self.start, **settings)

    def test_spike_and_hourly_thresholds_obey_route_path_and_time(self):
        for day in range(1, 8):
            self.day(day, 100)
        self.hour(0, 180, 500)
        self.hour(0, 20, 100, "cdn.test")
        self.hour(0, 5000, 10, route="INTERNAL")
        self.hour(1, 50, 10, route="DIRECT")
        self.hour(24, 5000, 10)
        events = {event["kind"]: event for event in self.events()}
        self.assertEqual(set(events), {"用量突增", "大额上传", "集中下载"})
        self.assertIn("日均 100.0 MB", events["用量突增"]["reason"])
        self.assertEqual(events["用量突增"]["end"], self.end)
        event = events["集中下载"]
        self.assertEqual(event["process"], ["App", "/App"])
        self.assertEqual(event["end"], self.start + 3600)
        self.assertEqual((event["up"], event["down"]), (200 * MB, 600 * MB))
        self.assertEqual(self.events("DIRECT"), [])
        self.assertEqual(self.events("ALL")[0]["up"], 5250 * MB)
        self.db.execute("DELETE FROM daily WHERE day='2026-01-02'")
        self.assertNotIn("用量突增", [event["kind"] for event in self.events()])

    def test_only_first_seen_domain_and_not_ip_or_repeated_domain(self):
        self.hour(-24 * 7, 1, 0, "old.test")
        self.hour(1, 0, 180, "old.test")
        self.hour(3, 50, 20, "new.test")
        self.hour(5, 10, 20, "new.test")
        self.hour(8, 0, 180, "192.0.2.12")
        self.hour(9, 0, 180, "private.test", "DIRECT")
        (event,) = self.events()
        self.assertEqual((event["kind"], event["host"]), ("新域名", "new.test"))
        self.assertIsNone(event["process"])
        self.assertEqual(event["up"] + event["down"], 100 * MB)

    def test_sustained_transfers_require_consecutive_hours_and_clip_end(self):
        for hour in (0, 1, 3, 4, 5, 6, 7):
            self.hour(hour, 4, 6)
        self.assertEqual(self.events(), [])
        self.hour(8, 6, 5)
        self.end = self.start + 8 * 3600 + 60
        (event,) = self.events()
        self.assertEqual(event["kind"], "持续传输")
        self.assertEqual(event["start"], self.start + 3 * 3600)
        self.assertEqual(event["end"], self.end)
        self.assertEqual(event["up"] + event["down"], 61 * MB)

    def test_hourly_events_are_capped_per_kind(self):
        for hour in range(12):
            self.hour(hour, 200 + hour, 0)
        uploads = [e for e in self.events() if e["kind"] == "大额上传"]
        self.assertEqual([e["up"] // MB for e in uploads], [211, 210, 209, 208, 207])
