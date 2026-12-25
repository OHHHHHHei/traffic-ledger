"""Snapshot deltas and buffered, transactional collection."""

import datetime as dt
import json
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass

from . import aggregation
from .attribution import identify


def delta(current, previous):
    return current - previous if current >= previous else max(0, current)


def route_for(connection):
    if connection["metadata"].get("type") == "Inner":
        return "INTERNAL"
    chains = connection.get("chains", [])
    if "DIRECT" in chains:
        return "DIRECT"
    if any(node.startswith("REJECT") for node in chains):
        return "REJECT"
    return "PROXY"


@dataclass(frozen=True, slots=True)
class Observation:
    up: int
    down: int
    owner: tuple
    route: str
    touched: float


def insert_connection(db, ident, connection, observation):
    m = connection["metadata"]
    chains = connection.get("chains", [])
    db.execute(
        """
        INSERT INTO connections (
            id, started, first_seen, last_seen, process, path, pid, attribution,
            host, ip, source, sport, dport, network, route, node, chain, rule,
            raw_up, raw_down, active, inbound
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)
        """,
        (
            ident,
            connection.get("start", ""),
            observation.touched,
            observation.touched,
            *observation.owner,
            m.get("host") or m.get("sniffHost") or "",
            m.get("destinationIP") or m.get("remoteDestination") or "",
            m.get("sourceIP", ""),
            str(m.get("sourcePort", "")),
            str(m.get("destinationPort", "")),
            m.get("network", ""),
            observation.route,
            chains[0] if chains else "",
            json.dumps(chains, ensure_ascii=False),
            connection.get("rule", "") + ": " + connection.get("rulePayload", ""),
            observation.up,
            observation.down,
            m.get("type") or "",
        ),
    )


class Collector:
    def __init__(self, runtime, flush_interval=0):
        self.runtime = runtime
        self.flush_interval = flush_interval
        self.db = None
        self.last_commit = 0
        self.committed_changes = 0
        self.merged_changes = 0
        self.known = {}
        self.total = None
        self.last = None
        self.last_cleanup = 0
        self.checkpoint = (self.known, self.total, self.last, self.last_cleanup)
        self.owner_scan = 0
        self.last_unresolved_change = 0
        self.rollups = aggregation.Rollups()

    def flush(self, now=None):
        if self.db is not None:
            # A flush on disconnect runs outside ingest's transaction handler.
            with self.database() as db:
                self.rollups.write(db)
                db.commit()
            self.last_commit = time.time() if now is None else now
            self.committed_changes = self.db.total_changes
            self.merged_changes = 0
            # Each poll builds a fresh mapping of immutable observations.
            self.checkpoint = (self.known, self.total, self.last, self.last_cleanup)
            with self.runtime.LOCK:
                self.runtime.STATUS["last_committed"] = self.last_commit

    def close(self):
        if self.db is not None:
            try:
                self.flush()
            finally:
                self.db.close()
                self.db = None

    @contextmanager
    def database(self):
        if self.db is None:
            self.db = sqlite3.connect(self.runtime.DATA / "ledger.sqlite3", timeout=15)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA cache_size=-2048")
        try:
            yield self.db
        except Exception:
            self.db.rollback()
            self.rollups.pending.clear()
            self.known, self.total, self.last, self.last_cleanup = self.checkpoint
            self.committed_changes = self.db.total_changes
            self.merged_changes = 0
            raise

    def _observe(self, db, ident, connection, owners, now):
        m = connection["metadata"]
        up = connection["upload"]
        down = connection["download"]
        old = self.known.get(ident)
        if old is None:
            # A missing connection may reappear. Read the last counters and
            # attribution together, keeping a restart's first snapshot as baseline.
            saved = db.execute(
                """SELECT raw_up, raw_down, process, path, pid, attribution, route
                   FROM connections WHERE id=?""",
                (ident,),
            ).fetchone()
            if saved:
                old = Observation(saved[0], saved[1], saved[2:6], saved[6], 0)

        if old is None:
            current = Observation(
                up, down, identify(m, owners), route_for(connection), now
            )
            insert_connection(db, ident, connection, current)
            return current, up, down

        owner = old.owner
        if owner[3] == "unknown" and (
            owners or m.get("process") or m.get("processPath")
        ):
            owner = identify(m, owners)
        du = delta(up, old.up)
        dd = delta(down, old.down)
        if owner != old.owner:
            self.rollups.write(db)
            db.execute(
                """UPDATE connections SET process=?, path=?, pid=?, attribution=?
                   WHERE id=?""",
                (*owner, ident),
            )
            aggregation.reassign(db, ident)
        elif not du and not dd and old.touched and now - old.touched < 15:
            return old, 0, 0

        db.execute(
            """UPDATE connections SET last_seen=?, raw_up=?, raw_down=?, active=1
               WHERE id=?""",
            (now, up, down, ident),
        )
        if not old.touched and m.get("type"):
            db.execute(
                "UPDATE connections SET inbound=? WHERE id=? AND inbound=''",
                (m["type"], ident),
            )
        return Observation(up, down, owner, old.route, now), du, dd

    def ingest(self, d, owners, now):
        bucket = int(now) // 60 * 60
        day = dt.datetime.fromtimestamp(now).date().isoformat()
        seenup = seendown = 0
        current = {}
        samples = []
        daily = {}
        with self.database() as db:
            for connection in d.get("connections", []):
                ident = connection["id"]
                if connection["metadata"].get("type") == "Inner":
                    # Legacy rows share the raw Mihomo ID with pre-upgrade proxy
                    # traffic. Keep those bytes and their routing history intact.
                    ident = "internal:" + ident
                observation, du, dd = self._observe(db, ident, connection, owners, now)
                if observation.owner[3] == "unknown" and (
                    du or dd or ident not in self.known
                ):
                    self.last_unresolved_change = now
                current[ident] = observation
                if self.total is None or not (du or dd):
                    continue
                seenup += du
                seendown += dd
                samples.append((bucket, ident, du, dd))
                key = (*observation.owner[:2], observation.route)
                up, down = daily.get(key, (0, 0))
                daily[key] = up + du, down + dd

            db.executemany(
                "UPDATE connections SET active=0 WHERE id=?",
                ((ident,) for ident in self.known.keys() - current.keys()),
            )
            db.executemany(
                """INSERT INTO samples VALUES(?,?,?,?)
                   ON CONFLICT(bucket,id) DO UPDATE SET
                   up=up+excluded.up, down=down+excluded.down""",
                samples,
            )
            db.executemany(
                """INSERT INTO daily VALUES(?,?,?,?,?,?)
                   ON CONFLICT(day,process,path,route) DO UPDATE SET
                   up=up+excluded.up, down=down+excluded.down""",
                ((day, *key, *traffic) for key, traffic in daily.items()),
            )
            self.rollups.add(samples)
            # Keep the original commit threshold when many connections share a process.
            self.merged_changes += len(samples) - len(daily)
            cu = cd = 0
            if self.total is not None:
                cu = delta(d["uploadTotal"], self.total[0])
                cd = delta(d["downloadTotal"], self.total[1])
            gap = int(self.last is not None and now - self.last > 5)
            db.execute(
                """
                INSERT INTO health(bucket,core_up,core_down,missed_up,missed_down,gaps)
                VALUES(?,?,?,?,?,?) ON CONFLICT(bucket) DO UPDATE SET
                    core_up=core_up+excluded.core_up,
                    core_down=core_down+excluded.core_down,
                    missed_up=missed_up+excluded.missed_up,
                    missed_down=missed_down+excluded.missed_down,
                    gaps=gaps+excluded.gaps
                """,
                (bucket, cu, cd, max(0, cu - seenup), max(0, cd - seendown), gap),
            )
            if now - self.last_cleanup > 3600:
                cutoff = int(now - 30 * 86400) // 60 * 60
                self.rollups.write(db)
                db.execute("DELETE FROM samples WHERE bucket<?", (cutoff,))
                aggregation.prune(db, cutoff)
                db.execute("DELETE FROM health WHERE bucket<?", (cutoff,))
                db.execute(
                    "DELETE FROM connections WHERE last_seen<? AND active=0", (cutoff,)
                )
                self.last_cleanup = now
            self.known = current
            self.total = (d["uploadTotal"], d["downloadTotal"])
            self.last = now
            if (
                self.flush_interval == 0
                or now - self.last_commit >= self.flush_interval
                or db.total_changes - self.committed_changes + self.merged_changes
                >= 5000
            ):
                self.flush(now)
            with self.runtime.LOCK:
                self.runtime.STATUS.update(
                    state="recording",
                    last_success=now,
                    error=None,
                    active=len(current),
                    poll_seconds=1,
                )

    def needs_owners(self, connections, now):
        retry = now - self.owner_scan >= 10
        for connection in connections:
            m = connection["metadata"]
            if m.get("type") == "Inner" or m.get("process") or m.get("processPath"):
                continue
            known = self.known.get(connection["id"])
            if known:
                if known.owner[3] != "unknown" or not retry:
                    continue
                # Retry once after a new unresolved connection or transfer.
                # A silent socket alone need not wake lsof every ten seconds.
                if (
                    self.last_unresolved_change < self.owner_scan
                    and connection["upload"] == known.up
                    and connection["download"] == known.down
                ):
                    continue
            if (
                m.get("sourceIP")
                and m.get("sourcePort")
                and (m.get("inboundIP") or m.get("destinationIP"))
            ):
                return True
        return False

    def run(self):
        failures = 0
        polls = scans = 0
        scan_seconds = 0.0
        runtime = self.runtime
        while not runtime.STOP.is_set():
            began = time.monotonic()
            try:
                d = runtime.snapshot()
                now = time.time()
                needs_owner = self.needs_owners(d.get("connections", []), now)
                owners = {}
                if needs_owner:
                    self.owner_scan = now
                    scans += 1
                    scan_started = time.monotonic()
                    try:
                        owners = runtime.socket_owners()
                    except (OSError, subprocess.TimeoutExpired):
                        # The snapshot still contains valid byte counters.
                        pass
                    scan_seconds += time.monotonic() - scan_started
                    if not owners:
                        self.last_unresolved_change = now
                self.ingest(d, owners, now)
                failures = 0
                polls += 1
                with runtime.LOCK:
                    runtime.STATUS.update(
                        last_cycle_ms=round((time.monotonic() - began) * 1000, 2),
                        owner_scan=needs_owner,
                        polls=polls,
                        owner_scans=scans,
                        owner_scan_ms=round(scan_seconds * 1000, 2),
                    )
            except Exception as e:  # noqa: BLE001 - report a failed poll and resume collection
                failures += 1
                if self.db is not None and self.db.in_transaction:
                    try:
                        self.flush()
                    except sqlite3.Error:
                        pass
                with runtime.LOCK:
                    runtime.STATUS.update(state="disconnected", error=str(e))
            runtime.STOP.wait(
                max(
                    0.05,
                    (min(30, 2 ** min(failures, 5)) if failures else 1)
                    - (time.monotonic() - began),
                )
            )
        self.close()
