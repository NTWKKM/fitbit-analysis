"""Normalize raw Google Health data points into a per-civil-day table.

Rules (see DESIGN.md):
- Missing data stays absent/null — never coerced to 0.
- Dates are the user's civil date: payload civil date > point utcOffset > TZ_NAME.
- Unknown numeric fields are kept generically as "<data-type>.<field.path>".
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from statistics import fmean
from typing import Any
from zoneinfo import ZoneInfo

from .catalog import DataTypeSpec

_SKIP_KEYS = {
    "interval",
    "sampleTime",
    "date",
    "civilStartTime",
    "civilEndTime",
    "startTime",
    "endTime",
    "metadata",
    "dataSource",
    "stages",
}
_OFFSET_RE = re.compile(r"^(-?\d+(?:\.\d+)?)s$")


def to_number(v: Any) -> float | int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v if math.isfinite(v) else None
    if isinstance(v, str):
        try:
            f = float(v)
        except ValueError:
            return None
        if not math.isfinite(f):
            return None
        return int(f) if f.is_integer() and "." not in v else f
    return None


def flatten_numeric(obj: Any, prefix: str = "") -> dict[str, float | int]:
    out: dict[str, float | int] = {}
    if not isinstance(obj, dict):
        return out
    for k, v in obj.items():
        if k in _SKIP_KEYS:
            continue
        path = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            out.update(flatten_numeric(v, path))
        else:
            n = to_number(v)
            if n is not None:
                out[path] = n
    return out


def civil_date(d: Any) -> str | None:
    if isinstance(d, dict) and all(k in d for k in ("year", "month", "day")):
        try:
            return date(int(d["year"]), int(d["month"]), int(d["day"])).isoformat()
        except (TypeError, ValueError):
            return None
    return None


def parse_offset(raw: Any) -> timedelta | None:
    if isinstance(raw, str):
        m = _OFFSET_RE.match(raw)
        if m:
            return timedelta(seconds=float(m.group(1)))
    return None


def to_local(ts: Any, offset: Any, tz: ZoneInfo) -> datetime | None:
    if not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    off = parse_offset(offset)
    return dt.astimezone(timezone(off)) if off is not None else dt.astimezone(tz)


def _sample_date(body: dict, tz: ZoneInfo) -> str | None:
    st = body.get("sampleTime", {})
    if not isinstance(st, dict):
        return None
    cd = civil_date((st.get("civilTime") or {}).get("date"))
    if cd:
        return cd
    loc = to_local(st.get("physicalTime"), st.get("utcOffset"), tz)
    return loc.date().isoformat() if loc else None


def _interval_local(body: dict, tz: ZoneInfo, edge: str = "start") -> datetime | None:
    iv = body.get("interval", {})
    if not isinstance(iv, dict):
        return None
    return to_local(iv.get(f"{edge}Time"), iv.get(f"{edge}UtcOffset"), tz)


# ---------------- per-record-type normalizers ----------------

Day = dict[str, Any]


def _rollup(spec: DataTypeSpec, points: list[dict]) -> dict[str, Day]:
    out: dict[str, Day] = defaultdict(dict)
    for p in points:
        d = civil_date((p.get("civilStartTime") or {}).get("date"))
        body = p.get(spec.camel)
        if not d or not isinstance(body, dict):
            continue
        vals = flatten_numeric(body)
        for k, v in vals.items():
            out[d][f"{spec.name}.{k}"] = v
        if spec.name == "active-zone-minutes":
            zone_vals = [
                vals[k]
                for k in ("sumInFatBurnHeartZone", "sumInCardioHeartZone", "sumInPeakHeartZone")
                if k in vals
            ]
            if zone_vals and "totalSum" not in vals:
                out[d]["active-zone-minutes.totalAzm"] = sum(zone_vals)
    return out


def _daily(spec: DataTypeSpec, points: list[dict]) -> dict[str, Day]:
    out: dict[str, Day] = defaultdict(dict)
    for p in points:
        body = p.get(spec.camel)
        if not isinstance(body, dict):
            continue
        d = civil_date(body.get("date"))
        if not d:
            continue
        vals = flatten_numeric(body)
        for k, v in vals.items():
            out[d][f"{spec.name}.{k}"] = v
        if spec.name == "daily-sleep-temperature-derivations":
            n, b = vals.get("nightlyTemperatureCelsius"), vals.get("baselineTemperatureCelsius")
            if n is not None and b is not None:
                out[d][f"{spec.name}.deltaFromBaselineCelsius"] = round(n - b, 3)
    return out


def _samples(spec: DataTypeSpec, points: list[dict], tz: ZoneInfo) -> dict[str, Day]:
    buckets: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for p in points:
        body = p.get(spec.camel)
        if not isinstance(body, dict):
            continue
        d = _sample_date(body, tz)
        if not d:
            continue
        for k, v in flatten_numeric(body).items():
            buckets[d][k].append(float(v))
    out: dict[str, Day] = defaultdict(dict)
    for d, fields in buckets.items():
        for k, vs in fields.items():
            out[d][f"{spec.name}.{k}"] = round(fmean(vs), 3)
            if len(vs) > 1:
                out[d][f"{spec.name}.{k}.min"] = min(vs)
                out[d][f"{spec.name}.{k}.max"] = max(vs)
        out[d][f"{spec.name}.n"] = max(len(vs) for vs in fields.values())
    return out


def _intervals(spec: DataTypeSpec, points: list[dict], tz: ZoneInfo) -> dict[str, Day]:
    out: dict[str, Day] = defaultdict(dict)
    for p in points:
        body = p.get(spec.camel)
        if not isinstance(body, dict):
            continue
        loc = _interval_local(body, tz)
        if not loc:
            continue
        d = loc.date().isoformat()
        out[d][f"{spec.name}.n"] = out[d].get(f"{spec.name}.n", 0) + 1
        for k, v in flatten_numeric(body).items():
            key = f"{spec.name}.{k}"
            out[d][key] = out[d].get(key, 0) + v
    return out


def _minutes(v: Any) -> float | None:
    n = to_number(v)
    return float(n) if n is not None else None


def _sleep(points: list[dict], tz: ZoneInfo) -> dict[str, Day]:
    """Attribute each sleep session to the civil date of wake-up."""
    out: dict[str, Day] = defaultdict(dict)
    for p in points:
        body = p.get("sleep")
        if not isinstance(body, dict):
            continue
        end, start = _interval_local(body, tz, "end"), _interval_local(body, tz, "start")
        if not end:
            continue
        d = end.date().isoformat()
        summary = body.get("summary", {}) if isinstance(body.get("summary"), dict) else {}
        meta = body.get("metadata", {}) if isinstance(body.get("metadata"), dict) else {}
        asleep = _minutes(summary.get("minutesAsleep"))
        in_period = _minutes(summary.get("minutesInSleepPeriod"))
        is_main = bool(meta.get("mainSleep", True))
        day = out[d]
        if not is_main:
            day["sleep.napMinutes"] = day.get("sleep.napMinutes", 0) + (asleep or 0)
            continue
        if asleep is not None:
            day["sleep.minutesAsleep"] = day.get("sleep.minutesAsleep", 0) + asleep
        if in_period is not None:
            day["sleep.minutesInSleepPeriod"] = day.get("sleep.minutesInSleepPeriod", 0) + in_period
        for key in ("minutesAwake", "minutesToFallAsleep", "minutesAfterWakeUp"):
            m = _minutes(summary.get(key))
            if m is not None:
                day[f"sleep.{key}"] = day.get(f"sleep.{key}", 0) + m
        for st in summary.get("stagesSummary", []) or []:
            if isinstance(st, dict) and isinstance(st.get("type"), str):
                m = _minutes(st.get("minutes"))
                if m is not None:
                    k = f"sleep.stage.{st['type'].lower()}"
                    day[k] = day.get(k, 0) + m
        if start:
            # bedtime as minutes from 18:00 previous evening — keeps midnight crossings continuous
            day["sleep.bedtimeMin"] = (start.hour * 60 + start.minute - 18 * 60) % (24 * 60)
            day["sleep.bedtime"] = start.strftime("%H:%M")
        day["sleep.waketime"] = end.strftime("%H:%M")
        day["sleep.waketimeMin"] = end.hour * 60 + end.minute
        if day.get("sleep.minutesAsleep") and day.get("sleep.minutesInSleepPeriod"):
            day["sleep.efficiency"] = round(
                day["sleep.minutesAsleep"] / day["sleep.minutesInSleepPeriod"], 3
            )
    return out


def _exercise(points: list[dict], tz: ZoneInfo) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for p in points:
        body = p.get("exercise")
        if not isinstance(body, dict):
            continue
        start, end = _interval_local(body, tz), _interval_local(body, tz, "end")
        if not start:
            continue
        dur = round((end - start).total_seconds() / 60, 1) if end else None
        out[start.date().isoformat()].append(
            {
                "id": p.get("name") or p.get("dataPointName") or "",
                "type": str(body.get("exerciseType", "UNKNOWN")),
                "start": start.strftime("%H:%M"),
                "durationMin": dur,
                "metrics": flatten_numeric(body.get("metricsSummary", {})),
                "manual": (p.get("dataSource") or {}).get("recordingMethod") == "MANUAL",
            }
        )
    return out


def _events(spec: DataTypeSpec, points: list[dict], tz: ZoneInfo) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for p in points:
        body = p.get(spec.camel)
        if not isinstance(body, dict):
            continue
        start = _interval_local(body, tz)
        if not start:
            continue
        info = {k: v for k, v in body.items() if isinstance(v, (str, int, float))}
        out[start.date().isoformat()].append(
            {
                "id": p.get("name") or p.get("dataPointName") or "",
                "dataType": spec.name,
                "time": start.strftime("%H:%M"),
                **info,
            }
        )
    return out


# ---------------- assembly ----------------


def build_days(
    start: date, end: date, raw: dict[str, list[dict]], specs: dict[str, DataTypeSpec], tz_name: str
) -> list[dict]:
    tz = ZoneInfo(tz_name)
    metrics: dict[str, Day] = defaultdict(dict)
    exercises: dict[str, list[dict]] = {}
    events: dict[str, list[dict]] = {}

    for name, points in raw.items():
        spec = specs[name]
        if name == "sleep":
            part = _sleep(points, tz)
        elif name == "exercise":
            exercises = _exercise(points, tz)
            continue
        elif spec.record == "session" and spec.method == "list":
            events = _events(spec, points, tz)
            continue
        elif spec.method == "rollup":
            part = _rollup(spec, points)
        elif spec.record == "daily":
            part = _daily(spec, points)
        elif spec.record == "sample":
            part = _samples(spec, points, tz)
        else:
            part = _intervals(spec, points, tz)
        for d, vals in part.items():
            metrics[d].update(vals)

    days, cur = [], start
    while cur < end:
        k = cur.isoformat()
        days.append(
            {
                "date": k,
                "metrics": metrics.get(k, {}),
                "exercises": exercises.get(k, []),
                "events": events.get(k, []),
            }
        )
        cur += timedelta(days=1)
    return days
