"""Port of daily.test.mjs — pure-function tests for daily.py.

Run: python -m unittest daily_test   (or: python daily_test.py)
"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

import db
import daily


class DailyTests(unittest.TestCase):
    def test_partition_diff(self):
        previous = [
            {"id": 1, "jr": "JR1", "name": "A", "link": "https://jobs/1"},
            {"id": 2, "jr": "JR2", "name": "B"},
        ]
        current = [{"id": 2, "jr": "JR2", "name": "B"}, {"id": 3, "jr": "JR3", "name": "C"}]
        diff = daily.partition_diff(current, previous)
        self.assertEqual([j["jr"] for j in diff["newJobs"]], ["JR3"])
        self.assertEqual(diff["canceledJobs"], [{"jr": "JR1", "title": "A", "link": "https://jobs/1"}])

    def test_job_key_stable_with_id(self):
        self.assertEqual(daily.job_key({"id": 42, "jr": "JR42", "name": "X"}), "42")

    def test_db_resolves_public_job_posted_date(self):
        self.assertEqual(db.to_mysql_datetime("2026-05-20"), "2026-05-20 00:00:00")
        self.assertEqual(
            db.resolve_job_posted_date(
                {"datePosted": "2026-05-20", "postedTs": 1779408000, "creationTs": 1772236800},
                "2026-05-22",
            ),
            "2026-05-20",
        )
        self.assertEqual(db.resolve_job_posted_date({"datePosted": "2026-05-20T01:02:03"}, "2026-05-22"), "2026-05-20")
        self.assertEqual(db.resolve_job_posted_date({"postedTs": 1779408000}, "2026-05-22"), "2026-05-22")
        self.assertEqual(db.resolve_job_posted_date({"creationTs": 1772236800}, "2026-05-22"), "2026-02-28")
        self.assertEqual(db.resolve_job_posted_date({}, "2026-05-22"), "2026-05-22")
        self.assertEqual(db.resolve_job_posted_datetime({"datePosted": "2026-05-20"}), "2026-05-20 00:00:00")

    def test_summarize_fits(self):
        summary = daily.summarize_fits(
            [
                {"suitability": "Strong fit"},
                {"suitability": "Good fit"},
                {"suitability": "Possible stretch"},
                {"suitability": "Possible stretch"},
                {"suitability": "Low fit"},
            ]
        )
        self.assertEqual(summary, {"strongFit": 1, "goodFit": 1, "possibleStretch": 2, "lowFit": 1})

    def test_sort_scored(self):
        sorted_jobs = daily.sort_scored(
            [{"score": 50, "title": "B"}, {"score": 80, "title": "A"}, {"score": 50, "title": "A"}]
        )
        self.assertEqual([f"{j['score']}-{j['title']}" for j in sorted_jobs], ["80-A", "50-A", "50-B"])

    def test_build_report_baseline_no_scoring(self):
        calls = []
        report = daily.build_report(
            current_jobs=[{"id": 1, "jr": "JR1", "name": "A"}],
            previous_jobs=[],
            previous_snapshot_file=None,
            score_fn=lambda jobs: calls.append(1) or [],
        )
        self.assertTrue(report["baselineCreated"])
        self.assertEqual(report["rankedJobCount"], 0)
        self.assertEqual(len(calls), 0)

    def test_build_report_current_snapshot_uses_source_infix(self):
        previous = [{"id": 1, "jr": "JR1", "name": "Old"}]
        current = [*previous, {"id": 2, "jr": "JR2", "name": "New"}]

        arm_report = daily.build_report(
            current_jobs=current,
            previous_jobs=previous,
            previous_snapshot_file="/tmp/2026-05-22_arm_shanghai-china.json",
            report_date="2026-05-23",
            source="arm",
            score_fn=lambda jobs: [],
        )
        nvidia_report = daily.build_report(
            current_jobs=current,
            previous_jobs=previous,
            previous_snapshot_file="/tmp/2026-05-22_shanghai-china.json",
            report_date="2026-05-23",
            source="nvidia",
            score_fn=lambda jobs: [],
        )

        self.assertEqual(arm_report["currentSnapshot"], "2026-05-23_arm_shanghai-china.json")
        self.assertEqual(nvidia_report["currentSnapshot"], "2026-05-23_shanghai-china.json")

    def test_build_report_scores_only_new(self):
        previous = [{"id": 1, "jr": "JR1", "name": "Old"}]
        current = [
            {"id": 1, "jr": "JR1", "name": "Old"},
            {"id": 2, "jr": "JR2", "name": "New role", "link": "https://x", "locations": ["China, Shanghai"]},
        ]
        received = {}

        def fake(jobs):
            received["jobs"] = jobs
            return [
                {
                    "jr": j["jr"], "id": j["id"], "title": j["name"], "link": j.get("link"),
                    "locations": j.get("locations"), "score": 70, "suitability": "Good fit",
                    "recommendation": "Maybe", "matchedReasons": ["m1"], "gapReasons": ["g1"], "verdict": "v",
                }
                for j in jobs
            ]

        report = daily.build_report(
            current_jobs=current, previous_jobs=previous,
            previous_snapshot_file="/tmp/prev.json", score_fn=fake,
        )
        self.assertEqual(len(received["jobs"]), 1)
        self.assertEqual(received["jobs"][0]["jr"], "JR2")
        self.assertEqual(report["addedCount"], 1)
        self.assertEqual(report["rankedJobs"][0]["suitability"], "Good fit")
        self.assertEqual(report["fitSummary"]["goodFit"], 1)

    def test_build_report_skips_already_scored(self):
        day1 = [{"id": 1, "jr": "JR1", "name": "Old"}]
        day2 = [*day1, {"id": 2, "jr": "JR2", "name": "Already scored", "link": "https://x", "locations": ["China, Shanghai"]}]
        received = {}

        def fake(jobs):
            received["jobs"] = jobs
            return []

        report = daily.build_report(
            current_jobs=day2, previous_jobs=day1, previous_snapshot_file="/tmp/2026-05-01.json",
            snapshot_history=[{"label": "2026-05-01", "jobs": day1}, {"label": "2026-05-02", "jobs": day2}],
            successful_score_keys={daily.job_key({"id": 2})}, score_fn=fake,
        )
        self.assertEqual(received["jobs"], [])
        self.assertEqual(report["rankedJobCount"], 0)

    def test_build_report_backfills(self):
        day1 = [{"id": 1, "jr": "JR1", "name": "Old"}]
        day2 = [*day1, {"id": 2, "jr": "JR2", "name": "Missed yesterday", "link": "https://x/2", "locations": ["China, Shanghai"]}]
        day3 = [*day2, {"id": 3, "jr": "JR3", "name": "New today", "link": "https://x/3", "locations": ["China, Shanghai"]}]
        received = {}

        def fake(jobs):
            received["jobs"] = jobs
            return [
                {
                    "jr": j["jr"], "id": j["id"], "title": j["name"], "link": j.get("link"), "locations": j.get("locations"),
                    "score": 80 if j["id"] == 2 else 70, "suitability": "Strong fit" if j["id"] == 2 else "Good fit",
                    "recommendation": "Apply", "matchedReasons": [], "gapReasons": [], "verdict": "Scored.",
                }
                for j in jobs
            ]

        report = daily.build_report(
            current_jobs=day3, previous_jobs=day2, previous_snapshot_file="/tmp/2026-05-02.json",
            snapshot_history=[
                {"label": "2026-05-01", "jobs": day1},
                {"label": "2026-05-02", "jobs": day2},
                {"label": "2026-05-03", "jobs": day3},
            ],
            successful_score_keys=set(), report_date="2026-05-03", score_fn=fake,
        )
        # L3 still scores the backlog (JR2 first seen yesterday, unscored until now)
        # so the ledger advances. But the L4 digest is today-only: only JR3 surfaces.
        # Today's JR3 is scored ahead of backlog JR2 (today-first ordering); under the
        # default cap both still get scored, only the order differs.
        self.assertEqual([f"{j['jr']}:{j['firstSeenDate']}" for j in received["jobs"]], ["JR3:2026-05-03", "JR2:2026-05-02"])
        self.assertEqual(report["addedCount"], 1)
        self.assertEqual(report["backlogCount"], 1)
        self.assertEqual(report["scoredDates"], ["2026-05-03"])
        self.assertEqual([f"{j['jr']}:{j['firstSeenDate']}" for j in report["rankedJobs"]], ["JR3:2026-05-03"])

    def test_build_report_defers_excess(self):
        day1 = [{"id": 1, "jr": "JR1", "name": "Old"}]
        day2 = [
            *day1,
            {"id": 2, "jr": "JR2", "name": "Queued A", "link": "https://x/2", "locations": ["China, Shanghai"]},
            {"id": 3, "jr": "JR3", "name": "Queued B", "link": "https://x/3", "locations": ["China, Shanghai"]},
            {"id": 4, "jr": "JR4", "name": "Queued C", "link": "https://x/4", "locations": ["China, Shanghai"]},
        ]
        received = {}

        def fake(jobs):
            received["jobs"] = jobs
            return [
                {
                    "jr": j["jr"], "id": j["id"], "title": j["name"], "link": j.get("link"), "locations": j.get("locations"),
                    "score": 70, "suitability": "Good fit", "recommendation": "Maybe",
                    "matchedReasons": [], "gapReasons": [], "verdict": "Scored.",
                }
                for j in jobs
            ]

        report = daily.build_report(
            current_jobs=day2, previous_jobs=day1, previous_snapshot_file="/tmp/2026-05-01.json",
            snapshot_history=[{"label": "2026-05-01", "jobs": day1}, {"label": "2026-05-02", "jobs": day2}],
            successful_score_keys=set(), report_date="2026-05-02", max_scoring_jobs_per_run=1, score_fn=fake,
        )
        self.assertEqual([j["jr"] for j in received["jobs"]], ["JR2"])
        self.assertEqual(report["rankedJobCount"], 1)
        self.assertEqual(report["deferredScoreCount"], 2)
        self.assertEqual(report["remainingUnscoredCount"], 2)
        self.assertEqual(report["deferredDates"], ["2026-05-02"])
        self.assertRegex(daily.render_telegram_digest(report), r"2 queued")

    def test_build_report_today_scores_before_backlog(self):
        # A profile change re-queues old jobs (empty successful_score_keys) alongside
        # today's new arrival. With a scarce slot, today's job must win — otherwise a
        # backlog re-score buries same-day arrivals and they never reach the digest.
        old = {"id": 1, "jr": "JR_OLD", "name": "Backlog", "link": "https://x/1", "locations": ["China, Shanghai"]}
        new = {"id": 2, "jr": "JR_NEW", "name": "Today", "link": "https://x/2", "locations": ["China, Shanghai"]}
        day0 = []  # empty baseline so JR_OLD gets a real (earlier) firstSeenDate
        day1 = [old]
        day2 = [old, new]  # current_jobs order puts the backlog job first
        received = {}

        def fake(jobs):
            received["jobs"] = jobs
            return [
                {
                    "jr": j["jr"], "id": j["id"], "title": j["name"], "link": j.get("link"), "locations": j.get("locations"),
                    "score": 70, "suitability": "Good fit", "recommendation": "Maybe",
                    "matchedReasons": [], "gapReasons": [], "verdict": "Scored.",
                }
                for j in jobs
            ]

        report = daily.build_report(
            current_jobs=day2, previous_jobs=day1, previous_snapshot_file="/tmp/2026-05-01.json",
            snapshot_history=[
                {"label": "2026-05-00", "jobs": day0},
                {"label": "2026-05-01", "jobs": day1},
                {"label": "2026-05-02", "jobs": day2},
            ],
            successful_score_keys=set(), report_date="2026-05-02", max_scoring_jobs_per_run=1, score_fn=fake,
        )
        self.assertEqual([j["jr"] for j in received["jobs"]], ["JR_NEW"])
        self.assertEqual([j["jr"] for j in report["rankedJobs"]], ["JR_NEW"])
        self.assertEqual(report["deferredScoreCount"], 1)

    def test_build_report_stamps_profile_hash(self):
        report = daily.build_report(
            current_jobs=[{"id": 1, "jr": "JR1", "name": "Old"}], previous_jobs=[],
            previous_snapshot_file=None, profile_hash="hashA",
        )
        self.assertEqual(report["profileHash"], "hashA")

    def test_build_report_rescores_on_profile_change(self):
        # The caller (run_one_source) derives successful_score_keys from db.scored_keys()
        # filtered by the current profile_hash. Under a *new* resume, the prior profile's
        # ledger rows are not returned, so the new build_report sees an empty handled set
        # and the previously-scored job becomes a candidate.
        day1 = [{"id": 1, "jr": "JR1", "name": "Old"}]
        day2 = [*day1, {"id": 2, "jr": "JR2", "name": "Scored under resume A", "link": "https://x", "locations": ["China, Shanghai"]}]
        received = {}

        def fake(jobs):
            received["jobs"] = jobs
            return []

        daily.build_report(
            current_jobs=day2, previous_jobs=day1, previous_snapshot_file="/tmp/2026-05-01.json",
            snapshot_history=[{"label": "2026-05-01", "jobs": day1}, {"label": "2026-05-02", "jobs": day2}],
            successful_score_keys=set(),  # new profile: nothing scored under it yet
            score_fn=fake, profile_hash="hashB",
        )
        self.assertEqual([j["jr"] for j in received["jobs"]], ["JR2"])

    def test_project_ledger_jobs_merges_snapshot_metadata(self):
        # fetch_scores_for_keys returns only score-side fields. project_ledger_jobs
        # merges them with today's snapshot to produce rankedJobs-shaped entries.
        current = [
            {"id": 1, "jr": "JR1", "name": "Old", "link": "https://x/1", "locations": ["China, Shanghai"]},
            {"id": 2, "jr": "JR2", "name": "Unscored", "link": "https://x/2"},
        ]
        key_to_score = {
            "1": {
                "score": 82, "suitability": "Strong fit", "recommendation": "Apply",
                "matchedReasons": ["m"], "gapReasons": [], "verdict": "v",
                "firstSeenDate": "2026-05-01",
            }
        }
        ledger = daily.project_ledger_jobs(current, key_to_score)
        self.assertEqual(len(ledger), 1)  # only key '1' is in the ledger
        self.assertEqual(ledger[0]["jr"], "JR1")
        self.assertEqual(ledger[0]["title"], "Old")
        self.assertEqual(ledger[0]["link"], "https://x/1")
        self.assertEqual(ledger[0]["score"], 82)
        self.assertEqual(ledger[0]["firstSeenDate"], "2026-05-01")

    def test_build_report_ledger_job_today_appears(self):
        # Same-day re-run: 1st run scored JR1 today (now in ledger via MySQL).
        # 2nd run scores nothing new but the digest must still surface JR1
        # because it was added today.
        day1 = [{"id": 1, "jr": "JR1", "name": "Pre-existing"}]
        day2 = [*day1, {"id": 2, "jr": "JR2", "name": "Added today", "link": "https://x/2"}]
        ledger_jobs = [{
            "jr": "JR2", "id": 2, "title": "Added today", "link": "https://x/2",
            "score": 88, "suitability": "Strong fit", "recommendation": "Apply",
            "matchedReasons": [], "gapReasons": [], "verdict": "v",
            "firstSeenDate": "2026-05-02",  # == report_date below
        }]
        report = daily.build_report(
            current_jobs=day2, previous_jobs=day1, previous_snapshot_file="/tmp/2026-05-01.json",
            snapshot_history=[{"label": "2026-05-01", "jobs": day1}, {"label": "2026-05-02", "jobs": day2}],
            successful_score_keys={daily.job_key({"id": 2})},
            ledger_jobs=ledger_jobs,
            report_date="2026-05-02",
            score_fn=lambda jobs: [],
        )
        self.assertEqual(report["rankedJobCount"], 1)
        self.assertEqual(report["rankedJobs"][0]["jr"], "JR2")
        self.assertEqual(report["rankedJobs"][0]["score"], 88)

    def test_build_report_ledger_job_old_hidden(self):
        # An active job first seen days ago (already in MySQL ledger) must NOT appear
        # in today's digest — the digest is today vs yesterday, not cumulative.
        day1 = [{"id": 1, "jr": "JR1", "name": "Old role"}]
        day2 = day1  # nothing new today
        ledger_jobs = [{
            "jr": "JR1", "id": 1, "title": "Old role", "link": "https://x/1",
            "score": 90, "suitability": "Strong fit", "recommendation": "Apply",
            "matchedReasons": [], "gapReasons": [], "verdict": "v",
            "firstSeenDate": "2026-05-01",  # < report_date
        }]
        report = daily.build_report(
            current_jobs=day2, previous_jobs=day1, previous_snapshot_file="/tmp/2026-05-01.json",
            snapshot_history=[{"label": "2026-05-01", "jobs": day1}, {"label": "2026-05-02", "jobs": day2}],
            successful_score_keys={daily.job_key({"id": 1})},
            ledger_jobs=ledger_jobs,
            report_date="2026-05-02",
            score_fn=lambda jobs: [],
        )
        self.assertEqual(report["rankedJobCount"], 0)
        self.assertEqual(report["addedCount"], 0)

    def test_build_report_fresh_score_wins_over_ledger(self):
        # If a job is both freshly scored this run AND in the ledger (shouldn't
        # normally happen — successful_score_keys would have filtered it — but
        # the merge must be deterministic), the fresh result wins.
        day1 = []
        day2 = [{"id": 1, "jr": "JR1", "name": "X", "link": "https://x/1"}]
        ledger_jobs = [{
            "jr": "JR1", "id": 1, "title": "X", "link": "https://x/1",
            "score": 50, "suitability": "Possible stretch", "recommendation": "Maybe",
            "matchedReasons": [], "gapReasons": [], "verdict": "old", "firstSeenDate": "2026-05-01",
        }]

        def fresh(jobs):
            return [{
                "jr": j["jr"], "id": j["id"], "title": j["name"], "link": j["link"],
                "score": 91, "suitability": "Strong fit", "recommendation": "Apply",
                "matchedReasons": [], "gapReasons": [], "verdict": "new",
            } for j in jobs]

        report = daily.build_report(
            current_jobs=day2, previous_jobs=day1, previous_snapshot_file="/tmp/2026-05-01.json",
            snapshot_history=[{"label": "2026-05-01", "jobs": day1}, {"label": "2026-05-02", "jobs": day2}],
            successful_score_keys=set(),  # caller didn't dedup → JR1 enters as a candidate
            ledger_jobs=ledger_jobs,
            report_date="2026-05-02",  # match the history's "today" so JR1 surfaces in the digest
            score_fn=fresh,
        )
        self.assertEqual(report["rankedJobCount"], 1)
        self.assertEqual(report["rankedJobs"][0]["score"], 91)
        self.assertEqual(report["rankedJobs"][0]["verdict"], "new")

    def test_build_report_skips_intern(self):
        previous = [{"id": 1, "jr": "JR1", "name": "Old"}]
        current = [
            {"id": 1, "jr": "JR1", "name": "Old"},
            {"id": 2, "jr": "JR2", "name": "AI Developer Technology Engineer Intern, CUDA - 2026"},
            {"id": 3, "jr": "JR3", "name": "Senior Validation Engineer"},
        ]
        received = {}

        def fake(jobs):
            received["jobs"] = jobs
            return [
                {
                    "jr": j["jr"], "id": j["id"], "title": j["name"], "score": 70, "suitability": "Good fit",
                    "recommendation": "Maybe", "matchedReasons": [], "gapReasons": [], "verdict": "Scored.",
                }
                for j in jobs
            ]

        report = daily.build_report(
            current_jobs=current, previous_jobs=previous, previous_snapshot_file="/tmp/prev.json", score_fn=fake,
        )
        self.assertEqual([j["jr"] for j in received["jobs"]], ["JR3"])
        self.assertEqual([j["jr"] for j in report["rankedJobs"]], ["JR3"])
        intern = next(j for j in report["scoredThisRun"] if j["jr"] == "JR2")
        self.assertEqual(intern["recommendation"], "Skip")
        self.assertEqual(intern["score"], 0)
        self.assertEqual(intern["skippedReason"], "intern")

    def test_new_grads_and_interns_never_use_slots_or_return_from_ledger(self):
        date = "2026-12-21"
        current = [
            {"id": 1, "name": "Compute System Arch Engineer, AI Infra - New College Grad 2027"},
            {"id": 2, "name": "ASIC Intern"},
            {"id": 3, "name": "SCG ArchDesign Engineer - New College Graduate 2027"},
            {"id": 4, "name": "Senior Data Infrastructure Engineer"},
        ]
        report = daily.build_report(
            current_jobs=current, previous_jobs=[], previous_snapshot_file="previous.json",
            snapshot_history=[{"label": "2026-12-01", "jobs": []}, {"label": date, "jobs": current}],
            report_date=date, max_scoring_jobs_per_run=1,
            successful_score_keys={"1", "2"},
            ledger_jobs=[{"id": i, "score": 74, "firstSeenDate": date} for i in (1, 2)],
            score_fn=lambda jobs: [{"id": j["id"], "score": 72, "suitability": "Good fit"} for j in jobs],
        )
        self.assertEqual(report["addedCount"], 4)
        self.assertEqual(report["modelScoreCandidateCount"], 1)
        self.assertEqual(report["deferredScoreCount"], 0)
        self.assertEqual(report["rankedJobCount"], 1)
        self.assertEqual([j["id"] for j in report["rankedJobs"]], [4])
        self.assertEqual(report["fitSummary"]["lowFit"], 0)
        stored = {j["id"]: j for j in report["scoredThisRun"]}
        self.assertEqual(set(stored), {3, 4})
        self.assertEqual(stored[3]["skippedReason"], "new_grad")
        self.assertEqual(stored[3]["score"], 0)

    def test_excluded_roles_do_not_appear_in_digests_or_erase_cancellations(self):
        report = daily.build_report(
            current_jobs=[{"id": 1, "name": "New College Grad 2027"}],
            previous_jobs=[
                {"id": 2, "jr": "JR2", "name": "ASIC Intern"},
                {"id": 3, "jr": "JR3", "name": "GPU Engineer - New Grad"},
                {"id": 4, "jr": "JR4", "name": "Senior GPU Engineer"},
            ],
            previous_snapshot_file="previous.json",
        )
        grouped = daily.build_grouped([{"source": "nvidia", "display": "NVIDIA", "report": report}])
        for rendered in (daily.render_markdown(report), daily.render_telegram_digest(report),
                         daily.render_grouped_markdown(grouped), daily.render_grouped_telegram(grouped)):
            self.assertIn("Senior GPU Engineer", rendered)
            self.assertNotIn("ASIC Intern", rendered)
            self.assertNotIn("New Grad", rendered)
            self.assertNotIn("New College Grad", rendered)
            self.assertNotIn("No new jobs today", rendered)
        self.assertEqual(report["canceledCount"], 3)
        self.assertEqual(len(report["canceledJobs"]), 3)

    def test_is_intern_job(self):
        self.assertTrue(daily.is_intern_job({"name": "Software Engineering Intern - 2026"}))
        self.assertTrue(daily.is_intern_job({"title": "Summer Internship - Software"}))
        self.assertTrue(daily.is_intern_job({"title": "ASIC 验证实习生"}))
        self.assertFalse(
            daily.is_intern_job(
                {
                    "name": "Manager/Senior Manager, International Finance - China",
                    "employmentType": "Internship",
                    "description": "Oversee the financial and compliance framework.",
                }
            )
        )
        self.assertFalse(daily.is_intern_job({"name": "Senior Validation Engineer"}))

    def test_render_markdown_no_new(self):
        md = daily.render_markdown(
            {
                "date": "2026-04-30", "currentJobCount": 144, "addedCount": 0, "canceledCount": 0,
                "canceledJobs": [], "profileHighlights": ["semiconductor test", "data analytics"],
                "baselineCreated": False, "rankedJobCount": 0,
                "fitSummary": {"strongFit": 0, "goodFit": 0, "possibleStretch": 0, "lowFit": 0}, "rankedJobs": [],
            }
        )
        self.assertRegex(md, r"Jobs today: 144")
        self.assertRegex(md, r"Profile: semiconductor test, data analytics")
        self.assertRegex(md, r"No newly added NVIDIA jobs today")

    def test_render_markdown_ranked(self):
        md = daily.render_markdown(
            {
                "date": "2026-04-30", "currentJobCount": 145, "addedCount": 1, "canceledCount": 0,
                "canceledJobs": [], "profileHighlights": [], "baselineCreated": False, "rankedJobCount": 1,
                "fitSummary": {"strongFit": 0, "goodFit": 1, "possibleStretch": 0, "lowFit": 0},
                "rankedJobs": [
                    {
                        "jr": "JR9", "title": "Test Engineer", "link": "https://x", "score": 72, "suitability": "Good fit",
                        "recommendation": "Apply", "firstSeenDate": "2026-04-29", "posted": "2026-04-30",
                        "locations": ["China, Shanghai"], "verdict": "Looks promising.",
                        "matchedReasons": ["ATE background fits."], "gapReasons": ["No CUDA."],
                    }
                ],
            }
        )
        for pat in [r"\[JR9\] Test Engineer", r"Good fit \(72\)", r"Added: 2026-04-29", r"Verdict: Looks promising", r"ATE background fits", r"No CUDA"]:
            self.assertRegex(md, pat)

    def test_telegram_fits_limit(self):
        many = [
            {
                "jr": f"JR{1000 + i}",
                "title": f"Long-titled Senior Validation Methodology Engineer for Silicon Position {i}",
                "link": f"https://jobs.nvidia.com/careers/job/{1000 + i}", "score": 70 - i,
                "suitability": "Good fit" if i < 3 else "Possible stretch" if i < 15 else "Low fit",
                "recommendation": "Maybe" if i < 15 else "Skip",
                "verdict": "A long-form verdict that explains the fit and gaps in considerable detail. " * 4,
                "matchedReasons": ["m1", "m2"], "gapReasons": ["g1", "g2"],
            }
            for i in range(30)
        ]
        digest = daily.render_telegram_digest(
            {
                "date": "2026-04-26", "location": "Shanghai, China", "currentJobCount": 200, "addedCount": 30,
                "canceledCount": 5, "canceledJobs": [{"jr": f"JR-X{i}", "title": f"removed {i}"} for i in range(5)],
                "profileHighlights": [], "baselineCreated": False,
                "fitSummary": {"strongFit": 0, "goodFit": 3, "possibleStretch": 12, "lowFit": 15}, "rankedJobs": many,
            }
        )
        self.assertLessEqual(len(digest), 4096)
        self.assertRegex(digest, r"NVIDIA Shanghai, China — 2026-04-26")
        self.assertRegex(digest, r"\+30 added")
        self.assertRegex(digest, r"JR1000")

    def test_telegram_no_new_with_cancellations(self):
        digest = daily.render_telegram_digest(
            {
                "date": "2026-04-26", "location": "Shanghai, China", "currentJobCount": 147, "addedCount": 0,
                "canceledCount": 2,
                "canceledJobs": [
                    {"jr": "JR-X", "title": "removed A", "link": "https://x/removed-a"},
                    {"jr": "JR-Y", "title": "removed B"},
                ],
                "profileHighlights": [], "baselineCreated": False,
                "fitSummary": {"strongFit": 0, "goodFit": 0, "possibleStretch": 0, "lowFit": 0}, "rankedJobs": [],
            }
        )
        self.assertRegex(digest, r"No new jobs today")
        self.assertRegex(digest, r"❌ Canceled \(2\)")
        self.assertRegex(digest, r"removed A")
        self.assertRegex(digest, r"https://x/removed-a")
        self.assertNotRegex(digest, r"None")
        self.assertLess(len(digest), 500)

    def test_telegram_backfill_first_seen(self):
        digest = daily.render_telegram_digest(
            {
                "date": "2026-05-03", "location": "Shanghai, China", "currentJobCount": 100, "addedCount": 0,
                "backlogCount": 1, "rankedJobCount": 1, "canceledCount": 0, "canceledJobs": [],
                "profileHighlights": [], "baselineCreated": False,
                "fitSummary": {"strongFit": 1, "goodFit": 0, "possibleStretch": 0, "lowFit": 0},
                "rankedJobs": [
                    {
                        "jr": "JR2", "title": "Missed yesterday", "link": "https://x/2", "score": 80,
                        "suitability": "Strong fit", "recommendation": "Apply", "firstSeenDate": "2026-05-02", "verdict": "Good match.",
                    }
                ],
            }
        )
        self.assertRegex(digest, r"1 scored \(1 backfill\)")
        self.assertRegex(digest, r"added 2026-05-02")

    def test_telegram_baseline(self):
        digest = daily.render_telegram_digest(
            {
                "date": "2026-04-26", "location": "Shanghai, China", "currentJobCount": 147, "addedCount": 0,
                "canceledCount": 0, "canceledJobs": [], "profileHighlights": [], "baselineCreated": True,
                "fitSummary": {"strongFit": 0, "goodFit": 0, "possibleStretch": 0, "lowFit": 0}, "rankedJobs": [],
            }
        )
        self.assertRegex(digest, r"Baseline established")

    def test_run_scorer_merges_and_preserves_order(self):
        # Exercises the in-process scorer seam without calling codex, by stubbing score_job.
        src = os.path.join(os.path.dirname(daily.__file__), "scorer", "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        if not os.path.exists(daily.PROFILE_CACHE):
            self.skipTest("profile cache not present")
        import scorer.score as score_mod

        original = score_mod.score_job
        score_mod.score_job = lambda job, profile, *, timeout=120, attempts=1: {
            "score": 55, "suitability": "Possible stretch", "recommendation": "Maybe",
            "matchedReasons": ["m"], "gapReasons": ["g"], "verdict": "v",
        }
        try:
            jobs = [
                {"id": 1, "jr": "JR1", "name": "Role One", "link": "l1",
                 "locations": ["China, Shanghai"], "department": "D",
                 "datePosted": "2026-05-01T00:00:00", "postedTs": 111},
                {"id": 2, "jr": "JR2", "name": "Role Two", "link": "l2", "postedTs": 222},
            ]
            out = daily.run_scorer(jobs)
        finally:
            score_mod.score_job = original

        self.assertEqual([j["jr"] for j in out], ["JR1", "JR2"])  # original order preserved
        self.assertEqual(out[0]["posted"], "2026-05-01T00:00:00")  # datePosted preferred
        self.assertEqual(out[1]["posted"], 222)  # falls back to postedTs
        self.assertEqual(out[0]["title"], "Role One")
        self.assertEqual(out[0]["suitability"], "Possible stretch")
        self.assertEqual(daily.run_scorer([]), [])

    def _grouped(self):
        nvidia = {
            "date": "2026-05-23", "location": "Shanghai, China", "baselineCreated": False,
            "addedCount": 2, "canceledCount": 1, "rankedJobCount": 2, "backlogCount": 0,
            "deferredScoreCount": 0, "scoreErrorCount": 0, "currentJobCount": 100,
            "canceledJobs": [{"jr": "JRX", "title": "Old role", "link": "https://n/old"}],
            "rankedJobs": [
                {"jr": "JR1", "title": "ASIC Eng", "score": 78, "suitability": "Strong fit", "recommendation": "Apply", "link": "https://n/1", "verdict": "Great match.", "firstSeenDate": "2026-05-23"},
                {"jr": "JR2", "title": "Intern role", "score": 0, "suitability": "Low fit", "recommendation": "Skip", "link": "https://n/2", "verdict": "Intern."},
            ],
        }
        amd = {
            "date": "2026-05-23", "location": "Shanghai, China", "baselineCreated": True,
            "addedCount": 0, "canceledCount": 0, "rankedJobCount": 0, "backlogCount": 0,
            "deferredScoreCount": 0, "scoreErrorCount": 0, "currentJobCount": 40,
            "canceledJobs": [], "rankedJobs": [],
        }
        return {
            "date": "2026-05-23", "location": "Shanghai, China",
            "sources": [
                {"source": "nvidia", "display": "NVIDIA", "report": nvidia},
                {"source": "amd", "display": "AMD", "report": amd},
            ],
            "totals": {"currentJobCount": 140, "addedCount": 2, "canceledCount": 1, "rankedJobCount": 2,
                       "backlogCount": 0, "deferredScoreCount": 0, "scoreErrorCount": 0},
        }

    def test_render_grouped_markdown(self):
        md = daily.render_grouped_markdown(self._grouped())
        self.assertRegex(md, r"Daily jobs — Shanghai, China — 2026-05-23")
        self.assertRegex(md, r"## NVIDIA \(\+2, 2 scored, -1\)")
        self.assertRegex(md, r"## AMD \(\+0, 0 scored, -0\)")
        self.assertRegex(md, r"\[JR1\] ASIC Eng")
        self.assertRegex(md, r"Baseline established today")
        self.assertRegex(md, r"\*\*Canceled:\*\*\n- \[JRX\] Old role — https://n/old")

    def test_render_grouped_telegram(self):
        tg = daily.render_grouped_telegram(self._grouped())
        self.assertLessEqual(len(tg), 4096)
        self.assertRegex(tg, r"🦀 Jobs — Shanghai, China — 2026-05-23")
        self.assertRegex(tg, r"=== NVIDIA \(\+2\) ===")
        self.assertRegex(tg, r"=== AMD ===")  # baseline section
        self.assertRegex(tg, r"1\. 🟢 \[JR1\] ASIC Eng\n   Strong fit \(78\) · Apply · added 2026-05-23")
        self.assertRegex(tg, r"⚪️ Skip \(1\):\n• \[JR2\] Intern role")
        self.assertRegex(tg, r"❌ Canceled \(1\):\n• \[JRX\] Old role")
        self.assertNotRegex(tg, r"Intern role\n  https://n/2")
        self.assertNotRegex(tg, r"Old role\n  https://n/old")

    def test_build_grouped_totals(self):
        grouped = self._grouped()
        # build_grouped sums per-source reports
        rebuilt = daily.build_grouped(grouped["sources"])
        self.assertEqual(rebuilt["totals"]["addedCount"], 2)
        self.assertEqual(rebuilt["totals"]["currentJobCount"], 140)

    def test_render_grouped_telegram_shows_no_changes_and_failures(self):
        grouped = {
            "date": "2026-05-25",
            "location": "Shanghai, China",
            "entries": [
                {
                    "source": "arm",
                    "display": "Arm",
                    "status": "ok",
                    "report": {
                        "addedCount": 0,
                        "rankedJobCount": 0,
                        "canceledCount": 0,
                        "baselineCreated": False,
                        "rankedJobs": [],
                        "canceledJobs": [],
                    },
                },
                {
                    "source": "nvidia",
                    "display": "NVIDIA",
                    "status": "error",
                    "error": "Browser executable missing",
                },
            ],
            "sources": [],
            "totals": {
                "currentJobCount": 0,
                "addedCount": 0,
                "rankedJobCount": 0,
                "canceledCount": 0,
                "failedSourceCount": 1,
            },
        }

        tg = daily.render_grouped_telegram(grouped)

        self.assertRegex(tg, r"0 active · \+0 added · 0 scored · -0 canceled · 1 failed")
        self.assertRegex(tg, r"=== Arm ===\n✅ Success: no changes\.")
        self.assertRegex(tg, r"=== NVIDIA ===\n❌ Fetch failed: Browser executable missing")

    def test_main_records_source_failures_without_aborting(self):
        original_enabled_sources = daily.enabled_sources
        original_run_one_source = daily.run_one_source
        original_acquire_run_lock = daily.acquire_run_lock
        original_ensure_dir = daily.ensure_dir
        original_remove_latest_report_files = daily.remove_latest_report_files
        original_write_grouped = daily.write_grouped
        released = []
        attempted = []
        written = []

        def fake_run_one_source(source, seed=False):
            attempted.append(source)
            if source == "nvidia":
                raise RuntimeError("browser missing")
            return {
                "currentJobCount": 1,
                "addedCount": 0,
                "rankedJobCount": 0,
                "canceledCount": 0,
                "backlogCount": 0,
                "deferredScoreCount": 0,
                "scoreErrorCount": 0,
            }

        try:
            daily.enabled_sources = lambda: ["nvidia", "amd"]
            daily.run_one_source = fake_run_one_source
            daily.acquire_run_lock = lambda: lambda: released.append(None)
            daily.ensure_dir = lambda path: None
            daily.remove_latest_report_files = lambda: None
            daily.write_grouped = written.append

            daily.main()

            self.assertEqual(attempted, ["nvidia", "amd"])
            self.assertEqual(released, [None])
            self.assertEqual([(e["source"], e["status"]) for e in written[0]["entries"]], [
                ("nvidia", "error"),
                ("amd", "ok"),
            ])
            self.assertEqual([e["source"] for e in written[0]["sources"]], ["amd"])
            self.assertEqual(written[0]["totals"]["failedSourceCount"], 1)
        finally:
            daily.enabled_sources = original_enabled_sources
            daily.run_one_source = original_run_one_source
            daily.acquire_run_lock = original_acquire_run_lock
            daily.ensure_dir = original_ensure_dir
            daily.remove_latest_report_files = original_remove_latest_report_files
            daily.write_grouped = original_write_grouped

    def test_main_raises_when_all_sources_fail(self):
        original_enabled_sources = daily.enabled_sources
        original_run_one_source = daily.run_one_source
        original_acquire_run_lock = daily.acquire_run_lock
        original_ensure_dir = daily.ensure_dir
        original_remove_latest_report_files = daily.remove_latest_report_files
        original_write_grouped = daily.write_grouped
        attempted = []
        released = []
        written = []

        def fake_run_one_source(source, seed=False):
            attempted.append(source)
            raise RuntimeError(f"{source} unavailable")

        try:
            daily.enabled_sources = lambda: ["nvidia", "amd"]
            daily.run_one_source = fake_run_one_source
            daily.acquire_run_lock = lambda: lambda: released.append(None)
            daily.ensure_dir = lambda path: None
            daily.remove_latest_report_files = lambda: None
            daily.write_grouped = written.append

            with self.assertRaisesRegex(RuntimeError, "all sources failed"):
                daily.main()

            self.assertEqual(attempted, ["nvidia", "amd"])
            self.assertEqual(released, [None])
            self.assertEqual(written, [])
        finally:
            daily.enabled_sources = original_enabled_sources
            daily.run_one_source = original_run_one_source
            daily.acquire_run_lock = original_acquire_run_lock
            daily.ensure_dir = original_ensure_dir
            daily.remove_latest_report_files = original_remove_latest_report_files
            daily.write_grouped = original_write_grouped

    def test_persist_daily_run_requires_mysql(self):
        # MySQL is the ledger; an unconfigured environment must fail loudly rather
        # than silently skipping (the old behavior that let JSON-report dedup drift).
        mysql_vars = (
            "MYSQL_DSN", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_HOST",
            "MYSQL_PORT", "MYSQL_SOCKET_PATH", "MYSQL_DATABASE",
        )
        saved = {var: os.environ.pop(var, None) for var in mysql_vars}
        try:
            with self.assertRaises(RuntimeError):
                db.persist_daily_run_from_env(
                    location="Shanghai, China", run_date="2026-05-26",
                    current_jobs=[], report={},
                )
        finally:
            for var, value in saved.items():
                if value is not None:
                    os.environ[var] = value

    def test_render_markdown_canceled_section(self):
        md = daily.render_markdown(
            {
                "date": "2026-04-30", "currentJobCount": 100, "addedCount": 0, "canceledCount": 1,
                "canceledJobs": [{"jr": "JR-X", "title": "Removed role", "link": "https://x/removed"}], "profileHighlights": [],
                "baselineCreated": False, "rankedJobCount": 0,
                "fitSummary": {"strongFit": 0, "goodFit": 0, "possibleStretch": 0, "lowFit": 0}, "rankedJobs": [],
            }
        )
        self.assertRegex(md, r"## Canceled")
        self.assertRegex(md, r"\[JR-X\] Removed role — https://x/removed")


class FetchRetryTests(unittest.TestCase):
    def setUp(self):
        self.fetch_main = AsyncMock()
        self.sleep = self.enterContext(patch("time.sleep"))
        self.enterContext(patch.dict(sys.modules, {"fetch": SimpleNamespace(main=self.fetch_main)}))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch("sys.stderr"))

    def test_transient_outage_can_recover_on_fifth_attempt(self):
        self.fetch_main.side_effect = [RuntimeError("net::ERR_CONNECTION_CLOSED")] * 4 + [None]

        daily.run_fetch()

        self.assertEqual(self.fetch_main.await_count, 5)
        self.assertEqual(self.sleep.call_args_list, [call(5), call(10), call(15), call(20)])

    def test_exhausted_default_or_configured_budget_raises(self):
        for configured, expected in [(None, 5), ("2", 2), ("0", 1)]:
            with self.subTest(configured=configured):
                self.fetch_main.reset_mock()
                self.sleep.reset_mock()
                if configured is None:
                    os.environ.pop("NVIDIA_FETCH_ATTEMPTS", None)
                else:
                    os.environ["NVIDIA_FETCH_ATTEMPTS"] = configured
                self.fetch_main.side_effect = RuntimeError("net::ERR_CONNECTION_CLOSED")

                with self.assertRaisesRegex(RuntimeError, "ERR_CONNECTION_CLOSED"):
                    daily.run_fetch()

                self.assertEqual(self.fetch_main.await_count, expected)
                self.assertEqual(self.sleep.call_count, expected - 1)

    def test_nontransient_error_fails_without_retry(self):
        self.fetch_main.side_effect = RuntimeError("incomplete NVIDIA search results")

        with self.assertRaisesRegex(RuntimeError, "incomplete NVIDIA search results"):
            daily.run_fetch()

        self.fetch_main.assert_awaited_once()
        self.sleep.assert_not_called()

    def test_success_returns_without_retry(self):
        daily.run_fetch()

        self.fetch_main.assert_awaited_once()
        self.sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
