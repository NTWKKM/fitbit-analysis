# DESIGN.md — Architecture Decision Records

## ADR-001: Python Standard Library Only (Zero External Dependencies)
- **Decision**: Implement the entire package (`fitbit_health/`) and test suite (`tests/`) using Python stdlib (`urllib`, `http.server`, `sqlite3`, `gzip`, `zoneinfo`, `unittest`, `statistics`, `json`).
- **Rationale**: User explicitly requested Python-only with no extra package installs. Keeps setup instant, avoids supply-chain/venv friction, and ensures portability.

## ADR-002: Loopback OAuth 2.0 + PKCE (S256)
- **Decision**: Local ephemeral `HTTPServer` on `127.0.0.1:<port>/callback` with `state` CSRF validation and PKCE S256, storing tokens in `.secrets/token.json` (`0600`).
- **Note**: Apps in Google Cloud "Testing" publishing status issue refresh tokens expiring after 7 days (`refresh_token_expires_in: 604799`). `ReauthRequired` surfaces a clear prompt to re-run `login`.

## ADR-003: Fetch All Readable Fitbit Air Data Types with Graceful Degradation
- **Decision**: Query all 33 readable data types in `catalog.py`. If a type returns `403` (missing scope) or another API error, record it in `sync_state.last_error` and continue fetching remaining types.

## ADR-004: Missing Data Stays Absent (Never Coerced to 0)
- **Decision**: Days without data omit metric rows from `daily_metrics`; charts break lines on `null` and statistics exclude missing days.

## ADR-005: Custom Inline SVG Charts in Generative UI Templates
- **Decision**: Render all sparklines, bar charts, stacked sleep-stage bars, and dual-axis line charts with vanilla JS generating inline `<svg>` styled via Antigravity semantic CSS tokens (`--chart-1..6`, `--border`, `--foreground`).

## ADR-006: SQLite WAL Store + Monthly Gzipped Raw Archive + Multi-Horizon Views
- **Decision**: Persist normalized records in `data/health.db` (SQLite WAL mode) with idempotent `UPSERT`, checkpoint `backfill_cursor` per calendar month, archive raw points to `data/raw/<type>/YYYY-MM.json.gz`, and pre-compute `data/views/summary.json` (7/14/30/90/180/365d/All + monthly).
- **Rationale**: Enables resumable multi-year backfill (including high-volume intraday streams) and fast 3-day-overlap daily sync without duplicate rows or loading gigabytes of JSON into agent context.

## ADR-007: Derived `totalAzm` & Partial-Today Anomaly Exclusion
- **Decision**: Sum `sumInFatBurnHeartZone + sumInCardioHeartZone + sumInPeakHeartZone` into `active-zone-minutes.totalAzm` when `totalSum` is absent; exclude today's incomplete day from cumulative metric (`steps`, `distance`, `total-calories`, etc.) z-score anomaly detection.
- **Rationale**: Validated against real Fitbit Air API responses where AZM is split by zone and mid-day runs otherwise false-alarm on partial totals.

## ADR-008: Personal Analytics in a Separate Pure Module (`insights.py`)
- **Decision**: Compute readiness, ACWR/consistency, sleep architecture/debt/social jetlag, lag effects and the wear guard in `insights.py` (no I/O), exposed as `personal` in `summary.json` (without per-day array) and `daily.json` (with 90-day `daily`). Templates read `D.personal`; agent narrative stays in `D.insights`.
- **Rationale**: Deterministic, unit-testable numbers; the agent narrates rather than computes.

## ADR-009: Wear Guard Overrides ADR-004 Only for Load Maths
- **Decision**: Sleep-dependent metrics (HRV, skin temp, sleep stages) are masked unless the night is valid (`wear == full`). AZM absent on a *worn* day counts as 0 for ACWR/consistency only; days with no data stay absent.
- **Rationale**: Prevents un-worn nights from skewing baselines or sleep debt, while a genuine rest day is not mistaken for missing data.

## ADR-010: Observational Lag Effects Reported with Effect Size and n
- **Decision**: Bedtime (<23:30) and hard-day (AZM>100) analyses report group means, % difference, Cohen's d, n and an explicit small-sample label; no p-values or causal claims.
- **Rationale**: ~100 days of single-person data cannot support inferential claims; honest uncertainty beats false precision.

## ADR-012: Single Unified Report (`report.html`) + Inline Summary Widget
- **Decision**: Consolidate `dashboard.html` and `story_report.html` into one unified Thai template `templates/report.html` → `fitbit_report.html` (Executive Summary + 4 scrolling chapters + persistent `localStorage`/URL filter bar + interactive SVG charts with crosshair tooltips + sortable accessible tables + glossary/reference bands + All Metrics explorer), removing both legacy templates while keeping `templates/summary_widget.html` → `fitbit_summary.html` for inline `<agent-embed>` chat summaries.
- **Rationale**: Eliminates overlapping reports and inconsistent styles/filters while preserving every personal-analytics capability and keeping the inline chat widget compact (≤450px).

## ADR-011: Glossary Tooltips & Reference Bands per Standalone Template
- **Decision**: `GLOSS`/`BANDS`/`rangeBar` are self-contained inside `report.html` and `summary_widget.html` (CSS-only `.term::after` tooltips; keyboard-focusable, plus a full glossary table in `report.html`). HRV band is the personal baseline ±1 SD, not an absolute range.
- **Rationale**: Templates must stay standalone and CSP-safe; absolute HRV ranges mislead because HRV is highly individual.

## ADR-013: Compact Widget Payload, Agent Brief & `save-insight` Persistence
- **Decision**: Strip `summary_widget.html` payload to 14 days × 6 highlight metrics + compact personal summary (`compact_widget_payload`, reducing `fitbit_summary.html` from ~400 KB to ~23 KB), strip long chart-only series (`acwrSeries`, `sleep.debt.series`) from `summary.json`, expose `brief` / `save-insight` / `compare` CLI commands, and render HTML artifacts directly to `--out-dir` instead of copying HTML through LLM tokens.
- **Rationale**: Eliminates token burn on large JSON/HTML blobs, enforces wear-guard validation and SQLite `insights_history` persistence with `watchList` follow-up continuity, and enables fast Quick Check vs Full Report vs Deep-Dive execution modes in `SKILL.md`.

## ADR-014: Progressive Disclosure — Dual-Mode Easy/Deep Report & Jargon-Free Digest (`plainSummary`)
- **Decision**: Compute a deterministic, jargon-free Thai digest `personal.plainSummary` in `insights.py` (status headline, 3 everyday pillars, 3 actionable daily targets, plain cautions), extend `save-insight` with backward-compatible `easySummary` and `easyBullets` (validated under Wear Guard), default `report.html` to a clean 1-page **Easy Summary Mode** (`?mode=easy`, persisted in `localStorage`) with a header switcher to **Deep Dive Mode** (`?mode=deep`, folding all 4 raw daily tables inside closed `<details>` by default), and restructure `summary_widget.html` around the plain takeaway + 3 everyday KPIs with technical metrics (`HRV`, `ACWR`, `SpO₂`, 14d sparklines) tucked inside `<details>`.
- **Rationale**: Prevents cognitive overload from clinical/sports-science acronyms on first glance while keeping full longitudinal charts, filters, and statistical metrics one click away.
