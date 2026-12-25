"""Short local probes performed only when an agent asks for 'doctor'."""

import http.client
import json

from . import ledger


def probe(connection, path):
    try:
        connection.request("GET", path)
        reply = connection.getresponse()
        if reply.status == 200:
            response = json.loads(reply.read())
            if isinstance(response, dict):
                return response
    except (OSError, http.client.HTTPException, ValueError):
        pass
    finally:
        connection.close()
    return {}


def live_status():
    status = probe(
        http.client.HTTPConnection("127.0.0.1", ledger.PORT, timeout=2), "/api/status"
    )
    mihomo = probe(ledger.UnixHTTP("localhost", timeout=2), "/version")
    return {
        "collector": {
            key: status[key]
            for key in (
                "state",
                "version",
                "last_success",
                "last_cycle_ms",
                "active",
                "owner_scans",
                "owner_scan_ms",
                "polls",
            )
            if key in status
        }
        or {"state": "unavailable"},
        "mihomo": {"reachable": bool(mihomo), "version": mihomo.get("version")},
    }
