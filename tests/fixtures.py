"""Synthetic API responses shaped like the documented Google Health API examples."""

from __future__ import annotations

import math
import random
from datetime import date, datetime, timedelta, timezone

from fitbit_health.catalog import BY_NAME
from fitbit_health.normalize import build_days

BKK = timezone(timedelta(hours=7))


def _civ(d: date) -> dict:
    return {"date": {"year": d.year, "month": d.month, "day": d.day}, "time": {}}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def synthetic_raw(start: date, n_days: int, seed: int = 7) -> dict[str, list[dict]]:
    rnd = random.Random(seed)
    raw: dict[str, list[dict]] = {
        k: []
        for k in (
            "steps",
            "distance",
            "active-zone-minutes",
            "total-calories",
            "heart-rate",
            "daily-resting-heart-rate",
            "daily-heart-rate-variability",
            "daily-oxygen-saturation",
            "daily-respiratory-rate",
            "daily-sleep-temperature-derivations",
            "sleep",
            "exercise",
            "oxygen-saturation",
        )
    }
    for i in range(n_days):
        d = start + timedelta(days=i)
        if i == n_days - 3:  # simulate a day without wearing the device
            continue
        steps = int(7000 + 2500 * math.sin(i / 3) + rnd.randint(-800, 800))
        raw["steps"].append({"civilStartTime": _civ(d), "steps": {"countSum": str(steps)}})
        raw["distance"].append(
            {"civilStartTime": _civ(d), "distance": {"millimetersSum": str(steps * 720)}}
        )
        raw["active-zone-minutes"].append(
            {
                "civilStartTime": _civ(d),
                "activeZoneMinutes": {
                    "sumInCardioZone": str(rnd.randint(0, 20)),
                    "totalSum": str(rnd.randint(5, 45)),
                },
            }
        )
        raw["total-calories"].append(
            {"civilStartTime": _civ(d), "totalCalories": {"kcalSum": 2000 + steps * 0.04}}
        )
        raw["heart-rate"].append(
            {
                "civilStartTime": _civ(d),
                "heartRate": {
                    "beatsPerMinuteAvg": 72 + rnd.random() * 6,
                    "beatsPerMinuteMin": "52",
                    "beatsPerMinuteMax": "148",
                },
            }
        )
        dd = {"year": d.year, "month": d.month, "day": d.day}
        rhr = 58 + (i > n_days - 7) * 3 + rnd.random() * 2
        raw["daily-resting-heart-rate"].append(
            {"dailyRestingHeartRate": {"date": dd, "beatsPerMinute": str(round(rhr))}}
        )
        raw["daily-heart-rate-variability"].append(
            {
                "dailyHeartRateVariability": {
                    "date": dd,
                    "averageHeartRateVariabilityMilliseconds": 45
                    - (i > n_days - 7) * 6
                    + rnd.random() * 4,
                }
            }
        )
        raw["daily-oxygen-saturation"].append(
            {"dailyOxygenSaturation": {"date": dd, "averagePercentage": 96 + rnd.random() * 2}}
        )
        raw["daily-respiratory-rate"].append(
            {"dailyRespiratoryRate": {"date": dd, "breathsPerMinute": 14 + rnd.random()}}
        )
        raw["daily-sleep-temperature-derivations"].append(
            {
                "dailySleepTemperatureDerivations": {
                    "date": dd,
                    "nightlyTemperatureCelsius": 34.0 + rnd.random() * 0.4,
                    "baselineTemperatureCelsius": 34.1,
                }
            }
        )
        bed = datetime(d.year, d.month, d.day, 23, rnd.randint(0, 59), tzinfo=BKK) - timedelta(
            days=1
        )
        if rnd.random() < 0.3:
            bed += timedelta(minutes=rnd.randint(30, 90))
        asleep = rnd.randint(340, 470)
        period = asleep + rnd.randint(20, 60)
        wake = bed + timedelta(minutes=period)
        deep, rem = int(asleep * 0.16), int(asleep * 0.22)
        raw["sleep"].append(
            {
                "sleep": {
                    "interval": {
                        "startTime": _iso(bed),
                        "startUtcOffset": "25200s",
                        "endTime": _iso(wake),
                        "endUtcOffset": "25200s",
                    },
                    "type": "STAGES",
                    "metadata": {"mainSleep": True},
                    "summary": {
                        "minutesInSleepPeriod": str(period),
                        "minutesAsleep": str(asleep),
                        "minutesAwake": str(period - asleep),
                        "stagesSummary": [
                            {"type": "AWAKE", "minutes": str(period - asleep)},
                            {"type": "LIGHT", "minutes": str(asleep - deep - rem)},
                            {"type": "DEEP", "minutes": str(deep)},
                            {"type": "REM", "minutes": str(rem)},
                        ],
                    },
                }
            }
        )
        for j in range(3):
            t = datetime(d.year, d.month, d.day, 2 + j, 0, tzinfo=BKK)
            raw["oxygen-saturation"].append(
                {
                    "oxygenSaturation": {
                        "sampleTime": {"physicalTime": _iso(t), "utcOffset": "25200s"},
                        "percentage": 95 + j,
                    }
                }
            )
        if i % 3 == 0:
            st = datetime(d.year, d.month, d.day, 18, 10, tzinfo=BKK)
            raw["exercise"].append(
                {
                    "dataSource": {"recordingMethod": "PASSIVELY_MEASURED"},
                    "exercise": {
                        "interval": {
                            "startTime": _iso(st),
                            "startUtcOffset": "25200s",
                            "endTime": _iso(st + timedelta(minutes=32)),
                            "endUtcOffset": "25200s",
                        },
                        "exerciseType": "WALKING",
                        "metricsSummary": {
                            "caloriesKcal": 140,
                            "distanceMillimeters": "2500000",
                            "steps": "3400",
                        },
                    },
                }
            )
    return raw


def synthetic_dataset(n_days: int = 30, end: date = date(2026, 11, 21)) -> dict:
    from fitbit_health.analyze import analyze

    start = end - timedelta(days=n_days)
    raw = synthetic_raw(start, n_days)
    days = build_days(start, end, raw, BY_NAME, "Asia/Bangkok")
    return {
        "meta": {
            "generatedAt": "2026-11-20T10:00:00+07:00",
            "tz": "Asia/Bangkok",
            "start": start.isoformat(),
            "endExclusive": end.isoformat(),
            "days": n_days,
            "typesWithData": sorted(raw),
            "typesEmpty": ["floors"],
            "typesFailed": {"irregular-rhythm-notification": "403 ACCESS_TOKEN_SCOPE_INSUFFICIENT"},
        },
        "days": days,
        "analysis": analyze(days),
    }
