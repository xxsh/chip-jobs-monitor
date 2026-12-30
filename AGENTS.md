# Repository Guidelines

## Project Structure & Module Organization

- `daily.py` orchestrates fetching, diffing, scoring, and reporting; `fetch.py` handles NVIDIA (Playwright), while `sources/` (`amazon`, `amd`, `apple`, `arm`, `intel` via `workday.py`, `microsoft`) and `fetch_sources.py` handle HTTP company adapters.
- `scorer/src/scorer/` contains profile extraction (`profile.py`), Stage-1 semantic intent triage (`intent.py`), scoring (`score.py`), title eligibility rules (`eligibility.py`, `excluded_titles.json`), the Codex CLI wrapper (`llm.py`), and JSON schemas (`schemas/`).
- `db.py` and `db/schema.sql` provide MySQL persistence (`runs`, `jobs`, `job_snapshots`, `scores`, `resume_scores`, `job_applications`, `cancellations`); `db.mjs` remains required by Node scripts.
- `scripts/` contains MySQL maintenance/import tools (`migrate-db.mjs`, `backfill-db.mjs`, `backfill-posted-dates.mjs`, `import-rescore-report.py`) and the dashboard server (`dashboard-server.mjs`, `application-history.mjs`); `web/` holds dashboard assets.
- Tests live at the repository root and under `scripts/`; fixtures live in `fixtures/`. Generated outputs go to `snapshots/`, `reports/`, `logs/`, and `scorer/cache/`.

## Build, Test, and Development Commands

Run from the repository root; no application build step is configured.

- `./run-daily.sh`: run the live pipeline with MySQL defaults, proxy removal, `caffeinate`, and a watchdog; fetches jobs and writes database records.
- `npm run daily:py`: run `daily.py` directly via `.venv/bin/python` (supports `MONITOR_SOURCES`, `SEED_SOURCES`, and `NVIDIA_SKIP_FETCH=1`).
- `npm run dashboard`: serve the dashboard at `http://127.0.0.1:4173` (override with `DASHBOARD_PORT`).
- `npm run db:migrate`, `npm run db:backfill`, `npm run db:backfill-posted-dates`, `npm run rescore:import`: manage MySQL schema, historical backfill, and manual rescore imports into `resume_scores`.
- `npm run daily:test`: run Python pipeline, Arm, Apple, Microsoft, fetch, scorer, and intent triage tests.
- `npm test`: run Node tests (`db.test.mjs` and `scripts/application-history.test.mjs`).
- `npm run fetch:verify`: compare rendering against golden snapshots.
- `npm run db:verify`: check Python/Node persistence parity; requires local MySQL.

## Coding Style & Naming Conventions

Use four-space indentation and `snake_case` in Python. JavaScript uses ES modules, two-space indentation, `camelCase`, single quotes, and semicolons. Preserve existing JSON field names. Prefer explicit error handling and type annotations for new interfaces. No formatter or linter is configured; follow surrounding code and keep diffs focused.

## Testing Guidelines

Use Python `unittest` (`*_test.py` or `test_*.py`, with `test_*` methods) and Node `node:test` (`*.test.mjs`). Add regression tests for behavior changes, including failure paths. Run the smallest relevant suite first. No numeric coverage threshold is configured.

## Commit & Pull Request Guidelines

Follow existing subjects such as `fix(fetch): reject incomplete NVIDIA search results` and `test: include fetch and scorer suites`. Use one commit per requirement or bug fix and open one separate PR for each commit. PRs should explain the problem, resulting behavior, and validation; link relevant issues and include screenshots for dashboard changes.

## Job Matching and Recommendations

- Exclude internships and campus or new graduate roles across all companies. Apply this rule to daily reports, dashboard rankings, and manual reviews of new, high-scoring, or canceled jobs, even when a past score was high.
- Match only the job title (`name` or `title`). Use `scorer/src/scorer/excluded_titles.json` as the shared rule set for Python (`scorer.eligibility.exclusion_reason`) and MySQL (`scripts/dashboard-server.mjs`). A description mentioning interns or a title containing “International” alone should never trigger exclusion.
- Skip excluded jobs before allocating model scoring slots. Record a zero score with `skippedReason` set to `intern` or `new_grad` for deduplication. Stage-1 semantic intent triage (`scorer/src/scorer/intent.py`, threshold `INTENT_TRIAGE_MIN_PROBABILITY=0.40`, defaulting to batched lightweight subscription `codex exec -m gpt-6-luna --ephemeral --no-subagents --effort low` via `INTENT_TRIAGE_PROVIDER=codex`, or opt-in Gemini Flash-Lite when `INTENT_TRIAGE_PROVIDER=gemini`, failing open on errors) similarly diverts misaligned roles with `skippedReason` set to `low_intent` before consuming per-run scoring slots. Keep skips and cached scores for excluded titles out of recommendations, fit summaries, and best-score calculations.
- Preserve raw snapshots, historical scores, cancellation records, and overall job counts. When changing title rules, test both exclusions and false positives in `daily_test.py` and `score_test.py`, and check that Python and MySQL agree.
- Non-semiconductor or mixed-catalog sources may also define a per-source `score_filter` in `sources/__init__.py` (for example, `ai_data_title_filter` on Amazon and `apple_score_filter` on Apple); filtered jobs are still snapshotted and persisted to MySQL, and only bypass model scoring.
- Scoring (`scorer/src/scorer/score.py`) evaluates full job descriptions using a requirement-first `coverageMatrix` and deterministically caps scores below `80` (`79` / `Good fit` / `Maybe`) when two or more core hard requirements are `missing`.

## Configuration & Data Integrity

MySQL and `scorer/cache/profile_latest.json` are required for daily scoring. Supply credentials through environment variables; never commit secrets, `.env`, or personal resume data.

Preserve source-specific filenames: NVIDIA uses `{date}_{slug}.json`; others use `{date}_{source}_{slug}.json`. Compare only earlier, same-source snapshots. Reject incomplete fetches and all-source failures. `daily.py` strips proxy environment variables before fetching and scoring, and retries transient NVIDIA fetch failures (default `NVIDIA_FETCH_ATTEMPTS=5`). Prioritize new jobs; persist backlog scores to the profile-aware `resume_scores` ledger.

The dashboard (`scripts/dashboard-server.mjs`) displays each active job's latest score event across `resume_scores` and `scores` (preferring `resume_scores` on ties) and joins requisition application history from `job_applications` via `scripts/application-history.mjs`.

`AGENTS.md` is tracked in git and must stay free of personal paths, credentials, or resume details. Keep `CLAUDE.md` local-only (`.gitignore`): never commit or push it.
