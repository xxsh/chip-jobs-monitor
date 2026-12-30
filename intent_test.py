import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
SCORER_SRC = ROOT / "scorer" / "src"
if str(SCORER_SRC) not in sys.path:
    sys.path.insert(0, str(SCORER_SRC))

import daily  # noqa: E402
from scorer import intent  # noqa: E402


class IntentTriageTests(unittest.TestCase):
    def test_should_pass_intent_gate_thresholds_and_fail_open(self):
        self.assertTrue(intent.should_pass_intent_gate(None, 0.40))
        self.assertTrue(intent.should_pass_intent_gate({"decision": "yes", "intentProbability": 0.85}, 0.40))
        self.assertTrue(intent.should_pass_intent_gate({"decision": "maybe", "intentProbability": 0.45}, 0.40))
        self.assertFalse(intent.should_pass_intent_gate({"decision": "no", "intentProbability": 0.15}, 0.40))
        self.assertFalse(intent.should_pass_intent_gate({"decision": "maybe", "intentProbability": 0.30}, 0.40))

    def test_triage_jobs_defaults_to_codex_subscription_even_when_gemini_key_present(self):
        jobs = [
            {"id": "1", "jr": "JR1", "name": "ATE Test Platform Engineer", "description": "Python STDF V93000"},
            {"id": "2", "jr": "JR2", "name": "ASIC RTL Designer", "description": "Verilog synthesis"},
        ]
        profile = {"primaryDomains": ["ATE"], "antiPreferences": ["RTL"]}

        # Default (no provider set) MUST use subscription codex (gpt-6-luna), NOT pay-as-you-go GEMINI_API_KEY.
        with patch.dict(
            os.environ,
            {"GEMINI_API_KEY": "present-but-must-not-be-used", "INTENT_TRIAGE_PROVIDER": ""},
            clear=False,
        ), patch.object(intent, "call_gemini_triage_batch") as gem_mock, patch.object(
            intent,
            "call_codex_triage_batch",
            return_value={
                "1": {"id": "1", "decision": "yes", "intentProbability": 0.9, "track": "ATE_SILICON_TEST", "reason": "direct"},
                "2": {"id": "2", "decision": "no", "intentProbability": 0.1, "track": "OTHER", "reason": "RTL"},
            },
        ) as codex_mock:
            out = intent.triage_jobs(jobs, profile, key_fn=lambda j: j["id"])
            gem_mock.assert_not_called()
            self.assertEqual(codex_mock.call_count, 1)
            self.assertEqual(codex_mock.call_args.kwargs["model"], "gpt-6-luna")
            self.assertEqual(out["1"]["decision"], "yes")
            self.assertEqual(out["2"]["decision"], "no")

        # Only explicit provider="gemini" (or INTENT_TRIAGE_PROVIDER=gemini) uses GEMINI_API_KEY.
        with patch.object(
            intent,
            "call_gemini_triage_batch",
            return_value={
                "1": {"id": "1", "decision": "yes", "intentProbability": 0.88, "track": "ATE_SILICON_TEST", "reason": "direct"},
            },
        ) as gem_mock, patch.object(intent, "call_codex_triage_batch") as codex_mock:
            out2 = intent.triage_jobs(jobs[:1], profile, key_fn=lambda j: j["id"], api_key="explicit-key", provider="gemini")
            self.assertEqual(gem_mock.call_count, 1)
            codex_mock.assert_not_called()
            self.assertEqual(out2["1"]["decision"], "yes")

    def test_call_codex_triage_batch_falls_back_to_default_model_if_slug_retired(self):
        calls = []

        def fake_call_codex(prompt, schema_path, *, timeout=300, extra_args=None):
            calls.append(list(extra_args or []))
            if "-m" in (extra_args or []):
                raise intent.LLMError("codex exited 1\nstderr: invalid model gpt-6-luna not found")
            return {
                "decisions": [
                    {"id": "1", "decision": "yes", "intentProbability": 0.85, "track": "ATE_SILICON_TEST", "reason": "ok"}
                ]
            }

        with patch.object(intent, "call_codex", side_effect=fake_call_codex):
            res = intent.call_codex_triage_batch([{"id": "1", "title": "ATE"}], {}, model="gpt-6-luna")
        self.assertEqual(len(calls), 2)
        self.assertIn("-m", calls[0])
        self.assertNotIn("-m", calls[1])
        self.assertEqual(res["1"]["decision"], "yes")

    def test_triage_jobs_fails_open_on_provider_exception(self):
        jobs = [{"id": "1", "jr": "JR1", "name": "Role A"}]
        with patch.object(intent, "call_gemini_triage_batch", side_effect=RuntimeError("HTTP 503")):
            out = intent.triage_jobs(jobs, {}, key_fn=lambda j: j["id"], api_key="fake-key", provider="gemini")
        self.assertEqual(out, {})

    def test_build_report_diverts_low_intent_before_per_run_cap_and_keeps_out_of_ranked_jobs(self):
        previous = [{"id": "0", "jr": "JR0", "name": "Existing"}]
        current = [
            *previous,
            {"id": "1", "jr": "JR1", "name": "ASIC RTL Designer", "link": "https://x/1"},
            {"id": "2", "jr": "JR2", "name": "Analog RF Designer", "link": "https://x/2"},
            {"id": "3", "jr": "JR3", "name": "ATE AI Platform Lead", "link": "https://x/3"},
        ]

        scored_inputs = []

        def fake_triage(candidates):
            return {
                "1": {"id": "1", "decision": "no", "intentProbability": 0.10, "track": "OTHER", "reason": "RTL role"},
                "2": {"id": "2", "decision": "no", "intentProbability": 0.15, "track": "OTHER", "reason": "RF role"},
                "3": {
                    "id": "3",
                    "decision": "yes",
                    "intentProbability": 0.90,
                    "track": "ATE_SILICON_TEST",
                    "reason": "Direct ATE + AI match",
                },
            }

        def fake_scorer(jobs_to_score):
            scored_inputs.extend(j["jr"] for j in jobs_to_score)
            return [
                {
                    "jr": j["jr"],
                    "id": j["id"],
                    "title": j["name"],
                    "link": j["link"],
                    "score": 84,
                    "suitability": "Strong fit",
                    "recommendation": "Apply",
                    "matchedReasons": ["ATE + AI"],
                    "gapReasons": [],
                    "verdict": "Strong fit.",
                }
                for j in jobs_to_score
            ]

        # Even with max_scoring_jobs_per_run=1, JR1 and JR2 do NOT consume the slot!
        report = daily.build_report(
            current_jobs=current,
            previous_jobs=previous,
            previous_snapshot_file="/tmp/2026-12-28_shanghai-china.json",
            report_date="2026-12-29",
            max_scoring_jobs_per_run=1,
            triage_fn=fake_triage,
            score_fn=fake_scorer,
            intent_min_probability=0.40,
        )

        self.assertEqual(scored_inputs, ["JR3"])
        self.assertEqual(report["intentSkippedCount"], 2)
        self.assertEqual(report["deferredScoreCount"], 0)
        self.assertEqual([j["jr"] for j in report["rankedJobs"]], ["JR3"])

        # Both low_intent skips are recorded in scoredThisRun so db.persist_daily_run deduplicates them tomorrow.
        by_jr = {row["jr"]: row for row in report["scoredThisRun"]}
        self.assertEqual(by_jr["JR1"]["skippedReason"], "low_intent")
        self.assertEqual(by_jr["JR2"]["skippedReason"], "low_intent")
        self.assertEqual(by_jr["JR3"]["score"], 84)

        # On a same-day re-run where ledger_jobs already holds the low_intent rows, rankedJobs excludes them.
        rerun = daily.build_report(
            current_jobs=current,
            previous_jobs=previous,
            previous_snapshot_file="/tmp/2026-12-28_shanghai-china.json",
            snapshot_history=[
                {"label": "2026-12-28", "jobs": previous},
                {"label": "2026-12-29", "jobs": current},
            ],
            successful_score_keys={"1", "2", "3"},
            ledger_jobs=report["scoredThisRun"],
            report_date="2026-12-29",
            triage_fn=fake_triage,
            score_fn=lambda _: [],
        )
        self.assertEqual([j["jr"] for j in rerun["rankedJobs"]], ["JR3"])


if __name__ == "__main__":
    unittest.main()
