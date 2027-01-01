# chip-jobs-monitor

Track openings at **NVIDIA, AMD, Intel, Arm, Amazon, Apple, and Microsoft**.
The monitor watches public career sites for jobs in Shanghai by default,
scores eligible roles against your resume, and groups changes by company in
Markdown, JSON, and a Telegram-ready digest.

**Before your first run**, configure MySQL and build a resume profile. Each
source normally starts with a baseline, so an empty first ranking is expected.
To check the project without fetching jobs or calling a model, start with
[offline tests](#tests).

## How it works

```text
daily.py
├─ For each enabled source
│  ├─ Fetch and save a snapshot
│  │  ├─ NVIDIA (Playwright) → snapshots/{date}_{slug}.json
│  │  └─ Other sources (HTTP) → snapshots/{date}_{source}_{slug}.json
│  ├─ Find the latest earlier snapshot for that source and location
│  ├─ Establish a baseline or compare openings and check MySQL resume_scores
│  │  └─ Filter → screen intent → allocate slots → score full descriptions
│  └─ Write dated JSON → persist jobs, scores and cancellations in MySQL
└─ Group results by company → reports/latest_{slug}*
```

On the **first run** for a source, the monitor saves current openings as a
baseline and scores none. On later dates, it prioritizes jobs first seen today,
then uses any remaining slots for older openings still active and unscored
under the current profile. The default is **10 full scores per source per run**.
For example, three eligible new roles leave seven slots for older roles.

MySQL's `resume_scores` table tracks which jobs each source has already handled
for a given profile. Rebuilding the profile with a different `resumeHash` makes
active jobs eligible for rescoring. The hash reflects extracted profile content,
so formatting edits alone may leave it unchanged.

### Which jobs get scored?

1. **Title and source filters run first.** The shared [title rules](scorer/src/scorer/excluded_titles.json)
   exclude internships, campus hires, and new graduate roles. They check only
   the title (`name` or `title`). A description mentioning interns or a title
   containing “International” alone won't trigger exclusion.
   [Source filters](sources/__init__.py) restrict Amazon and Microsoft to AI,
   data, and software titles. Apple uses team and title rules. Filtered jobs
   still count toward openings and remain in snapshots and MySQL.
2. **Stage 1 screens for intent.** By default, Codex compares batches of short
   job summaries with the profile. An explicit `yes` passes. Otherwise, a probability below
   `0.40` skips the job. If screening fails or a decision is missing, the job
   stays eligible. This step runs before the per-source limit.
3. **Stage 2 scores the full job description.** Codex checks each core requirement
   against the profile in a `coverageMatrix`. If at least two are `missing`,
   the scorer caps any score of 80 or higher at **79** (`Good fit`, `Maybe`).
   In the [regression test](score_test.py), four direct matches and two missing
   requirements turn an 85 into a 79. The result preserves the original score
   in `uncappedScore` and sets `scoreCapApplied` to `true`.

Title exclusions and low-intent decisions record a zero with `skippedReason`
set to `intern`, `new_grad`, or `low_intent` for deduplication. They consume no
full-scoring slots and stay out of recommendations. Failed scores remain
eligible for retry.

## Requirements

- **Python 3.12+** with PyMySQL. NVIDIA also needs [Playwright](https://playwright.dev/python/)
  and Chromium. The other adapters use HTTP.
- **MySQL** is required for daily runs. The account needs permission to create
  the database and [tables](db/schema.sql) if missing, and to read and write data.
- **[Codex CLI](https://github.com/openai/codex)** on `PATH`, signed in with
  your own ChatGPT account, for profile extraction and scoring.
- **Node.js 18+ and npm** for the test commands, MySQL admin scripts, and local
  dashboard. You can run `daily.py` directly with Python.

## Setup

Run commands from the root of [xxsh/chip-jobs-monitor](https://github.com/xxsh/chip-jobs-monitor).
Create the Python environment and snapshot directory first.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install playwright pymysql
mkdir -p snapshots
```

For live monitoring, start MySQL and [configure the connection](#configure).
Install Chromium for NVIDIA, sign in to Codex, and replace the placeholder
with your Markdown resume path. Profile extraction sends the resume to Codex.
Keep the resume, cache, and generated reports private.

```bash
.venv/bin/python -m playwright install chromium
codex login
export RESUME_PATH="/path/to/your_resume.md"
PYTHONPATH=scorer/src .venv/bin/python -m scorer.profile --resume "$RESUME_PATH"
```

Daily scoring reads **`scorer/cache/profile_latest.json`**. Changing
`RESUME_PATH` alone won't refresh it. Repeat the last command after a resume
change, adding `--force` to bypass a cached extraction.

## Configure

**Direct runs** (`daily.py` or `npm run daily:py`) read exported variables
and fail without MySQL configuration. For a local socket, replace the
placeholders below and supply `MYSQL_PASSWORD` through the environment if needed.

```bash
export MYSQL_USER="<user>"
export MYSQL_SOCKET_PATH="<socket-path>"
export MYSQL_DATABASE="<database>"
```

For TCP, leave `MYSQL_SOCKET_PATH` unset and set `MYSQL_HOST` and `MYSQL_PORT`.
Alternatively, export `MYSQL_DSN` in the form
`mysql://<user>:<password>@<host>:<port>/<database>`. A DSN takes precedence.

**`./run-daily.sh`** automatically exports settings from the repository's
local `.env` if present, then supplies defaults for `MYSQL_USER`,
`MYSQL_SOCKET_PATH`, and `MYSQL_DATABASE`. Use a DSN for TCP with the wrapper
because a socket takes precedence over host and port.

To save settings, copy [`.env.example`](.env.example) to a private `.env`,
edit it, and include your MySQL connection and resume path. For direct runs,
load the file in your shell first.

```bash
set -a
source .env
set +a
```

| Variable | Purpose | Default |
|---|---|---|
| `MYSQL_DSN` or individual `MYSQL_*` variables | Required for daily runs | Configure explicitly for direct runs. The wrapper supplies local socket defaults. |
| `RESUME_PATH` | Resume path relative to the repository root, or absolute | `../resume.md` |
| `MONITOR_SOURCES` | Comma-separated source names to run | All seven |
| `SEED_SOURCES` | Enabled sources to [seed](#add-a-company) without a baseline or cap | None |
| `NVIDIA_LOCATION` | NVIDIA search location and shared file slug. Other adapters set their own locations. | `Shanghai, China` |
| `NVIDIA_MAX_SCORING_JOBS_PER_RUN` | Stage 2 limit per source, including backlog. Use `0` for unlimited scoring. | `10` |
| `INTENT_TRIAGE_PROVIDER` | Stage 1 provider. Use `gemini` with `GEMINI_API_KEY`, or `off` to bypass. | `codex` |
| `INTENT_TRIAGE_MIN_PROBABILITY` | Stage 1 threshold unless the decision is `yes` | `0.40` |
| `NVIDIA_SKIP_FETCH` | Set to `1` to reuse snapshots for all enabled sources | Off |
| `NVIDIA_SNAPSHOT_LABEL` | Snapshot date to write or reuse | Today in UTC |
| `NVIDIA_CHROMIUM_PATH` | Override the browser binary | Bundled Chromium for direct runs |

## Run

After configuring MySQL and building the profile, choose one entry point.

```bash
# All enabled sources, using exported settings
.venv/bin/python daily.py

# Limit a direct run to two sources
MONITOR_SOURCES=nvidia,amd .venv/bin/python daily.py

# Use the zsh wrapper with local defaults and a watchdog
./run-daily.sh
```

**`NVIDIA_SKIP_FETCH=1` skips only fetching.** Each enabled source must have
a snapshot for the selected date. The run can still call models, replace
reports, and write to MySQL.

```bash
MONITOR_SOURCES=nvidia NVIDIA_SKIP_FETCH=1 .venv/bin/python daily.py
```

### Read the results

The default location slug is `shanghai-china`.

- Open `reports/latest_{slug}.md` for the grouped report or
  `reports/latest_{slug}_telegram.md` for the shorter digest. On normal runs,
  rankings cover jobs **first seen on the report date**. Both files also
  summarize cancellations.
- Check `reports/latest_{slug}.json` or the dated per-source JSON for
  `scoredThisRun`, which includes backlog work and skips. Backlog scores
  advance `resume_scores` without appearing in today's `rankedJobs`.
  `deferredScoreCount` counts candidates waiting for a slot.

## Add a company

Register a `fetch(max_jobs=None)` function in [`sources/__init__.py`](sources/__init__.py)
that returns the same normalized job records as `fetch.py`. See Intel for a
Workday example. Add a `score_filter` if only some roles should reach the model.

To score existing openings immediately, **seed once** using the same source
name in both variables. This example runs only Arm.

```bash
MONITOR_SOURCES=arm SEED_SOURCES=arm .venv/bin/python daily.py
```

Seeding treats all current openings as new, bypassing the baseline, previous
scores, and per-run limit. Title filters, source filters, and intent screening
still apply. Repeating it can trigger many model calls.

## Scheduling

- On **macOS**, copy `com.example.chip-jobs-monitor.plist` to `~/Library/LaunchAgents/`,
  replace `{{REPO_DIR}}` with this checkout's absolute path, then
  `launchctl load ~/Library/LaunchAgents/com.example.chip-jobs-monitor.plist`.
- On **Linux** with zsh installed, schedule `run-daily.sh` in cron (e.g. `0 9 * * * /path/to/run-daily.sh`).

## Tests

After creating the [Python environment](#setup), install Node dependencies
once with `npm ci`. The following suites run offline without a MySQL server,
browser launch, or Codex login. Put the project's `python3` first on `PATH`
for npm and leave `RUN_SCORING_SMOKE` unset to skip live scoring.

```bash
export PATH="$PWD/.venv/bin:$PATH"
unset RUN_SCORING_SMOKE
npm run daily:test  # Python pipeline, adapters, fetch, scoring and intent
npm test            # Node database helpers and application history
```

Two additional checks require local data.

- `npm run fetch:verify` checks NVIDIA rendering offline against matching
  JSON, Markdown, and CSV files in `snapshots/`. A fresh clone has none.
- **Database integration** with `npm run db:verify` compares Python and Node
  persistence. [The verifier](verify_db.py) needs local MySQL with socket
  access and matching `2026-*_shanghai-china.json` files in both `snapshots/`
  and `reports/`. It drops and recreates `nvidia_jobs_verify_node` and
  `nvidia_jobs_verify_py`. Use an isolated instance with `MYSQL_DSN` unset.

## Layout

```text
daily.py              daily pipeline and reports
fetch.py              NVIDIA scraper and snapshot renderers
sources/              HTTP adapters and source filters
scorer/               resume profiles, intent screening and scoring
db.py / db.mjs        MySQL access for Python and Node
scripts/, web/        MySQL admin scripts and local dashboard
reports/, snapshots/  generated output (gitignored)
```

## License

[MIT](LICENSE)
