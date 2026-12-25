"""Personal analytics on the daily table: wear guard, readiness, training load,
sleep architecture and lag effects. Pure stdlib, deterministic, no I/O.

Conventions
- A "sleep date" is the wake-up date (matches normalize.py); the metrics on a date
  therefore describe the night *before* it plus the day itself.
- Missing stays missing (ADR-004). The single exception is AZM on a *worn* day
  (steps/heart-rate present but AZM absent) which is read as 0 for load maths only.
- Sleep-dependent metrics (HRV, skin temp, sleep stages) are used only on days whose
  night is valid (``wear == "full"``) so un-worn nights cannot skew baselines.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from statistics import fmean, median, stdev
from typing import Any, Optional

from .config import PersonalGoals

HRV = "daily-heart-rate-variability.averageHeartRateVariabilityMilliseconds"
RHR = "daily-resting-heart-rate.beatsPerMinute"
TEMP = "daily-sleep-temperature-derivations.deltaFromBaselineCelsius"
RESP = "daily-respiratory-rate.breathsPerMinute"
ASLEEP = "sleep.minutesAsleep"
IN_PERIOD = "sleep.minutesInSleepPeriod"
SLEEP_EFF = "sleep.efficiency"
SLEEP_LATENCY = "sleep.minutesToFallAsleep"
SLEEP_AWAKE = "sleep.minutesAwake"
DEEP, REM, LIGHT = "sleep.stage.deep", "sleep.stage.rem", "sleep.stage.light"
BED, WAKE = "sleep.bedtimeMin", "sleep.waketimeMin"  # BED = minutes since 18:00
AZM = "active-zone-minutes.totalAzm"
AZM_FAT = "active-zone-minutes.sumInFatBurnHeartZone"
AZM_CARDIO = "active-zone-minutes.sumInCardioHeartZone"
AZM_PEAK = "active-zone-minutes.sumInPeakHeartZone"
STEPS = "steps.countSum"
HR_AVG = "heart-rate.beatsPerMinuteAvg"
WEIGHT_G = "weight.weightGramsAvg"

SLEEP_KEYS = (
    HRV,
    TEMP,
    RESP,
    ASLEEP,
    IN_PERIOD,
    SLEEP_EFF,
    SLEEP_LATENCY,
    SLEEP_AWAKE,
    DEEP,
    REM,
    LIGHT,
    BED,
    WAKE,
)

MIN_VALID_SLEEP_MIN = (
    240  # shorter sleep records are treated as fragments (watch removed / partial sync)
)
SLEEP_TARGET_MIN = 420
ACTIVE_DAY_AZM = 20
HARD_DAY_AZM = 100
EARLY_BED_MIN = 330  # 23:30 expressed as minutes since 18:00
BASELINE_DAYS = 30
BASELINE_MIN_N = 10

# readiness components: key, label, weight, higher_is_better, sd floor (avoid z blow-ups)
_COMPONENTS = (
    ("hrv", "HRV", HRV, 0.35, +1, 3.0),
    ("rhr", "RHR", RHR, 0.30, -1, 1.0),
    ("sleep", "เวลานอน", ASLEEP, 0.20, +1, 25.0),
    ("temp", "อุณหภูมิผิว", TEMP, 0.15, 0, 0.15),  # 0 → penalise deviation in either direction
)
READY_MIN_SCORE, RECOVER_MAX_SCORE = 60, 40
_LEVELS = {
    "ready": ("พร้อมฝึกหนัก", "ฝึกความหนักสูง/ออกกำลังตามแผนได้"),
    "moderate": ("ปานกลาง", "ออกกำลังเบา–ปานกลาง ฟังสัญญาณร่างกาย"),
    "recover": ("ควรพักฟื้น", "พัก เดินเบาๆ ยืดเหยียด และนอนให้พอ"),
}


# ---------------------------------------------------------------- helpers
def _r(v: Optional[float], nd: int = 2) -> Optional[float]:
    return None if v is None or (isinstance(v, float) and not math.isfinite(v)) else round(v, nd)


def _mean(xs: list[float]) -> Optional[float]:
    return fmean(xs) if xs else None


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _dates(days: list[dict]) -> list[str]:
    if not days:
        return []
    d0, d1 = date.fromisoformat(days[0]["date"]), date.fromisoformat(days[-1]["date"])
    return [(d0 + timedelta(n)).isoformat() for n in range((d1 - d0).days + 1)]


def _cohen_d(a: list[float], b: list[float]) -> Optional[float]:
    if len(a) < 2 or len(b) < 2:
        return None
    va, vb = stdev(a) ** 2, stdev(b) ** 2
    pooled = math.sqrt(((len(a) - 1) * va + (len(b) - 1) * vb) / (len(a) + len(b) - 2))
    return None if pooled == 0 else (fmean(a) - fmean(b)) / pooled


def _effect_label(d: Optional[float], n_small: int) -> str:
    if d is None or n_small < 3:
        return "ข้อมูลไม่พอ"
    ad = abs(d)
    size = "เล็กน้อยมาก" if ad < 0.2 else "เล็ก" if ad < 0.5 else "ปานกลาง" if ad < 0.8 else "ชัดเจน"
    return size + (" (ตัวอย่างน้อย)" if n_small < 8 else "")


def _pearson(pairs: list[tuple[float, float]]) -> Optional[float]:
    if len(pairs) < 5:
        return None
    xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
    mx, my = fmean(xs), fmean(ys)
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx == 0 or sy == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in pairs) / (sx * sy)


# ---------------------------------------------------------------- 5. wear guard
def classify_wear(m: dict[str, float], min_valid_sleep_min: int = MIN_VALID_SLEEP_MIN) -> str:
    """full | partial_sleep | no_sleep | no_data for one day's metrics."""
    daytime = STEPS in m or HR_AVG in m
    asleep = m.get(ASLEEP)
    if asleep is not None:
        return "full" if asleep >= min_valid_sleep_min else "partial_sleep"
    return "no_sleep" if daytime else "no_data"


class _Table:
    """Contiguous calendar table with wear classification and masked series."""

    def __init__(self, days: list[dict], min_valid_sleep_min: int = MIN_VALID_SLEEP_MIN):
        by = {d["date"]: d["metrics"] for d in days}
        ex_by = {d["date"]: d.get("exercises", []) for d in days}
        self.dates = _dates(days)
        self.idx = {d: i for i, d in enumerate(self.dates)}
        self.metrics = [by.get(d, {}) for d in self.dates]
        self.exercises = [ex_by.get(d, []) for d in self.dates]
        self.min_valid_sleep_min = min_valid_sleep_min
        self.wear = [classify_wear(m, min_valid_sleep_min) for m in self.metrics]

    def series(self, key: str) -> list[Optional[float]]:
        sleepy = key in SLEEP_KEYS
        return [
            m.get(key) if (not sleepy or w == "full") else None
            for m, w in zip(self.metrics, self.wear)
        ]

    def azm_filled(self) -> list[Optional[float]]:
        out: list[Optional[float]] = []
        for m, w in zip(self.metrics, self.wear):
            if AZM in m:
                out.append(m[AZM])
            elif w != "no_data":  # worn but no AZM → 0 (see module docstring)
                out.append(0.0)
            else:
                out.append(None)
        return out


def wear_report(t: _Table, end: int, window: int = 30) -> dict[str, Any]:
    lo = max(0, end - window + 1)
    rng = range(lo, end + 1)
    counts = {k: 0 for k in ("full", "partial_sleep", "no_sleep", "no_data")}
    for i in rng:
        counts[t.wear[i]] += 1
    n = len(rng)
    return {
        "windowDays": n,
        "from": t.dates[lo] if n else None,
        "to": t.dates[end] if n else None,
        "counts": counts,
        "fullRate": _r(counts["full"] / n, 3) if n else None,
        "missingNights": [t.dates[i] for i in rng if t.wear[i] in ("no_sleep", "no_data")],
        "partialNights": [t.dates[i] for i in rng if t.wear[i] == "partial_sleep"],
        "minValidSleepMin": t.min_valid_sleep_min,
        "note": (
            "no_sleep = ใส่นาฬิกาตอนกลางวันแต่ไม่มีบันทึกการนอน (ไม่ได้ใส่ตอนนอน/ซิงก์ไม่ครบ); "
            "no_data = ไม่มีข้อมูลเลย; วันเหล่านี้ไม่นับเป็นวันพักและไม่ถูกนำไปคำนวณค่าเฉลี่ย/baseline ของการนอน, HRV, อุณหภูมิ"
        ),
    }


# ---------------------------------------------------------------- 1. readiness
def _baseline(
    vals: list[Optional[float]], i: int, floor: float
) -> Optional[tuple[float, float, int]]:
    prev = [v for v in vals[max(0, i - BASELINE_DAYS) : i] if v is not None]
    if len(prev) < BASELINE_MIN_N:
        return None
    return fmean(prev), max(stdev(prev), floor), len(prev)


def readiness_at(t: _Table, series: dict[str, list[Optional[float]]], i: int) -> Optional[dict]:
    comps = []
    for cid, label, key, weight, sign, floor in _COMPONENTS:
        v = series[cid][i]
        if v is None:
            continue
        b = _baseline(series[cid], i, floor)
        if b is None:
            continue
        mu, sd, n = b
        z = (v - mu) / sd
        zs = -abs(z) if sign == 0 else sign * z  # zs: positive = favourable
        comps.append(
            {
                "id": cid,
                "label": label,
                "value": _r(v, 2),
                "baselineMean": _r(mu, 2),
                "baselineSd": _r(sd, 2),
                "baselineN": n,
                "z": _r(z, 2),
                "favourableZ": _r(_clip(zs, -3, 3), 2),
                "weight": weight,
            }
        )
    if len(comps) < 3:
        return None
    wsum = sum(c["weight"] for c in comps)
    zc = sum(c["favourableZ"] * c["weight"] for c in comps) / wsum
    score = int(round(_clip(50 + 25 * zc, 0, 100)))
    level = (
        "ready"
        if score >= READY_MIN_SCORE
        else "recover"
        if score < RECOVER_MAX_SCORE
        else "moderate"
    )
    flags = [c["label"] for c in comps if c["favourableZ"] <= -2]
    if flags and level == "ready":  # a single red-flag component blocks a "ready" verdict
        level = "moderate"
    label, advice = _LEVELS[level]
    return {
        "date": t.dates[i],
        "score": score,
        "level": level,
        "label": label,
        "advice": advice,
        "compositeZ": _r(zc, 2),
        "components": comps,
        "redFlags": flags,
        "missing": [c[1] for c in _COMPONENTS if c[0] not in {x["id"] for x in comps}],
    }


def readiness_series(t: _Table) -> list[Optional[dict]]:
    series = {cid: t.series(key) for cid, _, key, *_ in _COMPONENTS}
    return [readiness_at(t, series, i) for i in range(len(t.dates))]


# ---------------------------------------------------------------- 2. training load
def _acwr_zone(r: Optional[float]) -> tuple[str, str]:
    if r is None:
        return "unknown", "ข้อมูลไม่พอ"
    if r < 0.8:
        return "under", "โหลดต่ำกว่าปกติ (detraining)"
    if r <= 1.3:
        return "optimal", "โหลดสมดุล (sweet spot)"
    if r <= 1.5:
        return "caution", "โหลดเพิ่มเร็ว ระวัง"
    return "danger", "โหลดพุ่งเร็วเกินไป เสี่ยงบาดเจ็บ/ล้าสะสม"


def acwr_at(azm: list[Optional[float]], i: int) -> Optional[dict]:
    acute = [v for v in azm[max(0, i - 6) : i + 1] if v is not None]
    chronic = [v for v in azm[max(0, i - 27) : i + 1] if v is not None]
    if len(acute) < 4 or len(chronic) < 14:
        return None
    ma, mc = fmean(acute), fmean(chronic)
    ratio = ma / mc if mc > 0 else None
    zone, text = _acwr_zone(ratio)
    return {
        "acute7Mean": _r(ma, 1),
        "chronic28Mean": _r(mc, 1),
        "ratio": _r(ratio, 2),
        "zone": zone,
        "text": text,
    }


def training_load(
    t: _Table,
    end: int,
    *,
    active_day_azm: int = ACTIVE_DAY_AZM,
    azm_weekly_goal: int = 150,
) -> dict[str, Any]:
    azm = t.azm_filled()
    weeks = []
    for k in range(8):
        hi = end - 7 * k
        lo = hi - 6
        if lo < 0:
            break
        vals = [(t.dates[i], azm[i]) for i in range(lo, hi + 1) if azm[i] is not None]
        total = sum(v for _, v in vals)
        top = max(vals, key=lambda p: p[1], default=None)
        weeks.append(
            {
                "from": t.dates[lo],
                "to": t.dates[hi],
                "validDays": len(vals),
                "totalAzm": _r(total, 0),
                "activeDays": sum(1 for _, v in vals if v >= active_day_azm),
                "topDay": top[0] if top and top[1] > 0 else None,
                "topDayAzm": _r(top[1], 0) if top else None,
                "topDayShare": _r(top[1] / total, 2) if top and total > 0 else None,
                "meetsWho150": total >= azm_weekly_goal,
            }
        )
    weeks.reverse()
    cur = weeks[-1] if weeks else None
    if cur:
        a, share = cur["activeDays"], cur["topDayShare"] or 0
        concentrated = share >= 0.6 and (cur["totalAzm"] or 0) >= 60
        cur["pattern"] = (
            "กระจุกตัว"
            if concentrated
            else "สม่ำเสมอ"
            if a >= 4
            else "ปานกลาง"
            if a >= 2
            else "น้อยมาก"
        )
    series = [(t.dates[i], acwr_at(azm, i)) for i in range(max(0, end - 59), end + 1)]
    return {
        "asOf": t.dates[end] if t.dates else None,
        "activeDayThresholdAzm": active_day_azm,
        "acwr": acwr_at(azm, end),
        "acwrSeries": [{"date": d, **a} for d, a in series if a],
        "weeks": weeks,
        "currentWeek": cur,
        "method": "ACWR = ค่าเฉลี่ย AZM/วัน 7 วัน ÷ ค่าเฉลี่ย 28 วัน (เฉพาะวันที่สวมนาฬิกา; วันสวมแต่ไม่มี AZM นับ 0)",
    }


# ---------------------------------------------------------------- 3. sleep architecture
def deep_rem_pct(m: dict[str, float]) -> Optional[float]:
    deep, rem, light = m.get(DEEP), m.get(REM), m.get(LIGHT)
    if deep is None or rem is None or light is None or deep + rem + light <= 0:
        return None
    return 100 * (deep + rem) / (deep + rem + light)


def _bed_date(wake_date: str, bedtime_min: float) -> date:
    wd = date.fromisoformat(wake_date)
    return (
        wd - timedelta(days=1) if bedtime_min < 360 else wd
    )  # before 00:00 → previous calendar day


def sleep_report(
    t: _Table, end: int, *, sleep_target_min: int = SLEEP_TARGET_MIN
) -> dict[str, Any]:
    full = [i for i in range(len(t.dates)) if t.wear[i] == "full"]
    last = [i for i in full if end - 29 <= i <= end]
    last7 = [i for i in full if end - 6 <= i <= end]
    last14 = [i for i in full if end - 13 <= i <= end]

    # architecture
    pct = {i: deep_rem_pct(t.metrics[i]) for i in full}
    p7 = [pct[i] for i in last7 if pct[i] is not None]
    p30 = [pct[i] for i in last if pct[i] is not None]
    m30 = _mean(p30)
    arch_status = (
        None if m30 is None else "good" if m30 >= 40 else "slightly_low" if m30 >= 33 else "low"
    )
    arch = {
        "deepRemPct7": _r(_mean(p7), 1),
        "deepRemPct30": _r(m30, 1),
        "reference": {"target": [40, 45], "typicalRange": [33, 48]},
        "status": arch_status,
        "nightly": [{"date": t.dates[i], "pct": _r(pct[i], 1)} for i in last if pct[i] is not None],
    }

    # sleep debt: the last 7 *calendar* nights, valid nights only
    win = list(range(max(0, end - 6), end + 1))
    valid = [i for i in win if t.wear[i] == "full"]
    deficits = [sleep_target_min - t.metrics[i][ASLEEP] for i in valid]
    net = sum(deficits)
    debt = {
        "targetMin": sleep_target_min,
        "windowNights": len(win),
        "validNights": len(valid),
        "unrecordedNights": [t.dates[i] for i in win if t.wear[i] != "full"],
        "debtMin": _r(max(0.0, net), 0),
        "netBalanceMin": _r(-net, 0),
        "avgPerNightMin": _r(_mean([t.metrics[i][ASLEEP] for i in valid]), 0),
        "avgDeficitPerNightMin": _r(net / len(valid), 0) if valid else None,
        "series": [
            {
                "date": t.dates[i],
                "debtMin": _r(
                    max(
                        0.0,
                        sum(
                            sleep_target_min - t.metrics[j][ASLEEP]
                            for j in range(max(0, i - 6), i + 1)
                            if t.wear[j] == "full"
                        ),
                    ),
                    0,
                ),
            }
            for i in full
            if i >= end - 59
        ],
    }

    # sleep quality (efficiency stored as 0..1 ratio or 0..100 pct, latency, awake)
    def _eff_pct(v: float) -> float:
        return v * 100.0 if v <= 1.0 else v

    eff30 = _mean([_eff_pct(t.metrics[i][SLEEP_EFF]) for i in last if SLEEP_EFF in t.metrics[i]])
    eff7 = _mean([_eff_pct(t.metrics[i][SLEEP_EFF]) for i in last7 if SLEEP_EFF in t.metrics[i]])
    lat30 = _mean([t.metrics[i][SLEEP_LATENCY] for i in last if SLEEP_LATENCY in t.metrics[i]])
    awk30 = _mean([t.metrics[i][SLEEP_AWAKE] for i in last if SLEEP_AWAKE in t.metrics[i]])
    if lat30 is not None and lat30 > 30:
        q_issue = "หลับยาก (ใช้เวลาหลับนาน >30 น.)"
    elif awk30 is not None and awk30 > 45:
        q_issue = "ตื่นกลางดึกบ่อย (>45 น./คืน)"
    elif eff30 is not None and eff30 < 85:
        q_issue = "ประสิทธิภาพการนอนต่ำ (<85%)"
    elif eff30 is not None or lat30 is not None or awk30 is not None:
        q_issue = "ประสิทธิภาพการนอนดี"
    else:
        q_issue = None
    quality = {
        "efficiencyPct7": _r(eff7, 1),
        "efficiencyPct30": _r(eff30, 1),
        "latencyMin30": _r(lat30, 1),
        "awakeMin30": _r(awk30, 1),
        "issue": q_issue,
    }

    # sleep regularity (14-day SD of bedtime & waketime)
    beds14 = [t.metrics[i][BED] for i in last14 if BED in t.metrics[i]]
    wakes14 = [t.metrics[i][WAKE] for i in last14 if WAKE in t.metrics[i]]
    bed_sd = stdev(beds14) if len(beds14) >= 4 else None
    wake_sd = stdev(wakes14) if len(wakes14) >= 4 else None
    reg_label = None
    if bed_sd is not None:
        reg_label = "สม่ำเสมอดี" if bed_sd <= 30 else "แกว่งปานกลาง" if bed_sd <= 60 else "ไม่สม่ำเสมอ"
    regularity = {
        "windowDays": 14,
        "n": len(beds14),
        "bedtimeSdMin": _r(bed_sd, 0),
        "waketimeSdMin": _r(wake_sd, 0),
        "label": reg_label,
    }

    # social jetlag over the last 8 weeks (free night = Fri/Sat bedtime → Sat/Sun wake)
    work, free = [], []
    for i in full:
        if i < end - 55 or BED not in t.metrics[i] or WAKE not in t.metrics[i]:
            continue
        m = t.metrics[i]
        dur = m.get(IN_PERIOD) or m[ASLEEP]
        mid = m[BED] + dur / 2  # minutes since 18:00
        wake_clock = m[WAKE]
        (free if _bed_date(t.dates[i], m[BED]).weekday() in (4, 5) else work).append(
            (m[BED], mid, wake_clock, m[ASLEEP])
        )

    def grp(rows: list[tuple[float, float, float, float]]) -> dict[str, Any]:
        return {
            "nights": len(rows),
            "bedtimeMin": _r(_mean([r[0] for r in rows]), 0),
            "midpointMin": _r(_mean([r[1] for r in rows]), 0),
            "waketimeMin": _r(_mean([r[2] for r in rows]), 0),
            "sleepMin": _r(_mean([r[3] for r in rows]), 0),
        }

    gw, gf = grp(work), grp(free)
    ok = len(work) >= 3 and len(free) >= 3
    jet = None
    if ok:
        jet = {
            "socialJetlagMin": _r(abs(gf["midpointMin"] - gw["midpointMin"]), 0),
            "bedtimeShiftMin": _r(gf["bedtimeMin"] - gw["bedtimeMin"], 0),
            "waketimeShiftMin": _r(gf["waketimeMin"] - gw["waketimeMin"], 0),
            "sleepCatchUpMin": _r(gf["sleepMin"] - gw["sleepMin"], 0),
        }
    return {
        "architecture": arch,
        "debt": debt,
        "quality": quality,
        "regularity": regularity,
        "socialJetlag": {
            "windowDays": 56,
            "work": gw,
            "free": gf,
            "result": jet,
            "note": None if ok else "ต้องมีอย่างน้อย 3 คืนทั้งวันทำงานและวันหยุด",
            "definition": "คืนวันหยุด = เข้านอนคืนวันศุกร์/เสาร์; midpoint = จุดกึ่งกลางการนอน",
        },
    }


# ---------------------------------------------------------------- 4. lag effects
def _compare(t: _Table, early: list[int], late: list[int], key: str, fn=None) -> dict[str, Any]:
    get = (lambda i: fn(t.metrics[i])) if fn else (lambda i: t.series(key)[i])
    a = [v for v in (get(i) for i in early) if v is not None]
    b = [v for v in (get(i) for i in late) if v is not None]
    ma, mb = _mean(a), _mean(b)
    d = _cohen_d(a, b)
    return {
        "nEarly": len(a),
        "nLate": len(b),
        "meanEarly": _r(ma, 2),
        "meanLate": _r(mb, 2),
        "diffPct": _r(100 * (ma - mb) / mb, 1) if ma is not None and mb else None,
        "cohenD": _r(d, 2),
        "evidence": _effect_label(d, min(len(a), len(b))),
    }


def _fmt_bed_clock(min_since_18: int) -> str:
    total = (18 * 60 + int(min_since_18)) % (24 * 60)
    return f"{total // 60:02d}:{total % 60:02d}"


def lag_report(
    t: _Table,
    end: int,
    end_load: int,
    *,
    early_bed_min: int = EARLY_BED_MIN,
    hard_day_azm: int = HARD_DAY_AZM,
) -> dict[str, Any]:
    full = [i for i in range(end + 1) if t.wear[i] == "full" and BED in t.metrics[i]]
    early = [i for i in full if t.metrics[i][BED] < early_bed_min]
    late = [i for i in full if t.metrics[i][BED] >= early_bed_min]
    cutoff_str = _fmt_bed_clock(early_bed_min)
    bedtime = {
        "cutoff": cutoff_str,
        "definition": f"เทียบคืนที่เข้านอนก่อน {cutoff_str} กับหลัง {cutoff_str} (วัดที่ค่าของคืนเดียวกัน)",
        "hrv": _compare(t, early, late, HRV),
        "rhr": _compare(t, early, late, RHR),
        "deepRemPct": _compare(t, early, late, "", deep_rem_pct),
        "sleepMin": _compare(t, early, late, ASLEEP),
    }

    hrv, rhr, azm = t.series(HRV), t.series(RHR), t.azm_filled()
    events = []
    for i in range(len(t.dates)):
        if i > end_load or azm[i] is None or azm[i] <= hard_day_azm:
            continue
        base = [v for v in hrv[max(0, i - 14) : i] if v is not None]
        rbase = [v for v in rhr[max(0, i - 14) : i] if v is not None]
        if len(base) < 5:
            continue
        b, rb = fmean(base), (fmean(rbase) if len(rbase) >= 5 else None)
        curve, rec = [], None
        for k in range(1, 6):
            j = i + k
            if j >= len(t.dates):
                break
            v = hrv[j]
            rv = rhr[j]
            curve.append(
                {
                    "lag": k,
                    "hrvPct": _r(100 * (v - b) / b, 1) if v is not None else None,
                    "rhrDelta": _r(rv - rb, 1) if rv is not None and rb is not None else None,
                }
            )
            if rec is None and v is not None and v >= 0.95 * b:
                rec = k
        observed = [c for c in curve if c["hrvPct"] is not None]
        dips = [c["hrvPct"] for c in observed if c["lag"] <= 3]
        events.append(
            {
                "date": t.dates[i],
                "azm": _r(azm[i], 0),
                "hrvBaseline": _r(b, 1),
                "lowestHrvPct": _r(min(dips), 1) if dips else None,
                "recoveryNights": rec,
                "censored": rec is None and len(curve) < 5,
                "curve": curve,
            }
        )
    done = [e["recoveryNights"] for e in events if e["recoveryNights"] is not None]
    mean_curve = []
    for k in range(1, 6):
        xs = [
            c["hrvPct"]
            for e in events
            for c in e["curve"]
            if c["lag"] == k and c["hrvPct"] is not None
        ]
        rs = [
            c["rhrDelta"]
            for e in events
            for c in e["curve"]
            if c["lag"] == k and c["rhrDelta"] is not None
        ]
        mean_curve.append(
            {"lag": k, "hrvPct": _r(_mean(xs), 1), "rhrDelta": _r(_mean(rs), 1), "n": len(xs)}
        )
    hard = {
        "thresholdAzm": hard_day_azm,
        "definition": "ฟื้นตัว = HRV คืนที่ k หลังวันฝึกหนัก กลับมา ≥95% ของค่าเฉลี่ย 14 วันก่อนหน้า (lag 1 = คืนหลังวันฝึก)",
        "events": events,
        "nEvents": len(events),
        "medianRecoveryNights": _r(median(done), 1) if done else None,
        "meanCurve": mean_curve,
        "evidence": "ตัวอย่างน้อย (n<5)" if len(events) < 5 else "พอใช้",
    }

    lag_r = []
    for k in range(1, 4):  # lag 0 would pair AZM with the night *before* it (reverse direction)
        pairs = [
            (azm[i], hrv[i + k])
            for i in range(0, end + 1 - k)
            if azm[i] is not None and hrv[i + k] is not None
        ]
        lag_r.append({"lag": k, "r": _r(_pearson(pairs), 2), "n": len(pairs)})
    return {
        "bedtime": bedtime,
        "hardDay": hard,
        "azmHrvCorrelation": lag_r,
        "caveat": "ความสัมพันธ์เชิงสังเกตจากข้อมูลของคุณเอง ไม่ใช่การพิสูจน์เหตุและผล",
    }


# ---------------------------------------------------------------- 6. illness / strain signal
def illness_signal(t: _Table, end: int) -> dict[str, Any]:
    """Multi-signal physiological strain detector (HRV ↓, RHR ↑, Temp ↑, Resp Rate ↑)."""
    hrv = t.series(HRV)
    rhr = t.series(RHR)
    temp = t.series(TEMP)
    resp = t.series(RESP)

    valid_recent = [i for i in range(max(0, end - 6), end + 1) if t.wear[i] == "full"]
    nights_checked: list[dict[str, Any]] = []
    for i in valid_recent[-3:]:
        triggers: list[str] = []
        details: dict[str, Any] = {}
        if hrv[i] is not None and (b := _baseline(hrv, i, 3.0)):
            z = (hrv[i] - b[0]) / b[1]
            details["hrvZ"] = _r(z, 2)
            if z <= -1.0:
                triggers.append(f"HRV ต่ำ ({hrv[i]:.0f} ms, z={z:+.1f})")
        if rhr[i] is not None and (b := _baseline(rhr, i, 1.0)):
            z = (rhr[i] - b[0]) / b[1]
            details["rhrZ"] = _r(z, 2)
            if z >= 1.0:
                triggers.append(f"RHR สูง ({rhr[i]:.0f} bpm, z={z:+.1f})")
        if temp[i] is not None and (b := _baseline(temp, i, 0.15)):
            z = (temp[i] - b[0]) / b[1]
            details["tempDelta"] = _r(temp[i], 2)
            if temp[i] >= 0.4 or z >= 1.5:
                triggers.append(f"อุณหภูมิผิวสูง ({temp[i]:+.2f}°C)")
        if resp[i] is not None and (b := _baseline(resp, i, 0.4)):
            z = (resp[i] - b[0]) / b[1]
            details["respZ"] = _r(z, 2)
            if z >= 1.0:
                triggers.append(f"หายใจเร็วขึ้น ({resp[i]:.1f} ครั้ง/น., z={z:+.1f})")
        nights_checked.append(
            {"date": t.dates[i], "signalCount": len(triggers), "signals": triggers, **details}
        )

    consecutive = 0
    for item in reversed(nights_checked):
        if item["signalCount"] >= 2:
            consecutive += 1
        else:
            break
    latest = nights_checked[-1] if nights_checked else None
    latest_cnt = latest["signalCount"] if latest else 0
    if consecutive >= 2 or latest_cnt >= 3:
        level, label = "elevated", "สัญญาณล้า/อาจเริ่มไม่สบายหลายตัวพร้อมกัน"
    elif latest_cnt >= 2:
        level, label = "watch", "เฝ้าระวัง (พบสัญญาณตึงเครียด 2 ตัวในคืนล่าสุด)"
    else:
        level, label = "normal", "ปกติ"
    return {
        "level": level,
        "label": label,
        "consecutiveNights": consecutive,
        "latestSignals": latest["signals"] if latest else [],
        "recentNights": nights_checked,
        "note": "สัญญาณรวมจาก HRV, RHR, อุณหภูมิผิว และอัตราการหายใจขณะหลับ เพื่อการดูแลสุขภาพทั่วไป ไม่ใช่การวินิจฉัยโรค",
    }


# ---------------------------------------------------------------- 7. exercise intelligence
def exercise_intel(t: _Table, end_load: int, window: int = 90) -> dict[str, Any]:
    """Summarize workout types, HR zone mix (30d), and observational next-night HRV response."""
    lo90 = max(0, end_load - window + 1)
    lo30 = max(0, end_load - 29)
    hrv = t.series(HRV)

    by_type_30: dict[str, list[float]] = {}
    by_type_90: dict[str, int] = {}
    hrv_resp: dict[str, list[float]] = {}
    sessions30 = 0
    sessions90 = 0
    total_dur30 = 0.0

    for i in range(lo90, end_load + 1):
        exs = t.exercises[i]
        if not exs:
            continue
        day_types: set[str] = set()
        for ex in exs:
            name = str(ex.get("type") or "UNKNOWN")
            dur = float(ex.get("durationMin") or 0.0)
            sessions90 += 1
            by_type_90[name] = by_type_90.get(name, 0) + 1
            day_types.add(name)
            if i >= lo30:
                sessions30 += 1
                total_dur30 += dur
                by_type_30.setdefault(name, []).append(dur)
        if i + 1 < len(t.dates) and hrv[i + 1] is not None:
            base = [v for v in hrv[max(0, i - 14) : i] if v is not None]
            if len(base) >= 5:
                b = fmean(base)
                pct = 100.0 * (hrv[i + 1] - b) / b
                for name in day_types:
                    hrv_resp.setdefault(name, []).append(pct)

    top_types = sorted(
        (
            {
                "type": k,
                "sessions30": len(v),
                "totalMin30": _r(sum(v), 0),
                "avgMin30": _r(fmean(v), 0),
                "sessions90": by_type_90.get(k, len(v)),
            }
            for k, v in by_type_30.items()
        ),
        key=lambda x: (-x["sessions30"], -(x["totalMin30"] or 0)),
    )[:6]

    fat = sum(t.metrics[i].get(AZM_FAT, 0.0) for i in range(lo30, end_load + 1))
    cardio = sum(t.metrics[i].get(AZM_CARDIO, 0.0) for i in range(lo30, end_load + 1))
    peak = sum(t.metrics[i].get(AZM_PEAK, 0.0) for i in range(lo30, end_load + 1))
    ztot = fat + cardio + peak
    hr_zones = {
        "totalMin": _r(ztot, 0),
        "fatBurnMin": _r(fat, 0),
        "cardioMin": _r(cardio, 0),
        "peakMin": _r(peak, 0),
        "fatBurnPct": _r(100 * fat / ztot, 1) if ztot > 0 else None,
        "cardioPct": _r(100 * cardio / ztot, 1) if ztot > 0 else None,
        "peakPct": _r(100 * peak / ztot, 1) if ztot > 0 else None,
    }

    recovery_by_type = sorted(
        (
            {
                "type": k,
                "n": len(vals),
                "meanNextNightHrvPct": _r(fmean(vals), 1),
                "evidence": "ตัวอย่างน้อย (n<5)" if len(vals) < 5 else "พอใช้",
            }
            for k, vals in hrv_resp.items()
            if len(vals) >= 3
        ),
        key=lambda x: (x["meanNextNightHrvPct"] if x["meanNextNightHrvPct"] is not None else 0.0),
    )[:5]

    return {
        "sessions30": sessions30,
        "sessions90": sessions90,
        "totalDurationMin30": _r(total_dur30, 0),
        "byType30": top_types,
        "hrZoneDist30": hr_zones,
        "recoveryByType": recovery_by_type,
        "caveat": "ผล HRV คืนถัดไปแยกตามชนิดกีฬาเป็นการสังเกตเบื้องต้น ไม่ใช่การพิสูจน์เหตุและผล",
    }


# ---------------------------------------------------------------- 8. weight trend
def weight_trend(t: _Table, end: int) -> Optional[dict[str, Any]]:
    pts = [
        (i, t.dates[i], t.metrics[i][WEIGHT_G] / 1000.0)
        for i in range(end + 1)
        if WEIGHT_G in t.metrics[i] and t.metrics[i][WEIGHT_G] > 0
    ]
    if not pts:
        return None
    latest_i, latest_d, latest_kg = pts[-1]
    last7 = [w for i, _, w in pts if i >= latest_i - 6]
    prev30 = [w for i, _, w in pts if latest_i - 36 <= i <= latest_i - 24]
    n30 = sum(1 for i, _, _ in pts if i >= end - 29)
    ma7 = _mean(last7)
    delta30 = (ma7 - _mean(prev30)) if (ma7 is not None and prev30) else None
    return {
        "latestDate": latest_d,
        "latestKg": _r(latest_kg, 2),
        "ma7Kg": _r(ma7, 2),
        "delta30Kg": _r(delta30, 2),
        "n30": n30,
    }


# ---------------------------------------------------------------- 9. today's action plan
def today_plan(
    readiness_latest: Optional[dict[str, Any]],
    load: dict[str, Any],
    sleep: dict[str, Any],
    illness: dict[str, Any],
    goals: PersonalGoals,
) -> dict[str, Any]:
    """Deterministic daily action guidance combining readiness, ACWR, sleep debt, and strain."""
    reasons: list[str] = []
    score = readiness_latest["score"] if readiness_latest else None
    level = readiness_latest["level"] if readiness_latest else None
    acwr = (load.get("acwr") or {}).get("ratio")
    debt_min = (sleep.get("debt") or {}).get("debtMin") or 0
    ill_level = illness.get("level", "normal")

    if ill_level == "elevated" or level == "recover":
        intensity = "พักฟื้น / เบามาก"
        azm_range = [0, 15]
    elif acwr is not None and acwr > 1.5:
        intensity = "ลดความหนัก (ควบคุมโหลด)"
        azm_range = [0, 20]
    elif ill_level == "watch" or level == "moderate" or (acwr is not None and acwr > 1.3):
        intensity = "เบา–ปานกลาง"
        azm_range = [15, 40]
    else:
        intensity = "ตามแผน / ฝึกหนักได้"
        azm_range = [25, 65]

    if score is not None:
        reasons.append(f"ความพร้อมวันนี้ {score}/100 ({readiness_latest['label']})")
    if ill_level != "normal":
        reasons.append(f"{illness['label']}: {', '.join(illness['latestSignals'][:3])}")
    if acwr is not None:
        reasons.append(f"ACWR {acwr:.2f} ({load['acwr']['text']})")
    if debt_min >= 120:
        reasons.append(f"หนี้นอนสะสม {int(debt_min)} น. ควรเข้านอนเร็วขึ้น")

    shift = 30 if debt_min >= 240 else 15 if debt_min >= 120 else 0
    target_bed = _fmt_bed_clock(max(120, goals.early_bed_min - shift))
    return {
        "intensity": intensity,
        "targetAzmRange": azm_range,
        "targetSteps": goals.steps_goal
        if intensity != "พักฟื้น / เบามาก"
        else min(goals.steps_goal, 6000),
        "targetBedtime": target_bed,
        "reasons": reasons[:4],
    }


def _fmt_hm_thai(minutes: Optional[float]) -> str:
    if minutes is None or not math.isfinite(minutes):
        return "–"
    total = max(0, int(round(minutes)))
    h, m = divmod(total, 60)
    if h == 0:
        return f"{m} นาที"
    if m == 0:
        return f"{h} ชม."
    return f"{h} ชม. {m} น."


def plain_summary(
    t: _Table,
    end: int,
    end_done: int,
    readiness_latest: Optional[dict[str, Any]],
    load: dict[str, Any],
    sleep: dict[str, Any],
    illness: dict[str, Any],
    plan: dict[str, Any],
    wear: dict[str, Any],
    goals: PersonalGoals,
    partial_today: Optional[str] = None,
) -> dict[str, Any]:
    """Plain-Thai, jargon-free digest for the Easy Summary view and inline chat widget."""
    score = readiness_latest["score"] if readiness_latest else None
    level = readiness_latest["level"] if readiness_latest else None
    acwr = (load.get("acwr") or {}).get("ratio")
    debt_obj = sleep.get("debt") or {}
    debt_min = debt_obj.get("debtMin") or 0
    avg_sleep_min = debt_obj.get("avgPerNightMin")
    unrec_nights = debt_obj.get("unrecordedNights") or []
    ill_level = illness.get("level", "normal")

    if ill_level == "elevated" or level == "recover":
        tone = "bad"
        status_label = "ควรพักฟื้น"
        headline = "วันนี้ร่างกายส่งสัญญาณอ่อนล้า ควรพักฟื้นและเน้นขยับตัวเบาๆ"
    elif acwr is not None and acwr > 1.3:
        tone = "warn"
        status_label = "ควรผ่อนความหนัก"
        headline = "ช่วงนี้ออกกำลังหนักขึ้นเร็วกว่าปกติ วันนี้ควรผ่อนจังหวะให้ร่างกายปรับตัว"
    elif ill_level == "watch" or level == "moderate" or debt_min >= 180:
        tone = "warn"
        status_label = "ดูแลแบบประคองตัว"
        headline = (
            "สภาพร่างกายพอไปไหว แต่ยังพักผ่อนสะสมไม่พอ ควรออกแรงแต่พอดีและเข้านอนให้เร็วขึ้น"
            if debt_min >= 180
            else "สภาพร่างกายวันนี้อยู่ในระดับปานกลาง ออกกำลังหรือขยับตัวเบาถึงปานกลางได้"
        )
    elif score is not None:
        tone = "good"
        status_label = "ร่างกายพร้อมดี"
        headline = "วันนี้ร่างกายฟื้นตัวดี พร้อมใช้ชีวิตและออกกำลังกายตามปกติ"
    else:
        tone = "info"
        status_label = "กำลังสะสมข้อมูล"
        headline = "กำลังสะสมข้อมูลพื้นฐานของร่างกาย แนะนำใส่นาฬิกานอนต่อเนื่องเพื่อดูแนวโน้ม"

    # Pillar 1: Body status
    rhr_vals = [t.metrics[i][RHR] for i in range(max(0, end - 6), end + 1) if RHR in t.metrics[i]]
    rhr7 = _mean(rhr_vals)
    if ill_level == "elevated" or level == "recover":
        body_tone, body_badge = "bad", "อ่อนล้า"
        body_detail = "ร่างกายยังฟื้นตัวไม่เต็มที่ ควรหลีกเลี่ยงกิจกรรมหนักในวันนี้"
    elif ill_level == "watch" or level == "moderate":
        body_tone, body_badge = "warn", "ปานกลาง"
        body_detail = "ฟื้นตัวได้ระดับกลางๆ ขยับร่างกายได้ตามปกติแต่ไม่ควรฝืนหนักเกินไป"
    elif score is not None:
        body_tone, body_badge = "good", "ฟื้นตัวดี"
        body_detail = "สัญญาณการพักฟื้นสมดุลดีเมื่อเทียบกับค่าปกติของตัวคุณเอง"
    else:
        body_tone, body_badge = "info", "กำลังเก็บข้อมูล"
        body_detail = "ต้องมีข้อมูลการนอนครบอย่างน้อย 10 คืนเพื่อเทียบกับค่าปกติส่วนตัว"
    if rhr7 is not None:
        body_detail += f" · ชีพจรขณะพักเฉลี่ย {round(rhr7)} ครั้ง/นาที"
    body_val = (
        f"{score}/100 คะแนน"
        if score is not None
        else (f"{round(rhr7)} ครั้ง/นาที" if rhr7 is not None else "รอข้อมูลเพิ่ม")
    )

    # Pillar 2: Sleep
    target_hr = _fmt_hm_thai(goals.sleep_target_min)
    if avg_sleep_min is None:
        sl_tone, sl_badge, sl_val = "info", "ไม่มีบันทึก", "ไม่มีบันทึก"
        sl_detail = "ยังไม่มีข้อมูลการนอนที่สมบูรณ์ใน 7 คืนล่าสุด"
    else:
        sl_val = f"{_fmt_hm_thai(avg_sleep_min)}/คืน"
        if debt_min > 300:
            sl_tone, sl_badge = "bad", "อดนอนสะสม"
            sl_detail = f"นอนน้อยกว่าเป้า ({target_hr}/คืน) สะสมรวม {_fmt_hm_thai(debt_min)} ในสัปดาห์นี้"
        elif debt_min > 120:
            sl_tone, sl_badge = "warn", "นอนไม่พอเล็กน้อย"
            sl_detail = f"ยังขาดเวลานอนสะสมรวม {_fmt_hm_thai(debt_min)} ลองเข้านอนเร็วขึ้นคืนละ 15–30 นาที"
        else:
            sl_tone, sl_badge = "good", "นอนเพียงพอ"
            sl_detail = f"เวลานอนเฉลี่ยใกล้เคียงหรือถึงเป้าหมาย ({target_hr}/คืน)"
        if unrec_nights:
            sl_detail += f" · มี {len(unrec_nights)} คืนไม่ได้ใส่นาฬิกานอน ระบบจึงตัดออกไม่นำมาคิด"

    # Pillar 3: Activity
    step_vals = [
        t.metrics[i][STEPS]
        for i in range(max(0, end_done - 6), end_done + 1)
        if STEPS in t.metrics[i]
    ]
    steps7 = _mean(step_vals)
    cw = load.get("currentWeek") or {}
    active_days = cw.get("activeDays")
    total_active_min = cw.get("totalAzm")
    if acwr is not None and acwr > 1.5:
        act_tone, act_badge = "bad", "เร่งหนักเกินไป"
        load_phrase = "ช่วงสัปดาห์นี้ออกแรงหนักพุ่งขึ้นเร็วกว่าเดือนก่อนมาก ควรมีวันพัก"
    elif acwr is not None and acwr > 1.3:
        act_tone, act_badge = "warn", "หนักขึ้นเร็ว"
        load_phrase = "ความหนักสัปดาห์นี้สูงกว่าช่วงที่ร่างกายคุ้นเคยเล็กน้อย"
    elif (total_active_min is not None and total_active_min >= goals.azm_weekly_goal) or (
        acwr is not None and 0.8 <= acwr <= 1.3
    ):
        act_tone, act_badge = "good", "สมดุลดี"
        load_phrase = "ความหนักของการออกแรงสมดุลกับความฟิตของร่างกาย"
    else:
        act_tone, act_badge = "info", "ขยับเพิ่มได้"
        load_phrase = "ช่วงนี้ออกแรงน้อยกว่าปกติ สามารถเพิ่มการเดินเร็วหรือออกกำลังเบาๆ ได้"
    act_val = (
        f"{round(steps7):,} ก้าว/วัน"
        if steps7 is not None
        else (f"ออกแรง {active_days}/7 วัน" if active_days is not None else "รอข้อมูล")
    )
    act_detail = (
        f"สัปดาห์นี้มีวันออกแรงชัดๆ {active_days}/7 วัน (รวม {int(round(total_active_min or 0))} นาทีออกแรง) · {load_phrase}"
        if active_days is not None
        else load_phrase
    )

    azm_lo, azm_hi = plan.get("targetAzmRange") or [0, 0]
    actions = [
        {
            "id": "exercise",
            "label": "การออกแรงวันนี้",
            "value": f"{plan.get('intensity', 'ตามปกติ')} ({azm_lo}–{azm_hi} นาที)",
            "hint": "นับช่วงที่ขยับจนหัวใจเต้นเร็วขึ้น เช่น เดินเร็ว วิ่ง ปั่นจักรยาน หรือเล่นกีฬา",
        },
        {
            "id": "steps",
            "label": "เป้าหมายก้าวเดิน",
            "value": f"{int(plan.get('targetSteps') or goals.steps_goal):,} ก้าว",
            "hint": "ทยอยลุกเดินระหว่างวันช่วยลดความเมื่อยล้าและกระตุ้นระบบเผาผลาญ",
        },
        {
            "id": "bedtime",
            "label": "เวลาเข้านอนคืนนี้",
            "value": f"ก่อน {plan.get('targetBedtime', '23:30')} น.",
            "hint": (
                "เข้านอนเร็วขึ้นเล็กน้อยเพื่อทยอยชดเชยเวลาพักผ่อนที่ขาดไป"
                if debt_min >= 120
                else "รักษาเวลาเข้านอนและตื่นให้ใกล้เคียงกันทุกวันเพื่อการหลับลึกที่ดี"
            ),
        },
    ]

    cautions: list[str] = []
    if ill_level != "normal":
        cautions.append(
            "ร่างกายมีสัญญาณความล้าหรือความเครียดสะสมจากการนอนหลับล่าสุด หากรู้สึกเพลียหรือไม่สบายควรเน้นพักผ่อน"
        )
    cutoff7 = t.dates[max(0, end - 6)]
    recent_miss = [d for d in (wear.get("missingNights") or []) if d >= cutoff7]
    if recent_miss:
        cautions.append(
            f"มี {len(recent_miss)} คืนใน 7 วันล่าสุดที่ไม่มีบันทึกการนอน (ไม่ได้ใส่นาฬิกาหรือซิงก์ไม่ครบ) ระบบตัดออกไม่นับว่านอน 0 ชม."
        )
    if partial_today and t.dates[end] >= partial_today:
        cautions.append(
            f"ข้อมูลของวันนี้ ({partial_today}) ยังสะสมไม่ครบวัน ยอดก้าวเดินและแคลอรีจะอัปเดตเพิ่มตามจริง"
        )

    return {
        "tone": tone,
        "statusLabel": status_label,
        "headline": headline,
        "pillars": [
            {
                "id": "body",
                "title": "สภาพร่างกายวันนี้",
                "value": body_val,
                "badge": body_badge,
                "tone": body_tone,
                "detail": body_detail,
            },
            {
                "id": "sleep",
                "title": "การนอนหลับ 7 คืนล่าสุด",
                "value": sl_val,
                "badge": sl_badge,
                "tone": sl_tone,
                "detail": sl_detail,
            },
            {
                "id": "activity",
                "title": "การขยับร่างกาย",
                "value": act_val,
                "badge": act_badge,
                "tone": act_tone,
                "detail": act_detail,
            },
        ],
        "actions": actions,
        "cautions": cautions,
    }


# ---------------------------------------------------------------- orchestration
def build_personal(
    days: list[dict],
    partial_today: Optional[str] = None,
    daily_window: int = 90,
    goals: Optional[PersonalGoals] = None,
) -> dict[str, Any]:
    """Compute every personal analytic. ``days`` is the full ``store.load_days()`` table."""
    if not days:
        return {}
    g = goals or PersonalGoals()
    t = _Table(days, min_valid_sleep_min=g.min_valid_sleep_min)
    last = len(t.dates) - 1
    # load/lag use completed days only (today's AZM is partial)
    end_done = last - 1 if partial_today and t.dates[last] >= partial_today and last > 0 else last

    ready = readiness_series(t)
    latest_ready = next((r for r in reversed(ready) if r), None)
    azm = t.azm_filled()
    acwr_by_date = {t.dates[i]: acwr_at(azm, i) for i in range(end_done + 1)}
    pcts = [deep_rem_pct(m) if w == "full" else None for m, w in zip(t.metrics, t.wear)]
    sleep = sleep_report(t, last, sleep_target_min=g.sleep_target_min)
    load = training_load(
        t, end_done, active_day_azm=g.active_day_azm, azm_weekly_goal=g.azm_weekly_goal
    )
    illness = illness_signal(t, last)
    ex_intel = exercise_intel(t, end_done)
    w_trend = weight_trend(t, last)
    plan = today_plan(latest_ready, load, sleep, illness, g)
    wear_rep = wear_report(t, last)
    plain = plain_summary(
        t,
        last,
        end_done,
        latest_ready,
        load,
        sleep,
        illness,
        plan,
        wear_rep,
        g,
        partial_today=partial_today,
    )
    debt_by_date = {s["date"]: s["debtMin"] for s in sleep["debt"]["series"]}

    daily = []
    for i in range(max(0, last - daily_window + 1), last + 1):
        d = t.dates[i]
        r = ready[i]
        a = acwr_by_date.get(d)
        daily.append(
            {
                "date": d,
                "wear": t.wear[i],
                "load": None
                if azm[i] is None
                else "active"
                if azm[i] >= g.active_day_azm
                else "rest",
                "azm": _r(azm[i], 0),
                "readiness": r["score"] if r else None,
                "readinessLevel": r["level"] if r else None,
                "acwr": a["ratio"] if a else None,
                "deepRemPct": _r(pcts[i], 1),
                "sleepDebtMin": debt_by_date.get(d),
            }
        )
    return {
        "asOf": t.dates[last],
        "completeThrough": t.dates[end_done],
        "wear": wear_rep,
        "plainSummary": plain,
        "readiness": {
            "latest": latest_ready,
            "baselineDays": BASELINE_DAYS,
            "thresholds": {"ready": READY_MIN_SCORE, "recover": RECOVER_MAX_SCORE},
            "method": "z-score ของ HRV, RHR, เวลานอน, อุณหภูมิผิว เทียบ baseline 30 วันก่อนหน้าของตัวเอง → น้ำหนัก 35/30/20/15 → คะแนน 0–100 (50 = ปกติของคุณ)",
        },
        "illnessSignal": illness,
        "todayPlan": plan,
        "trainingLoad": load,
        "exerciseIntel": ex_intel,
        "sleep": sleep,
        "weightTrend": w_trend,
        "lag": lag_report(
            t, last, end_done, early_bed_min=g.early_bed_min, hard_day_azm=g.hard_day_azm
        ),
        "daily": daily,
    }
