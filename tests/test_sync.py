import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from fitbit_health.analyze import analyze, analyze_horizons
from fitbit_health.catalog import BY_NAME
from fitbit_health.normalize import build_days
from fitbit_health.store import HealthStore
from fitbit_health.sync import month_windows_backward, run_backfill, run_sync


class FakeClient:
    def __init__(self, data_by_ym):
        self.data_by_ym = data_by_ym
        self.calls = []

    def daily_rollup(self, spec, start, end):
        self.calls.append((spec.name, start, end))
        ym = f"{start.year:04d}-{start.month:02d}"
        return list(self.data_by_ym.get((spec.name, ym), []))

    def list_points(self, spec, filter_expr):
        self.calls.append((spec.name, filter_expr))
        return []


def _step_pt(d: date, count: int) -> dict:
    return {
        "civilStartTime": {"date": {"year": d.year, "month": d.month, "day": d.day}, "time": {}},
        "steps": {"countSum": str(count)},
    }


class SyncAndBackfillTest(unittest.TestCase):
    def test_month_windows_backward(self):
        wins = month_windows_backward(date(2026, 11, 20), max_years=1)
        self.assertEqual(wins[0], ("2026-11", date(2026, 11, 1), date(2026, 11, 21)))
        self.assertEqual(wins[1], ("2026-10", date(2026, 10, 1), date(2026, 11, 1)))
        self.assertEqual(len(wins), 13)

    def test_backfill_stops_after_empty_streak_and_resumes(self):
        with tempfile.TemporaryDirectory() as d:
            data_dir = Path(d)
            data = {
                ("steps", "2026-11"): [_step_pt(date(2026, 11, 19), 9000)],
                ("steps", "2026-10"): [_step_pt(date(2026, 10, 15), 7500)],
            }
            client = FakeClient(data)
            with HealthStore(data_dir / "health.db") as store:
                res = run_backfill(
                    client,
                    store,
                    "Asia/Bangkok",
                    max_years=2,
                    empty_stop=3,
                    types=["steps"],
                    data_dir=data_dir,
                    today=date(2026, 11, 20),
                )
                self.assertEqual(res["points"], 2)
                st = store.get_sync_state("steps")
                self.assertEqual(st["backfill_done"], 1)
                self.assertEqual(st["empty_streak"], 3)
                # 2 non-empty months + 3 empty months = 5 calls
                self.assertEqual(len(client.calls), 5)

                # Re-running backfill skips completed type (0 additional calls)
                run_backfill(
                    client,
                    store,
                    "Asia/Bangkok",
                    max_years=2,
                    empty_stop=3,
                    types=["steps"],
                    data_dir=data_dir,
                    today=date(2026, 11, 20),
                )
                self.assertEqual(len(client.calls), 5)

                summary = json.loads((data_dir / "views" / "summary.json").read_text())
                self.assertIn("short", summary["horizons"])
                self.assertIn("medium", summary["horizons"])
                self.assertIn("long", summary["horizons"])
                self.assertEqual(len(summary["horizons"]["monthly"]), 2)

    def test_sync_uses_3_day_overlap_and_merges_raw_month(self):
        from fitbit_health.store import read_raw_month, write_raw_month

        with tempfile.TemporaryDirectory() as d:
            data_dir = Path(d)
            write_raw_month(
                "steps", "2026-11", [_step_pt(date(2026, 11, 1), 7000)], data_dir / "raw"
            )
            client = FakeClient({("steps", "2026-11"): [_step_pt(date(2026, 11, 20), 5000)]})
            with HealthStore(data_dir / "health.db") as store:
                store.update_sync_state("steps", latest_date="2026-11-19")
                store.update_sync_state("floors", backfill_done=1)
                run_sync(
                    client,
                    store,
                    "Asia/Bangkok",
                    overlap_days=3,
                    types=["steps", "floors"],
                    data_dir=data_dir,
                    today=date(2026, 11, 20),
                )
                # steps: 2026-11-19 - 3 days = 2026-11-16
                self.assertEqual(client.calls[0][1], date(2026, 11, 16))
                self.assertEqual(client.calls[0][2], date(2026, 11, 21))
                # floors (empty but backfill_done=1): 2026-11-20 - 3 days = 2026-11-17 (not 30 days)
                self.assertEqual(client.calls[1][1], date(2026, 11, 17))
                # raw archive for 2026-11 preserves 2026-11-01 + adds 2026-11-20
                merged = read_raw_month("steps", "2026-11", data_dir / "raw")
                self.assertEqual(len(merged), 2)


class AzmAndPartialTodayTest(unittest.TestCase):
    def test_total_azm_and_partial_today_exclusion(self):
        start = date(2026, 11, 1)
        pts_steps = [
            _step_pt(start + timedelta(days=i), 8000 if i < 19 else 500) for i in range(20)
        ]
        pts_azm = [
            {
                "civilStartTime": {"date": {"year": 2026, "month": 11, "day": 10}, "time": {}},
                "activeZoneMinutes": {
                    "sumInFatBurnHeartZone": "20",
                    "sumInCardioHeartZone": "15",
                    "sumInPeakHeartZone": "5",
                },
            }
        ]
        days = build_days(
            start,
            start + timedelta(days=20),
            {"steps": pts_steps, "active-zone-minutes": pts_azm},
            BY_NAME,
            "Asia/Bangkok",
        )
        self.assertEqual(days[9]["metrics"]["active-zone-minutes.totalAzm"], 40)

        today_iso = (start + timedelta(days=19)).isoformat()
        res = analyze(days, partial_today=today_iso)
        self.assertEqual(res["highlights"]["azm"], "active-zone-minutes.totalAzm")
        # Partial today (500 steps) must NOT trigger an anomaly
        self.assertEqual(res["stats"]["steps.countSum"]["anomalies"], [])

        hz = analyze_horizons(days, [], partial_today=today_iso)
        self.assertEqual(hz["short"]["7d"]["metrics"]["steps"]["mean"], 8000.0)


if __name__ == "__main__":
    unittest.main()
