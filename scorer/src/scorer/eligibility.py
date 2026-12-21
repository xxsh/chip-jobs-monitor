"""Title-only exclusions shared with the dashboard's MySQL queries."""

import json
import re
from pathlib import Path
from typing import Any


_RULES = {
    reason: re.compile("|".join(patterns), re.IGNORECASE)
    for reason, patterns in json.loads(
        Path(__file__).with_name("excluded_titles.json").read_text(encoding="utf-8")
    ).items()
}


def exclusion_reason(job: dict[str, Any]) -> str | None:
    for reason, pattern in _RULES.items():
        if any(pattern.search(str(job.get(field) or "")) for field in ("name", "title")):
            return reason
    return None


def skipped_score(reason: str) -> dict[str, Any]:
    label = {"intern": "Internship", "new_grad": "Campus or new graduate"}[reason]
    return {
        "score": 0,
        "suitability": "Low fit",
        "recommendation": "Skip",
        "matchedReasons": [],
        "gapReasons": [f"{label} roles are excluded from matching."],
        "verdict": f"{label} role skipped automatically.",
        "skippedReason": reason,
    }
