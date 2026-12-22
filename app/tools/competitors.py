"""Competitor discovery and comparison using public Google Maps data."""

import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from app.tools.google_maps import google_maps_lookup

logger = logging.getLogger(__name__)

MAX_COMPETITORS = 5
GENERIC_CATEGORIES = {"establishment", "point of interest", "store", "service"}


def _utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm(name):
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def _digits(phone):
    return re.sub(r"\D", "", phone or "")


def _city_from_match(match):
    city = match.get("city") or ""
    if isinstance(city, str) and city:
        return city.split(",")[0].strip()
    address = match.get("address") or ""
    parts = [p.strip() for p in address.split(",") if p.strip()]
    for part in reversed(parts):
        if re.search(r"\b\d{6}\b", part) and len(parts) >= 2:
            continue
        if part.lower() in ("india", "rajasthan", "maharashtra", "delhi", "karnataka"):
            continue
        if re.search(r"[A-Za-z]{3}", part):
            return part
    return ""


def _haversine_km(lat1, lon1, lat2, lon2):
    try:
        lat1, lon1, lat2, lon2 = map(float, (lat1, lon1, lat2, lon2))
    except (TypeError, ValueError):
        return None
    radius = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    return round(2 * radius * math.asin(math.sqrt(a)), 2)


def _primary_category(matches):
    counts = {}
    for match in matches or []:
        for category in match.get("categories") or []:
            if not category or category.lower() in GENERIC_CATEGORIES:
                continue
            counts[category] = counts.get(category, 0) + 1
            break
    if not counts:
        return ""
    return sorted(counts.items(), key=lambda item: (-item[1], len(item[0])))[0][0]


def research_competitors(business_name, matches=None, plan=None, max_competitors=MAX_COMPETITORS):
    """Find nearby competitors via Google Maps and compare them with the target."""

    matches = matches or []
    collected_at = _utcnow()
    target_ids = {m.get("place_id") for m in matches if m.get("place_id")}
    target_names = {_norm(m.get("name")) for m in matches if m.get("name")}
    target_phones = {_digits(m.get("phone")) for m in matches if m.get("phone")}
    target_phones.discard("")

    first = matches[0] if matches else {}
    category = _primary_category(matches)
    city = _city_from_match(first)
    neighborhood = first.get("neighborhood") or ""
    area = ", ".join(part for part in (neighborhood, city) if part)

    queries = []
    for query in ((plan or {}).get("competitor_queries") or []):
        if isinstance(query, str) and query.strip():
            queries.append(query.strip())
    generated = []
    if category and area:
        generated.append(f"{category} in {area}")
    if category and city and neighborhood:
        generated.append(f"best {category} near {neighborhood}")
    elif category and city:
        generated.append(f"{category} shops in {city}")
    for query in generated:
        if query.lower() not in [q.lower() for q in queries]:
            queries.append(query)
    if not queries:
        queries = [f"{category or 'similar businesses'} near {business_name}".strip()]

    seen_places = set(target_ids)
    competitors, queries_used, errors, raw_count = [], [], [], 0

    def _lookup(query):
        try:
            return query, google_maps_lookup(query, limit=8), None
        except Exception as error:
            return query, None, str(error)

    query_list = queries[:2]
    lookups = []
    if query_list:
        with ThreadPoolExecutor(
            max_workers=min(2, len(query_list)), thread_name_prefix="competitors"
        ) as pool:
            lookups = list(pool.map(_lookup, query_list))

    for query, response, error in lookups:
        if len(competitors) >= max_competitors:
            break
        if error is not None:
            errors.append({"query": query, "error": error})
            continue
        queries_used.append(query)
        if response.get("status") != "success":
            errors.append({"query": query, "error": response.get("error") or response.get("status")})
            continue
        for place in response.get("matches") or []:
            raw_count += 1
            place_id = place.get("place_id")
            name_norm = _norm(place.get("name"))
            if place_id and place_id in seen_places:
                continue
            if name_norm and name_norm in target_names:
                continue
            # Same brand, other branch: same phone as a target branch
            if _digits(place.get("phone")) in target_phones:
                continue
            if not place.get("name"):
                continue
            key = place_id or name_norm
            if key in seen_places:
                continue
            seen_places.add(key)
            distance = None
            if first.get("latitude") is not None and first.get("longitude") is not None:
                distance = _haversine_km(
                    first.get("latitude"), first.get("longitude"),
                    place.get("latitude"), place.get("longitude"),
                )
            highlights = place.get("highlights") or []
            competitors.append({
                "name": place.get("name"),
                "categories": (place.get("categories") or [])[:4],
                "category": place.get("category"),
                "rating": place.get("rating"),
                "review_count": place.get("review_count"),
                "address": place.get("address"),
                "neighborhood": place.get("neighborhood"),
                "phone": place.get("phone"),
                "website": place.get("website") or "",
                "has_website": bool(place.get("website")) and not _is_social(place.get("website")),
                "price_hint": place.get("price_hint") or "",
                "current_status": place.get("current_status") or "",
                "highlights": highlights[:6],
                "distance_km": distance,
                "maps_url": place.get("maps_url"),
                "place_id": place_id,
                "found_via_query": query,
                "source_url": place.get("maps_url"),
                "collected_at": collected_at,
                "verification": "verified",
            })
            if len(competitors) >= max_competitors:
                break

    competitors.sort(
        key=lambda c: (
            -(c.get("review_count") or 0),
            -(c.get("rating") or 0),
        )
    )

    target_ratings = [m.get("rating") for m in matches if isinstance(m.get("rating"), (int, float))]
    target_reviews = [m.get("review_count") for m in matches if isinstance(m.get("review_count"), (int, float))]
    target_avg_rating = round(sum(target_ratings) / len(target_ratings), 2) if target_ratings else None
    target_total_reviews = sum(int(r) for r in target_reviews) if target_reviews else 0

    comp_ratings = [c["rating"] for c in competitors if isinstance(c.get("rating"), (int, float))]
    comp_reviews = [c["review_count"] for c in competitors if isinstance(c.get("review_count"), (int, float))]
    comp_avg_rating = round(sum(comp_ratings) / len(comp_ratings), 2) if comp_ratings else None
    comp_avg_reviews = round(sum(comp_reviews) / len(comp_reviews)) if comp_reviews else None
    comp_total_reviews = sum(int(r) for r in comp_reviews) if comp_reviews else 0

    combined_ratings = ([target_avg_rating] if target_avg_rating is not None else []) + comp_ratings
    position_by_rating = None
    if target_avg_rating is not None and combined_ratings:
        better = sum(1 for r in comp_ratings if r > target_avg_rating)
        position_by_rating = better + 1
    position_by_reviews = None
    if target_reviews and comp_reviews:
        better_reviews = sum(1 for r in comp_reviews if r > target_total_reviews)
        position_by_reviews = better_reviews + 1

    insights = []
    if competitors:
        if target_avg_rating is not None and comp_avg_rating is not None:
            if target_avg_rating > comp_avg_rating:
                insights.append(
                    f"Target average rating ({target_avg_rating}) is above the nearby competitor "
                    f"average ({comp_avg_rating})."
                )
            elif target_avg_rating < comp_avg_rating:
                insights.append(
                    f"Target average rating ({target_avg_rating}) is below the nearby competitor "
                    f"average ({comp_avg_rating})."
                )
            else:
                insights.append(f"Target rating matches the nearby competitor average ({comp_avg_rating}).")
        if target_reviews and comp_avg_reviews is not None:
            if target_total_reviews >= comp_avg_reviews * max(1, len(target_ratings)):
                insights.append(
                    f"Target has {target_total_reviews} total reviews across {len(target_ratings)} "
                    f"branch(es); competitors average {comp_avg_reviews} reviews per listing."
                )
            else:
                insights.append(
                    f"Target has {target_total_reviews} total reviews across {len(target_ratings)} "
                    f"branch(es) vs {comp_avg_reviews} average per competitor listing."
                )
        if comp_ratings:
            top = max(competitors, key=lambda c: (c.get("rating") or 0, c.get("review_count") or 0))
            if top.get("rating"):
                insights.append(
                    f"Highest-rated nearby competitor: {top['name']} ({top['rating']}★, "
                    f"{top.get('review_count') or '?'} reviews)."
                )
        if comp_reviews:
            busiest = max(competitors, key=lambda c: (c.get("review_count") or 0))
            insights.append(
                f"Most-reviewed nearby competitor: {busiest['name']} "
                f"({busiest.get('review_count') or '?'} reviews)."
            )
        no_site = [c["name"] for c in competitors if not c.get("has_website")]
        if no_site:
            insights.append(
                f"{len(no_site)} nearby competitor(s) have no official website link on Google Maps "
                f"({', '.join(no_site[:3])}) — a local SEO/digital presence opportunity."
            )

    return {
        "business": business_name,
        "collected_at": collected_at,
        "search_area": area,
        "primary_category": category,
        "queries": queries_used,
        "competitors": competitors,
        "competitor_count": len(competitors),
        "raw_results_seen": raw_count,
        "comparison": {
            "target_avg_rating": target_avg_rating,
            "target_total_reviews": target_total_reviews,
            "competitor_avg_rating": comp_avg_rating,
            "competitor_avg_reviews": comp_avg_reviews,
            "competitor_total_reviews": comp_total_reviews,
            "position_by_rating": position_by_rating,
            "position_by_reviews": position_by_reviews,
            "insights": insights,
        },
        "errors": errors,
        "status": "success" if competitors else ("no_results" if not errors else "failed"),
    }


def _is_social(url):
    host = ""
    try:
        from urllib.parse import urlparse
        host = (urlparse(url or "").hostname or "").lower()
    except Exception:
        return False
    return any(host == s or host.endswith("." + s) for s in (
        "instagram.com", "facebook.com", "youtube.com", "wa.me", "whatsapp.com",
        "linkedin.com", "twitter.com", "x.com", "tiktok.com",
    ))
