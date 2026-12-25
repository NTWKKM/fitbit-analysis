"""Deterministic statistics over the daily table (agent writes narrative from these)."""

from __future__ import annotations

from statistics import fmean, pstdev
from typing import Any

# KPI resolver: (id, prefix, preferred substrings in order)
HIGHLIGHTS: list[tuple[str, str, tuple[str, ...]]] = [
    ("steps", "steps.", ("count",)),
    ("distance", "distance.", ("sum", "")),
    ("azm", "active-zone-minutes.", ("totalAzm", "totalSum", "sum", "")),
    ("calories", "total-calories.", ("sum", "kcal", "")),
    ("floors", "floors.", ("sum", "")),
    ("active_min", "active-minutes.", ("sum", "")),
    ("sedentary", "sedentary-period.", ("sum", "duration", "")),
    ("hr_avg", "heart-rate.", ("avg", "mean", "")),
    ("rhr", "daily-resting-heart-rate.", ("beatsPerMinute", "")),
    ("hrv", "daily-heart-rate-variability.", ("rmssd", "average", "")),
    ("resp", "daily-respiratory-rate.", ("breathsPerMinute", "average", "")),
    ("spo2", "daily-oxygen-saturation.", ("average", "percentage", "")),
    ("temp_delta", "daily-sleep-temperature-derivations.deltaFromBaselineCelsius", ("",)),
    ("vo2", "daily-vo2-max.", ("vo2Max", "")),
    ("sleep", "sleep.minutesAsleep", ("",)),
    ("sleep_eff", "sleep.efficiency", ("",)),
    ("sleep_deep", "sleep.stage.deep", ("",)),
    ("sleep_rem", "sleep.stage.rem", ("",)),
    ("sleep_light", "sleep.stage.light", ("",)),
    ("sleep_awake", "sleep.stage.awake", ("",)),
    ("bedtime", "sleep.bedtimeMin", ("",)),
]

_DERIVED_SUFFIXES = (".min", ".max", ".n")


def numeric_keys(days: list[dict]) -> list[str]:
    keys: set[str] = set()
    for d in days:
        for k, v in d["metrics"].items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                keys.add(k)
    return sorted(keys)


def resolve_highlights(keys: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for hid, prefix, prefs in HIGHLIGHTS:
        cands = [k for k in keys if k.startswith(prefix) and not k.endswith(_DERIVED_SUFFIXES)]
        for pref in prefs:
            hit = next((k for k in cands if pref.lower() in k.lower()), None)
            if hit:
                out[hid] = hit
                break
    return out


def _slope(ys: list[tuple[int, float]]) -> float | None:
    if len(ys) < 5:
        return None
    xs = [x for x, _ in ys]
    vs = [v for _, v in ys]
    mx, mv = fmean(xs), fmean(vs)
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return None
    return sum((x - mx) * (v - mv) for x, v in ys) / den


_CUMULATIVE_PREFIXES = (
    "steps.",
    "distance.",
    "total-calories.",
    "active-energy-burned.",
    "active-zone-minutes.",
    "active-minutes.",
    "floors.",
)


def metric_stats(
    days: list[dict], key: str, recent: int = 7, partial_today: str | None = None
) -> dict[str, Any]:
    series = [
        (i, float(d["metrics"][key]))
        for i, d in enumerate(days)
        if isinstance(d["metrics"].get(key), (int, float))
    ]
    is_cum = key.startswith(_CUMULATIVE_PREFIXES)
    stat_series = [
        (i, v)
        for i, v in series
        if not (is_cum and partial_today and days[i]["date"] == partial_today)
    ] or series
    vals = [v for _, v in stat_series]
    last_idx = len(days) - recent
    recent_vals = [v for i, v in stat_series if i >= last_idx]
    base_vals = [v for i, v in stat_series if i < last_idx]
    mean_all = fmean(vals) if vals else None
    sd = pstdev(vals) if len(vals) > 1 else 0.0
    anomalies = []
    if sd and len(vals) >= 7:
        for i, v in stat_series:
            if i >= last_idx and abs(v - mean_all) / sd > 2:
                anomalies.append(
                    {"date": days[i]["date"], "value": v, "z": round((v - mean_all) / sd, 2)}
                )
    r7 = fmean(recent_vals) if recent_vals else None
    base = fmean(base_vals) if base_vals else None
    all_vals = [v for _, v in series]
    return {
        "n": len(all_vals),
        "mean": _r(mean_all),
        "sd": _r(sd),
        "min": _r(min(vals)) if vals else None,
        "max": _r(max(vals)) if vals else None,
        "latest": _r(all_vals[-1]) if all_vals else None,
        "latestDate": days[series[-1][0]]["date"] if series else None,
        "mean7": _r(r7),
        "meanBaseline": _r(base),
        "delta7Pct": _r((r7 - base) / base * 100) if r7 is not None and base else None,
        "slopePerDay": _r(_slope(stat_series)),
        "anomalies": anomalies,
    }


def _r(v: float | None, nd: int = 3) -> float | None:
    return None if v is None else round(v, nd)


def analyze(
    days: list[dict],
    partial_today: str | None = None,
    *,
    steps_goal: int = 8000,
    azm_goal: int = 150,
) -> dict[str, Any]:
    keys = numeric_keys(days)
    stats = {
        k: metric_stats(days, k, partial_today=partial_today)
        for k in keys
        if not k.endswith(_DERIVED_SUFFIXES)
    }
    hl = resolve_highlights(keys)
    steps_key = hl.get("steps")
    goal_days = (
        sum(1 for d in days if (d["metrics"].get(steps_key) or 0) >= steps_goal)
        if steps_key
        else None
    )
    azm_key = hl.get("azm")
    azm_week = sum(d["metrics"].get(azm_key) or 0 for d in days[-7:]) if azm_key else None
    coverage = {
        "daysWithAnyData": sum(1 for d in days if d["metrics"]),
        "daysWithSleep": sum(1 for d in days if "sleep.minutesAsleep" in d["metrics"]),
        "exerciseSessions": sum(len(d["exercises"]) for d in days),
    }
    return {
        "highlights": hl,
        "stats": stats,
        "goals": {
            "stepsGoal": steps_goal,
            "stepsGoalDays": goal_days,
            "azmLast7": azm_week,
            "azmGoal": azm_goal,
        },
        "coverage": coverage,
    }


def _window_mean(
    days: list[dict], key: str, partial_today: str | None = None
) -> tuple[float | None, int]:
    is_cum = key.startswith(_CUMULATIVE_PREFIXES)
    vals = [
        float(d["metrics"][key])
        for d in days
        if isinstance(d["metrics"].get(key), (int, float))
        and not (is_cum and partial_today and d["date"] == partial_today)
    ]
    return (_r(fmean(vals)) if vals else None), len(vals)


def analyze_horizons(
    days: list[dict], monthly: list[dict], partial_today: str | None = None
) -> dict[str, Any]:
    """Compute Short (7/14d), Medium (30/90d), and Long (180/365d/All + monthly) summaries."""
    keys = numeric_keys(days)
    hl = resolve_highlights(keys)
    windows: dict[str, dict[str, Any]] = {}
    for label, span in (
        ("7d", 7),
        ("14d", 14),
        ("30d", 30),
        ("90d", 90),
        ("180d", 180),
        ("365d", 365),
    ):
        if not days:
            continue
        cur_slice = days[-span:]
        prev_slice = days[-2 * span : -span] if len(days) > span else []
        metrics_out: dict[str, Any] = {}
        for hid, key in hl.items():
            cur_m, cur_n = _window_mean(cur_slice, key, partial_today)
            prev_m, prev_n = (
                _window_mean(prev_slice, key, partial_today) if prev_slice else (None, 0)
            )
            delta = _r((cur_m - prev_m) / prev_m * 100) if (cur_m is not None and prev_m) else None
            if cur_n > 0:
                metrics_out[hid] = {
                    "key": key,
                    "mean": cur_m,
                    "n": cur_n,
                    "prevMean": prev_m,
                    "prevN": prev_n,
                    "deltaPct": delta,
                }
        windows[label] = {
            "start": cur_slice[0]["date"],
            "end": cur_slice[-1]["date"],
            "daysCovered": sum(1 for d in cur_slice if d["metrics"]),
            "exerciseSessions": sum(len(d["exercises"]) for d in cur_slice),
            "metrics": metrics_out,
        }

    all_metrics: dict[str, Any] = {}
    for hid, key in hl.items():
        m, n = _window_mean(days, key, partial_today)
        if n > 0:
            all_metrics[hid] = {"key": key, "mean": m, "n": n}

    return {
        "highlights": hl,
        "partialToday": partial_today,
        "short": {"7d": windows.get("7d"), "14d": windows.get("14d")},
        "medium": {"30d": windows.get("30d"), "90d": windows.get("90d")},
        "long": {
            "180d": windows.get("180d"),
            "365d": windows.get("365d"),
            "allTime": {
                "start": days[0]["date"] if days else None,
                "end": days[-1]["date"] if days else None,
                "totalDays": len(days),
                "daysCovered": sum(1 for d in days if d["metrics"]),
                "exerciseSessions": sum(len(d["exercises"]) for d in days),
                "metrics": all_metrics,
            },
        },
        "monthly": monthly,
    }
