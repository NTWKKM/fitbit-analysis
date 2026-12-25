"""Data types readable for Fitbit Air (and other sources synced to Google Health).

Source: https://developers.google.com/health/data-types (fetched 2026-11-20).
Strategy: use dailyRollUp when supported (one aggregated value per civil day),
otherwise the list endpoint with a record-type-specific filter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

SCOPE_PREFIX = "https://www.googleapis.com/auth/googlehealth."

SCOPES = [
    SCOPE_PREFIX + s
    for s in (
        "activity_and_fitness.readonly",
        "health_metrics_and_measurements.readonly",
        "sleep.readonly",
        "irn.readonly",
        "nutrition.readonly",
    )
]

Record = Literal["interval", "sample", "daily", "session"]
Method = Literal["rollup", "list"]

# dailyRollUp max query range (days) — 14 for these, 90 for everything else.
_ROLLUP_14 = {"heart-rate", "active-minutes", "total-calories", "calories-in-heart-rate-zone"}


@dataclass(frozen=True)
class DataTypeSpec:
    name: str  # kebab-case, used in URL path
    record: Record
    method: Method

    @property
    def snake(self) -> str:  # used inside filter expressions
        return self.name.replace("-", "_")

    @property
    def camel(self) -> str:  # JSON payload key in responses
        head, *rest = self.name.split("-")
        return head + "".join(p.capitalize() for p in rest)

    @property
    def max_days(self) -> int:
        return 14 if self.name in _ROLLUP_14 else 90


def _s(name: str, record: Record, method: Method) -> DataTypeSpec:
    return DataTypeSpec(name, record, method)


DATA_TYPES: list[DataTypeSpec] = [
    # Activity (interval, rollup-capable)
    _s("steps", "interval", "rollup"),
    _s("distance", "interval", "rollup"),
    _s("floors", "interval", "rollup"),
    _s("active-zone-minutes", "interval", "rollup"),
    _s("active-minutes", "interval", "rollup"),
    _s("total-calories", "interval", "rollup"),
    _s("active-energy-burned", "interval", "rollup"),
    _s("sedentary-period", "interval", "rollup"),
    _s("time-in-heart-rate-zone", "interval", "rollup"),
    _s("calories-in-heart-rate-zone", "interval", "rollup"),
    _s("swim-lengths-data", "interval", "rollup"),
    _s("altitude", "interval", "rollup"),
    _s("activity-level", "interval", "list"),
    # Heart & vitals
    _s("heart-rate", "sample", "rollup"),
    _s("daily-resting-heart-rate", "daily", "list"),
    _s("daily-heart-rate-variability", "daily", "list"),
    _s("daily-heart-rate-zones", "daily", "list"),
    _s("heart-rate-variability", "sample", "list"),
    _s("daily-respiratory-rate", "daily", "list"),
    _s("respiratory-rate-sleep-summary", "sample", "list"),
    _s("daily-oxygen-saturation", "daily", "list"),
    _s("oxygen-saturation", "sample", "list"),
    _s("daily-sleep-temperature-derivations", "daily", "list"),
    _s("irregular-rhythm-notification", "session", "list"),
    # Fitness
    _s("daily-vo2-max", "daily", "list"),
    _s("vo2-max", "sample", "list"),
    _s("run-vo2-max", "sample", "rollup"),
    # Sessions
    _s("sleep", "session", "list"),
    _s("exercise", "session", "list"),
    # Body / logs (only present if synced from scale or app)
    _s("weight", "sample", "rollup"),
    _s("body-fat", "sample", "rollup"),
    _s("hydration-log", "session", "rollup"),
    _s("nutrition-log", "session", "rollup"),
]

BY_NAME = {s.name: s for s in DATA_TYPES}
