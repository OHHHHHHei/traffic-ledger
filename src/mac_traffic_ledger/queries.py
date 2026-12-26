"""Read-only dashboard queries over a single SQLite snapshot."""

import datetime as dt
import json
import math
import threading
import time
from collections import OrderedDict

from . import audit, periods, plans
from .aggregation import hour_start
from .attribution import process_role
from .insights import analyze
from .services import DOMAINS, SERVICE_NAMES, service_for  # noqa: F401 - re-exported

PAGE_SIZE = 50
RANKING_PAGES = 5
RANKING_TTL = 120
RANKINGS = OrderedDict()
RANKING_LOCK = threading.Lock()


def target_filter(options):
    terms = []
    args = {}
    route = options.get("route", "PROXY")
    if route != "ALL":
        terms.append("route=:route")
        args["route"] = route
    if options.get("search"):
        terms.append("(process LIKE :q OR path LIKE :q OR host LIKE :q OR ip LIKE :q)")
        args["q"] = "%" + options["search"][:200] + "%"
    if options.get("process"):
        process = json.loads(options["process"])
        if (
            not isinstance(process, list)
            or len(process) != 2
            or not all(isinstance(value, str) for value in process)
        ):
            raise ValueError("Invalid process filter")
        terms.append("process=:name AND path=:path")
        args["name"], args["path"] = process
    elif options.get("process_name"):
        terms.append("process=:name COLLATE NOCASE")
        args["name"] = options["process_name"]
        if "path" in options:
            terms.append("path=:path")
            args["path"] = options["path"]
    if options.get("host"):
        terms.append("host=:host")
        args["host"] = options["host"]
    if options.get("service"):
        terms.append("service_for(host)=:service")
        args["service"] = options["service"]
    return " AND ".join(terms) or "1", args


def daily_rows(db, start, end, options):
    terms = ["day BETWEEN ? AND ?"]
    args = [dt.date.fromtimestamp(t).isoformat() for t in (start, end - 1)]
    route = options.get("route", "PROXY")
    if route != "ALL":
        terms.append("route=?")
        args.append(route)
    if options.get("search"):
        terms.append("(process LIKE ? OR path LIKE ?)")
        args.extend(["%" + options["search"][:200] + "%"] * 2)
    if options.get("process_name"):
        terms.append("process=? COLLATE NOCASE")
        args.append(options["process_name"])
    return [
        dict(r)
        for r in db.execute(
            "SELECT * FROM daily WHERE "
            + " AND ".join(terms)
            + " ORDER BY day DESC,up+down DESC",
            args,
        )
    ]


def connection_filter(where):
    if where in ("1", "route=:route"):
        return where
    return f"target IN (SELECT id FROM targets WHERE {where})"


def connection_source(where, args):
    # A lifetime total is valid only for IDs wholly inside the selection.
    # For the few IDs crossing either boundary, sum just the selected minutes.
    where = connection_filter(where)
    if args["end"] - args["start"] < 86400:
        source = f"""
            SELECT s.id,SUM(s.up) up,SUM(s.down) down FROM samples s
            JOIN connection_totals t ON t.id=s.id
            WHERE s.bucket>=:start AND s.bucket<:end AND {where} GROUP BY s.id
        """
    else:
        source = f"""
            SELECT id,up,down FROM connection_totals
            WHERE first_bucket>=:start AND last_bucket<:end AND {where}
            UNION ALL
            SELECT t.id,SUM(s.up),SUM(s.down)
            FROM connection_totals t CROSS JOIN samples s ON s.id=t.id
            WHERE first_bucket<:end AND last_bucket>=:start
              AND (first_bucket<:start OR last_bucket>=:end)
              AND s.bucket>=:start AND s.bucket<:end AND {where}
            GROUP BY t.id
        """
    return source


def _rank(db, where, args, block, page_size):
    block_size = RANKING_PAGES * page_size
    params = dict(args, limit=block_size, offset=block * block_size)
    source = connection_source(where, args)
    # Let SQLite keep only the largest rows during sorting. Materializing a month
    # of IDs here would create a temporary result with hundreds of thousands of rows.
    count = db.execute(f"SELECT COUNT(*) FROM ({source})", params).fetchone()[0]
    ranked = db.execute(
        f"SELECT * FROM ({source}) ORDER BY up+down DESC,id LIMIT :limit OFFSET :offset",
        params,
    ).fetchall()
    return count, ranked


def connection_page(db, where, args, options, directory, page_size=PAGE_SIZE):
    page = max(0, int(options.get("page", 0)))
    block = page // RANKING_PAGES
    key = directory, where, tuple(args.items()), block, page_size
    with RANKING_LOCK:
        entry = RANKINGS.get(key) if options.get("reuse_ranking") == "1" else None
        if entry and time.monotonic() - entry[0] < RANKING_TTL:
            RANKINGS.move_to_end(key)
        else:
            entry = None
    if entry is None:
        ranked_at = time.time()
        count, ranked = _rank(db, where, args, block, page_size)
        entry = time.monotonic(), ranked_at, count, ranked
        with RANKING_LOCK:
            RANKINGS[key] = entry
            RANKINGS.move_to_end(key)
            while len(RANKINGS) > 8:
                RANKINGS.popitem(last=False)
    _, ranked_at, count, ranked = entry
    offset = page % RANKING_PAGES * page_size
    picked = ranked[offset : offset + page_size]
    records = []
    if picked:
        placeholders = ",".join("?" for _ in picked)
        details = {
            r["id"]: dict(r)
            for r in db.execute(
                f"SELECT * FROM connections WHERE id IN ({placeholders})",
                [r["id"] for r in picked],
            )
        }
        for ident, up, down in picked:
            row = details.get(ident)
            if row:
                row.update(
                    up=up,
                    down=down,
                    role=process_role(row["process"]),
                    service=service_for(row["host"] or row["ip"]),
                )
                records.append(row)
    return {
        "connections": records,
        "count": count,
        "page": page,
        "page_size": page_size,
        "ranked_at": ranked_at,
    }


def _minute_overview(db, where, args):
    # One indexed pass over a short range feeds all three displays. Count
    # distinct IDs here to avoid scanning a whole month for boundary crossings.
    selected = connection_filter(where)
    rows = db.execute(
        f"""
        WITH minutes AS MATERIALIZED (
            SELECT s.bucket,s.id,t.target,s.up,s.down,
                   ({selected}) included,t.route='INTERNAL' internal
            FROM samples s JOIN connection_totals t ON t.id=s.id
            WHERE s.bucket>=:start AND s.bucket<:end
        ), totals AS (
            SELECT target, SUM(up) up, SUM(down) down, COUNT(DISTINCT id) n
            FROM minutes WHERE included GROUP BY target
        )
        SELECT 'total',process,path,route,host,node,unknown,up,down,n
        FROM totals JOIN targets ON targets.id=totals.target
        UNION ALL
        SELECT 'trend',NULL,NULL,NULL,NULL,NULL,NULL,SUM(up),SUM(down),
               (bucket-:origin)/:step*:step+:origin
        FROM minutes WHERE included GROUP BY 10
        UNION ALL
        SELECT 'internal',NULL,NULL,NULL,NULL,NULL,NULL,COALESCE(SUM(up+down),0),0,0
        FROM minutes WHERE internal
        """,
        args,
    )
    totals, trend = [], []
    for row in rows:
        if row[0] == "total":
            totals.append(row[1:])
        elif row[0] == "trend":
            trend.append({"bucket": row[9], "up": row[7], "down": row[8]})
        else:
            internal = row[7]
    return _rankings(totals), sorted(trend, key=lambda row: row["bucket"]), internal


def _traffic_source(db, args):
    """Use complete hours and read only the cut-off minutes from raw samples."""
    start, end = args["start"], args["end"]
    first = hour_start(start + 3599)
    last = hour_start(end)
    if end > db.execute("SELECT MAX(bucket) FROM samples").fetchone()[0]:
        last = hour_start(end + 3599)
    args.update(first=first, last=last)
    parts = [
        "SELECT bucket,target,up,down,starts FROM hour_totals WHERE bucket>=:first AND bucket<:last"
    ]
    minutes = """
        SELECT s.bucket, t.target, s.up, s.down, s.bucket=t.first_bucket AS starts
        FROM samples s JOIN connection_totals t ON t.id=s.id
    """
    if start < first:
        parts.append(minutes + " WHERE s.bucket>=:start AND s.bucket<:first")
    if last < end:
        parts.append(minutes + " WHERE s.bucket>=:last AND s.bucket<:end")
    return " UNION ALL ".join(parts)


def _hourly_overview(db, where, args):
    source = _traffic_source(db, args)
    # Connections that began before the chosen dates are absent from starts.
    # Count only those with at least one sample in the selection.
    rows = db.execute(
        f"""
        WITH traffic AS ({source}), totals AS (
            SELECT target, SUM(up) up, SUM(down) down, SUM(starts) n
            FROM traffic GROUP BY target
        ), carry AS (
            SELECT target, COUNT(*) n FROM connection_totals t
            WHERE first_bucket<:start AND last_bucket>=:start
              AND EXISTS (SELECT 1 FROM samples s WHERE s.id=t.id
                          AND s.bucket>=:start AND s.bucket<:end)
            GROUP BY target
        )
        SELECT process,path,route,host,node,unknown,up,down,totals.n+COALESCE(carry.n,0)
        FROM totals JOIN targets ON targets.id=totals.target
        LEFT JOIN carry ON carry.target=totals.target WHERE {where}
        """,
        args,
    )
    result = _rankings(rows)
    trend = [
        dict(row)
        for row in db.execute(
            f"""
        WITH traffic AS ({source})
        SELECT (bucket-:origin)/:step*:step+:origin AS bucket, SUM(up) AS up, SUM(down) AS down
        FROM traffic JOIN targets ON targets.id=traffic.target
        WHERE {where} GROUP BY 1 ORDER BY 1
    """,
            args,
        )
    ]
    internal = db.execute(
        f"""
        WITH traffic AS ({source})
        SELECT COALESCE(SUM(up+down),0) FROM traffic
        WHERE target IN (SELECT id FROM targets WHERE route='INTERNAL')
        """,
        args,
    ).fetchone()[0]
    return result, trend, internal


def _rankings(rows):
    summary = {
        "up": 0,
        "down": 0,
        "connections": 0,
        "unknown": 0,
        "relay": 0,
        "internal": 0,
    }
    processes, hosts, services = {}, {}, {}
    for process, path, route, host, node, unknown, up, down, count in rows:
        role = process_role(process)
        summary["up"] += up
        summary["down"] += down
        summary["connections"] += count
        if unknown:
            summary["unknown"] += up + down
        if role == "relay":
            summary["relay"] += up + down
        if route == "INTERNAL":
            summary["internal"] += up + down
        service = service_for(host)
        for group, key in (
            (processes, (process, path)),
            (hosts, (host, route, node)),
            (services, (service,)),
        ):
            sent, received, n = group.get(key, (0, 0, 0))
            group[key] = sent + up, received + down, n + count

    def sorted_rows(group, names, limit=None):
        ordered = sorted(group.items(), key=lambda item: -(item[1][0] + item[1][1]))
        return [
            dict(zip(names, key), up=up, down=down, connections=n)
            for key, (up, down, n) in ordered[:limit]
        ]

    apps = sorted_rows(processes, ("process", "path"))
    for row in apps:
        row["role"] = process_role(row["process"])
    return {
        "summary": summary,
        "processes": apps,
        "hosts": sorted_rows(hosts, ("host", "route", "node"), limit=100),
        "services": sorted_rows(services, ("service",)),
    }


def overview(db, start, end, where, args):
    span = end - start
    use_hours = end - args["start"] > 86400
    unit = 3600 if use_hours else 60
    step = max(1, math.ceil(span / (120 * unit))) * unit
    origin = hour_start(start) if use_hours else start
    args.update(step=step, origin=origin)
    reader = _hourly_overview if use_hours else _minute_overview
    result, trend, internal = reader(db, where, args)
    result.update(trend=trend, internal_total=internal)
    health = dict(
        db.execute(
            """
        SELECT COALESCE(SUM(core_up+core_down),0) core,
               COALESCE(SUM(missed_up+missed_down),0) missed,COALESCE(SUM(gaps),0) gaps
        FROM health WHERE bucket>=? AND bucket<?
    """,
            (start, end),
        ).fetchone()
    )
    result.update(
        trend_step=step,
        trend_origin=origin,
        health=health,
        range=[start, end],
        connections=[],
        page=0,
        page_size=PAGE_SIZE,
    )
    return result


def query(db, q, directory):
    opts = {key: values[0] for key, values in q.items()}
    return read(db, opts, directory)


def _audit_totals(db, start, end):
    # No need to sort all destinations, count connection IDs or build a trend.
    args = {"start": start, "end": end}
    if end - start > 86400 and db.execute("SELECT 1 FROM samples LIMIT 1").fetchone():
        source = _traffic_source(db, args)
    else:
        source = """SELECT s.up, s.down, t.target FROM samples s JOIN connection_totals t ON s.id=t.id
                    WHERE s.bucket>=:start AND s.bucket<:end"""
    raw = unknown = relay = 0
    for name, unidentified, amount in db.execute(
        f"""
        WITH traffic AS ({source})
        SELECT process,unknown,SUM(up+down) FROM traffic
        JOIN targets ON targets.id=traffic.target
        WHERE route='PROXY' GROUP BY process,unknown
    """,
        args,
    ):
        raw += amount
        if unidentified:
            unknown += amount
        if process_role(name) == "relay":
            relay += amount
    return raw, unknown, relay


def audit_report(
    db,
    start,
    end,
    process=None,
    limit=10,
    *,
    with_paths=True,
    page=0,
    service=None,
    host=None,
    verify=True,
):
    raw, unknown, relay = _audit_totals(db, start, end)
    matched = audit.audit(
        db, start, end, limit, page=page, service=service, host=host, verify=verify
    )
    if with_paths:
        matched["explanation"] = audit.explain(db, start, end, "PROXY", process, limit)
    return dict(
        matched,
        raw_bytes=raw,
        estimated_bytes=raw - matched["suspected_bytes"],
        unknown_bytes=unknown,
        relay_bytes=relay,
        inner=audit.inner_routes(db, start, end),
        coverage=periods.coverage(db, start, end),
    )


def read(db, opts, directory, *, page_size=PAGE_SIZE):
    now = time.time()
    view = opts.get("view", "overview")
    meta = dict(db.execute("SELECT key,value FROM meta"))
    if view == "budget":
        fields = {"quota_mb": float, "reset_day": int, "rates": json.loads}
        overrides = {k: convert(opts[k]) for k, convert in fields.items() if k in opts}
        result = plans.current(
            db, directory, now, review=opts.get("review") == "1", **overrides
        )
        return dict(result, meta=meta)
    start = float(opts.get("start", now - 86400))
    end = float(opts.get("end", now + 60))
    if not math.isfinite(start) or not math.isfinite(end) or start > end:
        raise ValueError("Invalid date range")
    start = int(start) // 60 * 60
    end = int(end) // 60 * 60 + 60
    route = opts.get("route", "PROXY")
    if view == "compare":
        return dict(periods.compare(db, start, end, route), meta=meta)
    if view == "explain":
        return dict(
            audit.explain(db, start, end, route, opts.get("process_name")), meta=meta
        )
    if view == "audit":
        limit = min(100, max(1, int(opts.get("limit", 10))))
        return dict(
            audit_report(
                db,
                start,
                end,
                opts.get("process_name"),
                limit,
                page=max(0, int(opts.get("page", 0))),
                service=opts.get("service"),
                host=opts.get("host"),
                verify=opts.get("verify") != "0",
                with_paths=opts.get("paths") != "0",
            ),
            meta=meta,
        )
    if view == "daily":
        if opts.get("by") == "service":
            return dict(periods.service_days(db, start, end, route), meta=meta)
        return {"rows": daily_rows(db, start, end, opts), "meta": meta}
    if view == "analysis":
        return dict(analyze(db, start, end, opts.get("route", "PROXY")), meta=meta)
    where, args = target_filter(opts)
    db.create_function("service_for", 1, service_for, deterministic=True)
    # A long-lived connection can have totals predating retained detail.
    oldest = db.execute("SELECT MIN(bucket) FROM samples").fetchone()[0]
    args.update(start=max(start, oldest) if oldest is not None else end, end=end)
    if view == "connections":
        return connection_page(db, where, args, opts, directory, page_size)
    return dict(
        overview(db, start, end, where, args),
        meta=meta,
        coverage=periods.coverage(db, start, end, now),
    )
