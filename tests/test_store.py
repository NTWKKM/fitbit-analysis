import tempfile
import unittest
from datetime import date
from pathlib import Path

from fitbit_health.store import HealthStore, read_raw_month, write_raw_month


class StoreTest(unittest.TestCase):
    def test_upsert_is_idempotent_and_loads_monthly(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "health.db"
            with HealthStore(db) as store:
                days = [
                    {
                        "date": "2026-10-30",
                        "metrics": {
                            "steps.countSum": 8000,
                            "daily-resting-heart-rate.beatsPerMinute": 70,
                        },
                        "exercises": [
                            {
                                "id": "ex1",
                                "type": "WALKING",
                                "start": "18:00",
                                "durationMin": 30,
                                "manual": False,
                                "metrics": {"caloriesKcal": 120},
                            }
                        ],
                        "events": [],
                    },
                    {
                        "date": "2026-11-01",
                        "metrics": {
                            "steps.countSum": 10000,
                            "daily-resting-heart-rate.beatsPerMinute": 68,
                        },
                        "exercises": [],
                        "events": [],
                    },
                ]
                store.upsert_days(days, "2026-11-20T10:00:00+07:00")
                # Upsert again with updated steps on 2026-11-01 — should not duplicate
                days[1]["metrics"]["steps.countSum"] = 12000
                store.upsert_days(days, "2026-11-20T11:00:00+07:00")

                self.assertEqual(store.counts()["exercises"], 1)
                self.assertEqual(store.date_bounds(), ("2026-10-30", "2026-11-01"))
                loaded = store.load_days(date(2026, 10, 30), date(2026, 11, 1))
                self.assertEqual(len(loaded), 3)
                self.assertEqual(loaded[1]["metrics"], {})  # 2026-10-31 missing stays empty
                self.assertEqual(loaded[2]["metrics"]["steps.countSum"], 12000.0)

                monthly = store.load_monthly_aggregates(["steps.countSum"])
                self.assertEqual([m["month"] for m in monthly], ["2026-10", "2026-11"])
                self.assertEqual(monthly[0]["exerciseSessions"], 1)
                self.assertEqual(monthly[1]["metrics"]["steps.countSum"], 12000.0)

    def test_sync_state_cursor_and_raw_gzip(self):
        with tempfile.TemporaryDirectory() as d:
            raw_dir = Path(d) / "raw"
            p = write_raw_month("steps", "2026-11", [{"a": 1}, {"a": 2}], raw_dir)
            self.assertTrue(p.exists() and p.name == "2026-11.json.gz")
            self.assertEqual(read_raw_month("steps", "2026-11", raw_dir), [{"a": 1}, {"a": 2}])

            with HealthStore(Path(d) / "health.db") as store:
                store.update_sync_state(
                    "steps",
                    earliest_date="2026-11-01",
                    latest_date="2026-11-20",
                    backfill_cursor="2026-11",
                    add_points=20,
                )
                store.update_sync_state(
                    "steps",
                    earliest_date="2026-10-01",
                    latest_date="2026-11-15",
                    backfill_cursor="2026-10",
                    add_points=31,
                )
                st = store.get_sync_state("steps")
                self.assertEqual(st["earliest_date"], "2026-10-01")
                self.assertEqual(st["latest_date"], "2026-11-20")
                self.assertEqual(st["backfill_cursor"], "2026-10")
                self.assertEqual(st["total_points"], 51)


if __name__ == "__main__":
    unittest.main()
