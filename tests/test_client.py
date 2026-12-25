import json
import unittest
import urllib.parse
from datetime import date

from fitbit_health.catalog import BY_NAME
from fitbit_health.client import ApiError, HealthClient, build_filter, date_chunks


class Tokens:
    def __init__(self):
        self.forced = 0

    def access_token(self, force_refresh=False):
        self.forced += force_refresh
        return "tok2" if force_refresh else "tok"


class Seq:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        return self.responses.pop(0)


class ChunkTest(unittest.TestCase):
    def test_chunks_cover_range(self):
        ch = date_chunks(date(2026, 10, 1), date(2026, 10, 31), 14)
        self.assertEqual([(a.day, b.day) for a, b in ch], [(1, 15), (15, 29), (29, 31)])

    def test_heart_rate_limit_14(self):
        self.assertEqual(BY_NAME["heart-rate"].max_days, 14)
        self.assertEqual(BY_NAME["steps"].max_days, 90)


class FilterTest(unittest.TestCase):
    def test_snake_case_and_operators(self):
        f = build_filter(BY_NAME["daily-resting-heart-rate"], date(2026, 11, 1), date(2026, 11, 8))
        self.assertEqual(
            f,
            'daily_resting_heart_rate.date >= "2026-11-01" AND daily_resting_heart_rate.date < "2026-11-08"',
        )

    def test_sleep_uses_civil_end(self):
        f = build_filter(BY_NAME["sleep"], date(2026, 11, 1), date(2026, 11, 2))
        self.assertIn("sleep.interval.civil_end_time >=", f)

    def test_sample_civil_time(self):
        f = build_filter(BY_NAME["oxygen-saturation"], date(2026, 11, 1), date(2026, 11, 2))
        self.assertIn('oxygen_saturation.sample_time.civil_time >= "2026-11-01T00:00:00"', f)

    def test_irn_physical_with_offset(self):
        f = build_filter(
            BY_NAME["irregular-rhythm-notification"], date(2026, 11, 1), date(2026, 11, 2)
        )
        self.assertIn('"2026-11-01T00:00:00+07:00"', f)


class ClientTest(unittest.TestCase):
    def test_list_paginates_and_encodes_filter(self):
        t = Seq(
            (200, {"dataPoints": [{"a": 1}], "nextPageToken": "p2"}),
            (200, {"dataPoints": [{"a": 2}]}),
        )
        c = HealthClient(Tokens(), t, sleep=lambda s: None)
        pts = c.list_points(BY_NAME["sleep"], 'sleep.x >= "a b"')
        self.assertEqual(len(pts), 2)
        q1 = urllib.parse.parse_qs(urllib.parse.urlparse(t.calls[0][1]).query)
        self.assertEqual(q1["filter"], ['sleep.x >= "a b"'])
        self.assertNotIn("+", t.calls[0][1])  # spaces as %20
        self.assertIn("pageToken=p2", t.calls[1][1])

    def test_rollup_chunks_and_body(self):
        t = Seq(*[(200, {"rollupDataPoints": [{"x": i}]}) for i in range(3)])
        c = HealthClient(Tokens(), t, sleep=lambda s: None)
        pts = c.daily_rollup(BY_NAME["heart-rate"], date(2026, 10, 1), date(2026, 10, 31))
        self.assertEqual(len(pts), 3)
        body = json.loads(t.calls[0][3])
        self.assertEqual(body["windowSizeDays"], 1)
        self.assertEqual(body["range"]["start"]["date"], {"year": 2026, "month": 10, "day": 1})
        self.assertTrue(t.calls[0][1].endswith("/heart-rate/dataPoints:dailyRollUp"))

    def test_backoff_on_429_then_success(self):
        sleeps = []
        t = Seq((429, {}), (503, {}), (200, {"dataPoints": []}))
        HealthClient(Tokens(), t, sleep=sleeps.append).list_points(BY_NAME["steps"], "f")
        self.assertEqual(sleeps, [1, 2])

    def test_401_refreshes_once(self):
        tok = Tokens()
        t = Seq((401, {}), (200, {"dataPoints": []}))
        HealthClient(tok, t, sleep=lambda s: None).list_points(BY_NAME["steps"], "f")
        self.assertEqual(tok.forced, 1)
        self.assertEqual(t.calls[1][2]["Authorization"], "Bearer tok2")

    def test_403_raises_with_reason(self):
        err = {
            "error": {
                "code": 403,
                "message": "scope",
                "status": "PERMISSION_DENIED",
                "details": [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}],
            }
        }
        t = Seq((403, err))
        with self.assertRaises(ApiError) as cm:
            HealthClient(Tokens(), t, sleep=lambda s: None).list_points(BY_NAME["steps"], "f")
        self.assertEqual(cm.exception.reason, "ACCESS_TOKEN_SCOPE_INSUFFICIENT")


if __name__ == "__main__":
    unittest.main()
