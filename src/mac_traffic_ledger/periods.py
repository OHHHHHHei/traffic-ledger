"""Coverage of recent minutes and comparisons of local calendar dates."""

import datetime as dt
import math
import time

from .insights import DAY, _midnight


def coverage(db, start, end, now=None):
    """Count sampled minutes, including zero traffic, across a half-open range."""
    now = time.time() if now is None else now
    first = math.floor(start / 60) * 60
    stop = min(math.ceil(end / 60) * 60, math.floor(now / 60) * 60 + 60)
    cursor = first
    longest = recorded = 0
    for (bucket,) in db.execute(
        "SELECT bucket FROM health WHERE bucket>=? AND bucket<? ORDER BY bucket",
        (first, stop),
    ):
        longest = max(longest, bucket - cursor)
        cursor = bucket + 60
        recorded += 1

    # A writer can hold 10 seconds of samples. Count a visible live minute,
    # but wait for a complete, committed minute before reporting a trailing gap.
    committed = math.floor((now - 10) / 60) * 60
    stop = max(cursor, min(stop, committed))
    expected = (stop - first) // 60
    return {
        "partial": not recorded or recorded < expected,
        "missing_minutes": expected - recorded,
        "longest_gap_minutes": max(longest, stop - cursor) // 60,
        "recorded_minutes": recorded,
        "expected_minutes": expected,
    }


def first_service_date(db):
    """An older ledger may be opened read-only before its collector upgrades."""
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='service_daily'"
    ).fetchone():
        return None
    return db.execute("SELECT MIN(day) FROM service_daily").fetchone()[0]


def _dates(start, end):
    if start >= end:
        raise ValueError("Invalid date range")
    return dt.date.fromtimestamp(start), dt.date.fromtimestamp(end - 1) + DAY


def _history(db):
    first = first_service_date(db)
    created = db.execute("SELECT value FROM meta WHERE key='created'").fetchone()
    created = float(created[0]) if created else 0
    partial = False
    if first:
        # Pruning may have removed just the morning of the oldest retained
        # date. Compare bytes: a later first transfer alone does not imply loss.
        incomplete = db.execute(
            """SELECT (SELECT SUM(up+down) FROM daily WHERE day=?)
                    > (SELECT SUM(up+down) FROM service_daily WHERE day=?)""",
            (first, first),
        ).fetchone()[0]
        day = dt.date.fromisoformat(first)
        partial = bool(incomplete or _midnight(day) < created < _midnight(day + DAY))
    return first, partial, created


def _recorded(db, table, first, after):
    dates = (first.isoformat(), after.isoformat())
    days = 0
    if table:
        days = db.execute(
            f"SELECT COUNT(DISTINCT day) FROM {table} WHERE day>=? AND day<?", dates
        ).fetchone()[0]
    if days < (after - first).days:
        # Idle dates have no traffic rows. Only count them while there is
        # still evidence of sampling, never as substitutes for expired detail.
        days += db.execute(
            """SELECT COUNT(*) FROM (
                   SELECT date(bucket,'unixepoch','localtime') FROM health
                   WHERE bucket>=? AND bucket<?
                   EXCEPT SELECT day FROM daily WHERE day>=? AND day<?
               )""",
            (_midnight(first), _midnight(after), *dates),
        ).fetchone()[0]
    return days


def _totals(db, table, label, first, after, route):
    return {
        name: (up, down)
        for name, up, down in db.execute(
            f"""SELECT {label},SUM(up),SUM(down) FROM {table}
                WHERE day>=? AND day<? AND (?='ALL' OR route=?) GROUP BY {label}""",
            (first.isoformat(), after.isoformat(), route, route),
        )
    }


def _period(db, first, after, route, now, history, *, by_service=False):
    first_service, first_partial, created = history
    start, end = _midnight(first), _midnight(after)
    ongoing = start <= now < end
    if ongoing:
        end = int(now) // 60 * 60 + 60
    expected = (after - first).days
    table, key = ("daily", "process")
    if by_service:
        table, key = ("service_daily" if first_service else None), "service"
    recorded = _recorded(db, table, first, after)
    totals = _totals(db, table, key, first, after, route) if table else {}
    partial = recorded < expected or start < created < end
    if (
        by_service
        and first_partial
        and first.isoformat() <= first_service < after.isoformat()
    ):
        partial = True
    period = {
        "days_recorded": recorded,
        "days_expected": expected,
        "partial": partial,
        "ongoing": ongoing,
    }
    if not by_service:
        period.update(
            start=start,
            end=end,
            up=sum(v[0] for v in totals.values()),
            down=sum(v[1] for v in totals.values()),
        )
    return period, totals


def service_days(db, start, end, route, limit=100):
    """Rank the retained service slice, even when the requested dates precede it."""
    history = _history(db)
    period, totals = _period(
        db, *_dates(start, end), route, time.time(), history, by_service=True
    )
    ranked = sorted(totals.items(), key=lambda item: (-sum(item[1]), item[0]))
    return {
        **period,
        "first_service_date": history[0],
        "first_day_partial": history[1],
        "services": [
            {"service": name, "up": up, "down": down}
            for name, (up, down) in ranked[:limit]
        ],
    }


def _changes(label, current, previous, limit):
    rows = []
    for name in current.keys() | previous.keys():
        new = sum(current.get(name, ()))
        old = sum(previous.get(name, ()))
        rows.append({label: name, "current": new, "previous": old, "delta": new - old})
    return sorted(rows, key=lambda row: (-abs(row["delta"]), row[label]))[:limit]


def compare(db, start, end, route, limit=10):
    """Compare N local dates with the preceding N dates, across DST changes."""
    first, after = _dates(start, end)
    before = first - (after - first)
    history = _history(db)
    now = time.time()

    def read(left, right):
        args = db, left, right, route, now, history
        period, processes = _period(*args)
        service_period, services = _period(*args, by_service=True)
        period["services_partial"] = service_period["partial"]
        return period, processes, services

    current, processes, services = read(first, after)
    previous, old_processes, old_services = read(before, first)
    services_partial = current["services_partial"] or previous["services_partial"]
    return {
        "current": current,
        "previous": previous,
        "processes": _changes("process", processes, old_processes, limit)
        if current["days_recorded"] and previous["days_recorded"]
        else [],
        "services": []
        if services_partial
        else _changes("service", services, old_services, limit),
        "services_partial": services_partial,
        "first_service_date": history[0],
    }
