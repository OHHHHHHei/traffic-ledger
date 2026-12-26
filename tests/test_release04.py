"""End-to-end checks on synthetic ledgers, including the public CLI and HTTP surface."""

import datetime as dt
import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib import error, request

from mac_traffic_ledger import cli, ledger, plans


class Release04(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        data = patch.object(ledger, "DATA", Path(folder.name))
        data.start()
        self.addCleanup(data.stop)
        self.now = int(dt.datetime(2026, 4, 15, 14, 32, 29).timestamp())
        clock = patch("time.time", return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)
        ledger.init()
        c = ledger.Collector()
        self.addCleanup(c.close)
        c.ingest(
            {"connections": [], "uploadTotal": 0, "downloadTotal": 0},
            {},
            self.now - 90000,
        )
        self.add(c, self.now - 86400, "one", 3)
        self.add(c, self.now - 180, "two", 8)
        self.add(c, self.now, "three", 2)
        with ledger.connect() as db:
            db.execute(
                "UPDATE meta SET value=? WHERE key='created'", (self.now - 4 * 86400,)
            )
        self.plan = {"quota_mb": 1000, "reset_day": 1, "rates": {"Test": 1.5}}

    def add(self, c, timestamp, ident, mb):
        row = {
            "id": ident,
            "upload": mb * 1000000,
            "download": 0,
            "chains": ["Test"],
            "metadata": {"type": "Tun", "process": "magpie", "host": "api.openai.com"},
        }
        c.ingest(
            {"connections": [row], "uploadTotal": row["upload"], "downloadTotal": 0},
            {},
            timestamp,
        )

    def start_http(self):
        server = ledger.ThreadingHTTPServer(("127.0.0.1", 0), ledger.Handler)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"
        self.client = request.build_opener(request.ProxyHandler({}))

    def http(self, path, payload=None, content_type="application/json"):
        body = None if payload is None else json.dumps(payload).encode()
        req = request.Request(
            self.base + path, body, headers={"Content-Type": content_type}
        )
        with self.client.open(req, timeout=3) as response:
            return json.load(response)

    def run_cli(self, *args):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(list(args)), 0)
        return json.loads(out.getvalue())

    def test_budget_post_shared_with_cli_is_a_frozen_reading(self):
        self.start_http()
        self.assertEqual(self.run_cli("budget")["settings_source"], "defaults")
        first = self.http("/api/budget", dict(self.plan, provider_mb=30))
        self.assertEqual(first["reading"]["difference"], 10500000)
        self.assertEqual(self.http("/api/data?view=budget")["settings"], self.plan)
        self.assertEqual(self.run_cli("budget")["reading"]["difference_mb"], 10.5)
        self.assertEqual(
            self.run_cli("budget", "--rates", '{"Test":0}')["estimated_mb"], 0
        )
        self.assertEqual(self.run_cli("budget")["estimated_mb"], 19.5)
        updated = self.http("/api/budget", dict(self.plan, rates={}))
        self.assertEqual(updated["reading"], first["reading"])
        self.assertEqual(updated["estimated"], 13000000)
        with ledger.connect() as db:
            self.assertIsNone(
                plans.current(db, ledger.DATA, self.now + 31 * 86400)["reading"]
            )
        cleared = self.http("/api/budget", dict(self.plan, provider_mb=None))
        self.assertIsNone(cleared["reading"])
        self.assertNotIn("reading", self.run_cli("budget"))

    def test_budget_rejects_bad_input_and_preserves_the_saved_plan(self):
        self.start_http()
        self.http("/api/budget", dict(self.plan, provider_mb=0))
        for change in [
            {"rates": {"Test": -1}},
            {"quota_mb": 0},
            {"provider_mb": -1},
            {"reset_day": 1.5},
        ]:
            with self.assertRaises(error.HTTPError) as exc:
                self.http("/api/budget", dict(self.plan, **change))
            self.assertEqual(exc.exception.code, 400)
        with self.assertRaises(error.HTTPError) as exc:
            self.http("/api/budget", self.plan, "text/plain")
        self.assertEqual(exc.exception.code, 415)
        saved = self.http("/api/data?view=budget")
        self.assertEqual(saved["reading"]["provider"], 0)
        self.assertEqual(saved["settings"], self.plan)

    def test_period_comparison_and_long_term_service_report(self):
        self.start_http()
        data = self.run_cli("compare", "--range", "today")
        self.assertEqual(data["delta_mb"], 7)
        self.assertEqual(data["services"][0]["delta_mb"], 7)
        self.assertEqual(data["processes"][0]["current_mb"], 10)
        self.assertTrue(data["current"]["ongoing"])
        older = self.run_cli("compare", "--range", "30d")
        self.assertTrue(older["services_partial"])
        self.assertIsNone(older["delta_mb"])
        daily = self.run_cli("daily", "--range", "today", "--by-service")
        self.assertEqual(daily["services"][0]["total_mb"], 10)
        self.assertIsInstance(daily["start"], str)
        web = self.http(f"/api/data?view=compare&start={self.now - 900}&end={self.now}")
        self.assertEqual(web["services"][0]["delta"], 7000000)
        self.assertEqual(
            self.http(
                f"/api/data?view=daily&by=service&start={self.now - 900}&end={self.now}"
            )["services"][0]["up"],
            10000000,
        )

    def test_audit_is_on_demand_with_the_same_snapshot_totals(self):
        self.start_http()
        url = f"/api/data?start={self.now - 900}&end={self.now}"
        summary = self.http(url)
        self.assertTrue(summary["coverage"]["partial"])
        self.assertGreater(summary["coverage"]["missing_minutes"], 0)
        with patch("mac_traffic_ledger.audit.explain") as explain:
            audit = self.http(url + "&view=audit&paths=0")
            explain.assert_not_called()
        self.assertEqual(audit["raw_bytes"], summary["summary"]["up"])
        self.assertEqual(audit["raw_bytes"], audit["estimated_bytes"])
        self.assertEqual(audit["pair_count"], 0)
        result = self.http(url + "&view=explain&process_name=MAGPIE")
        self.assertEqual(result["paths"][0]["role"], "relay")
        self.assertEqual(result["up"], audit["relay_bytes"])
        self.assertEqual(self.run_cli("audit", "--range", "today")["raw_mb"], 10)
        self.assertEqual(self.run_cli("explain", "--process", "MAGPIE")["total_mb"], 13)
        detail = self.run_cli("explain", "--process", "MAGPIE", "--details")
        self.assertEqual(detail["paths"][0]["node"], "Test")

    def test_budget_and_audit_web_and_cli_use_the_same_cycle_and_evidence(self):
        self.start_http()
        self.http("/api/budget", dict(self.plan, provider_mb=90))
        request = "/api/data?view=budget"
        with patch("mac_traffic_ledger.audit.legacy_pairs") as pairs:
            self.assertNotIn("review", self.http(request))
            pairs.assert_not_called()
        plan = self.http(request + "&review=1")
        reviewed = self.run_cli("budget", "--audit")
        self.assertEqual(
            reviewed["review"]["estimated_mb"], plan["review"]["estimated"] / 1e6
        )
        self.assertEqual(reviewed["review"]["remaining_mb"], reviewed["remaining_mb"])
        self.assertEqual(reviewed["reading"]["provider_mb"], 90)
        self.assertEqual(reviewed["review"]["pair_count"], 0)
        self.assertNotIn("nodes", reviewed)
        audit = self.run_cli(
            "audit",
            "--start",
            reviewed["review"]["start"],
            "--end",
            reviewed["review"]["end_exclusive"],
        )
        self.assertEqual(audit["raw_mb"], reviewed["actual_mb"])
        self.assertEqual(audit["coverage"], reviewed["review"]["coverage"])

    def test_doctor_flags_a_misrouted_inner_even_without_legacy_matches(self):
        self.start_http()
        with ledger.connect() as db:
            db.execute("UPDATE connections SET inbound='Inner' WHERE id='two'")
        web = self.http(
            f"/api/data?view=audit&start={self.now - 900}&end={self.now}&paths=0&verify=0"
        )
        self.assertEqual(web["pair_count"], 0)
        self.assertEqual(web["inner"]["proxy_bytes"], 8000000)
        with patch(
            "mac_traffic_ledger.diagnostics.probe",
            side_effect=[
                {"state": "recording", "last_success": self.now},
                {"version": "test"},
            ],
        ):
            result = self.run_cli("doctor")
        self.assertFalse(result["ok"])
        self.assertEqual(result["inner_24h"]["status"], "misclassified")
        self.assertEqual(result["inner_24h"]["proxy_mb"], 8)

    def test_doctor_checks_both_local_endpoints_only_when_requested(self):
        self.start_http()
        self.assertIn("version", self.http("/api/status"))
        with patch("mac_traffic_ledger.diagnostics.probe") as probe:
            self.run_cli("status")
            probe.assert_not_called()
            probe.side_effect = [
                {"state": "recording", "last_success": self.now},
                {"version": "test"},
            ]
            report = self.run_cli("doctor")
            self.assertTrue(report["ok"])
            self.assertTrue(report["mihomo"]["reachable"])
            self.assertTrue(report["coverage_24h"]["partial"])
            probe.side_effect = [{}, {}]
            offline = self.run_cli("doctor")
            self.assertFalse(offline["ok"])
            self.assertEqual(offline["database"], "readable")
            missing = ledger.DATA / "absent"
            with patch.object(ledger, "DATA", missing):
                probe.side_effect = [{"state": "recording"}, {"version": "test"}]
                broken = self.run_cli("doctor")
                self.assertFalse(broken["ok"])
                self.assertEqual(broken["database"], "unavailable")
                self.assertTrue(broken["mihomo"]["reachable"])
                self.assertFalse(missing.exists())
