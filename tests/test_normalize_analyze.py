import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from fitbit_health.analyze import analyze, resolve_highlights
from fitbit_health.catalog import BY_NAME
from fitbit_health.cli import load_insights, render
from fitbit_health.normalize import build_days, to_local, to_number
from zoneinfo import ZoneInfo

from tests.fixtures import synthetic_dataset, synthetic_raw


class NormalizeTest(unittest.TestCase):
    def setUp(self):
        self.start = date(2026, 10, 22)
        self.days = build_days(
            self.start, date(2026, 11, 21), synthetic_raw(self.start, 30), BY_NAME, "Asia/Bangkok"
        )

    def test_to_number_handles_int64_strings(self):
        self.assertEqual(to_number("72"), 72)
        self.assertEqual(to_number("72.5"), 72.5)
        self.assertIsNone(to_number(True))
        self.assertIsNone(to_number("abc"))
        self.assertIsNone(to_number("NaN"))
        self.assertIsNone(to_number(float("inf")))

    def test_offset_preferred_over_tz(self):
        loc = to_local("2026-03-03T20:57:30Z", "-18000s", ZoneInfo("Asia/Bangkok"))
        self.assertEqual(loc.hour, 15)

    def test_missing_day_stays_empty_not_zero(self):
        gap = self.days[-3]
        self.assertEqual(gap["metrics"], {})
        self.assertNotIn("steps.countSum", gap["metrics"])

    def test_sleep_attributed_to_wake_date_with_stages(self):
        m = self.days[5]["metrics"]
        self.assertIn("sleep.minutesAsleep", m)
        for st in ("deep", "rem", "light", "awake"):
            self.assertIn(f"sleep.stage.{st}", m)
        self.assertTrue(0 < m["sleep.efficiency"] <= 1)

    def test_samples_aggregate_mean_min_max(self):
        m = self.days[0]["metrics"]
        self.assertEqual(m["oxygen-saturation.percentage"], 96)
        self.assertEqual(m["oxygen-saturation.percentage.min"], 95)
        self.assertEqual(m["oxygen-saturation.n"], 3)

    def test_temperature_delta_derived(self):
        self.assertIn(
            "daily-sleep-temperature-derivations.deltaFromBaselineCelsius", self.days[0]["metrics"]
        )

    def test_exercise_local_time(self):
        ex = self.days[0]["exercises"][0]
        self.assertEqual((ex["start"], ex["durationMin"], ex["type"]), ("18:10", 32.0, "WALKING"))


class AnalyzeTest(unittest.TestCase):
    def test_highlights_and_recovery_signal(self):
        ds = synthetic_dataset()
        hl, st = ds["analysis"]["highlights"], ds["analysis"]["stats"]
        self.assertEqual(hl["steps"], "steps.countSum")
        self.assertEqual(hl["rhr"], "daily-resting-heart-rate.beatsPerMinute")
        self.assertEqual(
            hl["hrv"], "daily-heart-rate-variability.averageHeartRateVariabilityMilliseconds"
        )
        self.assertGreater(st[hl["rhr"]]["delta7Pct"], 0)  # fixture raises RHR in last week
        self.assertLess(st[hl["hrv"]]["delta7Pct"], 0)

    def test_resolver_ignores_derived(self):
        hl = resolve_highlights(
            ["heart-rate.beatsPerMinuteAvg", "heart-rate.beatsPerMinuteAvg.min"]
        )
        self.assertEqual(hl["hr_avg"], "heart-rate.beatsPerMinuteAvg")

    def test_empty_days(self):
        res = analyze([{"date": "2026-11-01", "metrics": {}, "exercises": [], "events": []}])
        self.assertEqual(res["stats"], {})


class RenderTest(unittest.TestCase):
    def test_render_embeds_parseable_json_and_escapes(self):
        with tempfile.TemporaryDirectory() as d:
            dp, ip, out = Path(d) / "daily.json", Path(d) / "insights.json", Path(d) / "o.html"
            dp.write_text(json.dumps(synthetic_dataset()))
            ip.write_text(
                json.dumps(
                    {
                        "summary": "x</script><b>",
                        "items": [{"level": "bogus", "title": "t"}, "bad"],
                        "recommendations": ["r1"],
                    }
                )
            )
            html = render("report.html", dp, ip, out).read_text()
            self.assertNotIn("__DATA__", html)
            blob = html.split('type="application/json">', 1)[1].split("</script>", 1)[0]
            data = json.loads(blob)
            self.assertEqual(data["insights"]["summary"], "x</script><b>")
            self.assertEqual(
                data["insights"]["items"], [{"level": "info", "title": "t", "text": ""}]
            )

    def test_render_unified_report_embeds_json_and_accessible_tables(self):
        with tempfile.TemporaryDirectory() as d:
            dp, ip, out = Path(d) / "daily.json", Path(d) / "insights.json", Path(d) / "report.html"
            dp.write_text(json.dumps(synthetic_dataset()))
            ip.write_text(
                json.dumps({"summary": "ok</script>", "items": [], "recommendations": []})
            )
            html = render("report.html", dp, ip, out).read_text()
            self.assertNotIn("__DATA__", html)
            blob = html.split('type="application/json">', 1)[1].split("</script>", 1)[0]
            data = json.loads(blob)
            self.assertEqual(data["insights"]["summary"], "ok</script>")
            for tbl_id in ("tbl-recovery", "tbl-sleep", "tbl-load", "tbl-longitudinal"):
                self.assertIn(f'id="{tbl_id}"', html)
            self.assertIn("localStorage", html)
            self.assertIn('command="--sort"', html)
            self.assertIn('id="sec-easy"', html)
            self.assertIn('data-mode="easy"', html)
            self.assertIn('data-mode="deep"', html)
            sum_out = Path(d) / "summary.html"
            sum_html = render("summary_widget.html", dp, ip, sum_out, compact=True).read_text()
            self.assertNotIn("__DATA__", sum_html)
            self.assertIn("<details", sum_html)

    def test_missing_insights_ok(self):
        self.assertEqual(load_insights(Path("/nonexistent/x.json"))["items"], [])


if __name__ == "__main__":
    unittest.main()
