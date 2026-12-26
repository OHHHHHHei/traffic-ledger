"""Incremental read models. The minute samples remain the source of truth."""

import datetime as dt

from .services import service_for


def hour_start(timestamp):
    return int(
        dt.datetime.fromtimestamp(timestamp)
        .replace(minute=0, second=0, microsecond=0)
        .timestamp()
    )


# Repeated strings live once per combination. An hour records how many connections
# first transferred data there. Queries add IDs that crossed the left boundary.
SCHEMA = """
CREATE TABLE IF NOT EXISTS targets(
    id INTEGER PRIMARY KEY, process TEXT, path TEXT, route TEXT, host TEXT, ip TEXT, node TEXT,
    unknown INTEGER, UNIQUE(process,path,route,host,ip,node,unknown)
);
CREATE TABLE IF NOT EXISTS connection_totals(
    id TEXT PRIMARY KEY, target INTEGER, route TEXT,
    first_bucket INTEGER, last_bucket INTEGER, up INTEGER, down INTEGER
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hour_totals(
    bucket INTEGER, target INTEGER, up INTEGER, down INTEGER, starts INTEGER,
    PRIMARY KEY(bucket,target)
) WITHOUT ROWID;
CREATE VIEW IF NOT EXISTS hourly AS
    SELECT h.*, t.process, t.path, t.route, t.host, t.node, t.unknown
    FROM hour_totals h JOIN targets t ON t.id=h.target;
CREATE TABLE IF NOT EXISTS node_daily(
    day TEXT, node TEXT, up INTEGER, down INTEGER, PRIMARY KEY(day,node)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS service_daily(
    day TEXT, service TEXT, route TEXT, up INTEGER, down INTEGER,
    PRIMARY KEY(day,service,route)
) WITHOUT ROWID;
"""

TARGET_FIELDS = "process, path, route, COALESCE(NULLIF(host,''),ip), ip, node, attribution='unknown'"
ADD_HOUR = """
    INSERT INTO hour_totals VALUES(?,?,?,?,?)
    ON CONFLICT(bucket,target) DO UPDATE SET
    up=up+excluded.up,down=down+excluded.down,starts=starts+excluded.starts
"""


def rebuild_hours(db, start, end):
    offset = hour_start(start) % 3600
    db.execute(
        """
        INSERT INTO hour_totals
        SELECT (s.bucket-?)/3600*3600+?, t.target, SUM(s.up), SUM(s.down),
               SUM(s.bucket=t.first_bucket)
        FROM samples s JOIN connection_totals t ON t.id=s.id
        WHERE s.bucket>=? AND s.bucket<? GROUP BY 1,2
        """,
        (offset, offset, start, end),
    )


def initialize(db):
    db.executescript(SCHEMA)
    db.execute("BEGIN")
    if not db.execute("SELECT 1 FROM meta WHERE key='hourly_since'").fetchone():
        _backfill_hours(db)
    # Only index marked forwarding legs. Older ledgers gain inbound above.
    db.execute(
        "CREATE INDEX IF NOT EXISTS connections_inner ON connections(id) WHERE inbound='Inner'"
    )
    if not db.execute("SELECT 1 FROM meta WHERE key='service_daily_ready'").fetchone():
        # The marker commits with the backfill. Never rebuild from a shorter
        # detail window on subsequent starts.
        db.create_function("service_for", 1, service_for, deterministic=True)
        db.execute("""
            INSERT INTO service_daily
            SELECT date(bucket,'unixepoch','localtime'),service_for(host),route,SUM(up),SUM(down)
            FROM hourly GROUP BY 1,2,3
        """)
        db.execute("INSERT INTO meta VALUES('service_daily_ready','1')")


def _backfill_hours(db):
    if "inbound" not in {r[1] for r in db.execute("PRAGMA table_info(connections)")}:
        db.execute(
            "ALTER TABLE connections ADD COLUMN inbound TEXT NOT NULL DEFAULT ''"
        )
    low, high = db.execute("SELECT MIN(bucket),MAX(bucket) FROM samples").fetchone()
    if low is not None:
        db.execute(
            "INSERT INTO targets(process,path,route,host,ip,node,unknown) "
            f"SELECT DISTINCT {TARGET_FIELDS} FROM connections"
        )
        db.execute("""
            INSERT INTO connection_totals
            SELECT s.id,t.id,c.route,s.first_bucket,s.last_bucket,s.up,s.down
            FROM (
                SELECT id, MIN(bucket) first_bucket, MAX(bucket) last_bucket,
                       SUM(up) up, SUM(down) down FROM samples GROUP BY id
            ) s JOIN connections c ON c.id=s.id
            JOIN targets t ON t.process=c.process AND t.path=c.path
                AND t.route=c.route AND t.host=COALESCE(NULLIF(c.host,''),c.ip)
                AND t.ip=c.ip AND t.node=c.node AND t.unknown=(c.attribution='unknown')
        """)
        rebuild_hours(db, low, high + 60)
        db.execute("""
            INSERT INTO node_daily
            SELECT date(bucket,'unixepoch','localtime'),node,SUM(up),SUM(down)
            FROM hourly WHERE route='PROXY' GROUP BY 1,2
        """)
    db.execute("INSERT INTO meta VALUES('hourly_since',?)", (str(low or 0),))


def target_for(db, ident):
    values = db.execute(
        f"SELECT {TARGET_FIELDS} FROM connections WHERE id=?", (ident,)
    ).fetchone()
    db.execute(
        "INSERT OR IGNORE INTO targets(process,path,route,host,ip,node,unknown) VALUES(?,?,?,?,?,?,?)",
        tuple(values),
    )
    return db.execute(
        """SELECT id FROM targets WHERE process=? AND path=? AND route=?
           AND host=? AND ip=? AND node=? AND unknown=?""",
        tuple(values),
    ).fetchone()[0]


def reassign(db, ident):
    """A late socket match moves prior detail, including closed hours, to the known app."""
    row = db.execute(
        "SELECT target,first_bucket FROM connection_totals WHERE id=?", (ident,)
    ).fetchone()
    if row is None:
        return
    old_target, first = row
    new_target = target_for(db, ident)
    db.execute("UPDATE connection_totals SET target=? WHERE id=?", (new_target, ident))
    hours = {}
    for bucket, up, down in db.execute(
        "SELECT bucket,up,down FROM samples WHERE id=?", (ident,)
    ):
        hour = hour_start(bucket)
        sent, received, starts = hours.get(hour, (0, 0, 0))
        hours[hour] = sent + up, received + down, starts + int(bucket == first)
    for hour, (up, down, starts) in hours.items():
        db.execute(ADD_HOUR, (hour, old_target, -up, -down, -starts))
        db.execute(ADD_HOUR, (hour, new_target, up, down, starts))
        db.execute(
            "DELETE FROM hour_totals WHERE bucket=? AND target=? AND up=0 AND down=0",
            (hour, old_target),
        )


class Rollups:
    """Coalesce deltas across a writer transaction before updating the read models."""

    def __init__(self):
        self.pending = {}

    def add(self, samples):
        if not samples:
            return
        hour = hour_start(samples[0][0])
        for minute, ident, up, down in samples:
            key = hour, ident
            first, _, sent, received = self.pending.get(key, (minute, minute, 0, 0))
            self.pending[key] = (first, minute, sent + up, received + down)

    def write(self, db):
        if not self.pending:
            return
        hours = {}
        nodes = {}
        services = {}
        for (hour, ident), (first, last, up, down) in self.pending.items():
            row = db.execute(
                """SELECT c.target,c.route,t.node,t.host FROM connection_totals c
                   JOIN targets t ON t.id=c.target WHERE c.id=?""",
                (ident,),
            ).fetchone()
            if row is None:
                target = target_for(db, ident)
                route, node, host = db.execute(
                    "SELECT route,node,host FROM targets WHERE id=?", (target,)
                ).fetchone()
                db.execute(
                    "INSERT INTO connection_totals VALUES(?,?,?,?,?,?,?)",
                    (ident, target, route, first, last, up, down),
                )
            else:
                target, route, node, host = row
                db.execute(
                    "UPDATE connection_totals SET up=up+?,down=down+?,last_bucket=? WHERE id=?",
                    (up, down, last, ident),
                )
            key = hour, target
            sent, received, starts = hours.get(key, (0, 0, 0))
            hours[key] = sent + up, received + down, starts + int(row is None)
            key = hour, service_for(host), route
            sent, received = services.get(key, (0, 0))
            services[key] = sent + up, received + down
            if route == "PROXY":
                sent, received = nodes.get((hour, node), (0, 0))
                nodes[hour, node] = sent + up, received + down
        db.executemany(ADD_HOUR, ((*key, *values) for key, values in hours.items()))
        db.executemany(
            """INSERT INTO service_daily VALUES(?,?,?,?,?)
               ON CONFLICT(day,service,route) DO UPDATE SET up=up+excluded.up,down=down+excluded.down""",
            (
                (dt.date.fromtimestamp(hour).isoformat(), service, route, up, down)
                for (hour, service, route), (up, down) in services.items()
            ),
        )
        db.executemany(
            """INSERT INTO node_daily VALUES(?,?,?,?)
               ON CONFLICT(day,node) DO UPDATE SET up=up+excluded.up,down=down+excluded.down""",
            (
                (dt.date.fromtimestamp(hour).isoformat(), node, up, down)
                for (hour, node), (up, down) in nodes.items()
            ),
        )
        self.pending.clear()


def prune(db, cutoff):
    """Keep the partial hour at the 30-day boundary consistent with retained samples."""
    hour = hour_start(cutoff)
    db.execute("DELETE FROM hour_totals WHERE bucket<=?", (hour,))
    rebuild_hours(db, cutoff, hour + 3600)
    db.execute("DELETE FROM connection_totals WHERE last_bucket<?", (cutoff,))
    db.execute("DELETE FROM targets WHERE id NOT IN (SELECT target FROM hour_totals)")
    # A cycle anchored to the 31st may still need the first day's node breakdown.
    db.execute(
        "DELETE FROM node_daily WHERE day<?",
        (dt.date.fromtimestamp(cutoff).isoformat(),),
    )
