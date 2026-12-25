"""SQLite schema and connection lifetime for the local ledger."""

import sqlite3
import time
from contextlib import contextmanager

from . import aggregation

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS connections(
    id TEXT PRIMARY KEY, started TEXT, first_seen REAL, last_seen REAL,
    process TEXT, path TEXT, pid INTEGER, attribution TEXT, host TEXT, ip TEXT,
    source TEXT, sport TEXT, dport TEXT, network TEXT, route TEXT, node TEXT,
    chain TEXT, rule TEXT, raw_up INTEGER, raw_down INTEGER, active INTEGER,
    inbound TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS samples(
    bucket INTEGER, id TEXT, up INTEGER, down INTEGER, PRIMARY KEY(bucket,id)
);
CREATE INDEX IF NOT EXISTS samples_id ON samples(id);
CREATE TABLE IF NOT EXISTS daily(
    day TEXT, process TEXT, path TEXT, route TEXT, up INTEGER, down INTEGER,
    PRIMARY KEY(day,process,path,route)
);
CREATE TABLE IF NOT EXISTS health(
    bucket INTEGER PRIMARY KEY, core_up INTEGER, core_down INTEGER,
    seen_up INTEGER, seen_down INTEGER, missed_up INTEGER, missed_down INTEGER, gaps INTEGER
);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


@contextmanager
def connect(directory, *, readonly=False):
    path = directory / "ledger.sqlite3"
    if readonly:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    else:
        db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def initialize(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with connect(directory) as db:
        db.executescript(SCHEMA)
        aggregation.initialize(db)
        db.execute(
            "INSERT OR IGNORE INTO meta VALUES('created',?)", (str(time.time()),)
        )
        db.execute("UPDATE connections SET active=0 WHERE active=1")
