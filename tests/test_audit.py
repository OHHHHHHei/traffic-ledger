import sqlite3
import unittest

from mac_traffic_ledger import aggregation, database
from mac_traffic_ledger.attribution import INTERNAL, UNKNOWN
from mac_traffic_ledger.audit import audit, explain
from mac_traffic_ledger.insights import MB


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(database.SCHEMA + aggregation.SCHEMA)

    def add(self, ident, samples, **fields):
        values = {
            "id": ident,
            "process": UNKNOWN[0],
            "path": "",
            "attribution": "unknown",
            "first_seen": samples[0][0] + 4,
            "last_seen": samples[-1][0] + 55,
            "network": "tcp",
            "route": "PROXY",
            "node": "Node A",
            "source": "127.0.0.1",
            "host": "files.example.test",
            "ip": "",
            **fields,
        }
        self.db.execute(
            f"INSERT INTO connections({','.join(values)}) VALUES({','.join('?' for _ in values)})",
            tuple(values.values()),
        )
        rollups = aggregation.Rollups()
        for minute, up, down in samples:
            sample = minute, ident, up, down
            self.db.execute("INSERT INTO samples VALUES(?,?,?,?)", sample)
            rollups.add([sample])
        rollups.write(self.db)

    def pair(self, minute, amount=MB, *, left=None, right=None, up=52, down=14):
        self.add(f"domain-{minute}", [(minute, 100, amount - 100)], **(left or {}))
        ip = {"node": "Node B", "source": "", "host": "", "ip": "192.0.2.1"}
        self.add(
            f"ip-{minute}",
            [(minute, 100 + up, amount - 100 + down)],
            **(ip | (right or {})),
        )

    def test_estimate_is_read_only_and_limit_does_not_change_totals(self):
        self.pair(0)
        self.pair(
            60,
            3 * MB,
            left={"source": "::1", "network": "TCP"},
            right={"first_seen": 62, "last_seen": 117, "ip": "2001:db8::1"},
            up=50,
        )
        self.pair(120, MB - 1)
        self.db.execute("PRAGMA query_only=ON")
        result = audit(self.db, 0, 180, limit=1)
        self.assertEqual((result["suspected_bytes"], result["pair_count"]), (4 * MB, 2))
        (pair,) = result["pairs"]
        self.assertEqual((pair["start"], pair["end"], pair["bytes"]), (60, 120, 3 * MB))
        self.assertEqual(pair["host"], "files.example.test")
        self.assertEqual((pair["node"], pair["right"]["node"]), ("Node A", "Node B"))
        self.assertEqual(pair["left"]["id"], "domain-60")
        self.assertEqual(pair["right"]["first_seen"], 62)
        self.assertEqual(pair["left"]["inbound"], "")
        for key in ("left", "right"):
            self.assertNotIn("source", pair[key])
        self.assertIn("50 B", pair["reason"])

    def test_legacy_overhead_inclusive_bounds(self):
        self.pair(0, up=32)
        self.pair(60, up=80)
        self.assertEqual(audit(self.db, 0, 120)["pair_count"], 2)

    def test_exclusions(self):
        cases = [
            {"right": {"first_seen": 6.01}},
            {"left": {"last_seen": 112.99}},
            {"left": {"inbound": "Tun"}},
            {"right": {"inbound": "Inner"}},
            {"right": {"route": "INTERNAL"}},
            {"left": {"route": "DIRECT"}},
            {"right": {"network": "udp"}},
            {"left": {"attribution": "socket-exact", "process": "Magpie"}},
            {"right": {"attribution": "mihomo", "process": "Browser"}},
            {"left": {"source": "192.0.2.5"}},
            {"right": {"source": "127.0.0.1"}},
            {"left": {"host": "192.0.2.9"}},
            {"right": {"host": "another.test"}},
            {"right": {"ip": "not-an-ip"}},
            {"up": 0, "down": 0},
            {"up": -52},
            {"down": -14},
            {"up": 31},
            {"up": 81},
            {"down": 13},
            {"down": 15},
            {"up": 14, "down": 52},
        ]
        for index, case in enumerate(cases):
            start = index * 60
            with self.subTest(case=case):
                self.pair(start, **case)
                self.assertEqual(audit(self.db, start, start + 60)["pair_count"], 0)

    def test_ambiguous_pairs_are_excluded_on_both_sides(self):
        self.pair(0)
        self.add("extra-domain", [(0, 100, MB - 100)], host="another.test")
        self.pair(60)
        self.add("extra-ip", [(60, 152, MB - 86)], source="", host="", ip="192.0.2.2")
        self.assertEqual(audit(self.db, 0, 120)["pair_count"], 0)

    def test_clip_each_direction_to_retained_selected_minutes(self):
        self.add("domain", [(0, MB, 100), (60, MB, MB + 100), (180, 120, 400)])
        self.add(
            "ip",
            [(0, MB + 152, 114), (60, MB - 100, MB + 300), (180, 120, 200)],
            source="",
            host="",
            ip="192.0.2.1",
        )
        (pair,) = audit(self.db, 60, 180)["pairs"]
        self.assertEqual((pair["start"], pair["end"]), (60, 120))
        self.assertEqual(pair["right"]["up"], MB - 100)
        self.assertEqual(pair["left"]["down"], MB + 100)
        self.assertEqual(pair["bytes"], 2 * MB)
        self.assertEqual(audit(self.db, 120, 180)["suspected_bytes"], 0)
        self.assertEqual(audit(self.db, 180, 240)["suspected_bytes"], 0)
        self.db.execute("DELETE FROM samples WHERE bucket<60")
        self.assertEqual(audit(self.db, 0, 240)["suspected_bytes"], 2 * MB + 520)

    def test_explain_separates_observed_owners_from_destination_services(self):
        relay = {"process": "Magpie", "attribution": "mihomo", "inbound": "Tun"}
        self.add("a", [(0, 5, 20)], **relay, host="api.openai.com")
        self.add("b", [(0, 5, 10)], **relay, host="github.com")
        self.add(
            "c",
            [(0, 5, 5)],
            process="Magpie",
            attribution="socket-exact",
            inbound="Http",
            host="chatgpt.com",
        )
        self.add(
            "d", [(0, 100, 0)], process="App", attribution="mihomo", host="openai.com"
        )
        self.add("e", [(0, 1, 2)], **relay, route="DIRECT")
        self.db.execute("PRAGMA query_only=ON")
        data = explain(self.db, 0, 60, "PROXY")
        self.assertEqual((data["up"], data["down"], data["connections"]), (15, 35, 3))
        first, second = data["paths"]
        self.assertEqual((first["process"], first["role"]), ("Magpie", "relay"))
        self.assertEqual((first["inbound"], first["connections"]), ("Tun", 2))
        self.assertIn("Mihomo", first["reason"])
        self.assertIn("中转", first["reason"])
        self.assertIn("套接字", second["reason"])
        self.assertEqual(
            data["services"][0],
            {"service": "ChatGPT / OpenAI", "up": 10, "down": 25, "connections": 2},
        )
        data = explain(self.db, 0, 60, "ALL", "magpie", limit=1)
        self.assertEqual((data["up"], data["down"], data["connections"]), (16, 37, 4))
        self.assertEqual(len(data["paths"]), 1)
        self.assertEqual(len(data["services"]), 1)
        self.assertEqual(explain(self.db, 0, 60, "DIRECT")["connections"], 1)
        app = explain(self.db, 0, 60, "PROXY", "APP")
        self.assertEqual(app["paths"][0]["role"], "app")
        self.assertEqual(app["up"], 100)

    def test_explain_same_process_and_service_keeps_distinct_nodes(self):
        for node, up in (("A", 5), ("B", 10)):
            self.add(
                node,
                [(0, up, 2)],
                process="mihomo",
                attribution="mihomo",
                host="github.com",
                node=node,
            )
        data = explain(self.db, 0, 60, "PROXY")
        self.assertEqual(
            [(p["node"], p["up"]) for p in data["paths"]], [("B", 10), ("A", 5)]
        )
        self.assertEqual(data["services"][0]["connections"], 2)

    def test_explain_boundaries_and_unknown_or_internal_ownership(self):
        self.add("unknown", [(0, 10, 10), (60, 20, 20), (120, 30, 30), (86460, 40, 40)])
        self.add(
            "inner",
            [(60, 1, 2)],
            process=INTERNAL[0],
            attribution="internal",
            inbound="Inner",
            route="INTERNAL",
        )
        self.assertEqual(explain(self.db, 0, 120, "ALL")["connections"], 0)
        data = explain(self.db, 60, 120, "PROXY", UNKNOWN[0])
        self.assertEqual((data["up"], data["connections"]), (20, 1))
        self.assertIn("未能唯一识别", data["paths"][0]["reason"])
        data = explain(self.db, 60, 86460, "ALL", UNKNOWN[0])
        self.assertEqual((data["down"], data["connections"]), (50, 1))
        data = explain(self.db, 60, 120, "INTERNAL", INTERNAL[0])
        self.assertEqual(data["paths"][0]["role"], "internal")
        self.assertIn("Inner", data["paths"][0]["reason"])
