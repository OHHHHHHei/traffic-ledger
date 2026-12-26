"""Local monthly plan and point-in-time provider readings shared by UI and CLI."""

import json
import math
from collections import Counter

from . import audit, periods
from .insights import MB, budget

DEFAULTS = {"quota_mb": 300000, "reset_day": 1, "rates": {}}
FILENAME = "budget.json"


def _load(directory):
    try:
        saved = json.loads((directory / FILENAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return dict(DEFAULTS), {}, "defaults"
    return saved["settings"], saved.get("readings", {}), "saved"


def _calculate(db, now, settings, readings, source):
    result = budget(db, now, **settings)
    reading = readings.get(str(result["start"]))
    if reading and reading["end"] != result["end"]:
        reading = None
    return dict(result, settings=settings, settings_source=source, reading=reading)


def _review(db, plan, now):
    """What if only the domain leg counted for traffic seen in the same minute?"""
    start = plan["start"]
    end = min(plan["end"], int(now) // 60 * 60 + 60)
    pairs = audit.legacy_pairs(db, start, end)
    by_node = Counter()
    for pair in pairs:
        by_node[pair["right"]["node"]] += audit.minute_overlap(db, pair)
    overlap = sum(by_node.values())
    # Apply the same per-node rounding and 1× fallback as the original plan.
    estimated = plan["uncovered"]
    for node in plan["nodes"]:
        total = node["total"] - by_node.pop(node["node"], 0)
        estimated += round(total * node["rate"])
    estimated -= sum(by_node.values())
    return {
        "start": start,
        "end": end,
        "pair_count": len(pairs),
        "suspected_bytes": sum(p["bytes"] for p in pairs),
        "minute_overlap_bytes": overlap,
        "actual": plan["actual"] - overlap,
        "estimated": estimated,
        "remaining": round(plan["quota_mb"] * MB) - estimated,
        "coverage": periods.coverage(db, start, end, now),
    }


def current(db, directory, now, *, review=False, **overrides):
    settings, readings, source = _load(directory)
    plan = _calculate(
        db,
        now,
        {**settings, **overrides},
        readings,
        "overrides" if overrides else source,
    )
    if review:
        plan["review"] = _review(db, plan, now)
    return plan


def save(db, directory, now, request):
    """Update settings independently of the collector's long SQLite write transaction."""
    if not isinstance(request, dict) or not DEFAULTS.keys() <= request.keys():
        raise ValueError("请提供月额度、重置日和节点倍率")
    settings = {k: request[k] for k in DEFAULTS}
    if (
        type(settings["quota_mb"]) not in (int, float)
        or type(settings["reset_day"]) is not int
        or not isinstance(settings["rates"], dict)
    ):
        raise ValueError("套餐设置格式错误")
    _, readings, _ = _load(directory)
    result = _calculate(db, now, settings, readings, "saved")
    cycle = str(result["start"])
    if "provider_mb" in request:
        amount = request["provider_mb"]
        if amount is None:
            readings.pop(cycle, None)
        else:
            if (
                type(amount) not in (int, float)
                or not math.isfinite(amount)
                or amount < 0
            ):
                raise ValueError("请填写非负的服务商用量")
            provider = round(amount * MB)
            local = result["estimated"]
            readings[cycle] = {
                "as_of": int(now),
                "end": result["end"],
                "provider": provider,
                "local": local,
                "difference": provider - local,
            }
        result["reading"] = readings.get(cycle)
    path = directory / FILENAME
    pending = path.with_suffix(".tmp")
    pending.write_text(
        json.dumps({"settings": settings, "readings": readings}, ensure_ascii=False),
        encoding="utf-8",
    )
    pending.replace(path)
    return result
