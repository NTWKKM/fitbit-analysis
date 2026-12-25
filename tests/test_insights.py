import unittest
from datetime import date, timedelta

from fitbit_health import insights as ins

START = date(2026, 10, 1)


def make_days(n=60, *, missing_sleep=(), hard=(), hrv_fn=None):
    """Deterministic synthetic table. Index i → date START+i; sleep belongs to wake date."""
    days = []
    for i in range(n):
        m = {ins.STEPS: 5000.0, ins.HR_AVG: 80.0, ins.RHR: 60.0 + (i % 3)}
        if i not in missing_sleep:
            bed = 300.0 if i % 2 == 0 else 360.0  # even idx: before 23:30
            m.update(
                {
                    ins.ASLEEP: 400.0,
                    ins.IN_PERIOD: 420.0,
                    ins.DEEP: 80.0,
                    ins.REM: 100.0,
                    ins.LIGHT: 220.0,
                    ins.BED: bed,
                    ins.WAKE: 400.0,
                    ins.HRV: (hrv_fn(i) if hrv_fn else 40.0 + (i % 5)),
                    ins.TEMP: 0.1 * ((i % 3) - 1),
                }
            )
        if i in hard:
            m[ins.AZM] = 150.0
        elif i % 7 == 0:
            m[ins.AZM] = 30.0
        days.append({"date": (START + timedelta(i)).isoformat(), "metrics": m})
    return days


class WearGuardTest(unittest.TestCase):
    def test_classification(self):
        self.assertEqual(ins.classify_wear({ins.STEPS: 1.0}), "no_sleep")
        self.assertEqual(ins.classify_wear({}), "no_data")
        self.assertEqual(ins.classify_wear({ins.ASLEEP: 100.0}), "partial_sleep")
        self.assertEqual(ins.classify_wear({ins.ASLEEP: 400.0}), "full")

    def test_missing_nights_excluded_from_baseline_and_debt(self):
        days = make_days(40, missing_sleep={37, 38})
        p = ins.build_personal(days, None)
        self.assertEqual(p["wear"]["counts"]["no_sleep"], 2)
        debt = p["sleep"]["debt"]
        self.assertEqual(debt["validNights"], 5)
        self.assertEqual(len(debt["unrecordedNights"]), 2)
        # 5 valid nights × (420−400) = 100, un-worn nights are NOT counted as zero sleep
        self.assertEqual(debt["debtMin"], 100)

    def test_unworn_night_is_not_rest_day(self):
        days = make_days(40, missing_sleep={20})
        p = ins.build_personal(days, None)
        row = next(d for d in p["daily"] if d["date"] == days[20]["date"])
        self.assertEqual(row["wear"], "no_sleep")
        self.assertIsNone(row["readiness"])


class ReadinessTest(unittest.TestCase):
    def test_low_hrv_lowers_score_and_recommends_recovery(self):
        base = ins.build_personal(make_days(45), None)["readiness"]["latest"]
        days = make_days(45, hrv_fn=lambda i: 15.0 if i == 44 else 40.0 + (i % 5))
        low = ins.build_personal(days, None)["readiness"]["latest"]
        self.assertLess(low["score"], base["score"])
        self.assertLess(low["components"][0]["z"], -2)
        self.assertIn("HRV", low["redFlags"])
        self.assertNotEqual(low["level"], "ready")

    def test_needs_baseline(self):
        self.assertIsNone(ins.build_personal(make_days(6), None)["readiness"]["latest"])


class TrainingLoadTest(unittest.TestCase):
    def test_acwr_spike_and_concentration(self):
        hard = set(range(50, 57))
        p = ins.build_personal(make_days(57, hard=hard), None)
        a = p["trainingLoad"]["acwr"]
        self.assertGreater(a["ratio"], 1.5)
        self.assertEqual(a["zone"], "danger")
        cur = p["trainingLoad"]["currentWeek"]
        self.assertEqual(cur["activeDays"], 7)

    def test_single_day_concentration(self):
        p = ins.build_personal(make_days(57, hard={55}), None)
        cur = p["trainingLoad"]["currentWeek"]
        self.assertEqual(cur["topDayAzm"], 150.0)
        self.assertEqual(cur["pattern"], "กระจุกตัว")
        self.assertGreaterEqual(cur["topDayShare"], 0.6)

    def test_partial_today_excluded(self):
        days = make_days(40)
        today = days[-1]["date"]
        days[-1]["metrics"][ins.AZM] = 999.0
        p = ins.build_personal(days, today)
        self.assertEqual(p["completeThrough"], days[-2]["date"])
        self.assertLess(p["trainingLoad"]["acwr"]["acute7Mean"], 100)


class SleepAndLagTest(unittest.TestCase):
    def test_deep_rem_pct(self):
        self.assertAlmostEqual(ins.deep_rem_pct({ins.DEEP: 80, ins.REM: 100, ins.LIGHT: 220}), 45.0)
        self.assertIsNone(ins.deep_rem_pct({ins.DEEP: 80}))

    def test_bedtime_effect_on_hrv(self):
        # early-bed nights (even index) get +10% HRV
        days = make_days(60, hrv_fn=lambda i: 44.0 if i % 2 == 0 else 40.0)
        b = ins.build_personal(days, None)["lag"]["bedtime"]
        self.assertEqual(b["cutoff"], "23:30")
        self.assertAlmostEqual(b["hrv"]["diffPct"], 10.0, delta=0.2)
        self.assertGreater(b["hrv"]["nEarly"], 20)

    def test_hard_day_recovery(self):
        # hard day at idx 30, HRV dips to 30 on the following 2 nights then returns
        def hrv(i):
            return 30.0 if i in (31, 32) else 40.0

        days = make_days(50, hard={30}, hrv_fn=hrv)
        h = ins.build_personal(days, None)["lag"]["hardDay"]
        ev = next(e for e in h["events"] if e["date"] == days[30]["date"])
        self.assertEqual(ev["recoveryNights"], 3)
        self.assertLess(ev["lowestHrvPct"], -20)

    def test_social_jetlag_needs_both_groups(self):
        p = ins.build_personal(make_days(60), None)
        j = p["sleep"]["socialJetlag"]
        self.assertGreaterEqual(j["work"]["nights"], 3)
        self.assertGreaterEqual(j["free"]["nights"], 3)
        self.assertIsNotNone(j["result"])
        short = ins.build_personal(make_days(5), None)["sleep"]["socialJetlag"]
        self.assertIsNone(short["result"])


if __name__ == "__main__":
    unittest.main()
