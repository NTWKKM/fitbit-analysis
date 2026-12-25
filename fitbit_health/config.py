"""Settings loaded from environment / .env (never hardcode secrets)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SECRETS_DIR = ROOT / ".secrets"
TOKEN_PATH = SECRETS_DIR / "token.json"
DATA_DIR = ROOT / "data"
TEMPLATES_DIR = ROOT / "templates"


class ConfigError(RuntimeError):
    pass


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env loader; existing env vars win."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Settings:
    client_id: str
    client_secret: str
    redirect_port: int
    tz_name: str

    @property
    def redirect_uri(self) -> str:
        return f"http://localhost:{self.redirect_port}/callback"


def get_settings() -> Settings:
    load_dotenv()
    client_id = os.environ.get("GOOGLE_HEALTH_CLIENT_ID", "").strip()
    client_secret = os.environ.get("GOOGLE_HEALTH_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise ConfigError(
            "Missing GOOGLE_HEALTH_CLIENT_ID / GOOGLE_HEALTH_CLIENT_SECRET. "
            "Copy .env.example to .env and fill in your OAuth client values."
        )
    port_raw = os.environ.get("GOOGLE_HEALTH_REDIRECT_PORT", "8765")
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise ConfigError(
            f"GOOGLE_HEALTH_REDIRECT_PORT must be an integer, got {port_raw!r}"
        ) from exc
    return Settings(
        client_id=client_id,
        client_secret=client_secret,
        redirect_port=port,
        tz_name=os.environ.get("TZ_NAME", "Asia/Bangkok"),
    )


@dataclass(frozen=True)
class PersonalGoals:
    """User-configurable wellness targets loaded from data/goals.json with safe defaults."""

    steps_goal: int = 8000
    sleep_target_min: int = 420
    azm_weekly_goal: int = 150
    active_day_azm: int = 20
    hard_day_azm: int = 100
    early_bed_min: int = 330  # 23:30 expressed as minutes since 18:00
    min_valid_sleep_min: int = 240

    def to_dict(self) -> dict[str, int]:
        return {
            "stepsGoal": self.steps_goal,
            "sleepTargetMin": self.sleep_target_min,
            "azmWeeklyGoal": self.azm_weekly_goal,
            "activeDayAzm": self.active_day_azm,
            "hardDayAzm": self.hard_day_azm,
            "earlyBedMin": self.early_bed_min,
            "minValidSleepMin": self.min_valid_sleep_min,
        }


def _bounded_int(raw: dict[str, Any], key: str, default: int, lo: int, hi: int) -> int:
    val = raw.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return default
    ival = int(round(val))
    return ival if lo <= ival <= hi else default


def load_goals(path: Path = DATA_DIR / "goals.json") -> PersonalGoals:
    """Load personal goals from JSON with boundary validation; missing/invalid fields use defaults."""
    if not path.exists():
        return PersonalGoals()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return PersonalGoals()
    if not isinstance(raw, dict):
        return PersonalGoals()
    return PersonalGoals(
        steps_goal=_bounded_int(raw, "stepsGoal", 8000, 1000, 50000),
        sleep_target_min=_bounded_int(raw, "sleepTargetMin", 420, 300, 660),
        azm_weekly_goal=_bounded_int(raw, "azmWeeklyGoal", 150, 30, 1500),
        active_day_azm=_bounded_int(raw, "activeDayAzm", 20, 5, 300),
        hard_day_azm=_bounded_int(raw, "hardDayAzm", 100, 30, 500),
        early_bed_min=_bounded_int(raw, "earlyBedMin", 330, 120, 600),
        min_valid_sleep_min=_bounded_int(raw, "minValidSleepMin", 240, 120, 360),
    )
