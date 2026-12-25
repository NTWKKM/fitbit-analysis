"""Local-first SQLite store (data/health.db) + monthly gzipped raw archive."""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional

from .config import DATA_DIR

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS sync_state (
    data_type       TEXT PRIMARY KEY,
    earliest_date   TEXT,
    latest_date     TEXT,
    backfill_cursor TEXT,
    backfill_done   INTEGER NOT NULL DEFAULT 0,
    empty_streak    INTEGER NOT NULL DEFAULT 0,
    last_sync_at    TEXT,
    total_points    INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT
);

CREATE TABLE IF NOT EXISTS daily_metrics (
    date        TEXT NOT NULL,
    metric      TEXT NOT NULL,
    value       REAL NOT NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (date, metric)
);
CREATE INDEX IF NOT EXISTS idx_daily_metrics_metric_date ON daily_metrics(metric, date);

CREATE TABLE IF NOT EXISTS exercises (
    id            TEXT PRIMARY KEY,
    date          TEXT NOT NULL,
    start_time    TEXT,
    duration_min  REAL,
    exercise_type TEXT NOT NULL,
    manual        INTEGER NOT NULL DEFAULT 0,
    metrics_json  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exercises_date ON exercises(date);

CREATE TABLE IF NOT EXISTS events (
    id           TEXT PRIMARY KEY,
    date         TEXT NOT NULL,
    time         TEXT,
    data_type    TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_date ON events(date);

CREATE TABLE IF NOT EXISTS sync_runs (
    run_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    mode           TEXT NOT NULL,
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    start_date     TEXT,
    end_date       TEXT,
    points_fetched INTEGER NOT NULL DEFAULT 0,
    errors_json    TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS insights_history (
    date         TEXT PRIMARY KEY,
    generated_at TEXT NOT NULL,
    summary      TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
"""


def _exercise_id(d: str, ex: dict[str, Any]) -> str:
    if ex.get("id"):
        return str(ex["id"])
    raw = f"{d}|{ex.get('start', '')}|{ex.get('type', '')}|{ex.get('durationMin', '')}"
    return "ex:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _event_id(d: str, data_type: str, ev: dict[str, Any]) -> str:
    if ev.get("id"):
        return str(ev["id"])
    raw = f"{d}|{data_type}|{ev.get('time', '')}|{json.dumps(ev, sort_keys=True)}"
    return "ev:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def write_raw_month(
    data_type: str, ym: str, points: list[dict], raw_dir: Path = DATA_DIR / "raw"
) -> Path:
    """Atomically write gzipped monthly raw snapshot: data/raw/<type>/YYYY-MM.json.gz."""
    target = raw_dir / data_type / f"{ym}.json.gz"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".gz.tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        json.dump(points, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, target)
    return target


def read_raw_month(data_type: str, ym: str, raw_dir: Path = DATA_DIR / "raw") -> list[dict]:
    path = raw_dir / data_type / f"{ym}.json.gz"
    if not path.exists():
        return []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, list) else []


class HealthStore:
    def __init__(self, db_path: Path = DATA_DIR / "health.db") -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> HealthStore:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    # ---------- writes ----------

    def upsert_days(self, days: list[dict[str, Any]], updated_at: str) -> None:
        m_rows: list[tuple[str, str, float, str]] = []
        e_rows: list[tuple[str, str, str, Optional[float], str, int, str]] = []
        v_rows: list[tuple[str, str, str, str, str]] = []

        for day in days:
            d = day["date"]
            for k, v in (day.get("metrics") or {}).items():
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                    m_rows.append((d, k, float(v), updated_at))
            for ex in day.get("exercises") or []:
                e_rows.append(
                    (
                        _exercise_id(d, ex),
                        d,
                        str(ex.get("start") or ""),
                        ex.get("durationMin"),
                        str(ex.get("type") or "UNKNOWN"),
                        1 if ex.get("manual") else 0,
                        json.dumps(ex.get("metrics") or {}, ensure_ascii=False),
                    )
                )
            for ev in day.get("events") or []:
                dt = str(ev.get("dataType") or "event")
                v_rows.append(
                    (
                        _event_id(d, dt, ev),
                        d,
                        str(ev.get("time") or ""),
                        dt,
                        json.dumps(ev, ensure_ascii=False),
                    )
                )

        with self.conn:
            if m_rows:
                self.conn.executemany(
                    "INSERT INTO daily_metrics(date, metric, value, updated_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(date, metric) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    m_rows,
                )
            if e_rows:
                self.conn.executemany(
                    "INSERT INTO exercises(id, date, start_time, duration_min, exercise_type, manual, metrics_json) "
                    "VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                    "duration_min=excluded.duration_min, metrics_json=excluded.metrics_json",
                    e_rows,
                )
            if v_rows:
                self.conn.executemany(
                    "INSERT INTO events(id, date, time, data_type, payload_json) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET payload_json=excluded.payload_json",
                    v_rows,
                )

    def get_sync_state(self, data_type: str) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM sync_state WHERE data_type = ?", (data_type,)
        ).fetchone()
        return dict(row) if row else {}

    def all_sync_states(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM sync_state ORDER BY data_type").fetchall()
        return [dict(r) for r in rows]

    def update_sync_state(
        self,
        data_type: str,
        *,
        earliest_date: Optional[str] = None,
        latest_date: Optional[str] = None,
        backfill_cursor: Optional[str] = None,
        backfill_done: Optional[int] = None,
        empty_streak: Optional[int] = None,
        last_sync_at: Optional[str] = None,
        add_points: int = 0,
        last_error: Optional[str] = None,
    ) -> None:
        cur = self.get_sync_state(data_type)
        e_old, l_old = cur.get("earliest_date"), cur.get("latest_date")
        e_new = min(x for x in (e_old, earliest_date) if x) if (e_old or earliest_date) else None
        l_new = max(x for x in (l_old, latest_date) if x) if (l_old or latest_date) else None
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO sync_state(
                    data_type, earliest_date, latest_date, backfill_cursor,
                    backfill_done, empty_streak, last_sync_at, total_points, last_error
                ) VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(data_type) DO UPDATE SET
                    earliest_date=excluded.earliest_date,
                    latest_date=excluded.latest_date,
                    backfill_cursor=excluded.backfill_cursor,
                    backfill_done=excluded.backfill_done,
                    empty_streak=excluded.empty_streak,
                    last_sync_at=excluded.last_sync_at,
                    total_points=excluded.total_points,
                    last_error=excluded.last_error
                """,
                (
                    data_type,
                    e_new,
                    l_new,
                    backfill_cursor if backfill_cursor is not None else cur.get("backfill_cursor"),
                    backfill_done if backfill_done is not None else cur.get("backfill_done", 0),
                    empty_streak if empty_streak is not None else cur.get("empty_streak", 0),
                    last_sync_at if last_sync_at is not None else cur.get("last_sync_at"),
                    int(cur.get("total_points", 0)) + add_points,
                    last_error,
                ),
            )

    def record_run(
        self,
        mode: str,
        started_at: str,
        finished_at: str,
        start_date: str,
        end_date: str,
        points_fetched: int,
        errors: dict[str, str],
    ) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO sync_runs(mode, started_at, finished_at, start_date, end_date, points_fetched, errors_json) "
                "VALUES(?,?,?,?,?,?,?)",
                (
                    mode,
                    started_at,
                    finished_at,
                    start_date,
                    end_date,
                    points_fetched,
                    json.dumps(errors, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid or 0)

    def save_insight(self, day_iso: str, generated_at: str, payload: dict[str, Any]) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO insights_history(date, generated_at, summary, payload_json) VALUES(?,?,?,?) "
                "ON CONFLICT(date) DO UPDATE SET generated_at=excluded.generated_at, "
                "summary=excluded.summary, payload_json=excluded.payload_json",
                (
                    day_iso,
                    generated_at,
                    str(payload.get("summary", "")),
                    json.dumps(payload, ensure_ascii=False),
                ),
            )

    # ---------- reads ----------

    def date_bounds(self) -> tuple[Optional[str], Optional[str]]:
        row = self.conn.execute(
            "SELECT MIN(date) AS lo, MAX(date) AS hi FROM daily_metrics"
        ).fetchone()
        return (row["lo"], row["hi"]) if row else (None, None)

    def counts(self) -> dict[str, int]:
        return {
            "metric_rows": self.conn.execute("SELECT COUNT(*) FROM daily_metrics").fetchone()[0],
            "days": self.conn.execute("SELECT COUNT(DISTINCT date) FROM daily_metrics").fetchone()[
                0
            ],
            "metrics": self.conn.execute(
                "SELECT COUNT(DISTINCT metric) FROM daily_metrics"
            ).fetchone()[0],
            "exercises": self.conn.execute("SELECT COUNT(*) FROM exercises").fetchone()[0],
            "events": self.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            "sync_runs": self.conn.execute("SELECT COUNT(*) FROM sync_runs").fetchone()[0],
            "insights": self.conn.execute("SELECT COUNT(*) FROM insights_history").fetchone()[0],
        }

    def last_sync_finished_at(self) -> Optional[str]:
        row = self.conn.execute(
            "SELECT finished_at FROM sync_runs WHERE mode IN ('sync', 'backfill') "
            "ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        return str(row["finished_at"]) if row and row["finished_at"] else None

    def get_latest_insight(self) -> Optional[dict[str, Any]]:
        row = self.conn.execute(
            "SELECT date, generated_at, summary, payload_json FROM insights_history "
            "ORDER BY date DESC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        return {
            "date": row["date"],
            "generatedAt": row["generated_at"],
            "summary": row["summary"],
            "payload": json.loads(row["payload_json"]),
        }

    def list_insights(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT date, generated_at, summary, payload_json FROM insights_history "
            "ORDER BY date DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            {
                "date": r["date"],
                "generatedAt": r["generated_at"],
                "summary": r["summary"],
                "payload": json.loads(r["payload_json"]),
            }
            for r in rows
        ]

    def load_days(
        self, start: Optional[date] = None, end_inclusive: Optional[date] = None
    ) -> list[dict[str, Any]]:
        lo_s, hi_s = self.date_bounds()
        if not lo_s or not hi_s:
            return []
        s_date = start or date.fromisoformat(lo_s)
        e_date = end_inclusive or date.fromisoformat(hi_s)
        s_iso, e_iso = s_date.isoformat(), e_date.isoformat()

        metrics: dict[str, dict[str, float]] = defaultdict(dict)
        for r in self.conn.execute(
            "SELECT date, metric, value FROM daily_metrics WHERE date >= ? AND date <= ?",
            (s_iso, e_iso),
        ):
            metrics[r["date"]][r["metric"]] = r["value"]

        exercises: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in self.conn.execute(
            "SELECT id, date, start_time, duration_min, exercise_type, manual, metrics_json "
            "FROM exercises WHERE date >= ? AND date <= ? ORDER BY date, start_time",
            (s_iso, e_iso),
        ):
            exercises[r["date"]].append(
                {
                    "id": r["id"],
                    "type": r["exercise_type"],
                    "start": r["start_time"],
                    "durationMin": r["duration_min"],
                    "manual": bool(r["manual"]),
                    "metrics": json.loads(r["metrics_json"]),
                }
            )

        events: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in self.conn.execute(
            "SELECT date, payload_json FROM events WHERE date >= ? AND date <= ? ORDER BY date, time",
            (s_iso, e_iso),
        ):
            events[r["date"]].append(json.loads(r["payload_json"]))

        out: list[dict[str, Any]] = []
        cur = s_date
        while cur <= e_date:
            k = cur.isoformat()
            out.append(
                {
                    "date": k,
                    "metrics": metrics.get(k, {}),
                    "exercises": exercises.get(k, []),
                    "events": events.get(k, []),
                }
            )
            cur += timedelta(days=1)
        return out

    def load_monthly_aggregates(
        self, metric_keys: Optional[list[str]] = None
    ) -> list[dict[str, Any]]:
        """SQL-level YYYY-MM averages & counts for long-term multi-month/multi-year trends."""
        sql = (
            "SELECT substr(date, 1, 7) AS ym, metric, AVG(value) AS avg_v, SUM(value) AS sum_v, COUNT(*) AS n "
            "FROM daily_metrics"
        )
        params: list[Any] = []
        if metric_keys:
            placeholders = ",".join("?" for _ in metric_keys)
            sql += f" WHERE metric IN ({placeholders})"
            params.extend(metric_keys)
        sql += " GROUP BY ym, metric ORDER BY ym"

        months: dict[str, dict[str, Any]] = {}
        for r in self.conn.execute(sql, params):
            ym = r["ym"]
            m = months.setdefault(ym, {"month": ym, "metrics": {}, "counts": {}})
            m["metrics"][r["metric"]] = round(float(r["avg_v"]), 3)
            m["counts"][r["metric"]] = int(r["n"])

        ex_counts = {
            r["ym"]: int(r["n"])
            for r in self.conn.execute(
                "SELECT substr(date, 1, 7) AS ym, COUNT(*) AS n FROM exercises GROUP BY ym"
            )
        }
        for ym, m in months.items():
            m["exerciseSessions"] = ex_counts.get(ym, 0)
        return [months[k] for k in sorted(months)]
