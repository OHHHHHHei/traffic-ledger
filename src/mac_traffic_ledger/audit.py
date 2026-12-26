"""On-demand legacy overlap estimates and observed process attribution."""

import ipaddress
from collections import Counter, deque

from .attribution import process_role
from .insights import MB
from .services import service_for


def _retained_start(db, start, end):
    # Lifetime totals may include minutes that have already expired.
    oldest = db.execute("SELECT MIN(bucket) FROM samples").fetchone()[0]
    return max(start, oldest) if oldest is not None else end


def _legacy_rows(db, start, end):
    # Filter on the compact totals before looking up connection metadata.
    rows = db.execute(
        """
        SELECT c.id, c.process, c.attribution, c.inbound, c.first_seen, c.last_seen,
               c.host, c.ip, c.node, c.source, t.first_bucket, t.last_bucket, t.up, t.down
        FROM connection_totals t CROSS JOIN connections c ON c.id=t.id
        WHERE t.route='PROXY' AND t.first_bucket<? AND t.last_bucket>=?
          AND t.up+t.down>=?
          AND t.target IN (SELECT id FROM targets WHERE unknown=1 AND route='PROXY')
          AND c.attribution='unknown' AND c.inbound=''
          AND c.network='tcp' COLLATE NOCASE
          AND c.first_seen IS NOT NULL AND c.last_seen IS NOT NULL
        ORDER BY c.first_seen, c.id
        """,
        (end, start, MB),
    )
    for row in rows:
        record = dict(row)
        source = record.pop("source")
        host = record["host"]
        try:
            if host:
                if (
                    not ipaddress.ip_address(source).is_loopback
                    or "." not in host.rstrip(".")
                    or ":" in host
                    or host.replace(".", "").isdigit()
                ):
                    continue
            elif source:
                continue
            else:
                ipaddress.ip_address(record["ip"])
        except ValueError:
            continue
        yield record


def _unique_matches(rows):
    recent = deque()
    matches = []
    counts = Counter()
    for row in rows:
        while recent and row["first_seen"] - recent[0]["first_seen"] > 2:
            recent.popleft()
        for other in recent:
            if bool(row["host"]) == bool(other["host"]):
                continue
            if abs(row["last_seen"] - other["last_seen"]) > 2:
                continue
            left, right = (row, other) if row["host"] else (other, row)
            # The IP leg has a small, directional overhead (typically 52/14 B).
            # Forwarding can use a different exit node on each leg.
            up, down = right["up"] - left["up"], right["down"] - left["down"]
            if down == 14 and 32 <= up <= 80:
                matches.append((left, right, up, down))
                counts[left["id"]] += 1
                counts[right["id"]] += 1
        recent.append(row)
    for left, right, up, down in matches:
        if counts[left["id"]] == counts[right["id"]] == 1:
            yield left, right, up, down


def _clip(db, row, start, end):
    first, last = row.pop("first_bucket"), row.pop("last_bucket")
    if first < start or last >= end:
        first, last, up, down = db.execute(
            """
            SELECT MIN(bucket), MAX(bucket), SUM(up), SUM(down) FROM samples
            WHERE id=? AND bucket>=? AND bucket<?
            """,
            (row["id"], start, end),
        ).fetchone()
        row.update(up=up or 0, down=down or 0)
    return first, last


def inner_routes(db, start, end):
    """Check the recorded inbound type independently of route and ID conventions."""
    rows = db.execute(
        """
        SELECT t.route, COUNT(DISTINCT c.id), SUM(s.up+s.down)
        FROM connections c
        CROSS JOIN connection_totals t ON t.id=c.id
        CROSS JOIN samples s ON s.id=c.id
        WHERE c.inbound='Inner' AND t.first_bucket<? AND t.last_bucket>=?
          AND s.bucket>=? AND s.bucket<? AND s.up+s.down>0
        GROUP BY t.route
        """,
        (end, start, start, end),
    )
    routes = {route: (count, amount) for route, count, amount in rows}
    count = sum(n for n, _ in routes.values())
    internal, excluded = routes.get("INTERNAL", (0, 0))
    proxy, included = routes.get("PROXY", (0, 0))
    status = "unobserved"
    if count:
        status = "ok" if count == internal else "misclassified"
    return {
        "status": status,
        "connections": count,
        "total_bytes": sum(amount for _, amount in routes.values()),
        "internal_connections": internal,
        "internal_bytes": excluded,
        "proxy_connections": proxy,
        "proxy_bytes": included,
    }


def minute_overlap(db, pair):
    """Compare only minutes present on both legs, keeping upload and download separate."""
    if pair["end"] - pair["start"] == 60:
        return pair["bytes"]
    # Fetch each ID once, avoiding an extra primary-key lookup for every minute.
    return db.execute(
        """
        SELECT COALESCE(SUM(common),0) FROM (
            SELECT MIN(up)+MIN(down) AS common
            FROM samples WHERE id IN (?,?) AND bucket>=? AND bucket<?
            GROUP BY bucket HAVING COUNT(*)=2
        )
        """,
        (pair["left"]["id"], pair["right"]["id"], pair["start"], pair["end"]),
    ).fetchone()[0]


def legacy_pairs(db, start, end):
    """Match lifetime evidence, then compare each direction within retained minutes."""
    start = _retained_start(db, start, end)
    pairs = []
    if start < end:
        rows = _legacy_rows(db, start, end)
        for left, right, up, down in _unique_matches(rows):
            first, last = _clip(db, left, start, end)
            other_first, other_last = _clip(db, right, start, end)
            amount = min(left["up"], right["up"]) + min(left["down"], right["down"])
            if amount < MB:
                continue
            begin, finish = min(first, other_first), max(last, other_last) + 60
            pairs.append(
                {
                    "start": begin,
                    "end": finish,
                    "service": service_for(left["host"]),
                    "process": left["process"],
                    "host": left["host"],
                    "node": left["node"],
                    "bytes": amount,
                    "reason": (
                        "两条未记录入站类型的 TCP 连接唯一匹配，首末观察各相差不超过 2 秒。"
                        f"无来源 IP 端整条连接比回环域名端多上传 {up} B、多下载 {down} B。"
                    ),
                    "left": left,
                    "right": right,
                }
            )
    return pairs


def _breakdown(pairs, key):
    groups = {}
    for pair in pairs:
        name = pair[key]
        if key == "host":
            name = name.lower().rstrip(".")
        row = groups.setdefault(
            name, {key: name, "pair_count": 0, "suspected_bytes": 0}
        )
        row["pair_count"] += 1
        row["suspected_bytes"] += pair["bytes"]
    return sorted(groups.values(), key=lambda row: -row["suspected_bytes"])


def audit(db, start, end, limit=10, *, page=0, service=None, host=None, verify=True):
    """Keep the audit totals and rankings independent of the evidence page."""
    pairs = legacy_pairs(db, start, end)
    selected = [
        p
        for p in pairs
        if (not service or p["service"] == service)
        and (not host or p["host"].lower().rstrip(".") == host.lower().rstrip("."))
    ]
    selected.sort(key=lambda pair: -pair["bytes"])
    visible = selected[page * limit : (page + 1) * limit]
    # The dashboard can show the first page without reading every historical minute.
    verify = verify or len(visible) == len(pairs)
    for pair in pairs if verify else visible:
        pair["minute_overlap_bytes"] = minute_overlap(db, pair)
    return {
        "suspected_bytes": sum(pair["bytes"] for pair in pairs),
        "minute_overlap_bytes": sum(pair["minute_overlap_bytes"] for pair in pairs)
        if verify
        else None,
        "pair_count": len(pairs),
        "services": _breakdown(pairs, "service"),
        "hosts": _breakdown(pairs, "host")[:10],
        "matched_count": len(selected),
        "matched_bytes": sum(pair["bytes"] for pair in selected),
        "pairs": visible,
    }


def _reason(role, attribution):
    if attribution == "internal":
        return "Mihomo 标记为 Inner，属于内部转发，无法确定上游应用。"
    if attribution == "unknown":
        return "未能唯一识别进程，目标域名只能用于辨认服务。"
    source = {
        "mihomo": "Mihomo 上报了该进程。",
        "socket-exact": "系统套接字的协议和两端地址、端口唯一匹配该进程。",
    }.get(attribution, "账本记录了该进程。")
    if role == "relay":
        return source + "该进程负责中转，无法从目标服务确定原始发起应用。"
    return source + "归属仅反映这条连接的进程。"


def explain(db, start, end, route, process=None, limit=10):
    """Group observed connection owners and services independently of each other."""
    from .queries import connection_source

    target = process.casefold() if process else None

    def selected(name):
        if target is None:
            return process_role(name) == "relay"
        return name.casefold() == target

    db.create_function("selected_process", 1, selected, deterministic=True)
    db.create_function("service_for", 1, service_for, deterministic=True)
    args = {"start": _retained_start(db, start, end), "end": end, "route": route}
    where = "selected_process(process)"
    if route != "ALL":
        where += " AND route=:route"
    source = connection_source(where, args)
    # Connection IDs are randomly ordered. Resolve them via the covering index,
    # then read the larger connection rows in storage order on a cold ledger.
    rows = db.execute(
        f"""
        SELECT c.process, c.attribution, c.inbound, c.route, c.node,
               service_for(COALESCE(NULLIF(c.host,''), c.ip)),
               SUM(t.up), SUM(t.down), COUNT(*)
        FROM (
            SELECT idx.rowid AS rid, x.up, x.down
            FROM ({source}) x CROSS JOIN connections idx ON idx.id=x.id
            ORDER BY idx.rowid
        ) t CROSS JOIN connections c ON c.rowid=t.rid
        GROUP BY 1,2,3,4,5,6
        """,
        args,
    )
    paths, services = {}, {}
    totals = {"up": 0, "down": 0, "connections": 0}
    for (
        name,
        attribution,
        inbound,
        actual_route,
        node,
        service,
        up,
        down,
        count,
    ) in rows:
        path = (name, attribution, inbound, actual_route, node)
        for group in (
            totals,
            paths.setdefault(path, {}),
            services.setdefault(service, {}),
        ):
            group["up"] = group.get("up", 0) + up
            group["down"] = group.get("down", 0) + down
            group["connections"] = group.get("connections", 0) + count

    def top(groups):
        return sorted(groups.items(), key=lambda x: -(x[1]["up"] + x[1]["down"]))[
            :limit
        ]

    result = []
    for (name, attribution, inbound, actual_route, node), traffic in top(paths):
        role = process_role(name)
        result.append(
            dict(
                process=name,
                role=role,
                attribution=attribution,
                inbound=inbound,
                route=actual_route,
                node=node,
                reason=_reason(role, attribution),
                **traffic,
            )
        )
    return dict(
        totals,
        paths=result,
        services=[
            dict(service=service, **traffic) for service, traffic in top(services)
        ],
    )
