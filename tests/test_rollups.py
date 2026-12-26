import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mac_traffic_ledger import ledger
from mac_traffic_ledger.queries import service_for


class RollupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        data = patch.object(ledger, "DATA", Path(folder.name))
        data.start()
        self.addCleanup(data.stop)
        ledger.init()
        self.collector = ledger.Collector()
        self.addCleanup(self.collector.close)
        self.start = int(dt.datetime(2026, 1, 1).timestamp())
        self.send(0)

    def send(self, minute, *rows):
        connections = []
        for ident, process, host, up, down in rows:
            connections.append(
                {
                    "id": ident,
                    "metadata": {
                        "process": process,
                        "host": host,
                        "destinationIP": "192.0.2.123",
                        "type": "Inner" if ident == "internal" else "Tun",
                    },
                    "chains": ["Node"],
                    "upload": up,
                    "download": down,
                }
            )
        self.collector.ingest(
            {
                "connections": connections,
                "uploadTotal": sum(row["upload"] for row in connections),
                "downloadTotal": sum(row["download"] for row in connections),
            },
            {},
            self.start + minute * 60,
        )

    def read(self, first=0, last=4320, **extra):
        params = dict(
            start=self.start + first * 60, end=self.start + last * 60, **extra
        )
        return ledger.query({k: [str(v)] for k, v in params.items()})

    def test_partial_hours_crossing_ids_and_gaps(self):
        self.send(
            1, ("a", "Browser", "one.test", 10, 20), ("b", "Browser", "one.test", 1, 2)
        )
        self.send(30, ("a", "Browser", "one.test", 15, 30))
        self.send(67, ("c", "Browser", "one.test", 100, 200))
        self.send(1440, ("a", "Browser", "one.test", 20, 50))
        self.send(1501, ("a", "Browser", "one.test", 30, 60))
        self.send(
            1520,
            ("a", "Browser", "one.test", 40, 70),
            ("b", "Browser", "one.test", 4, 6),
        )
        for minutes in [(20, 1510), (30, 1501)]:
            overview = self.read(*minutes)
            self.assertEqual(overview["summary"]["connections"], 2)
            self.assertEqual(overview["hosts"][0]["connections"], 2)
            self.assertEqual(overview["summary"]["up"], 120)
            self.assertEqual(sum(row["down"] for row in overview["trend"]), 240)
            details = self.read(*minutes, view="connections")
            self.assertEqual(details["count"], 2)
            self.assertEqual(
                [(row["id"], row["up"], row["down"]) for row in details["connections"]],
                [("c", 100, 200), ("a", 20, 40)],
            )

    def test_late_owner_match_moves_detail_once_and_keeps_original_daily(self):
        self.send(1, ("a", "", "chatgpt.com", 12, 30))
        self.send(122, ("a", "", "chatgpt.com", 14, 35))
        self.send(123, ("a", "magpie", "chatgpt.com", 20, 40))
        for end in [124, 4320]:
            result = self.read(0, end)
            self.assertEqual(result["summary"]["unknown"], 0)
            self.assertEqual(result["summary"]["relay"], 60)
            self.assertEqual(len(result["processes"]), 1)
            self.assertEqual(result["processes"][0]["connections"], 1)
        self.assertEqual(sum(r["up"] for r in self.read(view="daily")["rows"]), 20)
        with ledger.connect() as db:
            self.assertEqual(
                tuple(db.execute("SELECT up,down FROM node_daily").fetchone()), (20, 40)
            )

    def test_service_exact_host_process_ip_and_internal_filters(self):
        self.send(
            2,
            ("a", "magpie", "api.openai.com", 1, 100),
            ("b", "App", "chatgpt.com", 20, 40),
            ("c", "App", "notchatgpt.com", 5, 10),
            ("internal", "", "", 40, 60),
        )
        self.assertEqual(service_for("API.OpenAI.com."), "ChatGPT / OpenAI")
        self.assertEqual(service_for("notchatgpt.com"), "其他域名")
        for end in [60, 4320]:
            params = {"last": end, "service": "ChatGPT / OpenAI"}
            data = self.read(**params)
            self.assertEqual(data["internal_total"], 100)
            self.assertEqual(data["summary"]["internal"], 0)
            self.assertEqual(data["summary"]["connections"], 2)
            self.assertEqual(data["services"][0]["down"], 140)
            page = self.read(
                **params, view="connections", process=json.dumps(["magpie", ""])
            )
            self.assertEqual(page["count"], 1)
            self.assertEqual(page["connections"][0]["role"], "relay")
            self.assertEqual(
                self.read(last=end, host="chatgpt.com")["summary"]["up"], 20
            )
            self.assertEqual(
                self.read(last=end, search="192.0.2.123")["summary"]["connections"], 3
            )
            self.assertEqual(
                self.read(last=end, route="ALL")["summary"]["internal"], 100
            )
            self.assertEqual(
                self.read(last=end, route="INTERNAL")["summary"]["connections"], 1
            )

    def test_retention_drops_targets_and_excludes_expired_bytes_from_long_connections(
        self,
    ):
        month = 30 * 24 * 60
        self.send(1, ("a", "", "kept.test", 10, 20), ("b", "B", "old.test", 1, 2))
        self.send(31, ("a", "", "kept.test", 15, 30))
        self.send(month + 20, ("a", "", "kept.test", 18, 35))
        self.send(month + 21, ("a", "A", "kept.test", 19, 36))
        overview = self.read(0, month + 40)
        self.assertEqual(overview["summary"]["connections"], 1)
        self.assertEqual(overview["summary"]["up"], 9)
        details = self.read(0, month + 40, view="connections")
        self.assertEqual(details["count"], 1)
        self.assertEqual(details["connections"][0]["down"], 16)
        with ledger.connect() as db:
            self.assertIsNone(
                db.execute("SELECT 1 FROM targets WHERE host='old.test'").fetchone()
            )
            self.assertEqual(db.execute("SELECT SUM(up) FROM daily").fetchone()[0], 20)
            self.assertEqual(db.execute("SELECT SUM(up) FROM hourly").fetchone()[0], 9)

    def test_event_drilldown_and_estimate_match_the_same_proxy_records(self):
        self.send(
            10,
            ("a", "Test", "one.test", 300_000_000, 5),
            ("internal", "", "", 900_000_000, 2),
        )
        self.send(120, ("a", "Test", "one.test", 300_000_010, 6))
        (event,) = self.read(view="analysis")["events"]
        self.assertEqual(event["kind"], "大额上传")
        selection = {
            "view": ["connections"],
            "start": [str(event["start"])],
            "end": [str(event["end"] - 1)],
            "process": [json.dumps(event["process"])],
        }
        page = ledger.query(selection)
        self.assertEqual(page["count"], 1)
        self.assertEqual(page["connections"][0]["up"], event["up"])
        with patch(
            "mac_traffic_ledger.queries.time.time", return_value=self.start + 86400
        ):
            plan = self.read(view="budget", rates=json.dumps({"Node": 2}))
        self.assertEqual(plan["actual"], 300_000_016)
        self.assertEqual(plan["estimated"], 600_000_032)
        self.assertEqual(plan["uncovered"], 0)

    def test_rollback_drops_buffered_rollups(self):
        self.collector.flush_interval = 10
        self.send(1, ("a", "A", "example.test", 1, 2))
        self.collector.flush_interval = 600
        self.send(2, ("a", "A", "example.test", 4, 7))
        with self.assertRaises(KeyError):
            self.collector.ingest(
                {"connections": [{"id": "broken"}]}, {}, self.start + 140
            )
        self.send(3, ("a", "A", "example.test", 6, 12))
        self.collector.flush()
        with ledger.connect() as db:
            for table in [
                "daily",
                "node_daily",
                "samples",
                "hourly",
                "connection_totals",
            ]:
                self.assertEqual(
                    tuple(
                        db.execute(f"SELECT SUM(up),SUM(down) FROM {table}").fetchone()
                    ),
                    (6, 12),
                )

    def test_upgrade_rebuilds_old_detail_once_and_keeps_older_daily_history(self):
        self.send(1, ("a", "App", "a.test", 1, 2))
        self.send(65, ("a", "App", "a.test", 25, 20))
        self.collector.close()
        with ledger.connect() as db:
            db.executescript("""
                DROP VIEW hourly;
                DROP TABLE hour_totals;
                DROP TABLE connection_totals;
                DROP TABLE targets;
                DROP TABLE node_daily;
                DELETE FROM meta WHERE key='hourly_since';
                DROP INDEX connections_inner;
                ALTER TABLE connections DROP COLUMN inbound;
                INSERT INTO daily VALUES('2025-01-01','Old','/old','PROXY',50,60);
            """)
            before = list(map(tuple, db.execute("SELECT * FROM daily ORDER BY day")))
        ledger.init()
        ledger.init()
        with ledger.connect() as db:
            self.assertEqual(
                before, list(map(tuple, db.execute("SELECT * FROM daily ORDER BY day")))
            )
            self.assertEqual(
                db.execute("SELECT inbound FROM connections").fetchone()[0], ""
            )
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT SUM(up),SUM(down),SUM(starts) FROM hourly"
                    ).fetchone()
                ),
                (25, 20, 1),
            )
            self.assertEqual(
                tuple(db.execute("SELECT up,down FROM node_daily").fetchone()), (25, 20)
            )
        self.assertEqual(self.read()["summary"]["connections"], 1)
