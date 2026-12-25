import pathlib
import tempfile
import unittest
from unittest.mock import patch

from mac_traffic_ledger import ledger
from mac_traffic_ledger.attribution import identify, process_role


def snapshot(traffic, inbound="HTTPS"):
    return {
        "uploadTotal": traffic,
        "downloadTotal": 0,
        "connections": [
            {
                "id": "a",
                "metadata": {
                    "type": inbound,
                    "network": "tcp",
                    "sourceIP": "127.0.0.1",
                    "sourcePort": 1234,
                    "inboundIP": "127.0.0.1",
                    "inboundPort": 8080,
                    "destinationIP": "192.0.2.2",
                    "destinationPort": 443,
                },
                "chains": ["Node"],
                "upload": traffic,
                "download": 0,
            }
        ],
    }


LISTENER = ("tcp", "127.0.0.1", "1234", "127.0.0.1", "8080")


class AttributionTests(unittest.TestCase):
    def test_proxy_socket_matches_listener_and_rejects_ambiguous_owners(self):
        metadata = snapshot(1)["connections"][0]["metadata"]
        owners = {LISTENER: {(123, "Browser")}}
        with patch("mac_traffic_ledger.attribution.pid_path", return_value="/Browser"):
            self.assertEqual(
                identify(metadata, owners), ("Browser", "/Browser", 123, "socket-exact")
            )
        owners[(*LISTENER[:3], "192.0.2.2", "443")] = {(999, "Other")}
        self.assertEqual(identify(metadata, owners)[3], "unknown")
        wrong_port = {(*LISTENER[:4], "443"): {(456, "Wrong")}}
        self.assertEqual(identify(metadata, wrong_port)[3], "unknown")

    def test_forwarders_are_labelled_without_changing_process(self):
        for name in ("magpie", "Magpie", "verge-mihomo", "mihomo"):
            self.assertEqual(process_role(name), "relay")
        self.assertEqual(process_role("My Magpie Helper"), "app")
        self.assertEqual(process_role("未知进程"), "unknown")
        self.assertEqual(process_role("Mihomo 内部"), "internal")


class CollectorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = patch.object(ledger, "DATA", pathlib.Path(tmp.name))
        directory.start()
        self.addCleanup(directory.stop)
        ledger.init()
        self.collector = ledger.Collector()
        self.addCleanup(self.collector.close)
        self.now = 1800000000

    def test_inner_traffic_is_separate_from_legacy_proxy_bytes(self):
        old = snapshot(0)
        old["connections"][0]["metadata"].pop("type")
        self.collector.ingest(old, {}, self.now)
        old["uploadTotal"] = old["connections"][0]["upload"] = 15
        self.collector.ingest(old, {}, self.now + 1)
        self.collector.close()

        restarted = ledger.Collector()
        self.addCleanup(restarted.close)
        inner = snapshot(15, "Inner")
        self.assertFalse(restarted.needs_owners(inner["connections"], self.now + 2))
        restarted.ingest(inner, {}, self.now + 2)
        restarted.ingest(snapshot(40, "Inner"), {}, self.now + 3)
        restarted.ingest(snapshot(45, "Inner"), {}, self.now + 4)
        with ledger.connect() as db:
            rows = db.execute(
                """SELECT c.route, c.inbound, c.attribution, SUM(s.up)
                   FROM connections c JOIN samples s USING(id)
                   GROUP BY c.id ORDER BY c.route"""
            )
            self.assertEqual(
                list(map(tuple, rows)),
                [("INTERNAL", "Inner", "internal", 30), ("PROXY", "", "unknown", 15)],
            )
            self.assertEqual(
                dict(db.execute("SELECT route, SUM(up) FROM daily GROUP BY route")),
                {"INTERNAL": 30, "PROXY": 15},
            )

    def test_idle_unresolved_retries_once_and_resumes_on_traffic(self):
        collector = self.collector
        idle = snapshot(100)
        collector.owner_scan = self.now
        collector.ingest(idle, {}, self.now)
        self.assertTrue(collector.needs_owners(idle["connections"], self.now + 10))
        collector.owner_scan = self.now + 10
        collector.ingest(idle, {}, self.now + 10)
        collector.ingest(idle, {}, self.now + 30)
        self.assertFalse(collector.needs_owners(idle["connections"], self.now + 31))
        busy = snapshot(130)
        self.assertTrue(collector.needs_owners(busy["connections"], self.now + 31))
        collector.ingest(busy, {}, self.now + 31)
        with ledger.connect() as db:
            self.assertEqual(db.execute("SELECT SUM(up) FROM daily").fetchone()[0], 30)

    def test_late_identification_and_owner_retry(self):
        self.collector.ingest(snapshot(0), {}, self.now)
        self.collector.owner_scan = self.now
        self.collector.ingest(snapshot(90), {}, self.now + 1)
        connections = snapshot(90)["connections"]
        self.assertFalse(self.collector.needs_owners(connections, self.now + 9))
        self.assertTrue(self.collector.needs_owners(connections, self.now + 10))
        identified = snapshot(130)
        identified["connections"][0]["metadata"]["process"] = "Browser"
        self.collector.ingest(identified, {}, self.now + 11)
        self.assertFalse(self.collector.needs_owners(connections, self.now + 12))
        with ledger.connect() as db:
            self.assertEqual(
                tuple(
                    db.execute(
                        """SELECT process, inbound, SUM(up) FROM connections
                           JOIN samples USING(id) GROUP BY id"""
                    ).fetchone()
                ),
                ("Browser", "HTTPS", 130),
            )
            self.assertEqual(db.execute("SELECT SUM(up) FROM daily").fetchone()[0], 130)

    def test_metadata_only_serialized_for_new_connections(self):
        with patch(
            "mac_traffic_ledger.collector.json.dumps", return_value="[]"
        ) as dumps:
            self.collector.ingest(snapshot(0), {}, self.now)
            self.collector.ingest(snapshot(0), {}, self.now + 5)
            self.collector.ingest(snapshot(0), {}, self.now + 16)
            self.collector.ingest(snapshot(1), {}, self.now + 17)
        dumps.assert_called_once()
