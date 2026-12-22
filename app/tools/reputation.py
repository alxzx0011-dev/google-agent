"""Public reputation research: Google ratings/topics and accessible directories."""

import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from app.services.web_fetcher import fetch_html
from app.tools.web_search import classify_url, domain_of

logger = logging.getLogger(__name__)

MAX_DIRECTORIES = 4
RATING_RE = re.compile(r"\b([1-5](?:\.\d)?)\s*(?:/\s*5|out of 5|★|stars?|rating)\b", re.IGNORECASE)
REVIEW_COUNT_RE = re.compile(r"([\d,]{1,7})\s*(?:reviews|ratings|google reviews)\b", re.IGNORECASE)
PHONE_RE = re.compile(r"(?:\+?91[\s\-]?)?[6-9]\d{9}\b|\+\d{1,3}[\s.\-]?(?:\(?\d{2,5}\)?[\s.\-]?){1,4}\d{2,5}")


def _utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean(value, limit=400):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _google_entries(matches):
    entries = []
    for match in matches or []:
        entries.append({
            "branch": match.get("name"),
            "place_id": match.get("place_id"),
            "rating": match.get("rating"),
            "review_count": match.get("review_count"),
            "review_topics": match.get("review_topics") or [],
            "price_hint": match.get("price_hint"),
            "maps_url": match.get("maps_url"),
            "reviews_url": match.get("reviews_url"),
            "source_url": match.get("maps_url") or match.get("reviews_url"),
            "collected_at": _utcnow(),
            "verification": "verified",
            "note": "Rating, review count and highlighted review topics from the public Google Maps listing.",
        })
    return entries


def _fetch_directory(url, business_name):
    domain = domain_of(url)
    entry = {
        "domain": domain, "url": url, "status": "failed", "title": "",
        "snippet": "", "rating": None, "review_count": None,
        "phones": [], "address_snippet": "", "collected_at": _utcnow(),
        "verification": "reported", "error": None,
    }
    page = fetch_html(url, timeout=2.2)
    if page.get("status") != "success":
        entry["error"] = page.get("error") or "Fetch failed"
        entry["status"] = "blocked" if "403" in str(entry["error"]) else "unavailable"
        return entry
    try:
        soup = BeautifulSoup(page["html"], "lxml")
    except Exception as error:
        entry["error"] = f"Parse failed: {error}"
        return entry

    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    meta = soup.find("meta", attrs={"name": "description"}) or soup.find(
        "meta", attrs={"property": "og:description"}
    )
    meta_desc = meta.get("content", "") if meta else ""
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer"]):
        tag.decompose()
    text = _clean(soup.get_text(" ", strip=True), 6000)
    combined = f"{title} {meta_desc} {text}"

    rating_match = RATING_RE.search(combined)
    count_match = REVIEW_COUNT_RE.search(combined)
    if rating_match:
        try:
            entry["rating"] = float(rating_match.group(1))
        except ValueError:
            entry["rating"] = None
    if count_match:
        try:
            entry["review_count"] = int(count_match.group(1).replace(",", ""))
        except ValueError:
            entry["review_count"] = None

    phones = []
    for phone in PHONE_RE.findall(text[:4000]):
        digits = re.sub(r"\D", "", phone)
        if 10 <= len(digits) <= 13 and phone not in phones:
            phones.append(phone.strip())
        if len(phones) >= 3:
            break

    entry.update({
        "status": "success",
        "title": _clean(title, 200),
        "snippet": _clean(meta_desc or text, 400),
        "phones": phones,
        "address_snippet": _clean(text[:260], 260),
    })
    return entry


def research_reputation(business_name, matches=None, search_results=None,
                        website_analysis=None, progress=None):
    """Collect Google reputation data and accessible third-party directory listings."""

    collected_at = _utcnow()
    google = _google_entries(matches)
    review_topics = []
    for entry in google:
        for topic in entry.get("review_topics") or []:
            if topic not in review_topics:
                review_topics.append(topic)

    directory_urls, seen_domains = [], set()
    for item in search_results or []:
        url = item.get("url") or ""
        if classify_url(url) != "directory":
            continue
        domain = domain_of(url)
        if not domain or domain in seen_domains:
            continue
        if any(domain.endswith(bad) for bad in ("google.com", "facebook.com", "justdial.com")):
            # Justdial pages returned HTTP 403 in testing; still record its URL as a source
            if "justdial.com" not in domain:
                continue
        seen_domains.add(domain)
        directory_urls.append(url)
        if len(directory_urls) >= MAX_DIRECTORIES:
            break

    directories = []
    if directory_urls:
        pool = ThreadPoolExecutor(max_workers=min(4, len(directory_urls)))
        futures = {pool.submit(_fetch_directory, url, business_name): url for url in directory_urls}
        try:
            for future in as_completed(futures, timeout=2.2):
                try:
                    directories.append(future.result())
                except Exception as error:  # pragma: no cover
                    directories.append({
                        "domain": domain_of(futures[future]), "url": futures[future],
                        "status": "failed", "error": str(error)[:160], "title": "",
                        "snippet": "", "rating": None, "review_count": None, "phones": [],
                        "address_snippet": "", "collected_at": collected_at,
                        "verification": "reported",
                    })
        except Exception:
            pass
        # Record directories that did not finish before the deadline and let
        # their background requests finish without blocking the pipeline.
        finished_urls = {entry.get("url") for entry in directories}
        for future, url in futures.items():
            if not future.done():
                future.cancel()
            if url not in finished_urls:
                directories.append({
                    "domain": domain_of(url), "url": url,
                    "status": "unavailable", "error": "Timed out for speed",
                    "title": "", "snippet": "", "rating": None, "review_count": None,
                    "phones": [], "address_snippet": "", "collected_at": collected_at,
                    "verification": "reported",
                })
        pool.shutdown(wait=False)
    order = {url: index for index, url in enumerate(directory_urls)}
    directories.sort(key=lambda item: order.get(item["url"], 999))

    # Aggregate branch ratings (weighted by review count)
    rated = [
        e for e in google
        if isinstance(e.get("rating"), (int, float)) and isinstance(e.get("review_count"), (int, float))
    ]
    combined = {"branch_count": len(google), "total_reviews": 0, "average_rating": None}
    if rated:
        total_reviews = sum(int(e["review_count"]) for e in rated)
        weighted = sum(float(e["rating"]) * int(e["review_count"]) for e in rated)
        combined["total_reviews"] = total_reviews
        combined["average_rating"] = round(
            weighted / total_reviews if total_reviews else
            sum(float(e["rating"]) for e in rated) / len(rated), 2
        )
        combined["best_rating"] = max(float(e["rating"]) for e in rated)
        combined["lowest_rating"] = min(float(e["rating"]) for e in rated)

    notes = []
    if google:
        notes.append(
            "Google review text is rendered dynamically on Google's site; the public page "
            "HTML exposes rating, review count and highlighted topic chips only. Those were "
            "collected without browser automation on Google."
        )
    else:
        notes.append("No Google Business listing rating was available.")

    if website_analysis and isinstance(website_analysis, dict) and website_analysis.get("status") == "success":
        schema_rating = ((website_analysis.get("schema") or {}).get("aggregate_rating") or {})
        if schema_rating.get("rating_value"):
            notes.append(
                f"Official website schema.org aggregate rating: {schema_rating.get('rating_value')} "
                f"({schema_rating.get('review_count') or '?'} reviews) — treated as reported by the business."
            )

    review_samples = []  # Accessible public customer-review texts (none fabricated)
    return {
        "business": business_name,
        "collected_at": collected_at,
        "google": google,
        "review_topics": review_topics[:10],
        "directories": directories,
        "directory_count_accessible": sum(1 for d in directories if d.get("status") == "success"),
        "combined": combined,
        "review_samples": review_samples,
        "reviews_available": bool(review_samples),
        "notes": notes,
        "status": "success",
    }
