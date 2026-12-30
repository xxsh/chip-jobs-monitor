import unittest
from unittest.mock import patch

from sources import apple, apple_score_filter, score_filter_for


def _make_card(
    role_id="200702878-3715",
    title=" Apple Vision Products Hardware System Engineer",
    team_name="Hardware",
    loc_id="postLocation-SGI",
    loc_name="Shanghai",
    posted="2026-12-25T07:36:25.673Z",
):
    return {
        "id": role_id,
        "reqId": role_id,
        "positionId": role_id.split("-")[0],
        "postingTitle": title,
        "transformedPostingTitle": "apple-vision-products-hardware-system-engineer",
        "jobSummary": "Build next-generation hardware systems.",
        "postDateInGMT": posted,
        "postingDate": "Dec 25, 2026",
        "homeOffice": False,
        "team": {"teamName": team_name, "teamCode": "HRDWR"},
        "locations": [
            {
                "postLocationId": loc_id,
                "city": "",
                "stateProvince": "",
                "countryName": "China",
                "name": loc_name,
                "level": 5,
            }
        ],
    }


def _make_detail(
    role_id="200702878-3715",
    title=" Apple Vision Products Hardware System Engineer",
):
    return {
        "id": "REQ-200702878",
        "reqId": "REQ-200702878",
        "jobNumber": role_id,
        "positionId": "200702878",
        "postingTitle": title,
        "transformedPostingTitle": "apple-vision-products-hardware-system-engineer",
        "jobSummary": "Build next-generation hardware systems.",
        "description": "Partner with R&D and production test teams from bring-up to mass production.",
        "responsibilities": "• Drive end-to-end hardware system validation.\n• Define factory test plans.",
        "minimumQualifications": "Bachelor’s degree in Electrical Engineering.\nHands-on prototype bring-up experience.",
        "preferredQualifications": "Strong failure analysis capabilities.\nProficiency in scripting and AI workflows.",
        "teamNames": ["Hardware"],
        "employmentType": "Standard",
        "homeOffice": False,
        "postDateInGMT": "2026-12-25T07:36:25.673+00:00",
        "postingDateMeta": "2026-12-25",
        "locations": [
            {
                "id": "postLocation-SGI",
                "name": "Shanghai",
                "city": "Shanghai",
                "code": "SGI",
                "stateProvince": "Shanghai",
                "countryName": "China",
            },
            {
                "id": "postLocation-SUZ",
                "name": "Suzhou",
                "city": "Suzhou",
                "code": "SUZ",
                "stateProvince": "Jiangsu",
                "countryName": "China",
            },
        ],
    }


class AppleSourceTests(unittest.TestCase):
    def test_normalize_job_maps_structured_detail_fields(self):
        card = _make_card()
        detail = _make_detail()
        job = apple._normalize_job(card, detail)

        self.assertEqual(job["id"], "200702878-3715")
        self.assertEqual(job["jr"], "200702878-3715")
        self.assertEqual(job["name"], "Apple Vision Products Hardware System Engineer")
        self.assertEqual(job["department"], "Hardware")
        self.assertEqual(job["locations"], ["Shanghai, China", "Suzhou, Jiangsu, China"])
        self.assertEqual(job["datePosted"], "2026-12-25")
        self.assertIsInstance(job["postedTs"], int)
        self.assertEqual(job["employmentType"], "Standard")
        self.assertIsNone(job["workLocationOption"])
        self.assertEqual(
            job["link"],
            "https://jobs.apple.com/en-us/details/200702878-3715/apple-vision-products-hardware-system-engineer",
        )
        self.assertIn("Build next-generation hardware systems.", job["summary"])
        self.assertIn("Partner with R&D and production test teams", job["summary"])
        self.assertEqual(
            job["responsibilities"],
            ["Drive end-to-end hardware system validation.", "Define factory test plans."],
        )
        self.assertEqual(
            job["requirements"],
            ["Bachelor’s degree in Electrical Engineering.", "Hands-on prototype bring-up experience."],
        )
        self.assertEqual(
            job["preferred"],
            ["Strong failure analysis capabilities.", "Proficiency in scripting and AI workflows."],
        )
        self.assertIn("Hands-on prototype bring-up experience.", job["description"])
        self.assertIsNone(job["detailError"])

    def test_location_filter_keeps_sgi_and_shng_and_drops_nationwide_china_retail(self):
        sgi_card = _make_card(role_id="200700001-3715", loc_id="postLocation-SGI", loc_name="Shanghai")
        metro_card = _make_card(
            role_id="200700002-7139",
            loc_id="postLocation-SHNG",
            loc_name="Shanghai Metro Area",
            team_name="Operations and Supply Chain",
        )
        retail_china_card = _make_card(
            role_id="PIPE-114438029",
            title="CN-Store Leader",
            team_name="Apple Retail",
            loc_id="postLocation-CHNC",
            loc_name="China",
        )

        self.assertTrue(apple._in_shanghai(sgi_card["locations"]))
        self.assertTrue(apple._in_shanghai(metro_card["locations"]))
        self.assertFalse(apple._in_shanghai(retail_china_card["locations"]))

    def test_fetch_apple_paginates_filters_and_enriches(self):
        page1 = {
            "totalRecords": 22,
            "searchResults": [
                _make_card(
                    role_id=f"2007000{i:02d}-3715",
                    posted=f"2026-12-{(i % 20) + 1:02d}T08:00:00Z",
                )
                for i in range(19)
            ]
            + [
                _make_card(
                    role_id="PIPE-114438029",
                    title="CN-Store Leader",
                    team_name="Apple Retail",
                    loc_id="postLocation-CHNC",
                    loc_name="China",
                )
            ],
        }
        page2 = {
            "totalRecords": 22,
            "searchResults": [
                _make_card(
                    role_id="200700098-7139",
                    loc_id="postLocation-SHNG",
                    loc_name="Shanghai Metro Area",
                    posted="2026-12-28T08:00:00Z",
                ),
                _make_card(
                    role_id="200700099-3715",
                    posted="2026-12-29T08:00:00Z",
                ),
            ],
        }

        def fake_page(page, location_code="postLocation-SGI"):
            return page1 if page == 1 else page2

        def fake_detail(job_id):
            detail = _make_detail(role_id=job_id)
            if job_id.endswith("-7139"):
                detail["locations"] = [
                    {
                        "id": "postLocation-SHNG",
                        "name": "Shanghai Metro Area",
                        "city": "",
                        "code": "SHNG",
                        "countryName": "China",
                    }
                ]
            return detail

        with patch.object(apple, "_fetch_search_page", side_effect=fake_page), patch.object(
            apple, "_fetch_detail", side_effect=fake_detail
        ):
            jobs = apple.fetch_apple()

        # 22 total records minus 1 nationwide China Retail role = 21 Shanghai roles
        self.assertEqual(len(jobs), 21)
        self.assertNotIn("PIPE-114438029", {j["id"] for j in jobs})
        self.assertEqual(jobs[0]["id"], "200700099-3715")

    def test_fetch_apple_rejects_empty_or_incomplete_search(self):
        with patch.object(apple, "_fetch_search_page", return_value={"totalRecords": 0, "searchResults": []}):
            with self.assertRaisesRegex(RuntimeError, "returned no results"):
                apple.fetch_apple()

        def truncated_page(page, location_code="postLocation-SGI"):
            if page == 1:
                return {"totalRecords": 60, "searchResults": [_make_card(role_id=f"2007000{i:02d}-3715") for i in range(20)]}
            return {"totalRecords": 60, "searchResults": []}

        with patch.object(apple, "_fetch_search_page", side_effect=truncated_page):
            with self.assertRaisesRegex(RuntimeError, "Incomplete Apple search"):
                apple.fetch_apple()

    def test_single_detail_failure_sets_detail_error_without_aborting_source(self):
        cards = [
            _make_card(role_id="200700001-3715"),
            _make_card(role_id="200700002-3715"),
        ]

        def flaky_detail(job_id):
            if job_id == "200700002-3715":
                raise RuntimeError("HTTP 500 fetching Apple detail")
            return _make_detail(role_id=job_id)

        with patch.object(
            apple, "_fetch_search_page", return_value={"totalRecords": 2, "searchResults": cards}
        ), patch.object(apple, "_fetch_detail", side_effect=flaky_detail):
            jobs = apple.fetch_apple()

        by_id = {j["id"]: j for j in jobs}
        self.assertIsNone(by_id["200700001-3715"]["detailError"])
        self.assertIn("HTTP 500", by_id["200700002-3715"]["detailError"])
        self.assertIn("Build next-generation hardware systems.", by_id["200700002-3715"]["description"])

    def test_apple_score_filter_policy(self):
        self.assertIs(score_filter_for("apple"), apple_score_filter)

        # Tech teams pass regardless of role phrasing.
        self.assertTrue(apple_score_filter({"name": "Display Module Specialist", "department": "Hardware"}))
        self.assertTrue(apple_score_filter({"name": "iCloud Services Manager", "department": "Software and Services"}))
        self.assertTrue(apple_score_filter({"name": "Annotation Lead", "department": "Machine Learning and AI"}))

        # Apple Retail is skipped.
        self.assertFalse(apple_score_filter({"name": "Shanghai Genius / Technical Specialist", "department": "Apple Retail"}))

        # Non-tech teams filter by engineering / test / validation / AI / data titles.
        self.assertTrue(
            apple_score_filter({"name": "Manufacturing Test Engineer", "department": "Operations and Supply Chain"})
        )
        self.assertTrue(
            apple_score_filter({"name": "Technical Program Manager, Mac", "department": "Operations and Supply Chain"})
        )
        self.assertTrue(
            apple_score_filter({"name": "Applied AI Data Scientist", "department": "Corporate Functions"})
        )
        self.assertFalse(
            apple_score_filter({"name": "Global Sourcing & Supply Manager", "department": "Operations and Supply Chain"})
        )
        self.assertFalse(
            apple_score_filter({"name": "Account Executive, Enterprise", "department": "Sales and Business Development"})
        )
        self.assertFalse(
            apple_score_filter({"name": "Senior Tax Analyst", "department": "Corporate Functions"})
        )


if __name__ == "__main__":
    unittest.main()
