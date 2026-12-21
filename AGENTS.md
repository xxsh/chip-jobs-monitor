# Repository Guidelines

## Project Structure & Module Organization

- `daily.py` orchestrates fetching, diffing, scoring, and reporting; `fetch.py` handles NVIDIA, while `sources/` contains other company adapters.
- `scorer/src/scorer/` contains profile extraction, scoring, and JSON schemas.
- `db.py` and `db/schema.sql` provide MySQL persistence; `db.mjs` remains required by Node scripts.
- `scripts/` contains administration tools and the dashboard server; `web/` holds dashboard assets.
- Tests live at the repository root and under `scripts/`; fixtures live in `fixtures/`. Generated outputs go to `snapshots/` and `reports/`.

## Build, Test, and Development Commands

Run from the repository root; no application build step is configured.

- `./run-daily.sh`: run the live pipeline with MySQL defaults, proxy removal, and a watchdog; fetches jobs and writes database records.
- `npm run dashboard`: serve the dashboard at `http://127.0.0.1:4173`.
- `npm run daily:test`: run Python pipeline, Arm, fetch, and scorer tests.
- `npm test`: run Node tests.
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
- Skip excluded jobs before allocating model scoring slots. Record a zero score with `skippedReason` set to `intern` or `new_grad` for deduplication. Keep skips and cached scores for excluded titles out of recommendations, fit summaries, and best-score calculations.
- Preserve raw snapshots, historical scores, cancellation records, and overall job counts. When changing title rules, test both exclusions and false positives in `daily_test.py` and `score_test.py`, and check that Python and MySQL agree.

## Configuration & Data Integrity

MySQL and `scorer/cache/profile_latest.json` are required for daily scoring. Supply credentials through environment variables; never commit secrets or personal resume data.

Preserve source-specific filenames: NVIDIA uses `{date}_{slug}.json`; others use `{date}_{source}_{slug}.json`. Compare only earlier, same-source snapshots. Reject incomplete fetches and all-source failures. Prioritize new jobs; persist backlog scores to the profile-aware `resume_scores` ledger.

Keep `AGENTS.md` local-only: never stage, commit, or push it.
