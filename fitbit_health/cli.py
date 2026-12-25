"""CLI: python3 -m fitbit_health {login|fetch|sync|backfill|views|status|brief|save-insight|compare|render}."""

from __future__ import annotations

import argparse
import calendar
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import analyze as an
from . import sync as sync_mod
from .auth import AuthError, TokenProvider, load_token, run_loopback_flow
from .catalog import BY_NAME, DATA_TYPES, SCOPES
from .client import ApiError, HealthClient, build_filter
from .config import DATA_DIR, TEMPLATES_DIR, ConfigError, get_settings
from .normalize import build_days
from .store import HealthStore


def token_expiry_warning(
    tok: dict[str, Any] | None, *, now_ts: float | None = None, warn_hours: float = 48.0
) -> str | None:
    """Return a Thai warning if the OAuth refresh token is expired or expires within warn_hours."""
    if not tok:
        return "ยังไม่ได้ login — รัน: python3 -m fitbit_health login"
    rexp = tok.get("refresh_expires_at")
    if not isinstance(rexp, (int, float)):
        return None
    now = datetime.now().timestamp() if now_ts is None else now_ts
    hours_left = (rexp - now) / 3600.0
    if hours_left <= 0:
        return "⚠️ Refresh token หมดอายุแล้ว — รัน: python3 -m fitbit_health login"
    if hours_left <= warn_hours:
        return (
            f"⚠️ Refresh token ใกล้หมดอายุ (เหลือ ~{hours_left / 24:.1f} วัน) — "
            "แนะนำรัน python3 -m fitbit_health login ล่วงหน้า"
        )
    return None


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _offset_str(tz: ZoneInfo) -> str:
    off = datetime.now(tz).utcoffset() or timedelta(0)
    mins = int(off.total_seconds() // 60)
    sign = "+" if mins >= 0 else "-"
    return f"{sign}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"


def cmd_login(_: argparse.Namespace) -> int:
    settings = get_settings()
    print(f"Redirect URI ที่ต้องลงทะเบียนใน Cloud Console: {settings.redirect_uri}")
    token = run_loopback_flow(settings, SCOPES)
    granted = set(token.get("scope", "").split())
    missing = [s for s in SCOPES if s not in granted]
    print("✅ Login สำเร็จ — token ถูกเก็บที่ .secrets/token.json (0600)")
    if missing:
        print("⚠️  scope ที่ไม่ได้รับอนุญาต (ข้อมูลส่วนนี้จะถูกข้าม):")
        for s in missing:
            print("   -", s)
    return 0


def fetch(days: int, out_dir: Path = DATA_DIR) -> dict[str, Any]:
    settings = get_settings()
    tz = ZoneInfo(settings.tz_name)
    client = HealthClient(TokenProvider(settings))
    end = datetime.now(tz).date() + timedelta(days=1)  # exclusive; includes today (partial)
    start = end - timedelta(days=days)
    raw: dict[str, list[dict]] = {}
    failed: dict[str, str] = {}
    offset = _offset_str(tz)
    for spec in DATA_TYPES:
        try:
            if spec.method == "rollup":
                pts = client.daily_rollup(spec, start, end)
            else:
                pts = client.list_points(spec, build_filter(spec, start, end, offset))
        except ApiError as e:
            failed[spec.name] = f"{e.status} {e.reason}".strip()
            print(f"  ✗ {spec.name:38s} {failed[spec.name]}", file=sys.stderr)
            continue
        raw[spec.name] = pts
        _write_json(out_dir / "raw" / f"{spec.name}.json", pts)
        print(f"  {'✓' if pts else '·'} {spec.name:38s} {len(pts)} points")

    day_rows = build_days(start, end, raw, BY_NAME, settings.tz_name)
    result = {
        "meta": {
            "generatedAt": datetime.now(tz).isoformat(timespec="seconds"),
            "tz": settings.tz_name,
            "start": start.isoformat(),
            "endExclusive": end.isoformat(),
            "days": days,
            "typesWithData": sorted(k for k, v in raw.items() if v),
            "typesEmpty": sorted(k for k, v in raw.items() if not v),
            "typesFailed": failed,
        },
        "days": day_rows,
        "analysis": an.analyze(day_rows),
    }
    _write_json(out_dir / "daily.json", result)
    return result


def cmd_fetch(args: argparse.Namespace) -> int:
    res = fetch(args.days)
    m = res["meta"]
    print(
        f"\nบันทึก data/daily.json — {m['start']} ถึง {m['endExclusive']} (ไม่รวม), "
        f"มีข้อมูล {len(m['typesWithData'])} types, ว่าง {len(m['typesEmpty'])}, "
        f"ล้มเหลว {len(m['typesFailed'])}"
    )
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    settings = get_settings()
    client = HealthClient(TokenProvider(settings))
    types = [t.strip() for t in args.types.split(",") if t.strip()] if args.types else None
    with HealthStore(DATA_DIR / "health.db") as store:
        if store.counts()["metric_rows"] == 0:
            imported = sync_mod.import_legacy_raw(store, settings.tz_name, DATA_DIR)
            if imported:
                print(f"นำเข้าข้อมูลเดิม {imported} วันเข้า data/health.db แล้ว")
        res = sync_mod.run_sync(
            client,
            store,
            settings.tz_name,
            overlap_days=args.overlap_days,
            types=types,
            data_dir=DATA_DIR,
        )
    print(
        f"\nซิงก์เสร็จสิ้น — ดึงเพิ่ม {res['points']} points, ล้มเหลว {len(res['errors'])}, "
        f"อัปเดต {res['views']['summary']}"
    )
    if warn := token_expiry_warning(load_token()):
        print(warn, file=sys.stderr)
    return 0


def cmd_backfill(args: argparse.Namespace) -> int:
    settings = get_settings()
    client = HealthClient(TokenProvider(settings))
    types = [t.strip() for t in args.types.split(",") if t.strip()] if args.types else None
    with HealthStore(DATA_DIR / "health.db") as store:
        res = sync_mod.run_backfill(
            client,
            store,
            settings.tz_name,
            max_years=args.max_years,
            empty_stop=args.empty_stop,
            types=types,
            reset=args.reset,
            data_dir=DATA_DIR,
        )
    print(
        f"\nBackfill เสร็จสิ้น — ดึงเพิ่ม {res['points']} points, ล้มเหลว {len(res['errors'])}, "
        f"อัปเดต {res['views']['summary']}"
    )
    return 0


def cmd_views(_: argparse.Namespace) -> int:
    settings = get_settings()
    with HealthStore(DATA_DIR / "health.db") as store:
        if store.counts()["metric_rows"] == 0:
            sync_mod.import_legacy_raw(store, settings.tz_name, DATA_DIR)
        views = sync_mod.build_views(store, settings.tz_name, data_dir=DATA_DIR)
    print("อัปเดต views:", views["summary"], "และ", views["daily"])
    return 0


def cmd_status(_: argparse.Namespace) -> int:
    tok = load_token()
    if not tok:
        print("ยังไม่ได้ login — รัน: python3 -m fitbit_health login")
    else:
        now = datetime.now().timestamp()
        rexp = tok.get("refresh_expires_at")
        left = f"{(rexp - now) / 86400:.1f} วัน" if rexp else "ไม่ระบุ"
        print(f"Token: มี refresh token, หมดอายุอีก ~{left}")
        if warn := token_expiry_warning(tok, now_ts=now):
            print(warn)
    db_path = DATA_DIR / "health.db"
    if db_path.exists():
        with HealthStore(db_path) as store:
            lo, hi = store.date_bounds()
            c = store.counts()
            states = store.all_sync_states()
            done = sum(1 for s in states if s.get("backfill_done"))
            print(
                f"SQLite (data/health.db): {lo or '-'} → {hi or '-'} | "
                f"{c['days']} วัน, {c['metrics']} metrics, {c['exercises']} exercises, {c['sync_runs']} runs"
            )
            print(f"Backfill: เสร็จแล้ว {done}/{len(DATA_TYPES)} types")
            errs = {s["data_type"]: s["last_error"] for s in states if s.get("last_error")}
            if errs:
                print("ล้มเหลว:", json.dumps(errs, ensure_ascii=False))
    else:
        path = DATA_DIR / "daily.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            m, cov = data["meta"], data["analysis"]["coverage"]
            print(f"ข้อมูลล่าสุด (legacy): {m['generatedAt']} | {m['start']} → {m['endExclusive']}")
            print(f"วันที่มีข้อมูล {cov['daysWithAnyData']}/{m['days']}, มีการนอน {cov['daysWithSleep']}")
    return 0


# ---------------- render ----------------


def _safe_json(obj: Any) -> str:
    return (
        json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        .replace("</", "<\\/")
        .replace("<!--", "<\\!--")
    )


def load_insights(path: Path) -> dict[str, Any]:
    """Defensive parse of agent-written insights (boundary validation)."""
    if not path.exists():
        return {
            "summary": "",
            "easySummary": "",
            "easyBullets": [],
            "items": [],
            "recommendations": [],
            "watchList": [],
        }
    data = json.loads(path.read_text(encoding="utf-8"))
    return validate_insight_payload(data)


def validate_insight_payload(
    data: Any, *, missing_nights: list[str] | None = None
) -> dict[str, Any]:
    """Validate and normalize an insight JSON payload."""
    if not isinstance(data, dict):
        raise ValueError("insights payload must be a JSON object")
    items = []
    for it in data.get("items", []) or []:
        if isinstance(it, dict) and isinstance(it.get("title"), str):
            level = (
                it.get("level") if it.get("level") in {"good", "warn", "alert", "info"} else "info"
            )
            items.append({"level": level, "title": it["title"], "text": str(it.get("text", ""))})
    recs = [
        str(r) for r in data.get("recommendations", []) or [] if isinstance(r, (str, int, float))
    ]
    easy_bullets = [
        str(b).strip()
        for b in data.get("easyBullets", []) or []
        if isinstance(b, (str, int, float)) and str(b).strip()
    ]
    watch_list = []
    for w in data.get("watchList", []) or []:
        if isinstance(w, dict) and isinstance(w.get("metric"), str):
            watch_list.append(
                {
                    "metric": w["metric"],
                    "label": str(w.get("label") or w["metric"]),
                    "baseline": w.get("baseline"),
                    "direction": str(w.get("direction") or "watch"),
                    "reason": str(w.get("reason") or ""),
                }
            )
    summary = str(data.get("summary", ""))
    easy_summary = str(data.get("easySummary", "")).strip()
    if missing_nights:
        blob = " ".join([summary, easy_summary, *easy_bullets, *(i["text"] for i in items)])
        if "นอน 0 ชม" in blob or "นอนหลับ 0 ชม" in blob:
            raise ValueError(
                "Wear guard violation: ห้ามรายงานว่า 'นอน 0 ชม.' เมื่อมีคืนที่ไม่ได้สวมนาฬิกา (missingNights)"
            )
    return {
        "summary": summary,
        "easySummary": easy_summary,
        "easyBullets": easy_bullets,
        "items": items,
        "recommendations": recs,
        "watchList": watch_list,
    }


def save_insight_bundle(
    raw: dict[str, Any],
    *,
    data_dir: Path = DATA_DIR,
    tz_name: str = "Asia/Bangkok",
    day_iso: str | None = None,
) -> dict[str, Any]:
    """Validate insight, write latest.json + history/YYYY-MM-DD.json, and persist to SQLite."""
    summary_path = data_dir / "views" / "summary.json"
    missing: list[str] = []
    if summary_path.exists():
        try:
            s = json.loads(summary_path.read_text(encoding="utf-8"))
            missing = list((s.get("personal") or {}).get("wear", {}).get("missingNights") or [])
        except (OSError, json.JSONDecodeError):
            missing = []
    clean = validate_insight_payload(raw, missing_nights=missing)
    tz = ZoneInfo(tz_name)
    now = datetime.now(tz)
    d_iso = day_iso or now.date().isoformat()
    gen_iso = now.isoformat(timespec="seconds")
    latest_path = data_dir / "insights" / "latest.json"
    hist_path = data_dir / "insights" / "history" / f"{d_iso}.json"
    _write_json(latest_path, clean)
    _write_json(hist_path, clean)
    db_path = data_dir / "health.db"
    if db_path.exists():
        with HealthStore(db_path) as store:
            store.save_insight(d_iso, gen_iso, clean)
    return {"date": d_iso, "latest": str(latest_path), "history": str(hist_path), "payload": clean}


def cmd_save_insight(args: argparse.Namespace) -> int:
    if args.file:
        raw_text = Path(args.file).read_text(encoding="utf-8")
    else:
        raw_text = sys.stdin.read()
    try:
        raw = json.loads(raw_text)
        res = save_insight_bundle(
            raw, data_dir=DATA_DIR, tz_name=args.tz, day_iso=args.date or None
        )
    except (ValueError, json.JSONDecodeError) as e:
        print(f"❌ บันทึก insight ไม่สำเร็จ: {e}", file=sys.stderr)
        return 1
    p = res["payload"]
    print(
        f"✅ บันทึก insight ({res['date']}) — {len(p['items'])} items, "
        f"{len(p['recommendations'])} recommendations, {len(p['watchList'])} watchList "
        f"→ {res['latest']}, {res['history']} + health.db"
    )
    return 0


def compact_widget_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Slim daily.json down to only what summary_widget.html renders (~95% smaller)."""
    analysis = data.get("analysis") or {}
    hl = analysis.get("highlights") or {}
    wanted_keys = set(hl.values())
    raw_days = data.get("days") or []
    recent14 = raw_days[-14:]
    slim_days = [
        {
            "date": d["date"],
            "metrics": {k: v for k, v in (d.get("metrics") or {}).items() if k in wanted_keys},
        }
        for d in recent14
    ]
    raw_stats = analysis.get("stats") or {}
    slim_stats = {
        k: {
            "mean7": raw_stats[k].get("mean7"),
            "delta7Pct": raw_stats[k].get("delta7Pct"),
        }
        for k in wanted_keys
        if k in raw_stats
    }
    p = data.get("personal") or None
    slim_personal = None
    if isinstance(p, dict) and p:
        ill = p.get("illnessSignal") or {}
        slim_personal = {
            "plainSummary": p.get("plainSummary"),
            "todayPlan": p.get("todayPlan"),
            "illnessSignal": {"level": ill.get("level"), "label": ill.get("label")}
            if ill
            else None,
            "readiness": {"latest": (p.get("readiness") or {}).get("latest")},
            "trainingLoad": {
                "acwr": (p.get("trainingLoad") or {}).get("acwr"),
                "currentWeek": (p.get("trainingLoad") or {}).get("currentWeek"),
            },
            "sleep": {
                "debt": {
                    "debtMin": ((p.get("sleep") or {}).get("debt") or {}).get("debtMin"),
                    "avgPerNightMin": ((p.get("sleep") or {}).get("debt") or {}).get(
                        "avgPerNightMin"
                    ),
                }
            },
            "wear": {"missingNights": (p.get("wear") or {}).get("missingNights") or []},
        }
    meta = data.get("meta") or {}
    ins_obj = data.get("insights") or {}
    return {
        "meta": {
            "start": recent14[0]["date"] if recent14 else meta.get("start"),
            "generatedAt": meta.get("generatedAt"),
            "partialToday": meta.get("partialToday"),
        },
        "days": slim_days,
        "analysis": {
            "highlights": hl,
            "goals": analysis.get("goals") or {},
            "stats": slim_stats,
        },
        "personal": slim_personal,
        "insights": {
            "summary": ins_obj.get("summary", ""),
            "easySummary": ins_obj.get("easySummary", ""),
            "easyBullets": (ins_obj.get("easyBullets") or [])[:4],
            "recommendations": (ins_obj.get("recommendations") or [])[:3],
        },
    }


def render(
    template: str, data_path: Path, insights_path: Path, out: Path, *, compact: bool = False
) -> Path:
    data = json.loads(data_path.read_text(encoding="utf-8"))
    data["insights"] = load_insights(insights_path)
    payload = compact_widget_payload(data) if compact else data
    html = (TEMPLATES_DIR / template).read_text(encoding="utf-8")
    if "__DATA__" not in html:
        raise ValueError(f"template {template} missing __DATA__ placeholder")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html.replace("__DATA__", _safe_json(payload)), encoding="utf-8")
    return out


def cmd_render(args: argparse.Namespace) -> int:
    data_path = DATA_DIR / "views" / "daily.json"
    if not data_path.exists():
        data_path = DATA_DIR / "daily.json"
    if not data_path.exists():
        print("ไม่พบ data/views/daily.json — รัน sync หรือ fetch ก่อน", file=sys.stderr)
        return 1
    ins = DATA_DIR / "insights" / "latest.json"
    if not ins.exists():
        ins = DATA_DIR / "insights.json"
    out_dir = Path(args.out_dir)
    targets = []
    if args.only in ("all", "report"):
        targets.append(("report.html", "fitbit_report.html", False))
    if args.only in ("all", "summary"):
        targets.append(("summary_widget.html", "fitbit_summary.html", True))
    for tpl, name, is_compact in targets:
        out_path = render(tpl, data_path, ins, out_dir / name, compact=is_compact)
        kb = out_path.stat().st_size / 1024.0
        print(f"เขียน {out_path} ({kb:.1f} KB)")
    return 0


# ---------------- brief & compare ----------------


def _eval_watch_list(
    watch_list: list[dict[str, Any]], summary: dict[str, Any]
) -> list[dict[str, Any]]:
    """Compare previous insight watchList baselines against latest 7d highlight means."""
    m7 = (((summary.get("horizons") or {}).get("short") or {}).get("7d") or {}).get("metrics") or {}
    out = []
    for w in watch_list:
        metric = w.get("metric", "")
        cur_entry = m7.get(metric)
        cur_val = cur_entry.get("mean") if isinstance(cur_entry, dict) else None
        base = w.get("baseline")
        delta = (
            round(cur_val - float(base), 2)
            if cur_val is not None and isinstance(base, (int, float))
            else None
        )
        out.append(
            {
                "metric": metric,
                "label": w.get("label") or metric,
                "baseline": base,
                "current7d": cur_val,
                "delta": delta,
                "reason": w.get("reason") or "",
            }
        )
    return out


def build_brief(data_dir: Path = DATA_DIR, tz_name: str = "Asia/Bangkok") -> dict[str, Any]:
    """Build a compact <=4 KB structured brief for fast, low-token agent reasoning."""
    summary_path = data_dir / "views" / "summary.json"
    if not summary_path.exists():
        raise FileNotFoundError(
            "ไม่พบ data/views/summary.json — รัน python3 -m fitbit_health sync ก่อน"
        )
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    tz = ZoneInfo(tz_name)
    now = datetime.now(tz)

    last_sync_at: str | None = None
    sync_age_hours: float | None = None
    db_path = data_dir / "health.db"
    prev_insight: dict[str, Any] | None = None
    if db_path.exists():
        with HealthStore(db_path) as store:
            last_sync_at = store.last_sync_finished_at()
            prev_insight = store.get_latest_insight()
    if last_sync_at:
        try:
            dt = datetime.fromisoformat(last_sync_at)
            sync_age_hours = round((now - dt).total_seconds() / 3600.0, 2)
        except ValueError:
            sync_age_hours = None
    if not prev_insight:
        lp = data_dir / "insights" / "latest.json"
        if lp.exists():
            prev_insight = {"date": None, "payload": load_insights(lp)}

    p = summary.get("personal") or {}
    h = summary.get("horizons") or {}
    short7 = ((h.get("short") or {}).get("7d") or {}).get("metrics") or {}
    med30 = ((h.get("medium") or {}).get("30d") or {}).get("metrics") or {}
    med90 = ((h.get("medium") or {}).get("90d") or {}).get("metrics") or {}
    monthly = (h.get("monthly") or [])[-3:]
    prev_payload = (prev_insight or {}).get("payload") or {}
    watch_eval = _eval_watch_list(prev_payload.get("watchList") or [], summary)

    return {
        "asOf": p.get("asOf") or (summary.get("meta") or {}).get("partialToday"),
        "partialToday": (summary.get("meta") or {}).get("partialToday"),
        "lastSyncAt": last_sync_at,
        "syncAgeHours": sync_age_hours,
        "freshEnoughForQuickCheck": sync_age_hours is not None and sync_age_hours <= 2.0,
        "tokenWarning": token_expiry_warning(load_token()),
        "goals": summary.get("goals"),
        "plainSummary": p.get("plainSummary"),
        "readiness": (p.get("readiness") or {}).get("latest"),
        "illnessSignal": {
            k: (p.get("illnessSignal") or {}).get(k)
            for k in ("level", "label", "consecutiveNights", "latestSignals")
        },
        "todayPlan": p.get("todayPlan"),
        "trainingLoad": {
            "acwr": (p.get("trainingLoad") or {}).get("acwr"),
            "currentWeek": (p.get("trainingLoad") or {}).get("currentWeek"),
        },
        "exerciseIntel": p.get("exerciseIntel"),
        "sleep": {
            "architecture": {
                k: ((p.get("sleep") or {}).get("architecture") or {}).get(k)
                for k in ("deepRemPct7", "deepRemPct30", "status")
            },
            "debt": {
                k: ((p.get("sleep") or {}).get("debt") or {}).get(k)
                for k in (
                    "targetMin",
                    "debtMin",
                    "validNights",
                    "unrecordedNights",
                    "avgPerNightMin",
                )
            },
            "quality": (p.get("sleep") or {}).get("quality"),
            "regularity": (p.get("sleep") or {}).get("regularity"),
            "socialJetlag": ((p.get("sleep") or {}).get("socialJetlag") or {}).get("result"),
        },
        "weightTrend": p.get("weightTrend"),
        "wear": {
            k: (p.get("wear") or {}).get(k) for k in ("fullRate", "missingNights", "partialNights")
        },
        "horizons": {
            "7d": {k: {"mean": v["mean"], "deltaPct": v["deltaPct"]} for k, v in short7.items()},
            "30d": {k: {"mean": v["mean"], "deltaPct": v["deltaPct"]} for k, v in med30.items()},
            "90d": {k: {"mean": v["mean"], "deltaPct": v["deltaPct"]} for k, v in med90.items()},
            "recentMonths": [
                {"month": m["month"], "exerciseSessions": m.get("exerciseSessions", 0)}
                for m in monthly
            ],
        },
        "previousInsight": {
            "date": (prev_insight or {}).get("date"),
            "summary": prev_payload.get("summary", ""),
            "watchListFollowUp": watch_eval,
        },
    }


def format_brief_markdown(b: dict[str, Any]) -> str:
    lines = [f"# Fitbit Brief ({b.get('asOf')})"]
    if b.get("tokenWarning"):
        lines.append(b["tokenWarning"])
    age = b.get("syncAgeHours")
    if age is not None:
        fresh = (
            "สด (<2 ชม. ข้าม sync ได้สำหรับ Quick Check)"
            if b["freshEnoughForQuickCheck"]
            else "ควร sync ใหม่"
        )
        lines.append(f"- **Sync**: ล่าสุด {b['lastSyncAt']} ({age:.1f} ชม.ที่แล้ว — {fresh})")
    ps = b.get("plainSummary") or {}
    if ps.get("headline"):
        lines.append(f"- **Plain Takeaway**: [{ps.get('statusLabel')}] {ps['headline']}")
    r = b.get("readiness")
    if r:
        lines.append(f"- **Readiness**: {r['score']}/100 ({r['label']}) — {r['advice']}")
    ill = b.get("illnessSignal") or {}
    if ill.get("level") and ill["level"] != "normal":
        lines.append(
            f"- **Strain/Illness Signal**: [{ill['level']}] {ill['label']} ({', '.join(ill.get('latestSignals') or [])})"
        )
    plan = b.get("todayPlan") or {}
    if plan:
        azm_lo, azm_hi = plan.get("targetAzmRange", [0, 0])
        lines.append(
            f"- **Today's Plan**: {plan.get('intensity')} | เป้า AZM {azm_lo}–{azm_hi} น. | "
            f"เป้าก้าว {plan.get('targetSteps')} | เข้านอนเป้า {plan.get('targetBedtime')}"
        )
    tl = b.get("trainingLoad") or {}
    acwr = tl.get("acwr") or {}
    cw = tl.get("currentWeek") or {}
    if acwr or cw:
        lines.append(
            f"- **Load**: ACWR {acwr.get('ratio')} ({acwr.get('text')}) | "
            f"สัปดาห์นี้ {cw.get('totalAzm')} AZM, active {cw.get('activeDays')}/7 วัน ({cw.get('pattern')})"
        )
    sl = b.get("sleep") or {}
    debt = sl.get("debt") or {}
    arch = sl.get("architecture") or {}
    reg = sl.get("regularity") or {}
    qual = sl.get("quality") or {}
    lines.append(
        f"- **Sleep**: หนี้นอน {debt.get('debtMin')} น. (เฉลี่ย {debt.get('avgPerNightMin')} น./คืน) | "
        f"Deep+REM 30d {arch.get('deepRemPct30')}% | Efficiency {qual.get('efficiencyPct30')}% | "
        f"Regularity SD {reg.get('bedtimeSdMin')} น. ({reg.get('label')})"
    )
    wear = b.get("wear") or {}
    if wear.get("missingNights") or wear.get("partialNights"):
        lines.append(
            f"- **Wear Guard**: missingNights={wear.get('missingNights')} | partialNights={wear.get('partialNights')}"
        )
    ex = b.get("exerciseIntel") or {}
    if ex.get("sessions30"):
        zones = ex.get("hrZoneDist30") or {}
        lines.append(
            f"- **Exercise (30d)**: {ex['sessions30']} ครั้ง ({ex['totalDurationMin30']} น.) | "
            f"Zones Fat {zones.get('fatBurnPct')}% / Cardio {zones.get('cardioPct')}% / Peak {zones.get('peakPct')}%"
        )
    wt = b.get("weightTrend")
    if wt:
        lines.append(
            f"- **Weight**: ล่าสุด {wt['latestKg']} kg (MA7 {wt['ma7Kg']} kg, Δ30d {wt['delta30Kg']} kg)"
        )
    h7 = (b.get("horizons") or {}).get("7d") or {}
    if h7:
        parts = [
            f"{k}={v['mean']} ({v['deltaPct']:+.1f}%)"
            if v.get("deltaPct") is not None
            else f"{k}={v['mean']}"
            for k, v in h7.items()
        ]
        lines.append("- **7d Highlights**: " + ", ".join(parts))
    prev = b.get("previousInsight") or {}
    if prev.get("summary"):
        lines.append(f"- **Prev Insight ({prev.get('date') or 'latest'})**: {prev['summary']}")
    for wf in prev.get("watchListFollowUp") or []:
        lines.append(
            f"  - Watch `{wf['label']}`: baseline={wf['baseline']} → 7d={wf['current7d']} (Δ={wf['delta']}) [{wf['reason']}]"
        )
    return "\n".join(lines)


def cmd_brief(args: argparse.Namespace) -> int:
    try:
        b = build_brief(data_dir=DATA_DIR, tz_name=args.tz)
    except FileNotFoundError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(b, ensure_ascii=False, indent=1))
    else:
        print(format_brief_markdown(b))
    return 0


def _parse_period(spec: str) -> tuple[date, date]:
    """Parse 'YYYY-MM' or 'YYYY-MM-DD:YYYY-MM-DD' into inclusive (start, end) dates."""
    if ":" in spec:
        a, b = spec.split(":", 1)
        return date.fromisoformat(a.strip()), date.fromisoformat(b.strip())
    if len(spec) == 7 and spec[4] == "-":
        y, m = int(spec[:4]), int(spec[5:7])
        last_day = calendar.monthrange(y, m)[1]
        return date(y, m, 1), date(y, m, last_day)
    raise ValueError(f"รูปแบบช่วงเวลาไม่ถูกต้อง: {spec!r} (ใช้ YYYY-MM หรือ YYYY-MM-DD:YYYY-MM-DD)")


def compare_periods(store: HealthStore, spec_a: str, spec_b: str) -> dict[str, Any]:
    s_a, e_a = _parse_period(spec_a)
    s_b, e_b = _parse_period(spec_b)
    days_a = store.load_days(s_a, e_a)
    days_b = store.load_days(s_b, e_b)
    keys = sorted(set(an.numeric_keys(days_a)) | set(an.numeric_keys(days_b)))
    hl = an.resolve_highlights(keys)
    rows: dict[str, Any] = {}
    for hid, key in hl.items():
        ma, na = an._window_mean(days_a, key)
        mb, nb = an._window_mean(days_b, key)
        delta_pct = round((mb - ma) / ma * 100, 1) if (ma and mb is not None) else None
        rows[hid] = {"a": ma, "nA": na, "b": mb, "nB": nb, "deltaPct": delta_pct}
    return {
        "periodA": {
            "spec": spec_a,
            "start": s_a.isoformat(),
            "end": e_a.isoformat(),
            "exercises": sum(len(d["exercises"]) for d in days_a),
        },
        "periodB": {
            "spec": spec_b,
            "start": s_b.isoformat(),
            "end": e_b.isoformat(),
            "exercises": sum(len(d["exercises"]) for d in days_b),
        },
        "metrics": rows,
    }


def cmd_compare(args: argparse.Namespace) -> int:
    db_path = DATA_DIR / "health.db"
    if not db_path.exists():
        print("❌ ไม่พบ data/health.db — รัน sync ก่อน", file=sys.stderr)
        return 1
    try:
        with HealthStore(db_path) as store:
            res = compare_periods(store, args.period_a, args.period_b)
    except ValueError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0
    pa, pb = res["periodA"], res["periodB"]
    print(f"# Compare: {pa['spec']} vs {pb['spec']}")
    print(f"- Exercises: {pa['exercises']} → {pb['exercises']}")
    for hid, v in res["metrics"].items():
        dp = f"{v['deltaPct']:+.1f}%" if v["deltaPct"] is not None else "n/a"
        print(f"- {hid}: {v['a']} (n={v['nA']}) → {v['b']} (n={v['nB']}) [{dp}]")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="fitbit_health")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login").set_defaults(fn=cmd_login)
    f = sub.add_parser("fetch")
    f.add_argument("--days", type=int, default=30)
    f.set_defaults(fn=cmd_fetch)
    s = sub.add_parser("sync")
    s.add_argument("--overlap-days", type=int, default=3)
    s.add_argument("--types", default="")
    s.set_defaults(fn=cmd_sync)
    b = sub.add_parser("backfill")
    b.add_argument("--max-years", type=int, default=5)
    b.add_argument("--empty-stop", type=int, default=6)
    b.add_argument("--types", default="")
    b.add_argument("--reset", action="store_true")
    b.set_defaults(fn=cmd_backfill)
    sub.add_parser("views").set_defaults(fn=cmd_views)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    br = sub.add_parser("brief")
    br.add_argument("--json", action="store_true")
    br.add_argument("--tz", default="Asia/Bangkok")
    br.set_defaults(fn=cmd_brief)
    si = sub.add_parser("save-insight")
    si.add_argument("--file", default="")
    si.add_argument("--date", default="")
    si.add_argument("--tz", default="Asia/Bangkok")
    si.set_defaults(fn=cmd_save_insight)
    cp = sub.add_parser("compare")
    cp.add_argument("period_a")
    cp.add_argument("period_b")
    cp.add_argument("--json", action="store_true")
    cp.set_defaults(fn=cmd_compare)
    r = sub.add_parser("render")
    r.add_argument("--out-dir", default=str(DATA_DIR / "rendered"))
    r.add_argument("--only", choices=("all", "summary", "report"), default="all")
    r.set_defaults(fn=cmd_render)
    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except (ConfigError, AuthError) as e:
        print(f"❌ {e}", file=sys.stderr)
        return 2
