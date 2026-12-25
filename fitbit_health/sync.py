"""Resumable full backfill, incremental daily sync, and multi-horizon view builder."""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from . import analyze as an
from .catalog import BY_NAME, DATA_TYPES, DataTypeSpec
from .client import ApiError, HealthClient, build_filter
from .config import DATA_DIR, load_goals
from .insights import build_personal
from .normalize import build_days
from .store import HealthStore, read_raw_month, write_raw_month


def _offset_str(tz: ZoneInfo) -> str:
    off = datetime.now(tz).utcoffset() or timedelta(0)
    mins = int(off.total_seconds() // 60)
    sign = "+" if mins >= 0 else "-"
    return f"{sign}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"


def month_windows_backward(today: date, max_years: int = 5) -> list[tuple[str, date, date]]:
    """Return calendar-month [start, end_exclusive) windows walking backward from today."""
    out: list[tuple[str, date, date]] = []
    y, m = today.year, today.month
    total_months = max_years * 12 + 1
    for i in range(total_months):
        start = date(y, m, 1)
        if i == 0:
            end = today + timedelta(days=1)
        else:
            ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
            end = date(ny, nm, 1)
        out.append((f"{y:04d}-{m:02d}", start, end))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out


def _fetch_range(
    client: HealthClient, spec: DataTypeSpec, start: date, end: date, offset: str
) -> list[dict]:
    if spec.method == "rollup":
        return client.daily_rollup(spec, start, end)
    return client.list_points(spec, build_filter(spec, start, end, offset))


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def import_legacy_raw(store: HealthStore, tz_name: str, data_dir: Path = DATA_DIR) -> int:
    """Import legacy flat data/raw/<type>.json files into SQLite once."""
    raw_dir = data_dir / "raw"
    if not raw_dir.exists():
        return 0
    raw: dict[str, list[dict]] = {}
    for p in sorted(raw_dir.glob("*.json")):
        name = p.stem
        if name not in BY_NAME:
            continue
        try:
            pts = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if isinstance(pts, list) and pts:
            raw[name] = pts
    if not raw:
        return 0

    tz = ZoneInfo(tz_name)
    now_iso = datetime.now(tz).isoformat(timespec="seconds")
    today = datetime.now(tz).date()
    days = build_days(today - timedelta(days=90), today + timedelta(days=1), raw, BY_NAME, tz_name)
    populated = [d for d in days if d["metrics"] or d["exercises"] or d["events"]]
    if populated:
        store.upsert_days(populated, now_iso)
        lo, hi = populated[0]["date"], populated[-1]["date"]
        for name, pts in raw.items():
            store.update_sync_state(
                name, earliest_date=lo, latest_date=hi, last_sync_at=now_iso, add_points=len(pts)
            )
    return len(populated)


def _point_key(p: dict[str, Any]) -> str:
    if p.get("name") or p.get("dataPointName"):
        return str(p.get("name") or p.get("dataPointName"))
    civ = (p.get("civilStartTime") or {}).get("date")
    if isinstance(civ, dict):
        return f"civ:{civ.get('year')}-{civ.get('month')}-{civ.get('day')}"
    return json.dumps(p, sort_keys=True, ensure_ascii=False)


def _merge_raw_month(data_type: str, ym: str, new_pts: list[dict], raw_dir: Path) -> list[dict]:
    existing = read_raw_month(data_type, ym, raw_dir)
    if not existing:
        return new_pts
    merged = {_point_key(p): p for p in existing}
    for p in new_pts:
        merged[_point_key(p)] = p
    return list(merged.values())


def run_sync(
    client: HealthClient,
    store: HealthStore,
    tz_name: str,
    *,
    overlap_days: int = 3,
    initial_days: int = 30,
    types: Optional[list[str]] = None,
    data_dir: Path = DATA_DIR,
    today: Optional[date] = None,
) -> dict[str, Any]:
    """Incremental daily sync: fetches [latest_date - overlap_days, today + 1) per type."""
    tz = ZoneInfo(tz_name)
    today = today or datetime.now(tz).date()
    end = today + timedelta(days=1)
    started_at = datetime.now(tz).isoformat(timespec="seconds")
    offset = _offset_str(tz)
    specs = [BY_NAME[t] for t in types] if types else list(DATA_TYPES)
    raw_dir = data_dir / "raw"
    total_pts = 0
    errors: dict[str, str] = {}
    earliest_sync = today

    for spec in specs:
        st = store.get_sync_state(spec.name)
        if st.get("latest_date"):
            start = min(date.fromisoformat(st["latest_date"]), today) - timedelta(days=overlap_days)
        elif st.get("last_sync_at") or st.get("backfill_done"):
            start = today - timedelta(days=overlap_days)
        else:
            start = end - timedelta(days=initial_days)
        if start < earliest_sync:
            earliest_sync = start
        try:
            pts = _fetch_range(client, spec, start, end, offset)
        except ApiError as e:
            err = f"{e.status} {e.reason}".strip()
            errors[spec.name] = err
            store.update_sync_state(spec.name, last_sync_at=started_at, last_error=err)
            print(f"  ✗ {spec.name:38s} {err}", file=sys.stderr)
            continue

        total_pts += len(pts)
        now_iso = datetime.now(tz).isoformat(timespec="seconds")
        if pts:
            ym = today.strftime("%Y-%m")
            merged = _merge_raw_month(spec.name, ym, pts, raw_dir)
            write_raw_month(spec.name, ym, merged, raw_dir)
            day_rows = build_days(start, end, {spec.name: pts}, BY_NAME, tz_name)
            non_empty = [d for d in day_rows if d["metrics"] or d["exercises"] or d["events"]]
            if non_empty:
                store.upsert_days(non_empty, now_iso)
                store.update_sync_state(
                    spec.name,
                    earliest_date=non_empty[0]["date"],
                    latest_date=non_empty[-1]["date"],
                    last_sync_at=now_iso,
                    add_points=len(pts),
                    last_error=None,
                )
            else:
                store.update_sync_state(spec.name, last_sync_at=now_iso, last_error=None)
        else:
            store.update_sync_state(spec.name, last_sync_at=now_iso, last_error=None)
        print(f"  {'✓' if pts else '·'} {spec.name:38s} {len(pts)} points ({start} → {today})")

    finished_at = datetime.now(tz).isoformat(timespec="seconds")
    store.record_run(
        "sync",
        started_at,
        finished_at,
        earliest_sync.isoformat(),
        today.isoformat(),
        total_pts,
        errors,
    )
    views = build_views(store, tz_name, data_dir=data_dir, today=today)
    return {"points": total_pts, "errors": errors, "views": views}


def run_backfill(
    client: HealthClient,
    store: HealthStore,
    tz_name: str,
    *,
    max_years: int = 5,
    empty_stop: int = 6,
    types: Optional[list[str]] = None,
    reset: bool = False,
    data_dir: Path = DATA_DIR,
    today: Optional[date] = None,
) -> dict[str, Any]:
    """Resumable month-by-month backward backfill (stops after `empty_stop` consecutive empty months)."""
    tz = ZoneInfo(tz_name)
    today = today or datetime.now(tz).date()
    started_at = datetime.now(tz).isoformat(timespec="seconds")
    offset = _offset_str(tz)
    specs = [BY_NAME[t] for t in types] if types else list(DATA_TYPES)
    windows = month_windows_backward(today, max_years=max_years)
    raw_dir = data_dir / "raw"
    total_pts = 0
    errors: dict[str, str] = {}

    for spec in specs:
        st = store.get_sync_state(spec.name)
        if not reset and st.get("backfill_done"):
            print(f"  ✓ {spec.name:38s} (backfill done, earliest={st.get('earliest_date') or '-'})")
            continue
        cursor = None if reset else st.get("backfill_cursor")
        streak = 0 if reset else int(st.get("empty_streak") or 0)
        type_pts = 0

        for ym, start, end in windows:
            if cursor and ym >= cursor:
                continue  # already processed this or newer month
            try:
                pts = _fetch_range(client, spec, start, end, offset)
            except ApiError as e:
                err = f"{e.status} {e.reason}".strip()
                errors[f"{spec.name}@{ym}"] = err
                store.update_sync_state(spec.name, last_error=err)
                print(f"  ✗ {spec.name:38s} {ym} {err}", file=sys.stderr)
                break

            now_iso = datetime.now(tz).isoformat(timespec="seconds")
            if pts:
                streak = 0
                type_pts += len(pts)
                total_pts += len(pts)
                write_raw_month(spec.name, ym, pts, raw_dir)
                day_rows = build_days(start, end, {spec.name: pts}, BY_NAME, tz_name)
                non_empty = [d for d in day_rows if d["metrics"] or d["exercises"] or d["events"]]
                if non_empty:
                    store.upsert_days(non_empty, now_iso)
                    store.update_sync_state(
                        spec.name,
                        earliest_date=non_empty[0]["date"],
                        latest_date=non_empty[-1]["date"],
                        backfill_cursor=ym,
                        empty_streak=0,
                        last_sync_at=now_iso,
                        add_points=len(pts),
                        last_error=None,
                    )
                else:
                    store.update_sync_state(
                        spec.name,
                        backfill_cursor=ym,
                        empty_streak=0,
                        last_sync_at=now_iso,
                        last_error=None,
                    )
                print(f"  ✓ {spec.name:38s} {ym} {len(pts)} points", flush=True)
            else:
                streak += 1
                done = 1 if streak >= empty_stop else 0
                store.update_sync_state(
                    spec.name,
                    backfill_cursor=ym,
                    backfill_done=done,
                    empty_streak=streak,
                    last_sync_at=now_iso,
                    last_error=None,
                )
                if done:
                    print(
                        f"  · {spec.name:38s} stopped at {ym} ({empty_stop} empty months, total={type_pts})",
                        flush=True,
                    )
                    break
        else:
            store.update_sync_state(spec.name, backfill_done=1)
            print(f"  ✓ {spec.name:38s} reached {max_years}y limit (total={type_pts})", flush=True)

    finished_at = datetime.now(tz).isoformat(timespec="seconds")
    lo, hi = store.date_bounds()
    store.record_run("backfill", started_at, finished_at, lo or "", hi or "", total_pts, errors)
    views = build_views(store, tz_name, data_dir=data_dir, today=today)
    return {"points": total_pts, "errors": errors, "views": views}


def build_views(
    store: HealthStore,
    tz_name: str,
    *,
    data_dir: Path = DATA_DIR,
    today: Optional[date] = None,
) -> dict[str, Any]:
    """Generate lightweight data/views/summary.json (multi-horizon) and data/views/daily.json."""
    tz = ZoneInfo(tz_name)
    today = today or datetime.now(tz).date()
    today_iso = today.isoformat()
    now_iso = datetime.now(tz).isoformat(timespec="seconds")

    all_days = store.load_days()
    states = store.all_sync_states()
    types_with_data = sorted(s["data_type"] for s in states if (s.get("total_points") or 0) > 0)
    types_empty = sorted(
        s["data_type"]
        for s in states
        if (s.get("total_points") or 0) == 0 and not s.get("last_error")
    )
    types_failed = {s["data_type"]: s["last_error"] for s in states if s.get("last_error")}

    keys = an.numeric_keys(all_days)
    hl = an.resolve_highlights(keys)
    monthly = store.load_monthly_aggregates(list(hl.values()) if hl else None)
    horizons = an.analyze_horizons(all_days, monthly, partial_today=today_iso)

    meta = {
        "generatedAt": now_iso,
        "tz": tz_name,
        "start": all_days[0]["date"] if all_days else None,
        "endExclusive": (today + timedelta(days=1)).isoformat(),
        "days": len(all_days),
        "partialToday": today_iso,
        "typesWithData": types_with_data,
        "typesEmpty": types_empty,
        "typesFailed": types_failed,
        "dbCounts": store.counts(),
    }

    goals = load_goals(data_dir / "goals.json")
    personal = build_personal(all_days, today_iso, goals=goals)
    personal_summary: dict[str, Any] = {}
    for k, v in personal.items():
        if k == "daily":
            continue
        if k == "trainingLoad" and isinstance(v, dict):
            personal_summary[k] = {sk: sv for sk, sv in v.items() if sk != "acwrSeries"}
        elif k == "sleep" and isinstance(v, dict):
            sl_copy = dict(v)
            if isinstance(sl_copy.get("debt"), dict):
                sl_copy["debt"] = {dk: dv for dk, dv in sl_copy["debt"].items() if dk != "series"}
            personal_summary[k] = sl_copy
        else:
            personal_summary[k] = v

    summary = {
        "meta": meta,
        "goals": goals.to_dict(),
        "horizons": horizons,
        "personal": personal_summary,
    }
    views_dir = data_dir / "views"
    _write_json(views_dir / "summary.json", summary)

    # Dashboard daily view (last 90 days daily detail + all-time monthly + multi-horizon)
    recent_days = all_days[-90:] if len(all_days) > 90 else all_days
    daily_view = {
        "meta": {
            **meta,
            "start": recent_days[0]["date"] if recent_days else None,
            "days": len(recent_days),
        },
        "goals": goals.to_dict(),
        "days": recent_days,
        "analysis": an.analyze(
            recent_days,
            partial_today=today_iso,
            steps_goal=goals.steps_goal,
            azm_goal=goals.azm_weekly_goal,
        ),
        "horizons": horizons,
        "personal": personal,
    }
    _write_json(views_dir / "daily.json", daily_view)
    # Keep legacy data/daily.json updated for backward compatibility
    _write_json(data_dir / "daily.json", daily_view)
    return {"summary": str(views_dir / "summary.json"), "daily": str(views_dir / "daily.json")}
