"""Google Health API v4 REST client: list (paginated) + dailyRollUp (chunked)."""

from __future__ import annotations

import json
import time
import urllib.parse
from datetime import date, timedelta
from typing import Any, Callable, Protocol

from .catalog import DataTypeSpec
from .transport import Transport, urllib_transport

BASE = "https://health.googleapis.com/v4/users/me/dataTypes"


class TokenSource(Protocol):
    def access_token(self, force_refresh: bool = False) -> str: ...


class ApiError(RuntimeError):
    def __init__(self, status: int, payload: Any) -> None:
        self.status = status
        err = payload.get("error", {}) if isinstance(payload, dict) else {}
        self.message = str(err.get("message", payload) if isinstance(err, dict) else err)[:300]
        self.reason = ""
        if isinstance(err, dict):
            for d in err.get("details", []) or []:
                if isinstance(d, dict) and d.get("reason"):
                    self.reason = str(d["reason"])
                    break
            self.reason = self.reason or str(err.get("status", ""))
        super().__init__(f"HTTP {status} {self.reason}: {self.message}")


def _civil(d: date) -> dict[str, Any]:
    return {
        "date": {"year": d.year, "month": d.month, "day": d.day},
        "time": {"hours": 0, "minutes": 0, "seconds": 0, "nanos": 0},
    }


def date_chunks(start: date, end: date, max_days: int) -> list[tuple[date, date]]:
    """Split closed-open [start, end) into consecutive chunks of <= max_days."""
    out, cur = [], start
    while cur < end:
        nxt = min(cur + timedelta(days=max_days), end)
        out.append((cur, nxt))
        cur = nxt
    return out


class HealthClient:
    def __init__(
        self,
        tokens: TokenSource,
        transport: Transport = urllib_transport,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 4,
    ) -> None:
        self.tokens, self.transport, self.sleep, self.max_retries = (
            tokens,
            transport,
            sleep,
            max_retries,
        )

    def _request(self, method: str, url: str, body: dict[str, Any] | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        force, refreshed, attempt = False, False, 0
        while True:
            headers = {
                "Authorization": f"Bearer {self.tokens.access_token(force_refresh=force)}",
                "Accept": "application/json",
            }
            if data is not None:
                headers["Content-Type"] = "application/json"
            status, payload = self.transport(method, url, headers, data)
            force = False
            if 200 <= status < 300:
                if not isinstance(payload, dict):
                    raise ApiError(status, {"error": {"message": "non-object JSON response"}})
                return payload
            if status == 401 and not refreshed:
                refreshed = force = True
                continue
            if (status == 429 or status >= 500) and attempt < self.max_retries:
                self.sleep(min(2**attempt, 30))
                attempt += 1
                continue
            raise ApiError(status, payload)

    def list_points(
        self, spec: DataTypeSpec, filter_expr: str, page_size: int = 1000, max_pages: int = 200
    ) -> list[dict]:
        points: list[dict] = []
        token: str | None = None
        for _ in range(max_pages):
            params = {"filter": filter_expr, "pageSize": str(page_size)}
            if token:
                params["pageToken"] = token
            url = f"{BASE}/{spec.name}/dataPoints?" + urllib.parse.urlencode(
                params, quote_via=urllib.parse.quote
            )
            payload = self._request("GET", url)
            batch = payload.get("dataPoints", [])
            if isinstance(batch, list):
                points.extend(p for p in batch if isinstance(p, dict))
            token = payload.get("nextPageToken") or None
            if not token:
                break
        return points

    def daily_rollup(self, spec: DataTypeSpec, start: date, end: date) -> list[dict]:
        points: list[dict] = []
        url = f"{BASE}/{spec.name}/dataPoints:dailyRollUp"
        for c_start, c_end in date_chunks(start, end, spec.max_days):
            body = {"range": {"start": _civil(c_start), "end": _civil(c_end)}, "windowSizeDays": 1}
            payload = self._request("POST", url, body)
            batch = payload.get("rollupDataPoints", [])
            if isinstance(batch, list):
                points.extend(p for p in batch if isinstance(p, dict))
        return points


def build_filter(spec: DataTypeSpec, start: date, end: date, utc_offset: str = "+07:00") -> str:
    """AIP-160 filter for list endpoints (snake_case type names; only >= and <)."""
    s = spec.snake
    if spec.record == "daily":
        field, lo, hi = f"{s}.date", start.isoformat(), end.isoformat()
    elif spec.record == "sample":
        field, lo, hi = f"{s}.sample_time.civil_time", f"{start}T00:00:00", f"{end}T00:00:00"
    elif spec.name == "sleep":
        field, lo, hi = "sleep.interval.civil_end_time", f"{start}T00:00:00", f"{end}T00:00:00"
    elif spec.record == "interval" or spec.name == "exercise":
        field, lo, hi = f"{s}.interval.civil_start_time", f"{start}T00:00:00", f"{end}T00:00:00"
    else:  # other sessions (e.g. IRN, ECG) use physical time
        field = f"{s}.interval.start_time"
        lo, hi = f"{start}T00:00:00{utc_offset}", f"{end}T00:00:00{utc_offset}"
    return f'{field} >= "{lo}" AND {field} < "{hi}"'
