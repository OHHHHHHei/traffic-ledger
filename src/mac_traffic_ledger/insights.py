"""Local traffic anomalies and monthly proxy allowance estimates."""

import calendar
import datetime as dt
import ipaddress
import math
from collections import Counter, defaultdict

MB = 1_000_000
DAY = dt.timedelta(days=1)


def _midnight(day):
    return int(dt.datetime.combine(day, dt.time()).timestamp())


def _cycle(today, reset_day):
    def anchor(month):
        last = calendar.monthrange(month.year, month.month)[1]
        return month.replace(day=min(reset_day, last))

    month = today.replace(day=1)
    if today < anchor(month):
        month = (month - DAY).replace(day=1)
    return anchor(month), anchor(month + 32 * DAY)


def budget(c, now, quota_mb=300000, reset_day=1, rates=None):
    """Estimate charges from known nodes. Unattributed bytes use a 1× rate."""
    if rates is None:
        rates = {}
    if not math.isfinite(quota_mb) or quota_mb <= 0 or not 1 <= reset_day <= 31:
        raise ValueError("Invalid monthly allowance or reset date")
    if not isinstance(rates, dict) or any(
        type(rate) not in (int, float) or not math.isfinite(rate) or rate < 0
        for rate in rates.values()
    ):
        raise ValueError("Invalid node rates")

    today = dt.date.fromtimestamp(now)
    first, following = _cycle(today, reset_day)
    start, end = _midnight(first), _midnight(following)
    span = (first.isoformat(), today.isoformat())
    actual, recorded_days = c.execute(
        """
        SELECT COALESCE(SUM(CASE WHEN route='PROXY' THEN up+down END), 0),
               COUNT(DISTINCT CASE WHEN day<? THEN day END)
        FROM daily WHERE day BETWEEN ? AND ?
        """,
        (today.isoformat(), *span),
    ).fetchone()
    created = c.execute("SELECT value FROM meta WHERE key='created'").fetchone()
    partial = recorded_days < (today - first).days or bool(
        created and float(created[0]) > start
    )
    nodes = []
    for node, total in c.execute(
        """
        SELECT node, SUM(up+down) AS total FROM node_daily
        WHERE day BETWEEN ? AND ? AND node<>''
        GROUP BY node ORDER BY total DESC, node
        """,
        span,
    ):
        rate = rates.get(node, 1)
        nodes.append(
            {
                "node": node,
                "total": total,
                "rate": rate,
                "estimated": round(total * rate),
            }
        )
    uncovered = actual - sum(row["total"] for row in nodes)
    estimated = uncovered + sum(row["estimated"] for row in nodes)
    remaining = round(quota_mb * MB) - estimated
    days_left = (following - today).days
    forecast = None
    if not partial and today > first:
        forecast = round(estimated * (end - start) / (now - start))
    return {
        "start": start,
        "end": end,
        "quota_mb": quota_mb,
        "reset_day": reset_day,
        "actual": actual,
        "estimated": estimated,
        "remaining": remaining,
        "daily_allowance": max(0, remaining) // days_left,
        "forecast": forecast,
        "days_left": days_left,
        "uncovered": uncovered,
        "partial": partial,
        "nodes": nodes,
    }


def _longest_run(hours):
    """Find consecutive hours with at least 10 MB of traffic in each."""
    best, run = [], []
    for hour in hours:
        bucket, up, down = hour
        if run and bucket != run[-1][0] + 3600:
            run = []
        if up + down < 10 * MB:
            run = []
            continue
        run.append(hour)
        if len(run) > len(best):
            best = run
    return best


def _process_events(c, start, end, route):
    first = dt.date.fromtimestamp(start)
    last = dt.date.fromtimestamp(end - 1)
    match = "" if route == "ALL" else " AND route=?"
    args = [] if route == "ALL" else [route]
    recorded = {
        dt.date.fromisoformat(row[0])
        for row in c.execute(
            "SELECT DISTINCT day FROM daily WHERE day BETWEEN ? AND ?",
            [(first - 7 * DAY).isoformat(), last.isoformat()],
        )
    }
    totals = defaultdict(dict)
    for day, name, path, total in c.execute(
        "SELECT day,process,path,SUM(up+down) FROM daily WHERE day BETWEEN ? AND ?"
        + match
        + " GROUP BY day,process,path",
        [(first - 7 * DAY).isoformat(), last.isoformat(), *args],
    ):
        totals[name, path][dt.date.fromisoformat(day)] = total

    by_process = defaultdict(list)
    for bucket, name, path, up, down in c.execute(
        "SELECT bucket,process,path,SUM(up),SUM(down) FROM hourly "
        "WHERE bucket>=? AND bucket<?" + match + " GROUP BY bucket,process,path "
        "ORDER BY bucket",
        [start, end, *args],
    ):
        by_process[name, path].append((bucket, up, down))

    for process, hours in by_process.items():
        yield from _for_process(process, hours, totals[process], recorded, start, end)


def _for_process(process, hours, history, recorded, start, end):
    def event(kind, reason, rows, left, right):
        return {
            "kind": kind,
            "title": process[0],
            "reason": reason,
            "up": sum(row[1] for row in rows),
            "down": sum(row[2] for row in rows),
            "start": max(left, start),
            "end": min(right, end),
            "process": list(process),
            "host": "",
        }

    days = defaultdict(list)
    for hour in hours:
        bucket, up, down = hour
        days[dt.date.fromtimestamp(bucket)].append(hour)
        if up >= 200 * MB:
            yield event(
                "大额上传",
                f"单小时上传 {up / MB:,.1f} MB",
                [hour],
                bucket,
                bucket + 3600,
            )
        if down >= 500 * MB:
            yield event(
                "集中下载",
                f"单小时下载 {down / MB:,.1f} MB",
                [hour],
                bucket,
                bucket + 3600,
            )

    run = _longest_run(hours)
    if len(run) >= 6:
        yield event(
            "持续传输",
            f"连续 {len(run)} 小时，每小时至少 10 MB",
            run,
            run[0][0],
            run[-1][0] + 3600,
        )

    for day, daily_hours in days.items():
        week = {day - n * DAY for n in range(1, 8)}
        if not week <= recorded:
            continue
        average = sum(history.get(date, 0) for date in week) / 7
        total = sum(up + down for _, up, down in daily_hours)
        if average > 0 and total >= 2 * average and total - average >= 200 * MB:
            reason = f"前 7 天日均 {average / MB:,.1f} MB，当日多用 {(total - average) / MB:,.1f} MB"
            yield event(
                "用量突增", reason, daily_hours, _midnight(day), _midnight(day + DAY)
            )


def _domain_events(c, start, end, route):
    oldest = c.execute("SELECT MIN(bucket) FROM hourly").fetchone()[0]
    if oldest is None:
        return
    # A domain already present at the retention boundary has no prior context.
    earliest = max(
        dt.date.fromtimestamp(start), dt.date.fromtimestamp(oldest) + 7 * DAY
    )
    if earliest > dt.date.fromtimestamp(end - 1):
        return
    match = "" if route == "ALL" else " AND route=?"
    args = [] if route == "ALL" else [route]
    rows = c.execute(
        """
        WITH history AS (
            SELECT host, date(bucket,'unixepoch','localtime') AS day,
                   SUM(up) AS sent, SUM(down) AS received,
                   ROW_NUMBER() OVER (PARTITION BY host ORDER BY MIN(bucket)) AS visit
            FROM hourly WHERE bucket<? AND host LIKE '%.%'
        """
        + match
        + """
            GROUP BY host,day
        )
        SELECT host,day,sent,received FROM history
        WHERE visit=1 AND day>=? AND sent+received>=?
        """,
        [end, *args, earliest.isoformat(), 100 * MB],
    )
    for host, date, up, down in rows:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            day = dt.date.fromisoformat(date)
            yield {
                "kind": "新域名",
                "title": host,
                "reason": f"保留期内首次出现，当日使用 {(up + down) / MB:,.1f} MB",
                "up": up,
                "down": down,
                "start": max(start, _midnight(day)),
                "end": min(end, _midnight(day + DAY)),
                "process": None,
                "host": host,
            }


def find_events(c, start, end, route):
    """Rank all matching events before applying display limits."""
    events = list(_process_events(c, start, end, route))
    events.extend(_domain_events(c, start, end, route))
    events.sort(key=lambda row: (row["up"] + row["down"], row["start"]), reverse=True)
    return events


def analyze(c, start, end, route):
    """Show the largest five events of each kind on the dashboard."""
    result = []
    counts = Counter()
    for event in find_events(c, start, end, route):
        counts[event["kind"]] += 1
        if counts[event["kind"]] <= 5:
            result.append(event)
    return {"events": result}
