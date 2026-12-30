"""Microsoft careers adapter (apply.careers.microsoft.com Eightfold PCSX JSON API).

Listing: GET https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com&query=&location=Shanghai%2C%20China&start=0..N
Detail:  GET https://apply.careers.microsoft.com/api/pcsx/position_details?position_id={id}&domain=microsoft.com&hl=en

Unlike NVIDIA's Eightfold tenant, Microsoft's PCSX JSON endpoints respond directly over
plain HTTP without browser session cookies. Eightfold's location query expands to nearby
cities (e.g. Suzhou, Nantong, Beijing on multi-hub postings), so we post-filter strictly
on `locations[]` containing the target city (`Shanghai`), matching fetch.py.
"""

from __future__ import annotations

import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from .base import html_to_text, http_get_json, normalized_job

BASE_URL = "https://apply.careers.microsoft.com"
DOMAIN = "microsoft.com"
SEARCH_API = f"{BASE_URL}/api/pcsx/search"
DETAIL_API = f"{BASE_URL}/api/pcsx/position_details"
PAGE_SIZE = 10

_SECTION_ALIASES = (
    (re.compile(r"^(?:overview|about\s+the\s+(?:role|job|team)|summary):?$", re.I), "summary"),
    (re.compile(r"^(?:key\s+)?responsibilities:?$", re.I), "responsibilities"),
    (
        re.compile(
            r"^(?:qualifications|required\s+qualifications|minimum\s+qualifications|basic\s+qualifications|other\s+requirements):?$",
            re.I,
        ),
        "requirements",
    ),
    (
        re.compile(r"^(?:preferred\s+qualifications|additional\s+qualifications|nice\s+to\s+have):?$", re.I),
        "preferred",
    ),
)

_BOILERPLATE_PATTERNS = (
    re.compile(r"^this position will be open for a minimum of\b", re.I),
    re.compile(r"^microsoft is an equal opportunity employer\b", re.I),
    re.compile(r"^benefits/perks listed below may vary\b", re.I),
)


def _matches_city(locations: list | None, city: str) -> bool:
    needle = city.lower()
    return any(needle in str(loc or "").lower() for loc in (locations or []))


def _fmt_ts_date(ts: int | float | None) -> str | None:
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return None


def _strip_bullet(line: str) -> str:
    return re.sub(r"^[•\-\*\u2022\s]+", "", line).strip()


def _split_description(text: str) -> dict:
    sections: dict[str, list[str]] = {
        "summary": [],
        "responsibilities": [],
        "requirements": [],
        "preferred": [],
    }
    current = "summary"
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if any(rx.search(line) for rx in _BOILERPLATE_PATTERNS):
            break
        heading_candidate = re.sub(r"^[#*\-\s]+", "", line).strip()
        switched = next((sec for rx, sec in _SECTION_ALIASES if rx.match(heading_candidate)), None)
        if switched:
            current = switched
            continue
        if current == "summary":
            sections["summary"].append(line)
        else:
            cleaned = _strip_bullet(line)
            if cleaned and cleaned not in sections[current]:
                sections[current].append(cleaned)

    return {
        "summary": "\n\n".join(sections["summary"]).strip(),
        "responsibilities": sections["responsibilities"],
        "requirements": sections["requirements"],
        "preferred": sections["preferred"],
    }


def _fetch_search_page(location_query: str, start: int) -> dict:
    params = urllib.parse.urlencode(
        {
            "domain": DOMAIN,
            "query": "",
            "location": location_query,
            "start": start,
        }
    )
    payload = http_get_json(f"{SEARCH_API}?{params}")
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected Microsoft search payload at start={start}")
    return data


def _fetch_detail(position_id: int | str) -> dict:
    params = urllib.parse.urlencode(
        {
            "position_id": position_id,
            "domain": DOMAIN,
            "hl": "en",
        }
    )
    payload = http_get_json(f"{DETAIL_API}?{params}")
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not data:
        raise RuntimeError(f"Empty Microsoft position_details for {position_id}")
    return data


def _normalize_position(card: dict, detail: dict | None = None, detail_error: str | None = None) -> dict:
    detail = detail or {}
    pid = detail.get("id") if detail.get("id") is not None else card.get("id")
    jr_raw = (
        detail.get("displayJobId")
        or card.get("displayJobId")
        or detail.get("atsJobId")
        or card.get("atsJobId")
        or pid
    )
    jr = str(jr_raw).strip() if jr_raw is not None else None
    title = (detail.get("name") or card.get("name") or "").strip() or None
    locations = detail.get("locations") or card.get("locations") or []
    department = (detail.get("department") or card.get("department") or "").strip() or None
    work_location_option = (detail.get("workLocationOption") or card.get("workLocationOption") or "").strip() or None
    posted_ts = detail.get("postedTs") if detail.get("postedTs") is not None else card.get("postedTs")
    creation_ts = detail.get("creationTs") if detail.get("creationTs") is not None else card.get("creationTs")

    emp_list = detail.get("efcustomTextEmploymentType")
    if isinstance(emp_list, list) and emp_list:
        employment_type = str(emp_list[0]).strip() or None
    elif isinstance(emp_list, str) and emp_list.strip():
        employment_type = emp_list.strip()
    else:
        employment_type = None

    link = detail.get("publicUrl")
    if not link:
        pos_url = detail.get("positionUrl") or card.get("positionUrl")
        if pos_url:
            link = urllib.parse.urljoin(BASE_URL, pos_url)
        elif pid is not None:
            link = f"{BASE_URL}/careers/job/{pid}"

    raw_html = detail.get("jobDescription") or ""
    full_text = html_to_text(raw_html)
    parsed = _split_description(full_text)

    return normalized_job(
        id=pid,
        jr=jr,
        name=title,
        locations=locations,
        department=department,
        work_location_option=work_location_option,
        posted_ts=posted_ts,
        creation_ts=creation_ts,
        date_posted=_fmt_ts_date(posted_ts),
        employment_type=employment_type,
        description=full_text,
        summary=parsed["summary"],
        responsibilities=parsed["responsibilities"],
        requirements=parsed["requirements"],
        preferred=parsed["preferred"],
        link=link,
        detail_error=detail_error,
    )


def _enrich_card(card: dict) -> dict:
    pid = card.get("id")
    if pid is None:
        return _normalize_position(card, {}, "missing Microsoft position id")
    try:
        detail = _fetch_detail(pid)
        return _normalize_position(card, detail)
    except Exception as exc:  # noqa: BLE001 - record single-job detail error, keep run alive
        return _normalize_position(card, {}, str(exc))


def fetch_microsoft(
    city: str = "Shanghai",
    location_query: str = "Shanghai, China",
    max_jobs: int | None = None,
    detail_concurrency: int = 6,
) -> list[dict]:
    """Fetch all Microsoft postings whose `locations[]` include `city`."""
    first = _fetch_search_page(location_query=location_query, start=0)
    total = int(first.get("count") or 0)
    first_batch = first.get("positions") or []
    if total <= 0 or not first_batch:
        raise RuntimeError(f"Microsoft search returned no results for {location_query!r} (count={total})")

    raw_positions: list[dict] = list(first_batch)
    start = len(first_batch)
    while start < total and start < 2000:
        if max_jobs and sum(1 for p in raw_positions if _matches_city(p.get("locations"), city)) >= max_jobs:
            break
        page = _fetch_search_page(location_query=location_query, start=start)
        batch = page.get("positions") or []
        if not batch:
            raise RuntimeError(f"Incomplete Microsoft search pagination: start={start}/{total} returned 0 positions")
        raw_positions.extend(batch)
        start += len(batch)

    deduped: list[dict] = []
    seen_ids: set = set()
    for pos in raw_positions:
        pid = pos.get("id")
        if pid is None or pid in seen_ids:
            continue
        seen_ids.add(pid)
        deduped.append(pos)

    if max_jobs is None:
        min_expected = max(1, total - PAGE_SIZE)
        if len(deduped) < min_expected:
            raise RuntimeError(f"Incomplete Microsoft search results: got {len(deduped)} unique of {total}")

    matched = [pos for pos in deduped if _matches_city(pos.get("locations"), city)]
    if max_jobs is not None:
        matched = matched[:max_jobs]

    workers = max(1, min(detail_concurrency, len(matched) or 1))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        jobs = list(executor.map(_enrich_card, matched))

    if len(jobs) >= 5 and all(j.get("detailError") for j in jobs):
        raise RuntimeError(f"All {len(jobs)} Microsoft position_details requests failed")

    jobs = [j for j in jobs if _matches_city(j.get("locations"), city)]
    jobs.sort(key=lambda j: j.get("postedTs") or 0, reverse=True)
    return jobs
