"""On-demand, read-only JSON queries for local agents and scripts."""

import argparse
import datetime as dt
import json
import sqlite3
import sys
import time

from . import audit, database, diagnostics, ledger, periods, plans, queries
from .attribution import process_role
from .insights import MB, find_events

REPORTS = {
    "summary": "Traffic totals and top processes and services",
    "processes": "Process ranking, merged across executable paths by default",
    "services": "Service ranking by destination domain",
    "hosts": "Destination and exit-node ranking (up to 100 groups)",
    "trend": "Chronological traffic buckets with recorded transfers",
    "connections": "Largest connections, paginated",
    "anomalies": "Traffic spikes and periods to investigate",
    "daily": "Daily totals including older retained bills",
    "compare": "Compare calendar dates with the preceding period by process and service",
    "audit": "Estimate possible duplicate proxy transfers without changing the ledger",
    "explain": "Show observed paths, attribution evidence and destination services",
}
DAY_VIEWS = {"daily", "anomalies", "compare"}
WEEK_DEFAULT = DAY_VIEWS | {"audit", "explain"}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parser():
    root = Parser(prog="traffic-ledger", description=__doc__, allow_abbrev=False)
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="Available dates and freshness of saved samples")
    commands.add_parser(
        "doctor", help="Check the saved ledger, local collector and Mihomo"
    )
    plan = commands.add_parser(
        "budget",
        help="Estimate this proxy cycle with the shared plan or one-time overrides",
    )
    plan.add_argument("--quota-mb", type=float)
    plan.add_argument("--reset-day", type=int)
    plan.add_argument(
        "--audit",
        action="store_true",
        help="Also estimate the effect of same-minute overlaps on this cycle, without saving changes",
    )
    plan.add_argument("--rates", help='JSON of node multipliers, e.g. {"Node":1.5}')
    plan.add_argument(
        "--details", action="store_true", help="Include node names and estimates"
    )
    for name, help_text in REPORTS.items():
        cmd = commands.add_parser(
            name, help=help_text, description=help_text, allow_abbrev=False
        )
        period = cmd.add_mutually_exclusive_group()
        choices = ["today", "yesterday", "7d", "7d-full", "30d", "month"]
        if name not in DAY_VIEWS:
            choices.append("1h")
        period.add_argument(
            "--range",
            choices=choices,
            help="Local calendar dates, 7d-full excludes today (default "
            + ("7d" if name in WEEK_DEFAULT else "today")
            + ")",
        )
        period.add_argument(
            "--start", help="Inclusive local date or ISO minute with optional offset"
        )
        cmd.add_argument(
            "--end",
            help="Exclusive end for --start (default through the current minute)",
        )
        cmd.add_argument(
            "--route",
            type=str.upper,
            default="PROXY",
            choices=["PROXY"]
            if name == "audit"
            else ["PROXY", "DIRECT", "INTERNAL", "ALL"],
        )
        if name not in {"anomalies", "compare", "audit"}:
            cmd.add_argument(
                "--process", help="Exact process name across paths (case-insensitive)"
            )
        if name not in {"anomalies", "compare", "audit", "explain"}:
            cmd.add_argument(
                "--search",
                help="Substring of process or path; detail views also match host or IP",
            )
        if name not in DAY_VIEWS | {"audit", "explain"}:
            cmd.add_argument(
                "--path",
                help="Exact executable path with --process, including its original case",
            )
        if name not in DAY_VIEWS | {"explain"}:
            cmd.add_argument("--host", help="Exact destination domain or displayed IP")
            cmd.add_argument(
                "--service",
                help="Service name or alias such as ChatGPT, Claude, GitHub",
            )
        if name == "daily":
            grouping = cmd.add_mutually_exclusive_group()
            grouping.add_argument(
                "--by-process",
                action="store_true",
                help="Show process ranking for the period instead of individual dates",
            )
            grouping.add_argument(
                "--by-service",
                action="store_true",
                help="Rank services using retained daily totals",
            )
        if name != "trend":
            default_limit = {"summary": 5, "daily": 31}.get(name, 10)
            cmd.add_argument(
                "--limit",
                type=int,
                default=default_limit,
                help="Maximum rows per ranking, or page size for connections, anomalies and audit pairs",
            )
        if name in {"connections", "processes", "anomalies", "audit", "explain"}:
            cmd.add_argument(
                "--details",
                action="store_true",
                help="Include paths and full connection metadata when available",
            )
        if name in {"connections", "anomalies", "audit"}:
            cmd.add_argument(
                "--page", type=int, default=1, help="One-based page number"
            )
    return root


def iso(timestamp):
    if timestamp is None:
        return None
    return (
        dt.datetime.fromtimestamp(timestamp).astimezone().isoformat(timespec="minutes")
    )


def boundary(value, whole_day):
    if whole_day:
        return int(
            dt.datetime.combine(dt.date.fromisoformat(value), dt.time()).timestamp()
        )
    stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.second or stamp.microsecond:
        raise ValueError("Use minute precision for --start and --end")
    return int(stamp.timestamp())


def period(args, now):
    end = int(now) // 60 * 60 + 60
    if args.start is not None:
        whole_day = args.command in DAY_VIEWS
        start = boundary(args.start, whole_day)
        if args.end is not None:
            end = boundary(args.end, whole_day)
        if start >= end:
            raise ValueError("--end must be later than --start")
        return start, end
    if args.end is not None:
        raise ValueError("--end requires --start")
    preset = args.range or ("7d" if args.command in WEEK_DEFAULT else "today")
    if preset == "1h":
        return end - 3600, end
    start = dt.datetime.fromtimestamp(now).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    if preset in ("yesterday", "7d-full"):
        end = int(start.timestamp())
        start -= dt.timedelta(days=1 if preset == "yesterday" else 7)
    elif preset == "month":
        start = start.replace(day=1)
    elif preset.endswith("d"):
        start -= dt.timedelta(days=int(preset[:-1]) - 1)
    return int(start.timestamp()), end


def service_name(value):
    for label in [*queries.DOMAINS, "其他域名", "IP 或未记录域名"]:
        if value.casefold() in {
            part.casefold() for part in [label, *label.split(" / ")]
        }:
            return label
    raise ValueError("Unknown service. See traffic-ledger services for available names")


def filters(args):
    options = {"route": args.route}
    for key in ("host", "search"):
        if value := getattr(args, key, None):
            options[key] = value
    if getattr(args, "service", None):
        options["service"] = service_name(args.service)
    if getattr(args, "process", None):
        options["process_name"] = args.process
    if getattr(args, "path", None) is not None:
        if not args.process:
            raise ValueError("--path requires --process")
        options["path"] = args.path
    return options


def volume(row):
    return {
        "up_mb": row["up"] / MB,
        "down_mb": row["down"] / MB,
        "total_mb": (row["up"] + row["down"]) / MB,
    }


def combine(rows, key):
    totals = {}
    for row in rows:
        group = totals.setdefault(row[key], {key: row[key], "up": 0, "down": 0})
        group["up"] += row["up"]
        group["down"] += row["down"]
        if "connections" in row:
            group["connections"] = group.get("connections", 0) + row["connections"]
    return list(totals.values())


def top(data, dimension, limit, details=False):
    rows = data[dimension]
    if dimension == "processes" and not details:
        rows = combine(rows, "process")
        rows.sort(key=lambda r: -(r["up"] + r["down"]))
        for row in rows:
            row["role"] = process_role(row["process"])
    return [
        {**{k: v for k, v in row.items() if k not in ("up", "down")}, **volume(row)}
        for row in rows[:limit]
    ]


def overview(data, args):
    if args.command == "trend":
        step = data["trend_step"]
        start, end = data["range"]
        return {
            "step_minutes": step // 60,
            "trend": [
                {
                    "start": iso(max(start, r["bucket"])),
                    "end_exclusive": iso(min(end, r["bucket"] + step)),
                    **volume(r),
                }
                for r in data["trend"]
            ],
        }

    total = data["summary"]
    result = {
        **volume(total),
        "connections": total["connections"],
        "unknown_mb": total["unknown"] / MB,
        "relay_mb": total["relay"] / MB,
        "internal_mb": total["internal"] / MB,
    }
    if args.command == "summary":
        result["all_routes_quality"] = {
            "gaps_over_5s": data["health"]["gaps"],
            "unattributed_delta_estimate_mb": data["health"]["missed"] / MB,
        }
        for dimension in ("processes", "services"):
            result[dimension] = top(data, dimension, args.limit)
    else:
        result[args.command] = top(
            data, args.command, args.limit, getattr(args, "details", False)
        )
    return result


def pagination(args, count):
    return {
        "page": args.page,
        "page_size": args.limit,
        "has_more": args.page * args.limit < count,
    }


def connection_rows(data, args):
    rows = []
    for row in data["connections"]:
        record = {
            key: row[key]
            for key in ("process", "role", "service", "host", "route", "inbound")
        }
        if args.details:
            record.update(
                {
                    key: row[key]
                    for key in (
                        "id",
                        "path",
                        "pid",
                        "source",
                        "sport",
                        "ip",
                        "dport",
                        "network",
                        "node",
                        "chain",
                        "rule",
                        "started",
                        "first_seen",
                        "last_seen",
                        "active",
                        "attribution",
                    )
                }
            )
        rows.append({**record, **volume(row)})
    return {
        "count": data["count"],
        **pagination(args, data["count"]),
        "connections": rows,
    }


def events(data, args):
    rows = []
    offset = (args.page - 1) * args.limit
    for event in data[offset : offset + args.limit]:
        row = {
            "kind": event["kind"],
            "reason": event["reason"],
            "start": iso(event["start"]),
            "end_exclusive": iso(event["end"]),
            **volume(event),
        }
        if event["process"]:
            row["process"] = event["process"][0]
            row["role"] = process_role(row["process"])
            if args.details:
                row["path"] = event["process"][1]
        else:
            row["host"] = event["host"]
        rows.append(row)
    return {"events": rows, "event_count": len(data), **pagination(args, len(data))}


def estimate(db, args, now):
    overrides = {
        key: getattr(args, key)
        for key in ("quota_mb", "reset_day")
        if getattr(args, key) is not None
    }
    if args.rates is not None:
        overrides["rates"] = json.loads(args.rates)
        if overrides["rates"] is None:
            raise ValueError("--rates requires a JSON object")
    plan = plans.current(db, ledger.DATA, now, review=args.audit, **overrides)
    result = {
        "settings_source": plan["settings_source"],
        "start": iso(plan["start"]),
        "end_exclusive": iso(plan["end"]),
        "quota_mb": plan["quota_mb"],
        "reset_day": plan["reset_day"],
        "days_left": plan["days_left"],
        "partial": plan["partial"],
    }
    for key in (
        "actual",
        "estimated",
        "remaining",
        "daily_allowance",
        "forecast",
        "uncovered",
    ):
        value = plan[key]
        result[key + "_mb"] = None if value is None else value / MB
    if args.audit:
        review = plan["review"]
        result["review"] = {
            "start": iso(review["start"]),
            "end_exclusive": iso(review["end"]),
            "pair_count": review["pair_count"],
            "suspected_mb": review["suspected_bytes"] / MB,
            "minute_overlap_mb": review["minute_overlap_bytes"] / MB,
            "actual_mb": review["actual"] / MB,
            "estimated_mb": review["estimated"] / MB,
            "remaining_mb": review["remaining"] / MB,
            "coverage": review["coverage"],
            "partial": plan["partial"] or review["coverage"]["partial"],
        }
    if reading := plan["reading"]:
        result["reading"] = {
            "as_of": iso(reading["as_of"]),
            "provider_mb": reading["provider"] / MB,
            "local_mb": reading["local"] / MB,
            "difference_mb": reading["difference"] / MB,
        }
    if args.details:
        result["nodes"] = [
            {
                "node": r["node"],
                "rate": r["rate"],
                "total_mb": r["total"] / MB,
                "estimated_mb": r["estimated"] / MB,
            }
            for r in plan["nodes"]
        ]
    return result


def comparison(data):
    result = {}
    for key in ("current", "previous"):
        row = dict(data[key])
        mb = volume(row)
        row.pop("up")
        row.pop("down")
        row["start"] = iso(row["start"])
        row["end_exclusive"] = iso(row.pop("end"))
        result[key] = {**row, **mb}
    result["partial"] = result["current"]["partial"] or result["previous"]["partial"]
    cur, prev = data["current"], data["previous"]
    result["delta_mb"] = None
    if cur["days_recorded"] and prev["days_recorded"]:
        result["delta_mb"] = (cur["up"] + cur["down"] - prev["up"] - prev["down"]) / MB
    result["services_partial"] = data["services_partial"]
    result["first_service_date"] = data["first_service_date"]
    for dimension, key in (("processes", "process"), ("services", "service")):
        result[dimension] = [
            {
                key: r[key],
                "current_mb": r["current"] / MB,
                "previous_mb": r["previous"] / MB,
                "delta_mb": r["delta"] / MB,
            }
            for r in data[dimension]
        ]
    return result


def audit_units(row):
    """Keep count and label fields, convert only byte totals."""
    return {
        key.replace("_bytes", "_mb"): value / MB if key.endswith("_bytes") else value
        for key, value in row.items()
    }


def audit_rows(data, details):
    pairs = []
    for pair in data["pairs"]:
        row = {
            "start": iso(pair["start"]),
            "end_exclusive": iso(pair["end"]),
            "process": pair["process"],
            "service": pair["service"],
            "suspected_mb": pair["bytes"] / MB,
            "minute_overlap_mb": pair["minute_overlap_bytes"] / MB,
            "reason": pair["reason"],
        }
        if details:
            for side in ("left", "right"):
                record = pair[side]
                row[side] = {
                    **{k: v for k, v in record.items() if k not in ("up", "down")},
                    **volume(record),
                }
        pairs.append(row)
    return {
        **{
            key + "_mb": data[key + "_bytes"] / MB
            for key in (
                "raw",
                "estimated",
                "suspected",
                "unknown",
                "relay",
                "minute_overlap",
                "matched",
            )
        },
        "pair_count": data["pair_count"],
        "matched_count": data["matched_count"],
        "inner": audit_units(data["inner"]),
        "services": [audit_units(r) for r in data["services"]],
        **({"hosts": [audit_units(r) for r in data["hosts"]]} if details else {}),
        "pairs": pairs,
        "coverage": data["coverage"],
        "partial": data["coverage"]["partial"],
    }


def report(db, args, now):
    first, last = db.execute("SELECT MIN(bucket),MAX(bucket) FROM health").fetchone()
    result = {
        "schema_version": 1,
        "view": args.command,
        "latest_sample_minute": iso(last),
        "stale": last is None or now - last >= 120,
    }
    if args.command in {"status", "doctor"}:
        days = db.execute("SELECT MIN(day),MAX(day) FROM daily").fetchone()
        result.update(
            first_sample_minute=iso(first),
            first_daily_date=days[0],
            last_daily_date=days[1],
            first_service_date=periods.first_service_date(db),
        )
        if args.command == "doctor":
            end = int(now) // 60 * 60 + 60
            result.update(
                database="readable",
                coverage_24h=periods.coverage(db, end - 86400, end, now),
            )
            if "inbound" in {
                r[1] for r in db.execute("PRAGMA table_info(connections)")
            }:
                result["inner_24h"] = audit_units(
                    audit.inner_routes(db, end - 86400, end)
                )
        return result
    if args.command == "budget":
        return {**result, "route": "PROXY", **estimate(db, args, now)}

    start, end = period(args, now)
    options = filters(args)
    result.update(start=iso(start), end_exclusive=iso(end), **options)
    if args.command == "compare":
        return {
            **result,
            **comparison(periods.compare(db, start, end, args.route, args.limit)),
        }
    if args.command == "audit":
        data = queries.audit_report(
            db,
            start,
            end,
            limit=args.limit,
            with_paths=False,
            page=args.page - 1,
            service=options.get("service"),
            host=args.host,
        )
        return {
            **result,
            **audit_rows(data, args.details),
            **pagination(args, data["matched_count"]),
        }
    if args.command == "daily":
        if args.by_service:
            if args.process or args.search:
                raise ValueError("--by-service only supports date and route filters")
            data = periods.service_days(db, start, end, args.route, args.limit)
            return {**result, **data, "services": top(data, "services", args.limit)}
        first_day, last_day = (dt.date.fromtimestamp(t) for t in (start, end - 1))
        recorded = db.execute(
            "SELECT COUNT(DISTINCT day) FROM daily WHERE day BETWEEN ? AND ?",
            (first_day.isoformat(), last_day.isoformat()),
        ).fetchone()[0]
        result["days_recorded"] = recorded
        result["partial"] = recorded < (last_day - first_day).days + 1
    elif args.command in {"connections", "anomalies", "explain"}:
        result["detail_start_minute"] = iso(first)
        result["coverage"] = periods.coverage(db, start, end, now)
        result["partial"] = result["coverage"]["partial"]
    if args.command == "explain":
        data = audit.explain(db, start, end, args.route, args.process, args.limit)
        paths = top(data, "paths", args.limit)
        if not args.details:
            for row in paths:
                row.pop("node", None)
        return {
            **result,
            **volume(data),
            "connections": data["connections"],
            "paths": paths,
            "services": top(data, "services", args.limit),
        }
    if args.command == "anomalies":
        return {**result, **events(find_events(db, start, end, args.route), args)}
    view = args.command if args.command in {"daily", "connections"} else "overview"
    # The dashboard API accepts an inclusive last minute.
    options.update(start=start, end=end - 1, view=view)
    if view == "connections":
        options["page"] = args.page - 1
    data = queries.read(
        db, options, ledger.DATA, page_size=getattr(args, "limit", queries.PAGE_SIZE)
    )
    if view == "daily" and args.by_process:
        result["processes"] = top({"processes": data["rows"]}, "processes", args.limit)
    elif view == "daily":
        days = combine(data["rows"], "day")
        result["daily"] = [{"date": r["day"], **volume(r)} for r in days[: args.limit]]
        result["days_matching"] = len(days)
    elif view == "connections":
        result.update(connection_rows(data, args))
    else:
        result.update(
            detail_start_minute=iso(first),
            coverage=data["coverage"],
            partial=data["coverage"]["partial"],
        )
        result.update(overview(data, args))
    return result


def run(args):
    try:
        with database.connect(ledger.DATA, readonly=True) as db:
            db.execute("BEGIN")
            result = report(db, args, time.time())
    except sqlite3.Error as exc:
        if args.command != "doctor":
            raise
        result = {
            "view": "doctor",
            "schema_version": 1,
            "stale": True,
            "database": "unavailable",
            "database_error": str(exc),
        }
    if args.command == "doctor":
        # Finish the read transaction before probing local services.
        result.update(diagnostics.live_status())
        collector = result["collector"]
        if collector.get("last_success"):
            collector["last_success"] = iso(collector["last_success"])
        result["ok"] = (
            not result["stale"]
            and collector.get("state") == "recording"
            and result["mihomo"]["reachable"]
            and result.get("inner_24h", {}).get("status") != "misclassified"
        )
    return result


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = parser().parse_args(argv or ["summary"])
        maximum = queries.PAGE_SIZE if args.command == "connections" else 100
        if not 1 <= getattr(args, "limit", 1) <= maximum:
            raise ValueError(f"--limit must be between 1 and {maximum}")
        if getattr(args, "page", 1) < 1:
            raise ValueError("--page starts at 1")
        result = run(args)
    except (ValueError, OverflowError, OSError, sqlite3.Error) as exc:
        database_error = isinstance(exc, sqlite3.Error)
        code = "database_error" if database_error else "invalid_arguments"
        print(
            json.dumps({"error": code, "message": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1 if database_error else 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
