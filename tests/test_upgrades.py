"""Unit tests for Set A (performance/CLI/reliability) and Set B (deep analytics/goals) upgrades."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from fitbit_health import cli, insights, sync
from fitbit_health.config import PersonalGoals, load_goals
from fitbit_health.store import HealthStore


def _make_days(n: int = 45, start: str = "2026-10-01") -> list[dict]:
    d0 = date.fromisoformat(start)
    out = []
    for i in range(n):
        d = (d0 + timedelta(days=i)).isoformat()
        m = {
            insights.HRV: 42.0 + (i % 3),
            insights.RHR: 68.0 + (i % 2),
            insights.TEMP: 0.05,
            insights.RESP: 14.0,
            insights.ASLEEP: 430.0,
            insights.IN_PERIOD: 460.0,
            insights.SLEEP_EFF: 0.94,
            insights.SLEEP_LATENCY: 12.0,
            insights.SLEEP_AWAKE: 18.0,
            insights.DEEP: 75.0,
            insights.REM: 105.0,
            insights.LIGHT: 250.0,
            insights.BED: 315.0 + (i % 4) * 5.0,  # ~23:15–23:30
            insights.WAKE: 810.0,
            insights.AZM: 35.0 if i % 2 == 0 else 10.0,
            insights.AZM_FAT: 20.0,
            insights.AZM_CARDIO: 12.0,
            insights.AZM_PEAK: 3.0,
            insights.STEPS: 8500.0,
            insights.WEIGHT_G: 72000.0 - i * 20.0,
        }
        exs = []
        if i % 4 == 0:
            exs.append(
                {
                    "id": f"ex-{i}",
                    "type": "RUNNING",
                    "start": f"{d}T07:00:00",
                    "durationMin": 35.0,
                    "manual": False,
                    "metrics": {},
                }
            )
        out.append({"date": d, "metrics": m, "exercises": exs, "events": []})
    return out


class TestPersonalGoals(unittest.TestCase):
    def test_defaults_and_boundary_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "goals.json"
            self.assertEqual(load_goals(p), PersonalGoals())

            p.write_text(
                json.dumps(
                    {
                        "stepsGoal": 10000,
                        "sleepTargetMin": 450,
                        "azmWeeklyGoal": 200,
                        "earlyBedMin": 300,
                        "activeDayAzm": -5,  # invalid → fallback default 20
                        "hardDayAzm": "bad",  # invalid → fallback default 100
                    }
                ),
                encoding="utf-8",
            )
            g = load_goals(p)
            self.assertEqual(g.steps_goal, 10000)
            self.assertEqual(g.sleep_target_min, 450)
            self.assertEqual(g.azm_weekly_goal, 200)
            self.assertEqual(g.early_bed_min, 300)
            self.assertEqual(g.active_day_azm, 20)
            self.assertEqual(g.hard_day_azm, 100)

            p.write_text("{not valid json", encoding="utf-8")
            self.assertEqual(load_goals(p), PersonalGoals())


class TestDeepAnalytics(unittest.TestCase):
    def test_illness_signal_detects_elevated_multi_signal(self) -> None:
        days = _make_days(40)
        # Normal baseline
        p0 = insights.build_personal(days)
        self.assertEqual(p0["illnessSignal"]["level"], "normal")

        # Inject 2 consecutive strained nights (low HRV, high RHR, high temp, high resp)
        for idx in (-2, -1):
            days[idx]["metrics"][insights.HRV] = 26.0
            days[idx]["metrics"][insights.RHR] = 77.0
            days[idx]["metrics"][insights.TEMP] = 0.75
            days[idx]["metrics"][insights.RESP] = 16.5
        p1 = insights.build_personal(days)
        self.assertEqual(p1["illnessSignal"]["level"], "elevated")
        self.assertGreaterEqual(p1["illnessSignal"]["consecutiveNights"], 2)
        self.assertEqual(p1["todayPlan"]["intensity"], "พักฟื้น / เบามาก")
        self.assertEqual(p1["todayPlan"]["targetAzmRange"], [0, 15])

    def test_sleep_quality_ratio_and_regularity(self) -> None:
        days = _make_days(35)
        p = insights.build_personal(days)
        q = p["sleep"]["quality"]
        self.assertAlmostEqual(q["efficiencyPct30"], 94.0, places=1)
        self.assertEqual(q["issue"], "ประสิทธิภาพการนอนดี")
        reg = p["sleep"]["regularity"]
        self.assertEqual(reg["label"], "สม่ำเสมอดี")
        self.assertLessEqual(reg["bedtimeSdMin"], 30)

        # High latency across 30d window should be flagged as หลับยาก
        for d in days[-30:]:
            d["metrics"][insights.SLEEP_LATENCY] = 40.0
        p2 = insights.build_personal(days)
        self.assertIn("หลับยาก", p2["sleep"]["quality"]["issue"])

    def test_exercise_intel_and_weight_trend(self) -> None:
        days = _make_days(40)
        p = insights.build_personal(days)
        ex = p["exerciseIntel"]
        self.assertGreater(ex["sessions30"], 0)
        self.assertEqual(ex["byType30"][0]["type"], "RUNNING")
        z = ex["hrZoneDist30"]
        self.assertAlmostEqual(
            (z["fatBurnPct"] or 0) + (z["cardioPct"] or 0) + (z["peakPct"] or 0), 100.0, places=0
        )
        self.assertTrue(any(r["type"] == "RUNNING" for r in ex["recoveryByType"]))

        wt = p["weightTrend"]
        self.assertIsNotNone(wt)
        self.assertLess(wt["delta30Kg"], 0)  # weight trended down over 40 days

    def test_today_plan_bedtime_shifts_with_sleep_debt(self) -> None:
        days = _make_days(35)
        for d in days[-7:]:
            d["metrics"][insights.ASLEEP] = 360.0  # 60m deficit * 7 = 420m debt
        goals = PersonalGoals(early_bed_min=330)  # 23:30
        p = insights.build_personal(days, goals=goals)
        self.assertEqual(p["todayPlan"]["targetBedtime"], "23:00")


class TestCliAndPerformanceUpgrades(unittest.TestCase):
    def test_token_expiry_warning(self) -> None:
        now = 1_700_000_000.0
        self.assertIsNotNone(cli.token_expiry_warning(None, now_ts=now))
        self.assertIn(
            "หมดอายุแล้ว",
            cli.token_expiry_warning({"refresh_expires_at": now - 60}, now_ts=now) or "",
        )
        self.assertIn(
            "ใกล้หมดอายุ",
            cli.token_expiry_warning({"refresh_expires_at": now + 24 * 3600}, now_ts=now) or "",
        )
        self.assertIsNone(
            cli.token_expiry_warning({"refresh_expires_at": now + 72 * 3600}, now_ts=now)
        )

    def test_compact_widget_payload_trims_days_and_metrics(self) -> None:
        days = _make_days(45)
        personal = insights.build_personal(days)
        full_daily = {
            "meta": {"start": days[0]["date"], "generatedAt": "2026-11-15T08:00:00+07:00"},
            "days": days,
            "analysis": {
                "highlights": {"steps": insights.STEPS, "rhr": insights.RHR},
                "goals": {"stepsGoal": 8000, "azmLast7": 180},
                "stats": {
                    insights.STEPS: {"mean7": 8500, "delta7Pct": 5.0, "extra": [1, 2, 3]},
                    insights.RHR: {"mean7": 68.5, "delta7Pct": -1.2},
                    "unused.metric": {"mean7": 99},
                },
            },
            "personal": personal,
            "insights": {"summary": "ภาพรวมดี", "items": [{"title": "x", "text": "y"}]},
        }
        slim = cli.compact_widget_payload(full_daily)
        self.assertEqual(len(slim["days"]), 14)
        self.assertEqual(set(slim["days"][0]["metrics"].keys()), {insights.STEPS, insights.RHR})
        self.assertNotIn("unused.metric", slim["analysis"]["stats"])
        self.assertNotIn("daily", slim["personal"])
        self.assertIn("plainSummary", slim["personal"])
        self.assertIn("todayPlan", slim["personal"])
        self.assertEqual(slim["insights"]["summary"], "ภาพรวมดี")
        self.assertEqual(slim["insights"]["easySummary"], "")

    def test_plain_summary_is_jargon_free_and_handles_strain_and_missing_nights(self) -> None:
        days = _make_days(40)
        # Drop last night's sleep metrics to verify missing-night caution in plain Thai
        for k in insights.SLEEP_KEYS:
            days[-2]["metrics"].pop(k, None)
        p = insights.build_personal(days, partial_today=days[-1]["date"])
        ps = p["plainSummary"]
        self.assertIn(ps["tone"], {"good", "warn", "bad", "info"})
        self.assertEqual(len(ps["pillars"]), 3)
        self.assertEqual(len(ps["actions"]), 3)
        for banned in ("ACWR", "RMSSD", "z-score", "SpO₂", "AZM"):
            self.assertNotIn(banned, ps["headline"])
            for pil in ps["pillars"]:
                self.assertNotIn(banned, pil["title"])
                self.assertNotIn(banned, pil["detail"])
        self.assertTrue(any("ไม่มีบันทึกการนอน" in c for c in ps["cautions"]))

        # Strain + heavy sleep debt shifts tone and headline to recovery/caution
        strained = _make_days(40)
        for idx in (-2, -1):
            strained[idx]["metrics"][insights.HRV] = 20.0
            strained[idx]["metrics"][insights.RHR] = 80.0
            strained[idx]["metrics"][insights.TEMP] = 0.75
            strained[idx]["metrics"][insights.ASLEEP] = 290.0
        ps_bad = insights.build_personal(strained)["plainSummary"]
        self.assertEqual(ps_bad["tone"], "bad")

    def test_easy_summary_validation_and_wear_guard(self) -> None:
        clean = cli.validate_insight_payload(
            {
                "summary": "สรุปเชิงเทคนิค",
                "easySummary": "วันนี้ร่างกายพร้อมดี ออกกำลังได้ตามปกติ",
                "easyBullets": ["นอนหลับเฉลี่ยเกิน 7 ชม.", "ขยับร่างกายสม่ำเสมอ"],
                "items": [],
                "recommendations": ["เข้านอนก่อน 23:30"],
            }
        )
        self.assertEqual(clean["easySummary"], "วันนี้ร่างกายพร้อมดี ออกกำลังได้ตามปกติ")
        self.assertEqual(len(clean["easyBullets"]), 2)

        with self.assertRaises(ValueError):
            cli.validate_insight_payload(
                {
                    "summary": "ปกติ",
                    "easySummary": "เมื่อคืนนอน 0 ชม. เพราะลืมใส่",
                    "items": [],
                    "recommendations": [],
                },
                missing_nights=["2026-11-03"],
            )

    def test_save_insight_wear_guard_and_sqlite_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            days = _make_days(35)
            with HealthStore(data_dir / "health.db") as store:
                store.upsert_days(days, "2026-11-05T08:00:00+07:00")
                sync.build_views(store, "Asia/Bangkok", data_dir=data_dir, today=date(2026, 11, 4))

            # summary.json should strip heavy series arrays while daily.json retains them
            s_obj = json.loads((data_dir / "views" / "summary.json").read_text(encoding="utf-8"))
            d_obj = json.loads((data_dir / "views" / "daily.json").read_text(encoding="utf-8"))
            self.assertNotIn("acwrSeries", s_obj["personal"]["trainingLoad"])
            self.assertNotIn("series", s_obj["personal"]["sleep"]["debt"])
            self.assertIn("acwrSeries", d_obj["personal"]["trainingLoad"])

            # Wear guard violation check
            with self.assertRaises(ValueError):
                cli.validate_insight_payload(
                    {"summary": "เมื่อคืนนอน 0 ชม.", "items": [], "recommendations": []},
                    missing_nights=["2026-11-03"],
                )

            # Save valid insight bundle with watchList
            payload = {
                "summary": "ความพร้อมดีและโหลดสมดุล",
                "items": [{"level": "good", "title": "Readiness", "text": "พร้อมฝึก"}],
                "recommendations": ["รักษาเวลานอนก่อน 23:30"],
                "watchList": [
                    {
                        "metric": "rhr",
                        "label": "RHR 7d",
                        "baseline": 70.0,
                        "direction": "down",
                        "reason": "ติดตามการฟื้นตัว",
                    }
                ],
            }
            res = cli.save_insight_bundle(payload, data_dir=data_dir, day_iso="2026-11-04")
            self.assertTrue(Path(res["latest"]).exists())
            self.assertTrue(Path(res["history"]).exists())
            with HealthStore(data_dir / "health.db") as store:
                latest_db = store.get_latest_insight()
                self.assertIsNotNone(latest_db)
                self.assertEqual(latest_db["date"], "2026-11-04")
                self.assertEqual(store.counts()["insights"], 1)

            # Brief should include watchList follow-up delta and format cleanly
            b = cli.build_brief(data_dir=data_dir)
            wf = b["previousInsight"]["watchListFollowUp"]
            self.assertEqual(len(wf), 1)
            self.assertEqual(wf[0]["metric"], "rhr")
            self.assertIsNotNone(wf[0]["delta"])
            md = cli.format_brief_markdown(b)
            self.assertIn("# Fitbit Brief", md)
            self.assertIn("Today's Plan", md)

    def test_compare_periods(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            days = _make_days(65, start="2026-10-01")
            with HealthStore(data_dir / "health.db") as store:
                store.upsert_days(days, "2026-12-05T08:00:00+07:00")
                cmp_res = cli.compare_periods(store, "2026-10", "2026-11")
                self.assertEqual(cmp_res["periodA"]["start"], "2026-10-01")
                self.assertEqual(cmp_res["periodB"]["start"], "2026-11-01")
                self.assertIn("steps", cmp_res["metrics"])
                cmp_range = cli.compare_periods(
                    store, "2026-10-01:2026-10-15", "2026-10-16:2026-10-30"
                )
                self.assertEqual(cmp_range["periodA"]["end"], "2026-10-15")
                with self.assertRaises(ValueError):
                    cli.compare_periods(store, "invalid", "2026-11")


if __name__ == "__main__":
    unittest.main()
