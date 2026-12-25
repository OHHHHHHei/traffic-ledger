"""Local macOS/Mihomo traffic ledger. Python standard library only."""

import csv
import http.client
import io
import json
import os
import signal
import socket
import sqlite3
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import database, queries
from .attribution import identify, socket_owners
from .collector import Collector as BaseCollector
from .collector import delta

# Keep the original module entry points available to scripts importing ledger.
__all__ = [
    "Collector",
    "Handler",
    "connect",
    "delta",
    "identify",
    "init",
    "main",
    "query",
    "snapshot",
    "socket_owners",
    "sqlite3",
]

ROOT = Path(__file__).resolve().parent
DATA = Path(
    os.environ.get(
        "LEDGER_DATA",
        str(Path.home() / "Library/Application Support/LocalTrafficLedger"),
    )
)
PORT = int(os.environ.get("LEDGER_PORT", "8766"))
SOCK = os.environ.get("MIHOMO_SOCKET")
STOP = threading.Event()
STATUS = {
    "state": "starting",
    "last_success": None,
    "error": None,
    "interval": 1,
    "retention_days": 30,
}
LOCK = threading.RLock()


def connect():
    return database.connect(DATA)


def init():
    database.initialize(DATA)


class Collector(BaseCollector):
    def __init__(self, flush_interval=0):
        super().__init__(sys.modules[__name__], flush_interval)


def query(q):
    with connect() as db:
        db.execute("BEGIN")
        data = queries.query(db, q, DATA)
        with LOCK:
            data["status"] = dict(STATUS)
        return data


def socket_paths():
    if SOCK:
        return [SOCK]
    return list(
        dict.fromkeys(
            [
                f"/var/run/clash-verge-service/users/{os.getuid()}/verge-mihomo.sock",
                "/tmp/verge/verge-mihomo.sock",
                str(Path(tempfile.gettempdir()) / "verge-mihomo.sock"),
            ]
        )
    )


class UnixHTTP(http.client.HTTPConnection):
    def connect(self):
        paths = socket_paths()
        for path in paths:
            candidate = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            candidate.settimeout(4)
            try:
                candidate.connect(path)
            except OSError:
                candidate.close()
            else:
                self.sock = candidate
                return
        raise ConnectionError(
            "无法连接 Clash/Mihomo，请确认 Clash 内核正在运行。尝试的通信路径："
            + ", ".join(paths)
        )


def snapshot():
    c = UnixHTTP("localhost", timeout=4)
    try:
        c.request("GET", "/connections")
        r = c.getresponse()
        if r.status != 200:
            raise RuntimeError("Mihomo HTTP " + str(r.status))
        return json.loads(r.read())
    finally:
        c.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        p = urlparse(self.path)
        try:
            if p.path == "/":
                data = (ROOT / "index.html").read_bytes()
                ctype = "text/html; charset=utf-8"
            elif p.path in ("/style.css", "/app.js", "/insights.js"):
                data = (ROOT / p.path[1:]).read_bytes()
                ctype = (
                    "text/css; charset=utf-8"
                    if p.path.endswith(".css")
                    else "text/javascript; charset=utf-8"
                )
            elif p.path == "/api/data":
                data = json.dumps(query(parse_qs(p.query)), ensure_ascii=False).encode()
                ctype = "application/json; charset=utf-8"
            elif p.path == "/api/export":
                q = parse_qs(p.query)
                if q.get("view", [""])[0] != "daily":
                    q["view"] = ["connections"]
                result = query(q)
                rows = result.get("rows", result.get("connections", []))
                out = io.StringIO()
                w = csv.DictWriter(out, fieldnames=list(rows[0]) if rows else ["id"])
                w.writeheader()
                for row in rows:
                    w.writerow(
                        {
                            k: (
                                "'" + v
                                if isinstance(v, str)
                                and v.startswith(("=", "+", "-", "@"))
                                else v
                            )
                            for k, v in row.items()
                        }
                    )
                data = ("\ufeff" + out.getvalue()).encode()
                ctype = "text/csv; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if p.path == "/api/export":
                self.send_header(
                    "Content-Disposition", 'attachment; filename="traffic-ledger.csv"'
                )
            self.end_headers()
            self.wfile.write(data)
        except (ValueError, TypeError, OverflowError):
            self.send_error(400)
        except BrokenPipeError:
            pass


def main():
    init()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)

    def shutdown(*_):
        STOP.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    collector = Collector(flush_interval=10)
    t = threading.Thread(target=collector.run, daemon=True)
    t.start()
    print("Traffic Ledger http://127.0.0.1:" + str(PORT), flush=True)
    server.serve_forever()
    STOP.set()
    t.join(20)
    server.server_close()


if __name__ == "__main__":
    main()
