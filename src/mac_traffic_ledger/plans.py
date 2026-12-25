"""Local monthly plan and point-in-time provider readings shared by UI and CLI."""

import json
import math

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


def current(db, directory, now, **overrides):
    settings, readings, source = _load(directory)
    return _calculate(
        db,
        now,
        {**settings, **overrides},
        readings,
        "overrides" if overrides else source,
    )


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
