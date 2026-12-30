"""Apple careers adapter (jobs.apple.com JSON search + jobDetails APIs).

Listing: POST https://jobs.apple.com/api/v1/search
         {"query":"","filters":{"locations":["postLocation-SGI"]},"page":1..N,...}
Detail:  GET  https://jobs.apple.com/api/v1/jobDetails/{id}

Both endpoints return structured JSON directly without Playwright or session cookies,
matching the browser's SSR window.__staticRouterHydrationData payload byte-for-byte.
We post-filter locations to Shanghai (SGI) and Shanghai Metro Area (SHNG) so country-wide
China (postLocation-CHNC) Apple Retail pipeline postings are excluded.
"""

from __future__ import annotations

import http.client
import json
import re
import socket
import ssl
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from .base import (
    USER_AGENT,
    _build_ssl_context,
    html_to_items,
    html_to_text,
    http_post_json,
    iso_date,
    iso_to_ts,
    normalized_job,
)

BASE_URL = "https://jobs.apple.com"
JOBS_HOST = "jobs.apple.com"
SEARCH_API = f"{BASE_URL}/api/v1/search"
DETAIL_API_PREFIX = "/api/v1/jobDetails/"
PAGE_SIZE = 20
SHANGHAI_LOCATION_IDS = {"postLocation-SGI", "postLocation-SHNG"}
SHANGHAI_LOCATION_CODES = {"SGI", "SHNG"}

_SSL_CONTEXT = _build_ssl_context()
_THREAD_LOCAL = threading.local()

_TRANSIENT_STATUSES = {429, 502, 503, 504}
_RETRY_ERRORS = (
    urllib.error.URLError,
    ssl.SSLError,
    http.client.HTTPException,
    ConnectionError,
    socket.timeout,
    TimeoutError,
    OSError,
)


def _search_payload(page: int, location_code: str = "postLocation-SGI", locale: str = "en-us") -> dict:
    return {
        "query": "",
        "filters": {"locations": [location_code]},
        "page": page,
        "locale": locale,
        "sort": "",
        "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"},
    }


def _fetch_search_page(page: int, location_code: str = "postLocation-SGI") -> dict:
    data = http_post_json(SEARCH_API, _search_payload(page=page, location_code=location_code))
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected Apple search response type on page {page}: {type(data).__name__}")
    res = data.get("res")
    return res if isinstance(res, dict) else data


def _reset_thread_conn() -> None:
    conn = getattr(_THREAD_LOCAL, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except OSError:
            pass
        _THREAD_LOCAL.conn = None


def _get_thread_conn(timeout: int = 30) -> http.client.HTTPSConnection:
    conn = getattr(_THREAD_LOCAL, "conn", None)
    if conn is None:
        conn = http.client.HTTPSConnection(JOBS_HOST, timeout=timeout, context=_SSL_CONTEXT)
        _THREAD_LOCAL.conn = conn
    return conn


def _fetch_detail(job_id: str, timeout: int = 30, attempts: int = 4, base_delay: float = 1.5) -> dict:
    """Fetch GET /api/v1/jobDetails/{job_id} reusing a per-thread keep-alive TLS connection."""
    path = f"{DETAIL_API_PREFIX}{job_id}"
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Connection": "keep-alive",
    }
    last_err: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            conn = _get_thread_conn(timeout=timeout)
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            if resp.status == 200:
                payload = json.loads(body.decode("utf-8"))
                res = payload.get("res") if isinstance(payload, dict) else None
                if isinstance(res, dict) and res:
                    return res
                raise RuntimeError(f"Empty jobDetails payload for {job_id}")
            if resp.status in _TRANSIENT_STATUSES and attempt < attempts:
                last_err = RuntimeError(f"HTTP {resp.status} for {path}")
                _reset_thread_conn()
                time.sleep(base_delay * attempt)
                continue
            raise RuntimeError(f"HTTP {resp.status} fetching Apple detail {job_id}")
        except _RETRY_ERRORS as exc:
            last_err = exc
            _reset_thread_conn()
            if attempt < attempts:
                time.sleep(base_delay * attempt)
                continue
            raise
    raise last_err or RuntimeError(f"Failed to fetch Apple detail {job_id}")


def _is_shanghai_location_entry(loc: dict) -> bool:
    if not isinstance(loc, dict):
        return False
    loc_id = loc.get("postLocationId") or loc.get("id") or ""
    if loc_id in SHANGHAI_LOCATION_IDS:
        return True
    code = (loc.get("code") or "").upper()
    if code in SHANGHAI_LOCATION_CODES:
        return True
    for field in ("city", "name", "metro", "stateProvince", "displayName"):
        val = (loc.get(field) or "").lower()
        if "shanghai" in val:
            return True
    return False


def _in_shanghai(locations: list | None) -> bool:
    """True iff at least one location entry explicitly targets Shanghai or Shanghai Metro Area."""
    return any(_is_shanghai_location_entry(loc) for loc in (locations or []))


def _format_locations(locations: list | None) -> list[str]:
    labels: list[str] = []
    for loc in locations or []:
        if not isinstance(loc, dict):
            continue
        parts: list[str] = []
        for raw in (loc.get("city") or loc.get("name"), loc.get("stateProvince"), loc.get("countryName")):
            cleaned = (str(raw).strip() if raw else "")
            if cleaned and cleaned not in parts:
                parts.append(cleaned)
        if parts:
            label = ", ".join(parts)
            if label not in labels:
                labels.append(label)
    return labels


def _parse_apple_date( *candidates: str | None) -> tuple[str | None, int | None]:
    for value in candidates:
        if not value:
            continue
        text = str(value).strip()
        ts = iso_to_ts(text)
        if ts is not None and re.match(r"^\d{4}-\d{2}-\d{2}", text):
            return iso_date(text), ts
        for fmt in ("%b %d, %Y", "%B %d, %Y"):
            try:
                dt = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
                return dt.strftime("%Y-%m-%d"), int(dt.timestamp())
            except ValueError:
                continue
    return None, None


def _text_to_items(raw: str | None) -> list[str]:
    if not raw:
        return []
    items = []
    for item in html_to_items(raw):
        cleaned = re.sub(r"^[•\-\*\u2022\s]+", "", item).strip()
        if cleaned and cleaned not in items:
            items.append(cleaned)
    return items


def _dedupe_items(*item_lists: list[str]) -> list[str]:
    merged: list[str] = []
    for items in item_lists:
        for item in items:
            if item and item not in merged:
                merged.append(item)
    return merged


def _normalize_job(card: dict, detail: dict | None = None, detail_error: str | None = None) -> dict:
    detail = detail or {}
    role_id_raw = card.get("id") or detail.get("jobNumber") or card.get("reqId") or detail.get("reqId") or card.get("positionId")
    role_id = str(role_id_raw).strip() if role_id_raw is not None else None
    jr_raw = card.get("reqId") or detail.get("jobNumber") or role_id
    jr = str(jr_raw).strip() if jr_raw is not None else role_id

    title = (detail.get("postingTitle") or card.get("postingTitle") or "").strip() or None
    slug = (detail.get("transformedPostingTitle") or card.get("transformedPostingTitle") or "").strip()
    if role_id and slug:
        link = f"{BASE_URL}/en-us/details/{role_id}/{slug}"
    elif role_id:
        link = f"{BASE_URL}/en-us/details/{role_id}"
    else:
        link = None

    locations = _format_locations(detail.get("locations") or card.get("locations"))

    team_names = [str(t).strip() for t in (detail.get("teamNames") or []) if t and str(t).strip()]
    department = ", ".join(team_names) if team_names else ((card.get("team") or {}).get("teamName") or None)
    if isinstance(department, str):
        department = department.strip() or None

    home_office = detail.get("homeOffice") if "homeOffice" in detail else card.get("homeOffice")
    work_location_option = "Remote" if home_office is True else None

    date_posted, posted_ts = _parse_apple_date(
        detail.get("postDateInGMT"),
        card.get("postDateInGMT"),
        detail.get("postingDateMeta"),
        detail.get("postingDate"),
        card.get("postingDate"),
    )

    employment_type = (detail.get("employmentType") or "").strip() or None

    summary_text = html_to_text(detail.get("jobSummary") or card.get("jobSummary") or "")
    overview_text = html_to_text(detail.get("description") or "")
    responsibilities = _text_to_items(detail.get("responsibilities"))
    requirements = _dedupe_items(
        _text_to_items(detail.get("minimumQualifications")),
        _text_to_items(detail.get("keyQualifications")),
        _text_to_items(detail.get("educationAndExperience")),
    )
    preferred = _dedupe_items(
        _text_to_items(detail.get("preferredQualifications")),
        _text_to_items(detail.get("additionalRequirements")),
    )

    summary = "\n\n".join(part for part in (summary_text, overview_text) if part)
    description_parts = [
        summary_text,
        overview_text,
        html_to_text(detail.get("responsibilities") or ""),
        html_to_text(detail.get("minimumQualifications") or ""),
        html_to_text(detail.get("keyQualifications") or ""),
        html_to_text(detail.get("preferredQualifications") or ""),
        html_to_text(detail.get("educationAndExperience") or ""),
        html_to_text(detail.get("additionalRequirements") or ""),
    ]
    description = "\n\n".join(part for part in description_parts if part)

    return normalized_job(
        id=role_id,
        jr=jr,
        name=title,
        locations=locations,
        department=department,
        work_location_option=work_location_option,
        posted_ts=posted_ts,
        creation_ts=None,
        date_posted=date_posted,
        employment_type=employment_type,
        description=description,
        summary=summary,
        responsibilities=responsibilities,
        requirements=requirements,
        preferred=preferred,
        link=link,
        detail_error=detail_error,
    )


def _enrich_card(card: dict) -> dict:
    job_id = str(card.get("id") or card.get("reqId") or card.get("positionId") or "").strip()
    if not job_id:
        return _normalize_job(card, {}, "missing Apple role id")
    try:
        detail = _fetch_detail(job_id)
        return _normalize_job(card, detail)
    except Exception as exc:  # noqa: BLE001 - isolate single-job detail errors unless systemic
        return _normalize_job(card, {}, str(exc))


def fetch_apple(
    location_code: str = "postLocation-SGI",
    max_jobs: int | None = None,
    search_concurrency: int = 4,
    detail_concurrency: int = 10,
) -> list[dict]:
    """Fetch all Apple postings in Shanghai (SGI + SHNG), enriched with full detail JSON."""
    first_page = _fetch_search_page(1, location_code=location_code)
    total_records = int(first_page.get("totalRecords") or 0)
    first_batch = first_page.get("searchResults") or []
    if total_records <= 0 or not first_batch:
        raise RuntimeError(f"Apple search returned no results for {location_code} (totalRecords={total_records})")

    total_pages = (total_records + PAGE_SIZE - 1) // PAGE_SIZE
    raw_cards: list[dict] = list(first_batch)

    if total_pages > 1 and not (max_jobs and sum(1 for c in raw_cards if _in_shanghai(c.get("locations"))) >= max_jobs):
        remaining_pages = list(range(2, total_pages + 1))
        if max_jobs is not None:
            for page in remaining_pages:
                page_data = _fetch_search_page(page, location_code=location_code)
                batch = page_data.get("searchResults") or []
                if not batch:
                    break
                raw_cards.extend(batch)
                if sum(1 for c in raw_cards if _in_shanghai(c.get("locations"))) >= max_jobs:
                    break
        else:
            workers = max(1, min(search_concurrency, len(remaining_pages)))
            with ThreadPoolExecutor(max_workers=workers) as executor:
                pages_data = list(
                    executor.map(lambda p: _fetch_search_page(p, location_code=location_code), remaining_pages)
                )
            for page_offset, page_data in enumerate(pages_data, start=2):
                batch = page_data.get("searchResults") or []
                if not batch and page_offset < total_pages:
                    raise RuntimeError(
                        f"Incomplete Apple search pagination: page {page_offset}/{total_pages} returned 0 results"
                    )
                raw_cards.extend(batch)

    # Deduplicate by id while preserving search order.
    deduped_cards: list[dict] = []
    seen_ids: set[str] = set()
    for card in raw_cards:
        cid = str(card.get("id") or card.get("reqId") or card.get("positionId") or "").strip()
        if not cid or cid in seen_ids:
            continue
        seen_ids.add(cid)
        deduped_cards.append(card)

    if max_jobs is None:
        # Allow minor +/-1 page drift if postings change mid-scrape, but reject truncated fetches.
        min_expected = max(1, total_records - PAGE_SIZE)
        if len(deduped_cards) < min_expected:
            raise RuntimeError(
                f"Incomplete Apple search results: fetched {len(deduped_cards)} unique jobs, expected ~{total_records}"
            )

    matched_cards = [card for card in deduped_cards if _in_shanghai(card.get("locations"))]
    if max_jobs is None and not matched_cards:
        raise RuntimeError(f"Apple search matched 0 Shanghai jobs out of {len(deduped_cards)} records")
    if max_jobs is not None:
        matched_cards = matched_cards[:max_jobs]

    workers = max(1, min(detail_concurrency, len(matched_cards) or 1))
    try:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            jobs = list(executor.map(_enrich_card, matched_cards))
    finally:
        _reset_thread_conn()

    failed_details = sum(1 for job in jobs if job.get("detailError"))
    if len(jobs) >= 5 and failed_details == len(jobs):
        raise RuntimeError(f"All {len(jobs)} Apple jobDetails requests failed (sample: {jobs[0]['detailError']})")

    # Secondary location check on enriched detail payload in case search metadata was broad.
    jobs = [job for job in jobs if any("shanghai" in loc.lower() for loc in (job.get("locations") or []))]
    jobs.sort(key=lambda j: (j.get("postedTs") or 0, j.get("id") or ""), reverse=True)
    return jobs
