"""Stage-1 Jev-style System-1 semantic intent gate before heavy Codex scoring.

Screens candidate postings in batches (default 25 jobs/call) using a fast
lightweight classifier before allocating full `gpt-6.3-astra --effort high`
scoring slots:
- Default (`INTENT_TRIAGE_PROVIDER=codex`): runs a single batched lightweight
  `codex exec -m gpt-6-luna --ephemeral --no-subagents --effort low` call using
  the user's flat-rate ChatGPT subscription (never spends pay-as-you-go API keys
  unless explicitly requested).
- Opt-in (`INTENT_TRIAGE_PROVIDER=gemini`): uses Gemini Flash-Lite REST API via
  `GEMINI_API_KEY`.

Jobs classified as `"no"` (or below `min_probability`, default 0.40 — empirically
validated at 100% recall on all historical >=60 Good/Strong fit roles across
NVIDIA, AMD, Arm, Intel, and Amazon) are diverted to deterministic `low_intent`
skips before allocating Codex model scoring slots.

Fails open: if the triage provider errors out, returns an empty decision map so
every candidate proceeds to Stage-2 scoring unchanged.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from scorer.llm import LLMError, call_codex

DEFAULT_PROVIDER = "codex"
DEFAULT_CODEX_MODEL = "gpt-6-luna"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_MODEL = DEFAULT_GEMINI_MODEL  # backward-compat alias for call_gemini_triage_batch
DEFAULT_MIN_PROBABILITY = 0.40
DEFAULT_BATCH_SIZE = 25
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
SCHEMA_PATH = Path(__file__).parent / "schemas" / "intent.schema.json"

RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "decisions": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "id": {"type": "STRING"},
                    "decision": {"type": "STRING", "enum": ["yes", "maybe", "no"]},
                    "intentProbability": {"type": "NUMBER"},
                    "track": {
                        "type": "STRING",
                        "enum": [
                            "ATE_SILICON_TEST",
                            "TEST_DATA_PLATFORM",
                            "DATA_PLATFORM_ANALYTICS",
                            "AI_AGENT_TOOLING",
                            "OTHER",
                        ],
                    },
                    "reason": {"type": "STRING"},
                },
                "required": ["id", "decision", "intentProbability", "track", "reason"],
            },
        }
    },
    "required": ["decisions"],
}

TRIAGE_PROMPT_TEMPLATE = """\
You are a Jev-style System-1 semantic job intent classifier.
Decide for each job in `<jobs_batch>` whether the candidate in `<candidate_profile>`
would genuinely consider applying, so obviously misaligned roles do not waste
downstream deep-scoring quota.

Decision rubric:
- "yes" (intentProbability 0.70..1.00): Direct or strong intent match to the candidate's
  primaryDomains / preferences (e.g. ATE_SILICON_TEST: semiconductor ATE test development,
  post-silicon validation automation, yield/FA systems, SoC test TPM; TEST_DATA_PLATFORM:
  production/factory/manufacturing test-data infrastructure & analytics; DATA_PLATFORM_ANALYTICS:
  large-scale distributed SQL/Python/Java/Spark/Parquet data platforms & analytics;
  AI_AGENT_TOOLING: LLM agents, LangGraph/LangChain, MCP, RAG, AI evaluation, engineering
  AI platforms & workflows), AND core work is NOT dominated by antiPreferences.
- "maybe" (intentProbability 0.40..0.69): Plausible adjacent/borderline interest worth deep
  scoring (e.g. general backend/platform SWE, adjacent hardware/system validation or DevOps/SRE
  with test/data/AI overlap, applied data science, or technical PM in adjacent areas).
- "no" (intentProbability 0.00..0.39): Candidate would NOT apply — core requirements fall squarely
  into antiPreferences (RTL/physical ASIC design, UVM IP verification, analog/RF circuit design or
  bench-only SPICE/circuit electrical characterization without ATE/data-platform focus, CPU/GPU
  low-level kernel/HPC performance tuning, EDA compiler/place-and-route, embedded firmware/BIOS/
  kernel drivers, frontend/mobile UI, pure academic ML research, pure K8s/network infra without
  data/AI/test angle) or unrelated domains (mechanical/CAD/packaging/optics/acoustics/chemistry,
  SAP/ERP, sales, non-tech ops).

Keep `reason` to ONE concise sentence citing specific evidence. Return exact input `id` values.

<candidate_profile>
{profile_json}
</candidate_profile>

<jobs_batch>
{jobs_json}
</jobs_batch>
"""


def _build_ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs():
        for path in ("/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem", "/usr/local/etc/openssl@3/cert.pem"):
            if os.path.exists(path):
                try:
                    ctx.load_verify_locations(path)
                    break
                except OSError:
                    continue
    return ctx


_DIRECT_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=_build_ssl_context()),
)

_TRANSIENT_ERRORS = (
    urllib.error.URLError,
    ssl.SSLError,
    http.client.HTTPException,
    ConnectionError,
    socket.timeout,
    TimeoutError,
)


def compact_job_for_triage(job: dict[str, Any], job_id: str) -> dict[str, Any]:
    """Extract a compact ~1.5 KB representation of a job posting for fast batch triage."""
    summary = str(job.get("summary") or job.get("description") or "")[:800]
    resps = "; ".join(str(x) for x in (job.get("responsibilities") or [])[:5])[:550]
    reqs = "; ".join(str(x) for x in (job.get("requirements") or [])[:7])[:700]
    prefs = "; ".join(str(x) for x in (job.get("preferred") or [])[:4])[:400]
    return {
        "id": job_id,
        "title": str(job.get("name") or job.get("title") or ""),
        "department": str(job.get("department") or ""),
        "summary": summary,
        "responsibilities": resps,
        "requirements": reqs,
        "preferred": prefs,
    }


def should_pass_intent_gate(entry: dict[str, Any] | None, min_probability: float = DEFAULT_MIN_PROBABILITY) -> bool:
    """True iff the job should proceed to Stage-2 Codex scoring (fail-open when entry is None)."""
    if not entry:
        return True
    decision = str(entry.get("decision") or "").lower()
    try:
        prob = float(entry.get("intentProbability", 1.0))
    except (TypeError, ValueError):
        prob = 1.0
    if decision == "yes":
        return True
    if decision == "no" and prob < min_probability:
        return False
    return prob >= min_probability


def low_intent_skipped_score(entry: dict[str, Any]) -> dict[str, Any]:
    """Build a deterministic skipped score record for a job filtered out by Stage-1 intent triage."""
    prob = float(entry.get("intentProbability") or 0.0)
    track = str(entry.get("track") or "OTHER")
    reason = str(entry.get("reason") or "Outside candidate target domains and preferences.").strip()
    return {
        "score": 0,
        "suitability": "Low fit",
        "recommendation": "Skip",
        "matchedReasons": [],
        "gapReasons": [reason],
        "verdict": f"Stage-1 intent triage skipped model scoring (p={prob:.2f}, track={track}): {reason}",
        "skippedReason": "low_intent",
        "intentDecision": entry.get("decision", "no"),
        "intentProbability": round(prob, 3),
        "intentTrack": track,
    }


def call_gemini_triage_batch(
    compact_jobs: list[dict[str, Any]],
    profile: dict[str, Any],
    *,
    api_key: str,
    model: str = DEFAULT_MODEL,
    timeout: int = 45,
    attempts: int = 2,
) -> dict[str, dict[str, Any]]:
    """Classify one batch of compact jobs via Gemini Flash-Lite REST API."""
    if not compact_jobs:
        return {}
    prompt = TRIAGE_PROMPT_TEMPLATE.format(
        profile_json=json.dumps(profile, ensure_ascii=False, indent=2),
        jobs_json=json.dumps(compact_jobs, ensure_ascii=False, indent=2),
    )
    model_id = model.removeprefix("models/")
    url = f"{GEMINI_API_BASE}/{urllib.parse.quote(model_id)}:generateContent?key={urllib.parse.quote(api_key)}"
    body = json.dumps(
        {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
                "responseSchema": RESPONSE_SCHEMA,
            },
        }
    ).encode("utf-8")

    last_err: Exception | None = None
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            candidates = payload.get("candidates") or []
            parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
            text = "".join(str(p.get("text") or "") for p in parts).strip()
            if not text:
                raise RuntimeError("empty Gemini triage response")
            parsed = json.loads(text)
            decisions = parsed.get("decisions") if isinstance(parsed, dict) else None
            if not isinstance(decisions, list):
                raise RuntimeError("Gemini triage response missing decisions list")
            return {
                str(d["id"]): {
                    "id": str(d["id"]),
                    "decision": str(d.get("decision") or "maybe").lower(),
                    "intentProbability": float(d.get("intentProbability", 0.5)),
                    "track": str(d.get("track") or "OTHER"),
                    "reason": str(d.get("reason") or "").strip(),
                }
                for d in decisions
                if isinstance(d, dict) and d.get("id") is not None
            }
        except urllib.error.HTTPError as exc:
            last_err = RuntimeError(f"Gemini triage HTTP {exc.code}")
            if exc.code in (429, 500, 502, 503, 504) and attempt < attempts:
                time.sleep(1.5 * attempt)
                continue
            raise last_err from exc
        except (_TRANSIENT_ERRORS, ValueError, RuntimeError) as exc:
            last_err = exc
            if attempt < attempts:
                time.sleep(1.5 * attempt)
                continue
            raise
    raise last_err or RuntimeError("Gemini triage failed")


def call_codex_triage_batch(
    compact_jobs: list[dict[str, Any]],
    profile: dict[str, Any],
    *,
    model: str | None = DEFAULT_CODEX_MODEL,
    timeout: int = 120,
    extra_args: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Batched Stage-1 triage via a single lightweight subscription codex exec call."""
    if not compact_jobs:
        return {}
    prompt = TRIAGE_PROMPT_TEMPLATE.format(
        profile_json=json.dumps(profile, ensure_ascii=False, indent=2),
        jobs_json=json.dumps(compact_jobs, ensure_ascii=False, indent=2),
    )
    base_args = ["--ephemeral", "--no-subagents", "--effort", "low"]
    if extra_args:
        base_args.extend(extra_args)

    chosen_model = (model or "").strip()
    try:
        args = ["-m", chosen_model, *base_args] if chosen_model else list(base_args)
        parsed = call_codex(prompt, SCHEMA_PATH, timeout=timeout, extra_args=args)
    except LLMError as exc:
        # Future-proof against model slug retirement in newer Codex CLI releases:
        # if `-m gpt-6-luna` is rejected as an unknown/unsupported model, retry once
        # with Codex's configured default model at `--effort low`.
        msg = str(exc).lower()
        if chosen_model and any(tok in msg for tok in ("model", "not found", "unsupported", "invalid")):
            parsed = call_codex(prompt, SCHEMA_PATH, timeout=timeout, extra_args=base_args)
        else:
            raise

    decisions = parsed.get("decisions") if isinstance(parsed, dict) else None
    if not isinstance(decisions, list):
        raise LLMError("codex triage response missing decisions list")
    return {
        str(d["id"]): {
            "id": str(d["id"]),
            "decision": str(d.get("decision") or "maybe").lower(),
            "intentProbability": float(d.get("intentProbability", 0.5)),
            "track": str(d.get("track") or "OTHER"),
            "reason": str(d.get("reason") or "").strip(),
        }
        for d in decisions
        if isinstance(d, dict) and d.get("id") is not None
    }


def triage_jobs(
    jobs: list[dict[str, Any]],
    profile: dict[str, Any],
    *,
    key_fn,
    provider: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    timeout: int = 45,
) -> dict[str, dict[str, Any]]:
    """Run batched Stage-1 intent triage over `jobs`. Fails open (returns partial/empty dict) on error.

    Provider selection (`INTENT_TRIAGE_PROVIDER`, default `codex`):
    - `codex` (default): single batched lightweight `codex exec -m gpt-6-luna --ephemeral
      --no-subagents --effort low` call using subscription quota (never spends API keys,
      even if `GEMINI_API_KEY` is present in the environment). Override model via
      `INTENT_TRIAGE_CODEX_MODEL` or `INTENT_TRIAGE_MODEL`.
    - `gemini` (explicit opt-in only): Gemini Flash-Lite REST API via `GEMINI_API_KEY`
      (override model via `INTENT_TRIAGE_GEMINI_MODEL` or `INTENT_TRIAGE_MODEL`).
    - `off`: disable Stage-1 triage.
    """
    if not jobs:
        return {}
    if os.environ.get("INTENT_TRIAGE_ENABLED", "1").strip().lower() in ("0", "false", "off", "no"):
        return {}

    resolved_provider = (provider or os.environ.get("INTENT_TRIAGE_PROVIDER") or DEFAULT_PROVIDER).strip().lower()
    if resolved_provider in ("0", "false", "off", "no", "none"):
        return {}

    if resolved_provider == "gemini":
        resolved_key = (api_key if api_key is not None else os.environ.get("GEMINI_API_KEY") or "").strip()
        if not resolved_key:
            print("  intent-triage: GEMINI_API_KEY not set for provider=gemini; failing open", file=sys.stderr)
            return {}
        use_gemini = True
        resolved_model = (
            model
            or os.environ.get("INTENT_TRIAGE_GEMINI_MODEL")
            or os.environ.get("INTENT_TRIAGE_MODEL")
            or DEFAULT_GEMINI_MODEL
        ).strip()
    elif resolved_provider == "codex":
        resolved_key = ""
        use_gemini = False
        resolved_model = (
            model
            or os.environ.get("INTENT_TRIAGE_CODEX_MODEL")
            or os.environ.get("INTENT_TRIAGE_MODEL")
            or DEFAULT_CODEX_MODEL
        ).strip()
    else:
        print(f"  WARN intent-triage: unknown provider '{resolved_provider}'; failing open", file=sys.stderr)
        return {}

    compact = [compact_job_for_triage(job, str(key_fn(job))) for job in jobs]
    decisions: dict[str, dict[str, Any]] = {}

    step = max(1, int(batch_size))
    for start in range(0, len(compact), step):
        batch = compact[start : start + step]
        try:
            if use_gemini:
                batch_out = call_gemini_triage_batch(
                    batch,
                    profile,
                    api_key=resolved_key,
                    model=resolved_model,
                    timeout=timeout,
                )
            else:
                batch_out = call_codex_triage_batch(
                    batch,
                    profile,
                    model=resolved_model,
                    timeout=max(timeout, 120),
                )
            decisions.update(batch_out)
        except Exception as exc:  # noqa: BLE001 - fail open so daily cron never breaks on triage outage
            print(
                f"  WARN intent-triage batch {start // step + 1} failed ({exc}); failing open for batch",
                file=sys.stderr,
            )
    return decisions
