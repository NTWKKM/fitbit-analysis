# ARCHITECTURE.md — Fitbit Air → Google Health API → Antigravity

## System Overview

Local-first Python stdlib pipeline that fetches Fitbit Air health data from **Google Health API v4** (`health.googleapis.com`), persists normalized records in **SQLite** (`data/health.db`, WAL mode) alongside monthly gzipped raw archives (`data/raw/<type>/YYYY-MM.json.gz`), computes **multi-horizon analytics** (Short 7/14d · Medium 30/90d · Long 180/365d/All + monthly), and feeds the `fitbit-report` Antigravity skill to render Generative UI HTML artifacts.

```mermaid
flowchart TB
  ENV[".env"] --> CFG["config.py"] --> AUTH["auth.py (Loopback OAuth + PKCE)"]
  AUTH --> CLI_HTTP["client.py (list / dailyRollUp)"]
  CAT["catalog.py (33 types)"] --> CLI_HTTP
  CLI_HTTP --> SYNC["sync.py (backfill / daily sync)"]
  SYNC --> RAW["data/raw/<type>/YYYY-MM.json.gz"]
  SYNC --> NORM["normalize.py (+ totalAzm)"]
  NORM --> DB["store.py -> data/health.db (SQLite WAL)"]
  DB --> AN["analyze.py (Short / Medium / Long / Monthly)"]
  DB --> PI["insights.py (readiness / load / sleep / lag / wear)"]
  PI --> VIEWS
  AN --> VIEWS["data/views/summary.json & daily.json"]
  VIEWS & HIST["data/insights/history/"] --> SKILL[".agents/skills/fitbit-report/SKILL.md"]
  SKILL --> UI["Antigravity Generative UI (Dashboard + Inline Widget)"]
```

## Module Seams

| Module | Responsibility | External I/O |
|---|---|---|
| `fitbit_health/config.py` | Load `.env` and validate `Settings` + optional `PersonalGoals` (`data/goals.json`) | Reads `.env`, `data/goals.json` |
| `fitbit_health/transport.py` | Thin `urllib.request` wrapper (`Transport` protocol for DI) | HTTPS |
| `fitbit_health/catalog.py` | Declarative registry of 33 Google Health API v4 data types & 5 read-only scopes | None |
| `fitbit_health/auth.py` | Loopback HTTP server (`localhost:<port>/callback`), PKCE S256, token refresh | Browser, OAuth2 token endpoint, `.secrets/token.json` |
| `fitbit_health/client.py` | Paginated `list_points`, auto-chunked `daily_rollup` (14d/90d), AIP-160 filters, 429/5xx backoff, 401 refresh | `health.googleapis.com/v4` |
| `fitbit_health/normalize.py` | Convert raw points to per-civil-day metrics (`totalAzm`, sleep stages, temp delta; missing stays absent) | None |
| `fitbit_health/store.py` | SQLite WAL store (`daily_metrics`, `exercises`, `events`, `sync_state`, `sync_runs`, `insights_history`) + atomic monthly `.json.gz` archive | `data/health.db`, `data/raw/` |
| `fitbit_health/sync.py` | Resumable month-by-month `run_backfill` (5y max, 6m empty stop), incremental `run_sync` (3d overlap), `build_views`, `import_legacy_raw` | API + SQLite + `data/views/` |
| `fitbit_health/analyze.py` | Highlight resolution, partial-today anomaly exclusion, `analyze`, and `analyze_horizons` (7/14/30/90/180/365d/All + monthly) | None |
| `fitbit_health/insights.py` | Personal analytics (pure stdlib): wear guard, jargon-free `plainSummary` (headline, 3 pillars, 3 daily actions, cautions), readiness z-score, multi-signal illness/strain detector, today's action plan, training load/ACWR, exercise intelligence (HR zones & recovery cost), sleep architecture/debt/quality/regularity/social jetlag, weight trend, lag effects → `personal` block in `summary.json`/`daily.json` | None |
| `fitbit_health/cli.py` | CLI commands (`login`, `sync`, `backfill`, `views`, `fetch`, `status`, `brief`, `save-insight` with `easySummary`/`easyBullets`, `compare`, `render` with `--only` & compact widget payload, proactive token expiry warnings) | `data/`, `templates/` |
| `templates/report.html` | Unified dual-mode web report & dashboard (Thai, UI/UX Pro Max): persistent header switcher between **Easy Summary Mode** (`mode=easy`, default 1-page jargon-free takeaway, 3 daily actions, 3 health pillars, practical tips & simple goals) and **Deep Dive Mode** (`mode=deep`, Executive Summary + 4 scrolling chapters with folded `<details>` daily tables, collapsible persistent filter bar, inline SVG charts with crosshair tooltips, sortable accessible tables, glossary & reference thresholds; rendered to `fitbit_report.html`) | None |
| `templates/summary_widget.html` | Compact ≤450px inline `<agent-embed>` plain-Thai summary widget with today's 3 actions, 3 everyday KPIs, and collapsible `<details>` technical metrics/sparklines (`fitbit_summary.html`) | None (CSP-safe) |

## Data Flow & Privacy Boundaries

- Credentials live exclusively in `.env` and `.secrets/token.json` (`0600`), both gitignored.
- Health data (PHI) lives locally in `data/` (gitignored).
- Network traffic goes strictly to `accounts.google.com`, `oauth2.googleapis.com`, and `health.googleapis.com`.
