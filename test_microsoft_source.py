import unittest
from unittest.mock import patch

from sources import ai_data_title_filter, microsoft, score_filter_for


def _make_card(
    pid=1970393557132410,
    jr="200070694",
    name="Senior Software Engineer--M365 Gateway Fabric Team",
    locations=None,
    posted_ts=1796918400,
):
    return {
        "id": pid,
        "displayJobId": jr,
        "atsJobId": jr,
        "name": name,
        "locations": locations if locations is not None else ["China, Shanghai, Shanghai", "China, Jiangsu, Suzhou"],
        "department": "Software Engineering",
        "workLocationOption": "onsite",
        "postedTs": posted_ts,
        "creationTs": 1796913463,
        "positionUrl": f"/careers/job/{pid}",
    }


def _make_detail(pid=1970393557132410, jr="200070694", posted_ts=1796918400):
    html = """
    <b>Overview</b><br>
    <p>Build intelligent, scalable systems at the heart of Microsoft 365 infrastructure.</p>
    <b>Responsibilities</b><br>
    <ul>
      <li>Design and implement features in Traffic Management including Copilot.</li>
      <li>Build distributed, highly available and resilient systems.</li>
    </ul>
    <b>Qualifications</b><br>
    <h3>Required Qualifications:</h3>
    <ul>
      <li>Bachelor's Degree in Computer Science AND 4+ years engineering experience.</li>
    </ul>
    <h3>Preferred Qualifications:</h3>
    <ul>
      <li>Solid understanding of distributed systems, and AI/ML-driven decision systems.</li>
      <li>Proficiency in Rust is a plus.</li>
    </ul>
    <p>This position will be open for a minimum of 5 days.</p>
    <p>Microsoft is an equal opportunity employer.</p>
    """
    return {
        **_make_card(pid=pid, jr=jr, posted_ts=posted_ts),
        "publicUrl": f"https://apply.careers.microsoft.com/careers/job/{pid}",
        "efcustomTextEmploymentType": ["Full-Time"],
        "jobDescription": html,
    }


class MicrosoftSourceTests(unittest.TestCase):
    def test_normalize_position_extracts_sections_and_strips_boilerplate(self):
        job = microsoft._normalize_position(_make_card(), _make_detail())

        self.assertEqual(job["id"], 1970393557132410)
        self.assertEqual(job["jr"], "200070694")
        self.assertEqual(job["name"], "Senior Software Engineer--M365 Gateway Fabric Team")
        self.assertEqual(job["department"], "Software Engineering")
        self.assertEqual(job["workLocationOption"], "onsite")
        self.assertEqual(job["employmentType"], "Full-Time")
        self.assertEqual(job["link"], "https://apply.careers.microsoft.com/careers/job/1970393557132410")
        self.assertEqual(job["datePosted"], "2026-12-10")
        self.assertEqual(
            job["summary"],
            "Build intelligent, scalable systems at the heart of Microsoft 365 infrastructure.",
        )
        self.assertEqual(
            job["responsibilities"],
            [
                "Design and implement features in Traffic Management including Copilot.",
                "Build distributed, highly available and resilient systems.",
            ],
        )
        self.assertEqual(
            job["requirements"],
            ["Bachelor's Degree in Computer Science AND 4+ years engineering experience."],
        )
        self.assertEqual(
            job["preferred"],
            [
                "Solid understanding of distributed systems, and AI/ML-driven decision systems.",
                "Proficiency in Rust is a plus.",
            ],
        )
        self.assertNotIn("equal opportunity employer", "\n".join(job["preferred"]).lower())
        self.assertIsNone(job["detailError"])

    def test_fetch_microsoft_filters_out_non_shanghai_proximity_hits(self):
        page1 = {
            "count": 12,
            "positions": [
                _make_card(pid=100 + i, jr=f"2000{i}", posted_ts=1795000000 + i)
                for i in range(9)
            ]
            + [
                _make_card(
                    pid=999,
                    jr="2000999",
                    name="Senior Data Center Technician",
                    locations=["China, Jiangsu, Nantong"],
                )
            ],
        }
        page2 = {
            "count": 12,
            "positions": [
                _make_card(pid=201, jr="2000201", posted_ts=1796000000),
                _make_card(
                    pid=202,
                    jr="2000202",
                    locations=["China, Beijing, Beijing", "China, Jiangsu, Suzhou"],
                ),
            ],
        }

        def fake_search(location_query, start):
            return page1 if start == 0 else page2

        def fake_detail(pid):
            ts = 1796000000 if pid == 201 else 1795000000
            det = _make_detail(pid=pid, jr=f"JR-{pid}", posted_ts=ts)
            if pid in (999, 202):
                det["locations"] = ["China, Jiangsu, Suzhou"]
            return det

        with patch.object(microsoft, "_fetch_search_page", side_effect=fake_search), patch.object(
            microsoft, "_fetch_detail", side_effect=fake_detail
        ):
            jobs = microsoft.fetch_microsoft()

        self.assertEqual(len(jobs), 10)
        self.assertEqual(jobs[0]["id"], 201)
        self.assertNotIn(999, {j["id"] for j in jobs})
        self.assertNotIn(202, {j["id"] for j in jobs})

    def test_fetch_microsoft_rejects_empty_or_truncated_results(self):
        with patch.object(microsoft, "_fetch_search_page", return_value={"count": 0, "positions": []}):
            with self.assertRaisesRegex(RuntimeError, "returned no results"):
                microsoft.fetch_microsoft()

        def truncated(location_query, start):
            if start == 0:
                return {"count": 25, "positions": [_make_card(pid=i) for i in range(10)]}
            return {"count": 25, "positions": []}

        with patch.object(microsoft, "_fetch_search_page", side_effect=truncated):
            with self.assertRaisesRegex(RuntimeError, "Incomplete Microsoft search"):
                microsoft.fetch_microsoft()

    def test_microsoft_registry_uses_ai_data_title_filter(self):
        self.assertIs(score_filter_for("microsoft"), ai_data_title_filter)
        self.assertTrue(ai_data_title_filter({"name": "Senior Software Engineer--M365 Gateway Fabric Team"}))
        self.assertTrue(ai_data_title_filter({"name": "Software Engineer 2 - Azure SRE Agent"}))
        self.assertFalse(ai_data_title_filter({"name": "Data Center Operations Manager"}))


if __name__ == "__main__":
    unittest.main()
