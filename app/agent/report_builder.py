"""Build evidence, gaps, completeness, recommendations and the final report."""

import json
import logging
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from app.services.groq_service import ai_available, ask_ai, ask_json
from app.tools.business_details import is_social_url
from app.tools.web_search import classify_url, domain_of

logger = logging.getLogger(__name__)

SOURCE_TYPE_LABELS = {
    "google_maps": "Google Maps listing",
    "google_reviews": "Google reviews page",
    "website": "Official website",
    "social": "Social profile",
    "directory": "Business directory",
    "other": "Public source",
}
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}
PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}
MAX_EVIDENCE = 85
MAX_SOURCES = 45


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _valid_url(url):
    if not isinstance(url, str):
        return False
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.hostname)


def _norm_url(url):
    if not isinstance(url, str):
        return ""
    return url.split("#")[0].rstrip("/").lower()


def _clean(value, limit=400):
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()[:limit]


def _fmt_price(product):
    price = product.get("price") or ""
    currency = product.get("currency") or ""
    if not price:
        return ""
    if currency and currency.lower() not in price.lower():
        return f"{currency} {price}"
    return price


def unique_matches(data):
    matches, seen = [], set()
    for group in data.get("google_maps_lookup") or []:
        if not isinstance(group, dict):
            continue
        for match in group.get("matches") or []:
            if not isinstance(match, dict):
                continue
            key = match.get("place_id") or (match.get("name"), match.get("address"))
            if key in seen:
                continue
            seen.add(key)
            matches.append(match)
    return matches


# --------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------

def collect_sources(data):
    """Build a deduplicated, ordered source registry from all research data."""

    collected_at = utcnow()
    sources, seen = [], set()

    def add(url, source_type, title="", status="collected", extra=None):
        if not _valid_url(url):
            return None
        key = _norm_url(url)
        if key in seen:
            return None
        if len(sources) >= MAX_SOURCES:
            return None
        seen.add(key)
        source = {
            "id": f"S{len(sources) + 1}",
            "url": url,
            "type": source_type,
            "type_label": SOURCE_TYPE_LABELS.get(source_type, "Public source"),
            "title": _clean(title, 160) or domain_of(url) or url,
            "domain": domain_of(url),
            "status": status,
            "collected_at": collected_at,
        }
        if extra:
            source.update(extra)
        sources.append(source)
        return source["id"]

    for match in unique_matches(data):
        name = match.get("name") or "Location"
        add(match.get("maps_url"), "google_maps", f"{name} — Google Maps", extra={"place_id": match.get("place_id")})
        if match.get("reviews_url"):
            add(match.get("reviews_url"), "google_reviews", f"{name} — Google reviews")

    website = data.get("website_analysis")
    if isinstance(website, dict) and website.get("website"):
        status = "fetched" if website.get("status") == "success" else "unreachable"
        add(website.get("final_url") or website.get("website"), "website",
            f"{website.get('business_details', {}).get('title') or domain_of(website['website'])} — Official website",
            status=status)
        if website.get("website") != website.get("final_url"):
            # Keep the originally listed URL too so provenance is clear.
            add(website.get("website"), "website", f"{domain_of(website['website'])} — listed website",
                status=status)
        for page in website.get("pages") or []:
            if page.get("status") == "success":
                add(page["url"], "website", page.get("title") or f"{page.get('kind', 'page')} page",
                    extra={"page_kind": page.get("kind")})
    else:
        for site in data.get("extract_business_details") or []:
            if isinstance(site, dict) and site.get("status") == "success":
                add(site.get("website"), "website", site.get("site_name") or site.get("business_name") or "Official website")

    for profile in (data.get("social_research") or {}).get("profiles") or []:
        add(profile.get("url"), "social", f"{profile.get('platform') or 'Social'} — {profile.get('title') or profile.get('handle') or 'profile'}",
            status=profile.get("status"))

    for listing in (data.get("reputation") or {}).get("directories") or []:
        add(listing.get("url"), "directory", listing.get("title") or listing.get("domain") or "Directory listing",
            status=listing.get("status"))

    for competitor in (data.get("competitors") or {}).get("competitors") or []:
        add(competitor.get("maps_url") or competitor.get("source_url"), "google_maps",
            f"{competitor.get('name')} — competitor on Google Maps")

    return sources


def source_lookup(sources):
    return {_norm_url(source["url"]): source for source in sources or []}


# --------------------------------------------------------------------------
# Evidence
# --------------------------------------------------------------------------

def build_evidence(data, sources, collected_at):
    evidence = []
    index = source_lookup(sources)

    def add(field, value, verification, source_url, source_type, evidence_text=""):
        value = _clean(value, 320)
        if not value:
            return
        if len(evidence) >= MAX_EVIDENCE:
            return
        if _valid_url(source_url) and _norm_url(source_url) not in index:
            # Source registry is capped; still keep the URL as provenance.
            sid = None
        else:
            sid = index.get(_norm_url(source_url), {}).get("id") if _valid_url(source_url) else None
        evidence.append({
            "id": f"E{len(evidence) + 1}",
            "field": field,
            "value": value,
            "verification": verification,
            "source_url": source_url if _valid_url(source_url) else "",
            "source_id": sid,
            "source_type": source_type,
            "evidence": _clean(evidence_text, 240),
            "collected_at": collected_at,
        })

    matches = unique_matches(data)
    for match in matches:
        name = match.get("name") or "Location"
        src = match.get("maps_url") or match.get("reviews_url") or ""
        ev = f"Public Google Maps listing for {name}"
        add("Business name (Google Maps)", name, "verified", src, "google_maps", ev)
        if match.get("categories"):
            add("Categories", ", ".join(match["categories"][:8]), "verified", src, "google_maps", ev)
        if match.get("address"):
            add("Address", match["address"], "verified", src, "google_maps", ev)
        if match.get("phone"):
            add("Phone", match["phone"], "verified", src, "google_maps", ev)
        if match.get("rating") is not None:
            add("Google rating & reviews",
                f"{match.get('rating')} / 5 ({match.get('review_count') or '?'} reviews)",
                "verified", match.get("reviews_url") or src, "google_maps", ev)
        if match.get("opening_hours"):
            add("Opening hours", " | ".join(match["opening_hours"][:7]), "verified", src, "google_maps", ev)
        if match.get("website"):
            is_social = is_social_url(match["website"])
            add("Website field on Google Maps",
                match["website"] + (" (social profile)" if is_social else ""),
                "verified", src, "google_maps", ev)
        if match.get("review_topics"):
            add("Google review topics", ", ".join(match["review_topics"][:8]), "verified",
                match.get("reviews_url") or src, "google_maps",
                "Topic chips highlighted by Google from customer reviews")

    website = data.get("website_analysis")
    if isinstance(website, dict) and website.get("website"):
        ok = website.get("status") == "success"
        web_src = website.get("final_url") or website.get("website")
        verified_site = "verified" if ok and (website.get("business_name_matched") or "Google Maps" in str(website.get("discovered_via") or "")) else "reported"
        if not ok:
            add("Official website status", f"{website.get('website')} unreachable: {website.get('error') or 'unknown error'}",
                "verified", website.get("website"), "website", "Direct fetch of the listed website failed")
        else:
            details = website.get("business_details") or {}
            if details.get("title"):
                add("Website title", details["title"], verified_site, web_src, "website", "Official website homepage")
            if details.get("description"):
                add("Business description", details["description"], verified_site, web_src, "website", "Website meta/schema description")
            contacts = website.get("contacts") or {}
            for email in (contacts.get("emails") or [])[:3]:
                add("Email", email, verified_site, web_src, "website", "Published on official website")
            for phone in (contacts.get("phones") or [])[:3]:
                add("Website phone", phone, verified_site, web_src, "website", "Published on official website")
            for address in (contacts.get("addresses") or [])[:2]:
                add("Website address", address, verified_site, web_src, "website", "Published on official website")
            for gst in (contacts.get("gstin") or [])[:2]:
                add("GSTIN", gst, verified_site, web_src, "website", "Business registration number published on the website")
            if details.get("price_range"):
                add("Price range", details["price_range"], verified_site, web_src, "website", "Website schema data")
            if details.get("founding_date"):
                add("Founded", details["founding_date"], verified_site, web_src, "website", "Website schema data")
            if website.get("page_count"):
                add("Pages analysed", f"{website.get('page_count')} public pages", verified_site, web_src, "website",
                    "Crawled homepage and internal About/Contact/Shop/Login/Register pages")
            for product in (website.get("products") or [])[:14]:
                price = _fmt_price(product)
                value = product.get("name") or "Product"
                if price:
                    value += f" — {price}"
                add("Product" + (" & price" if price else ""), value, verified_site,
                    product.get("source_url") or web_src, "website",
                    f"Extracted from public page ({product.get('extraction') or 'html'})")
            for feature in (website.get("website_features") or [])[:10]:
                add("Website feature", feature.get("feature"), verified_site,
                    feature.get("evidence_url") or web_src, "website", "Detected in public page content/links")
            auth = website.get("auth") or {}
            if auth.get("login_page"):
                add("Login page", auth["login_page"], verified_site, auth["login_page"], "website",
                    "Public login link found (inspected read-only)")
            if auth.get("login_methods"):
                add("Login methods (from public page)", ", ".join(auth["login_methods"]), verified_site,
                    auth.get("login_page") or web_src, "website", "Visible login options on public page")
            if auth.get("registration_page"):
                add("Registration page", auth["registration_page"], verified_site, auth["registration_page"], "website",
                    "Public registration link found (inspected read-only)")
            if auth.get("registration_methods"):
                add("Registration methods (from public page)", ", ".join(auth["registration_methods"]),
                    verified_site, auth.get("registration_page") or web_src, "website",
                    "Visible sign-up options on public page")

    social_data = data.get("social_research") or {}
    for profile in (social_data.get("profiles") or [])[:8]:
        add("Social profile", f"{profile.get('platform')}: {profile.get('url')}",
            "verified" if profile.get("sources") else "reported", profile.get("url"), "social",
            f"Source: {profile.get('source') or 'public source'}; status: {profile.get('status')}")
        metrics = profile.get("metrics") or {}
        if metrics:
            add("Social metrics (public metadata)",
                f"{profile.get('platform')} {profile.get('handle')}: " +
                ", ".join(f"{v} {k}" for k, v in metrics.items()),
                "reported", profile.get("url"), "social",
                f"From {profile.get('metrics_source') or 'public page metadata'}")

    for listing in (data.get("reputation") or {}).get("directories") or []:
        if listing.get("status") == "success":
            snippet = listing.get("snippet") or listing.get("title") or "Accessible directory listing"
            add(f"Directory listing ({listing.get('domain')})", snippet, "reported",
                listing.get("url"), "directory", "Third-party public directory page")
            if listing.get("rating") is not None:
                add(f"Directory rating ({listing.get('domain')})",
                    f"{listing.get('rating')} / 5" + (f" ({listing.get('review_count')} reviews)" if listing.get("review_count") else ""),
                    "reported", listing.get("url"), "directory", "Third-party public directory page")

    for competitor in (data.get("competitors") or {}).get("competitors") or []:
        details = []
        if competitor.get("rating") is not None:
            details.append(f"{competitor.get('rating')}★ ({competitor.get('review_count') or '?'} reviews)")
        if competitor.get("distance_km") is not None:
            details.append(f"{competitor['distance_km']} km away")
        add("Nearby competitor", f"{competitor.get('name')}" + (f" — {', '.join(details)}" if details else ""),
            "verified", competitor.get("maps_url") or competitor.get("source_url"), "google_maps",
            "Public Google Maps listing found via competitor search")

    sentiment = data.get("sentiment") or {}
    if sentiment.get("method") != "insufficient_data" and sentiment.get("summary"):
        add("Customer sentiment (AI/derived)", sentiment["summary"], "estimate", "", "analysis",
            f"Method: {sentiment.get('method')}")

    return evidence


# --------------------------------------------------------------------------
# Conflicts & duplicates
# --------------------------------------------------------------------------

def _digits(text):
    return re.sub(r"\D", "", text or "")


def detect_conflicts(data, collected_at):
    conflicts = []
    matches = unique_matches(data)
    website = data.get("website_analysis") if isinstance(data.get("website_analysis"), dict) else None

    def add(conflict_type, field, description, values, severity="medium", note=""):
        conflicts.append({
            "id": f"C{len(conflicts) + 1}",
            "type": conflict_type, "field": field, "description": description,
            "values": values, "severity": severity, "note": note,
            "detected_at": collected_at,
        })

    # 1) Multi-branch naming / phone / category variation
    if len(matches) > 1:
        names = [m.get("name") for m in matches if m.get("name")]
        norm_names = {re.sub(r"[^a-z0-9]+", " ", n.lower()).strip() for n in names}
        base_first = re.sub(r"[^a-z0-9]+", " ", (names[0] if names else "").lower()).strip()
        if len(norm_names) > 1 and not all(
            n.startswith(base_first.split(" (")[0]) or base_first.startswith(n.split(" (")[0]) for n in norm_names
        ):
            add("naming_inconsistency", "Business name",
                "Branches use noticeably different names on Google Maps; confirm whether they are the same legal business.",
                [{"value": m.get("name"), "source_url": m.get("maps_url"), "source_type": "google_maps"} for m in matches],
                "medium")
        else:
            # Same brand, slightly different display names/accent
            add("branch_naming_variation", "Business name",
                f"The {len(matches)} listings use similar but not identical names (e.g. one may include a rename note); "
                "this looks like one business with multiple branches.",
                [{"value": m.get("name"), "source_url": m.get("maps_url"), "source_type": "google_maps"} for m in matches],
                "low", "Not necessarily an error; displayed for transparency.")
        phones = [(m.get("name"), _digits(m.get("phone")), m.get("phone"), m.get("maps_url")) for m in matches if m.get("phone")]
        distinct_phones = {p[1] for p in phones}
        if len(distinct_phones) > 1:
            add("branch_phone_differences", "Phone",
                "Each branch lists a different phone number. That is normal for separate branches, but use the correct branch number.",
                [{"value": p[2], "source_url": p[3], "source_type": "google_maps"} for p in phones],
                "low")
        categories = {tuple(sorted((m.get("categories") or [])[:5])) for m in matches}
        if len(categories) > 1:
            add("category_inconsistency", "Categories",
                "Branches are categorised differently on Google Maps; primary categories should be aligned for consistency.",
                [{"value": f"{m.get('name')}: {', '.join((m.get('categories') or [])[:5])}", "source_url": m.get("maps_url"),
                  "source_type": "google_maps"} for m in matches],
                "low")

    # 2) Website listed on Maps is social, while official website exists
    social_map_sites = [m.get("website") for m in matches if m.get("website") and is_social_url(m.get("website"))]
    if social_map_sites and website and website.get("status") == "success":
        add("website_field_mismatch", "Website",
            "Google Maps website field points to a social profile, while a separate official website was discovered via search.",
            [
                {"value": f"Google Maps website field: {social_map_sites[0]}", "source_url": matches[0].get("maps_url"), "source_type": "google_maps"},
                {"value": f"Discovered website: {website.get('website')}", "source_url": website.get("final_url") or website.get("website"), "source_type": "website"},
            ], "medium", "Update the Google Business Profile website field to the official domain.")

    # 3) Official website phone vs Maps phones
    if website and website.get("status") == "success":
        web_phones = [p for p in (website.get("contacts") or {}).get("phones") or [] if _digits(p)]
        map_phones = [p for p in [_digits(m.get("phone")) for m in matches] if p]
        if web_phones and map_phones:
            unmatched = []
            for phone in web_phones:
                digits = _digits(phone)
                if not any(digits.endswith(mp[-10:]) or mp.endswith(digits[-10:]) for mp in map_phones):
                    unmatched.append(phone)
            if unmatched:
                add("website_phone_mismatch", "Phone",
                    "Phone number(s) published on the official website do not match the Google Maps listing(s).",
                    [
                        {"value": f"Website: {', '.join(unmatched)}", "source_url": website.get("final_url") or website.get("website"), "source_type": "website"},
                        *[{"value": f"Google Maps ({m.get('name')}): {m.get('phone')}", "source_url": m.get("maps_url"), "source_type": "google_maps"}
                          for m in matches if m.get("phone")],
                    ], "medium", "Verify which number is current before contacting or publishing.")

        # Website address vs Maps address (token overlap)
        schema_address = (website.get("business_details") or {}).get("address") or ""
        if not schema_address and (website.get("contacts") or {}).get("addresses"):
            schema_address = website["contacts"]["addresses"][0]
        if schema_address and matches:
            web_tokens = set(re.findall(r"[a-z0-9]{3,}", schema_address.lower()))
            map_tokens = set()
            for match in matches:
                map_tokens |= set(re.findall(r"[a-z0-9]{3,}", (match.get("address") or "").lower()))
            if web_tokens and map_tokens:
                overlap = len(web_tokens & map_tokens) / max(1, min(len(web_tokens), len(map_tokens)))
                if overlap < 0.34:
                    add("website_address_mismatch", "Address",
                        "The address published on the official website differs from the Google Maps address(es).",
                        [
                            {"value": f"Website: {schema_address}", "source_url": website.get("final_url") or website.get("website"), "source_type": "website"},
                            *[{"value": f"Google Maps ({m.get('name')}): {m.get('address')}", "source_url": m.get("maps_url"), "source_type": "google_maps"}
                              for m in matches if m.get("address")],
                        ], "medium", "Could be a registered office vs retail store; confirm.")

        # Website schema aggregate rating vs Maps rating
        schema_rating = ((website.get("schema") or {}).get("aggregate_rating") or {})
        try:
            web_rating = float(schema_rating.get("rating_value")) if schema_rating.get("rating_value") else None
        except (TypeError, ValueError):
            web_rating = None
        if web_rating is not None:
            for match in matches:
                map_rating = match.get("rating")
                if isinstance(map_rating, (int, float)) and abs(web_rating - map_rating) >= 0.5:
                    add("rating_mismatch", "Rating",
                        "The rating shown on the official website differs from the Google Maps rating.",
                        [
                            {"value": f"Website: {web_rating} ({schema_rating.get('review_count') or '?'} reviews)",
                             "source_url": website.get("final_url") or website.get("website"), "source_type": "website"},
                            {"value": f"Google Maps ({match.get('name')}): {map_rating} ({match.get('review_count') or '?'} reviews)",
                             "source_url": match.get("reviews_url") or match.get("maps_url"), "source_type": "google_maps"},
                        ], "medium")

    # 4) Directory phone/rating vs Maps
    reputation = data.get("reputation") or {}
    for listing in reputation.get("directories") or []:
        if listing.get("status") != "success":
            continue
        domain = listing.get("domain")
        if listing.get("rating") is not None and matches:
            map_ratings = [m.get("rating") for m in matches if isinstance(m.get("rating"), (int, float))]
            if map_ratings and all(abs(float(listing["rating"]) - r) >= 0.6 for r in map_ratings):
                add("directory_rating_mismatch", "Rating",
                    f"{domain} shows {listing['rating']}/5 while Google Maps shows {', '.join(str(r) for r in map_ratings)}.",
                    [
                        {"value": f"{domain}: {listing['rating']}/5", "source_url": listing.get("url"), "source_type": "directory"},
                        *[{"value": f"Google Maps ({m.get('name')}): {m.get('rating')}/5", "source_url": m.get("maps_url"), "source_type": "google_maps"}
                          for m in matches if m.get("rating") is not None],
                    ], "low", "Third-party directories can lag behind Google data; prefer the primary source.")
        d_phones = [_digits(p) for p in listing.get("phones") or [] if _digits(p)]
        map_phones = [_digits(m.get("phone")) for m in matches if _digits(m.get("phone"))]
        if d_phones and map_phones:
            unmatched = [p for p in d_phones if not any(p.endswith(mp[-10:]) or mp.endswith(p[-10:]) for mp in map_phones)]
            if unmatched:
                add("directory_phone_mismatch", "Phone",
                    f"{domain} lists a phone number that does not match the Google Maps listing(s).",
                    [
                        {"value": f"{domain}: {', '.join(unmatched)}", "source_url": listing.get("url"), "source_type": "directory"},
                        *[{"value": f"Google Maps ({m.get('name')}): {m.get('phone')}", "source_url": m.get("maps_url"), "source_type": "google_maps"}
                          for m in matches if m.get("phone")],
                    ], "low", "May be an outdated number on the directory.")

    return conflicts


def detect_duplicates(data, collected_at):
    duplicates = []

    def add(dup_type, value, detail, sources):
        duplicates.append({
            "id": f"D{len(duplicates) + 1}",
            "type": dup_type,
            "value": _clean(value, 220),
            "detail": _clean(detail, 300),
            "sources": [s for s in (sources or []) if _valid_url(s)],
            "detected_at": collected_at,
        })

    # Social profiles linked from multiple sources
    for profile in (data.get("social_research") or {}).get("profiles") or []:
        sources = profile.get("sources") or []
        if len(sources) > 1:
            add("social_profile_repeat", profile.get("url"),
                f"Same {profile.get('platform')} profile was found via {len(sources)} sources: " + "; ".join(sources[:3]),
                [profile.get("url")])

    # Branches sharing very similar names
    matches = unique_matches(data)
    if len(matches) > 1:
        for i, first in enumerate(matches):
            for second in matches[i + 1:]:
                n1 = re.sub(r"\s*\(.*?\)", "", (first.get("name") or "").lower()).strip()
                n2 = re.sub(r"\s*\(.*?\)", "", (second.get("name") or "").lower()).strip()
                if n1 and n2 and (n1 == n2 or n1 in n2 or n2 in n1):
                    add("possible_duplicate_branch",
                        f"{first.get('name')} / {second.get('name')}",
                        "Two Google Maps listings share a near-identical name but different place IDs/addresses; "
                        "treated as separate branches, verify they are not duplicate listings.",
                        [first.get("maps_url"), second.get("maps_url")])

    # Products appearing with different prices
    website = data.get("website_analysis") if isinstance(data.get("website_analysis"), dict) else None
    if website and website.get("products"):
        seen_products = {}
        for product in website["products"]:
            name = _clean(product.get("name"), 120).lower()
            price = _fmt_price(product)
            if not name:
                continue
            seen_products.setdefault(name, []).append((price, product.get("source_url"), product.get("extraction")))
        for name, entries in seen_products.items():
            prices = {e[0] for e in entries if e[0]}
            if len(prices) > 1:
                add("product_price_variation", name,
                    "Same product name appears with different prices: " +
                    ", ".join(sorted(prices)) + " (may be variants/sizes).",
                    [e[1] for e in entries])
            elif len(entries) > 1:
                add("product_repeat", name,
                    "Product appeared more than once across crawled pages; counted once.",
                    [e[1] for e in entries])

    # Directory domains seen with multiple URLs (only if not deduped in reputation)
    domains = {}
    for listing in (data.get("reputation") or {}).get("directories") or []:
        domain = listing.get("domain")
        if domain and listing.get("url"):
            domains.setdefault(domain, []).append(listing["url"])
    for domain, urls in domains.items():
        if len(urls) > 1:
            add("directory_repeat", domain,
                f"{len(urls)} {domain} pages were fetched for this business and merged into one listing view.",
                urls)

    return duplicates


# --------------------------------------------------------------------------
# Gaps & completeness
# --------------------------------------------------------------------------

def detect_gaps(business, data, plan=None):
    gaps = []
    matches = unique_matches(data)
    website = data.get("website_analysis") if isinstance(data.get("website_analysis"), dict) else None
    social = data.get("social_research") or {}
    reputation = data.get("reputation") or {}
    competitors = data.get("competitors") or {}
    sentiment = data.get("sentiment") or {}
    followups = data.get("follow_up_searches") or []
    searched_queries = set()
    for item in followups:
        if item.get("query"):
            searched_queries.add(item["query"].lower())
    for item in plan.get("web_queries", []) if plan else []:
        searched_queries.add(item.lower())

    name_hint = (plan or {}).get("business_name_hint") or business
    location_hint = (plan or {}).get("location_hint") or ""

    def add(field, category, description, severity="medium", suggested_query=""):
        gaps.append({
            "id": f"G{len(gaps) + 1}",
            "field": field,
            "category": category,
            "description": description,
            "severity": severity,
            "suggested_query": suggested_query[:140],
            "auto_searched": bool(suggested_query and suggested_query.lower() in searched_queries),
            "follow_up_done": bool(suggested_query and suggested_query.lower() in searched_queries),
        })

    if not matches:
        add("google_business_listing", "Discovery",
            "No Google Maps / Google Business listing matched the query. The business name or city may be incomplete.",
            "high", f"{business} {location_hint}".strip())

    website_ok = bool(website and website.get("status") == "success")
    if not website_ok:
        if website and website.get("error"):
            add("website_unreachable", "Website",
                f"Listed website {website.get('website')} could not be reached ({website.get('error')}). "
                "It may be expired, misconfigured or blocking automated access.",
                "high", f"{name_hint} official website")
        elif matches:
            social_sites = [m.get("website") for m in matches if m.get("website") and is_social_url(m.get("website"))]
            if social_sites:
                add("no_official_website", "Website",
                    f"No official website found — Google Maps website field points to a social profile ({domain_of(social_sites[0])}). "
                    "Customers cannot find structured product, pricing or contact information on a real domain.",
                    "high", f"{name_hint} official website")
            else:
                add("no_official_website", "Website",
                    "No official website was found on Google Maps or through web search.",
                    "high", f"{name_hint} official website")
        else:
            add("no_official_website", "Website",
                "No official website could be verified.", "medium", f"{name_hint} official website")

    if website_ok:
        contacts = website.get("contacts") or {}
        if not contacts.get("emails"):
            add("missing_email", "Contact", "No public email address was found on the website or Google listing.",
                "medium", f"{name_hint} contact email")
        if not contacts.get("phones") and not any(m.get("phone") for m in matches):
            add("missing_phone", "Contact", "No public phone number was found.", "medium", f"{name_hint} phone number")
        if not website.get("products"):
            add("no_products_prices", "Offer",
                "No structured product catalog or prices were found on the public website pages.",
                "medium", f"{name_hint} products price list")
        elif not website.get("price_count"):
            add("no_prices", "Offer",
                "Products were detected but no prices were published on the crawled public pages.",
                "medium", f"{name_hint} price list")
        page_kinds = {p.get("kind") for p in website.get("pages") or [] if p.get("status") == "success"}
        if "about" not in page_kinds:
            add("missing_about_page", "Website", "No About page was found or crawled on the official website.",
                "low", f"{name_hint} about us")
        if "contact" not in page_kinds:
            add("missing_contact_page", "Website", "No Contact page was found or crawled on the official website.",
                "low", f"{name_hint} contact us")
    else:
        if not any(m.get("phone") for m in matches):
            add("missing_phone", "Contact", "No public phone number was found for any branch.", "medium", f"{name_hint} phone number")
        if matches and not any(m.get("phone") for m in matches):
            add("missing_contact_details", "Contact", "Contact details are sparse in public sources.", "medium", f"{name_hint} contact")

    if matches:
        no_email_anywhere = not any(
            "@" in (m.get("email") or "") for m in matches
        ) and not ((website or {}).get("contacts") or {}).get("emails")
        if no_email_anywhere and not any(g["field"] == "missing_email" for g in gaps):
            add("missing_email", "Contact", "No public email address was found in the collected sources.",
                "medium", f"{name_hint} email address")
        branches_missing_phone = [m.get("name") for m in matches if not m.get("phone")]
        if branches_missing_phone:
            add("branch_phone_missing", "Contact",
                f"No phone listed for branch(es): {', '.join(str(b) for b in branches_missing_phone[:3])}.",
                "medium", "")
        branches_missing_hours = [m.get("name") for m in matches if not m.get("opening_hours")]
        if branches_missing_hours:
            add("opening_hours_missing", "Operations",
                f"Opening hours missing on Google Maps for: {', '.join(str(b) for b in branches_missing_hours[:3])}.",
                "low", "")
        branches_no_rating = [m.get("name") for m in matches if m.get("rating") is None]
        if branches_no_rating:
            add("rating_missing", "Reputation",
                f"No Google rating yet for: {', '.join(str(b) for b in branches_no_rating[:3])}.",
                "low", "")
        if not any(m.get("price_hint") for m in matches) and not (website_ok and (website.get("business_details") or {}).get("price_range")):
            add("price_range_missing", "Offer", "No price range indicator was found on Google Maps or the website.",
                "low", "")

    profiles = social.get("profiles") or []
    if not profiles:
        add("no_social_profiles", "Social", "No public social media profiles were found for the business.",
            "medium", f"{name_hint} instagram facebook youtube")
    else:
        walled = [p for p in profiles if p.get("status") == "login_wall"]
        no_metrics = [p for p in profiles if not p.get("metrics") and p.get("platform") != "YouTube"]
        if walled and len(walled) == len(profiles):
            add("social_content_login_walled", "Social",
                f"All {len(profiles)} social profile(s) are behind login/consent walls, so posts, follower counts "
                "and engagement could not be collected (no login bypass was attempted).",
                "low", "")
        if no_metrics and profiles:
            add("social_metrics_unavailable", "Social",
                "Follower/post metrics were not publicly exposed for at least one social profile.",
                "low", "")

    reviews = reputation.get("combined") or {}
    if matches and reviews.get("total_reviews"):
        if not reputation.get("reviews_available"):
            add("review_text_unavailable", "Reputation",
                "Individual customer review text is not available from the public HTML of Google Maps or accessible "
                "directories; only aggregate ratings, counts and review topic chips were collected.",
                "medium", f"{name_hint} customer reviews")
    accessible_dirs = [d for d in reputation.get("directories") or [] if d.get("status") == "success"]
    blocked_dirs = [d for d in reputation.get("directories") or [] if d.get("status") == "blocked"]
    if blocked_dirs and not accessible_dirs:
        add("directories_blocked", "Reputation",
            "Third-party directories blocked automated access (HTTP 403/robots restrictions); their data was not scraped.",
            "low", "")

    if matches and not (competitors.get("competitors") or []):
        add("competitors_not_found", "Competitors",
            "No nearby competitors could be identified from public Google Maps results.",
            "medium", competitors.get("primary_category") and f"{competitors.get('primary_category')} in {competitors.get('search_area') or (location_hint or '')}".strip())
    elif not matches:
        add("competitors_not_found", "Competitors", "Competitor analysis could not run without a confirmed business category/location.",
            "medium", f"{name_hint} competitors")

    has_gst = bool(((website or {}).get("contacts") or {}).get("gstin")) or any(
        re.search(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]\b", (d.get("snippet") or "").upper())
        for d in reputation.get("directories") or [] if d.get("status") == "success"
    )
    if not has_gst:
        add("legal_entity_unverified", "Legal",
            "Legal entity details (registered company name, GSTIN, incorporation date) were not verified from collected public sources.",
            "low", f"{name_hint} GST number legal name")

    if sentiment.get("method") in ("google_rating_and_topics", "insufficient_data") and matches:
        add("sentiment_from_ratings_only", "Reputation",
            "Sentiment analysis is based on aggregate ratings and Google review topics rather than full review text; "
            "treat percentages/themes as directional only.",
            "low", "")

    gaps.sort(key=lambda gap: SEVERITY_ORDER.get(gap["severity"], 3))
    return gaps[:14]


def check_completeness(data, gaps, plan=None):
    matches = unique_matches(data)
    website = data.get("website_analysis") if isinstance(data.get("website_analysis"), dict) else None
    website_ok = bool(website and website.get("status") == "success")
    contacts = (website or {}).get("contacts") or {} if website_ok else {}
    social = data.get("social_research") or {}
    profiles = social.get("profiles") or []
    reputation = data.get("reputation") or {}
    competitors = data.get("competitors") or {}
    sentiment = data.get("sentiment") or {}
    gaps = gaps or []
    checks = []

    def add(key, label, weight, earned, detail):
        earned = max(0, min(weight, round(earned)))
        checks.append({
            "key": key, "label": label, "weight": weight, "earned": earned,
            "passed": earned >= weight, "detail": detail,
        })

    # 1. Identity (15)
    identity = 0
    if matches:
        identity += 9
        if any(m.get("address") for m in matches):
            identity += 3
        if any(m.get("categories") for m in matches):
            identity += 3
    add("business_identity", "Google Business identity & location", 15, identity,
        "Listing, address and categories found" if identity >= 15 else
        "Google Maps listing found with partial identity data" if identity else "No Google Maps match")

    # 2. Contact information (10)
    contact = 0
    has_phone = any(m.get("phone") for m in matches) or bool(contacts.get("phones"))
    has_email = bool(contacts.get("emails"))
    has_address = any(m.get("address") for m in matches) or bool(contacts.get("addresses"))
    if has_phone:
        contact += 5
    if has_email:
        contact += 3
    if has_address:
        contact += 2
    add("contact_information", "Phone, email & address", 10, contact,
        f"Phone: {'yes' if has_phone else 'no'}, Email: {'yes' if has_email else 'no'}, Address: {'yes' if has_address else 'no'}")

    # 3. Official website (15)
    site_score = 0
    detail = "No official website analysed"
    if website_ok:
        site_score = 11
        kinds = {p.get("kind") for p in website.get("pages") or [] if p.get("status") == "success"}
        if "about" in kinds:
            site_score += 2
        if "contact" in kinds:
            site_score += 2
        detail = f"{website.get('page_count', 0)} page(s) crawled; About: {'yes' if 'about' in kinds else 'no'}, Contact: {'yes' if 'contact' in kinds else 'no'}"
    elif website:
        detail = f"Website listed but unreachable ({website.get('error')})"
    add("official_website", "Official website analysed", 15, site_score, detail)

    # 4. Products & pricing (12)
    products = (website or {}).get("products") or []
    price_count = (website or {}).get("price_count") or 0
    if price_count >= 3:
        prod_score = 12
    elif price_count >= 1:
        prod_score = 10
    elif products:
        prod_score = 6
    else:
        prod_score = 0
    add("products_pricing", "Products & pricing", 12, prod_score,
        f"{len(products)} product(s), {price_count} with price" if website_ok else "No website catalog available")

    # 5. Digital presence (8)
    dig_score = 0
    if profiles:
        dig_score += 5
        if any(p.get("accessible") for p in profiles):
            dig_score += 3
    add("digital_presence", "Social / digital presence", 8, dig_score,
        f"{len(profiles)} profile(s), {sum(1 for p in profiles if p.get('accessible'))} publicly accessible")

    # 6. Reputation (10)
    rep_score = 0
    combined = reputation.get("combined") or {}
    if matches and combined.get("total_reviews"):
        rep_score += 6
    if reputation.get("reviews_available") or reputation.get("directory_count_accessible"):
        rep_score += 4
    add("reputation", "Ratings, reviews & directories", 10, rep_score,
        f"{combined.get('total_reviews', 0)} ratings; {reputation.get('directory_count_accessible', 0)} accessible directory page(s)"
        + ("; review text available" if reputation.get("reviews_available") else "; review text not public"))

    # 7. Sentiment (8)
    sent_method = sentiment.get("method") or "insufficient_data"
    sent_score = 0
    if sent_method != "insufficient_data":
        sent_score = 5
        if sentiment.get("overall", {}).get("sample_size"):
            sent_score += 3
    add("sentiment", "Customer sentiment analysis", 8, sent_score,
        f"Method: {sent_method}")

    # 8. Competitors (10)
    comp_count = len(competitors.get("competitors") or [])
    comp_score = 10 if comp_count >= 3 else 7 if comp_count == 2 else 4 if comp_count == 1 else 0
    add("competitors", "Competitor landscape", 10, comp_score,
        f"{comp_count} nearby competitor(s) analysed" if comp_count else "No competitors identified")

    # 9. Verification / gaps (12)
    high = sum(1 for g in gaps if g.get("severity") == "high")
    medium = sum(1 for g in gaps if g.get("severity") == "medium")
    gap_score = 12 if high == 0 else 5 if high == 1 else 0
    if high == 0 and medium >= 3:
        gap_score = 9
    add("gap_closure", "Research gaps & verification", 12, gap_score,
        f"{high} high, {medium} medium, {sum(1 for g in gaps if g.get('severity') == 'low')} low severity gap(s)")

    score = sum(c["earned"] for c in checks)
    missing = [c["label"] for c in checks if c["earned"] < c["weight"]]
    return {
        "score": int(score),
        "max_score": 100,
        "grade": "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 55 else "D" if score >= 40 else "E",
        "report_ready": bool(matches or score >= 45),
        "checks": checks,
        "missing": missing,
        "high_severity_gaps": high,
        "checked_at": utcnow(),
        "summary": f"{int(score)}/100 completeness ({len(missing)} partially covered area(s), {high} high-severity gap(s))",
    }


# --------------------------------------------------------------------------
# Recommendations
# --------------------------------------------------------------------------

def build_recommendations(data, gaps, ai_recommendations=None):
    recs = []
    matches = unique_matches(data)
    website = data.get("website_analysis") if isinstance(data.get("website_analysis"), dict) else None
    website_ok = bool(website and website.get("status") == "success")
    social = data.get("social_research") or {}
    competitors = data.get("competitors") or {}
    comparison = competitors.get("comparison") or {}
    gap_fields = {gap["field"] for gap in gaps or []}
    business_name = data.get("original_request") or "the business"
    plan = data.get("plan") or {}
    name_hint = plan.get("business_name_hint") or business_name

    def add(priority, area, action, rationale):
        recs.append({
            "priority": priority, "area": area, "action": action,
            "rationale": rationale, "source": "rule", "verification": "estimate",
        })

    if "website_unreachable" in gap_fields:
        add("high", "Website",
            f"Restore or replace the unreachable website domain; publish a working homepage with address, phone, hours and catalog.",
            "The website listed in public sources could not be loaded, which breaks customer trust and search visibility.")
    if "no_official_website" in gap_fields:
        add("high", "Website",
            f"Create a real official website for {_clean(name_hint, 60)} with branches, contact details, product categories and prices, and add it to every Google Business Profile.",
            "The business currently relies on social profiles/third-party listings; a real domain improves discoverability, trust and conversion.")
    if website_ok and ("no_products_prices" in gap_fields or "no_prices" in gap_fields):
        add("high", "Website",
            "Publish a structured product catalog with clear prices (and use schema.org Product markup).",
            "No product/price data could be extracted, which weakens search snippets and comparison against competitors.")
    if "missing_email" in gap_fields:
        add("medium", "Contact",
            "Publish a role-based business email (e.g. info@ or sales@) on the website and Google Business Profile.",
            "No public email address was found, so formal enquiries and B2B outreach lack a direct channel.")
    if matches and len(matches) > 1:
        add("medium", "Local SEO",
            "Standardise the business name, primary category, phone and hours across all branch listings on Google Maps.",
            f"{len(matches)} branches show inconsistent names/categories or phone numbers, which can confuse customers and search engines.")
    if not matches:
        add("high", "Local SEO",
            "Create/claim a Google Business Profile with the exact business name and city, plus categories, hours and photos.",
            "No Google Maps listing was matched, so the business is effectively invisible in local search.")
    if "opening_hours_missing" in gap_fields:
        add("medium", "Operations", "Publish opening hours for every branch.",
            "Some branches have no hours listed, which increases the chance of missed visits and calls.")

    # Competitor-based recommendations
    target_rating = comparison.get("target_avg_rating")
    comp_rating = comparison.get("competitor_avg_rating")
    if target_rating is not None and comp_rating is not None:
        if target_rating >= comp_rating:
            add("medium", "Marketing",
                f"Use the {target_rating}★ rating vs nearby competitor average ({comp_rating}★) in local advertising and social proof.",
                "A rating advantage is a credible differentiator for local customers.")
        else:
            add("high", "Reputation",
                "Prioritise service recovery and review response to close the rating gap with nearby competitors.",
                f"Target rating {target_rating}★ trails the nearby competitor average of {comp_rating}★.")
    target_reviews = comparison.get("target_total_reviews") or 0
    comp_avg_reviews = comparison.get("competitor_avg_reviews")
    if comp_avg_reviews and target_reviews < comp_avg_reviews * max(1, len(matches) or 1):
        add("medium", "Reputation",
            "Launch a systematic review-request flow (QR at counter, WhatsApp follow-up after purchase).",
            f"{target_reviews} total ratings across branches vs {comp_avg_reviews} average per nearby competitor listing.")
    if competitors.get("competitors"):
        no_site = [c["name"] for c in competitors["competitors"] if not c.get("has_website")]
        if no_site:
            add("low", "Local SEO",
                "Strengthen local SEO and online ordering/contact options to stand out from competitors without websites.",
                f"{len(no_site)} nearby competitor(s) have no official website listed on Google Maps.")

    # Social
    if "no_social_profiles" in gap_fields:
        add("medium", "Social", "Set up and link official Instagram and Facebook profiles from the website and Google Maps.",
            "No social profiles were found, reducing trust and content discovery.")
    elif "social_content_login_walled" in gap_fields or "social_metrics_unavailable" in gap_fields:
        add("low", "Social",
            "Add public business details (address, hours, catalog highlights, contact link) to social bios and post a pinned announcement.",
            "Public page content is behind login/consent walls, so search engines and public visitors see very little information.")
    if "review_text_unavailable" in gap_fields:
        add("low", "Data",
            "Export or share consented review feedback for deeper aspect-level sentiment analysis.",
            "Individual review text was not publicly accessible; sentiment is based on ratings and topic chips.")
    if "legal_entity_unverified" in gap_fields:
        add("low", "Trust",
            "Publish legal name, GSTIN and registered address in the website footer and Google profile.",
            "Legal entity details were not verified from collected sources; publishing them builds B2B credibility.")

    # Add AI recommendations
    for text in ai_recommendations or []:
        text = _clean(text, 260)
        if not text:
            continue
        if any(text.lower()[:40] == r["action"].lower()[:40] for r in recs):
            continue
        recs.append({
            "priority": "medium", "area": "AI insight", "action": text,
            "rationale": "Suggested by AI gap review using the collected evidence.",
            "source": "ai", "verification": "estimate",
        })

    recs.sort(key=lambda r: PRIORITY_ORDER.get(r["priority"], 3))
    return recs[:9]


# --------------------------------------------------------------------------
# AI gap review
# --------------------------------------------------------------------------

def _compact_state(data, gaps):
    matches = unique_matches(data)
    website = data.get("website_analysis") if isinstance(data.get("website_analysis"), dict) else None
    website_ok = bool(website and website.get("status") == "success")
    return {
        "query": data.get("original_request"),
        "google_maps_matches": [
            {
                "name": m.get("name"), "address": m.get("address"), "phone": m.get("phone"),
                "website": m.get("website"), "rating": m.get("rating"),
                "review_count": m.get("review_count"),
                "categories": (m.get("categories") or [])[:4],
            }
            for m in matches[:3]
        ],
        "website": {
            "url": (website or {}).get("website"),
            "status": (website or {}).get("status"),
            "error": (website or {}).get("error"),
            "pages": (website or {}).get("page_count") if website_ok else 0,
            "emails": (((website or {}).get("contacts") or {}).get("emails") or [])[:3] if website_ok else [],
            "products_found": len((website or {}).get("products") or []) if website_ok else 0,
            "price_count": (website or {}).get("price_count", 0) if website_ok else 0,
            "features": [f.get("feature") for f in ((website or {}).get("website_features") or [])][:8] if website_ok else [],
        } if website else {"status": "not_found"},
        "social_profiles": [
            {"platform": p.get("platform"), "url": p.get("url"), "status": p.get("status")}
            for p in ((data.get("social_research") or {}).get("profiles") or [])[:6]
        ],
        "reputation": {
            "combined": (data.get("reputation") or {}).get("combined"),
            "review_topics": ((data.get("reputation") or {}).get("review_topics") or [])[:8],
            "directories_accessible": (data.get("reputation") or {}).get("directory_count_accessible", 0),
        },
        "competitors_found": len((data.get("competitors") or {}).get("competitors") or []),
        "competitor_insights": ((data.get("competitors") or {}).get("comparison") or {}).get("insights", [])[:5],
        "sentiment": {
            "method": (data.get("sentiment") or {}).get("method"),
            "overall": (data.get("sentiment") or {}).get("overall"),
            "summary": _clean((data.get("sentiment") or {}).get("summary"), 260),
        },
        "existing_gaps": [
            {"field": g.get("field"), "severity": g.get("severity"), "description": g.get("description")}
            for g in (gaps or [])[:12]
        ],
    }


def ai_gap_review(business, data, gaps):
    """Ask Groq to identify extra gaps + recommendations before the report."""

    empty = {"ai_used": False, "additional_gaps": [], "recommendations": [],
             "completeness_notes": [], "error": None}
    if not ai_available():
        empty["error"] = "AI unavailable"
        return empty

    state = _compact_state(data, gaps)
    prompt = (
        "You are the quality-control step of a business intelligence agent. Review the "
        "research state and existing gaps. Identify ONLY genuinely missing information "
        "that could realistically be found with one more public web search, plus "
        "actionable recommendations. Do not repeat existing gaps. Never invent facts.\n\n"
        "Return JSON with this shape:\n"
        '{"additional_gaps": [{"field": "short_key", "description": "what is missing", '
        '"severity": "high|medium|low", "search_query": "one short public search query or empty"}], '
        '"recommendations": ["short actionable recommendation"], '
        '"completeness_notes": ["short note"]}\n'
        "Limits: at most 3 additional gaps, 4 recommendations, 2 notes. Only include a "
        "search_query when a single web search could plausibly close the gap.\n\n"
        f"RESEARCH STATE JSON:\n{json.dumps(state, ensure_ascii=False, default=str)}"
    )
    ai = ask_json(prompt, max_tokens=1100,
                  system="You are a rigorous business research QA analyst. Use only the supplied state. Keep descriptions short and return JSON.")
    if not isinstance(ai, dict):
        empty["error"] = "No valid JSON from AI gap review"
        return empty

    existing_fields = {g.get("field") for g in gaps or []}
    additional = []
    for item in ai.get("additional_gaps") or []:
        if not isinstance(item, dict):
            continue
        field = _clean(item.get("field"), 50).lower().replace(" ", "_")
        description = _clean(item.get("description"), 240)
        if not field or not description or field in existing_fields:
            continue
        severity = item.get("severity") if item.get("severity") in ("high", "medium", "low") else "low"
        query = _clean(item.get("search_query"), 120)
        additional.append({
            "field": field, "category": "AI-identified", "description": description,
            "severity": severity, "suggested_query": query,
            "auto_searched": False, "follow_up_done": False, "source": "ai",
        })
        existing_fields.add(field)
        if len(additional) >= 3:
            break

    recommendations = [_clean(r, 220) for r in (ai.get("recommendations") or []) if _clean(r, 220)][:4]
    notes = [_clean(n, 200) for n in (ai.get("completeness_notes") or []) if _clean(n, 200)][:2]
    return {
        "ai_used": True,
        "additional_gaps": additional,
        "recommendations": recommendations,
        "completeness_notes": notes,
        "error": None,
    }


# --------------------------------------------------------------------------
# Report digest & AI report
# --------------------------------------------------------------------------

REPORT_SYSTEM = (
    "You are a senior business intelligence analyst writing a professional, "
    "evidence-based report. Use ONLY the supplied research data. Never invent "
    "facts, reviews, prices, phone numbers, social metrics or competitors. "
    "Clearly label estimates/AI conclusions. Cite sources using their IDs like [S1]. "
    "Write clean Markdown with short sections and bullet points."
)

REPORT_SECTIONS = [
    "Executive Summary",
    "Business Profile & Locations",
    "Products, Pricing & Website",
    "Digital & Social Presence",
    "Customer Sentiment & Reputation",
    "Competitive Landscape",
    "Conflicts, Data Gaps & Verification",
    "AI Recommendations",
]


def _report_digest(business, data, knowledge):
    matches = unique_matches(data)
    website = data.get("website_analysis") if isinstance(data.get("website_analysis"), dict) else None
    sources = knowledge.get("sources") or []
    source_ids = {_norm_url(s["url"]): s["id"] for s in sources}

    def sid(url):
        return source_ids.get(_norm_url(url), "")

    locations = []
    for m in matches:
        locations.append({
            "name": m.get("name"),
            "categories": (m.get("categories") or [])[:7],
            "address": m.get("address"),
            "neighborhood": m.get("neighborhood"),
            "phone": m.get("phone"),
            "website": m.get("website"),
            "website_is_social": bool(m.get("website") and is_social_url(m.get("website"))),
            "rating": m.get("rating"),
            "review_count": m.get("review_count"),
            "opening_hours": m.get("opening_hours") or [],
            "current_status": m.get("current_status"),
            "review_topics": m.get("review_topics") or [],
            "highlights": (m.get("highlights") or [])[:8],
            "maps_url": m.get("maps_url"),
            "source_id": sid(m.get("maps_url")),
        })

    site_info = None
    if website:
        details = website.get("business_details") or {}
        website_source_id = sid(website.get("final_url") or website.get("website"))
        site_info = {
            "url": website.get("website"),
            "status": website.get("status"),
            "error": website.get("error"),
            "discovered_via": website.get("discovered_via"),
            "source_id": website_source_id,
            "title": details.get("title"),
            "description": details.get("description"),
            "category": details.get("category"),
            "price_range": details.get("price_range"),
            "founding_date": details.get("founding_date"),
            "address": details.get("address"),
            "contacts": website.get("contacts"),
            "pages": [
                {"url": p.get("url"), "kind": p.get("kind"), "title": p.get("title"),
                 "status": p.get("status"), "used_playwright": p.get("used_playwright"),
                 "source_id": sid(p.get("url"))}
                for p in (website.get("pages") or [])[:10]
            ],
            "products": [
                {"name": p.get("name"), "price": _fmt_price(p), "availability": p.get("availability"),
                 "source_id": sid(p.get("source_url"))}
                for p in (website.get("products") or [])[:18]
            ],
            "price_count": website.get("price_count"),
            "website_features": [f.get("feature") for f in website.get("website_features") or []],
            "auth": {k: v for k, v in (website.get("auth") or {}).items() if k != "notes"},
            "tech": website.get("tech"),
            "useful_links": website.get("useful_links"),
            "schema_rating": (website.get("schema") or {}).get("aggregate_rating"),
            "about_page": {
                "url": (website.get("about_page") or {}).get("url"),
                "description": (website.get("about_page") or {}).get("description"),
                "text": ((website.get("about_page") or {}).get("text") or "")[:650],
            } if website.get("about_page") else None,
            "image_count": len(website.get("images") or []),
        }

    social = data.get("social_research") or {}
    reputation = data.get("reputation") or {}
    competitors = data.get("competitors") or {}
    sentiment = data.get("sentiment") or {}

    return {
        "business_query": business,
        "generated_at": utcnow(),
        "plan": {k: (data.get("plan") or {}).get(k) for k in ("planner", "business_name_hint", "location_hint", "notes")},
        "locations": locations,
        "website": site_info,
        "social_profiles": [
            {
                "platform": p.get("platform"), "url": p.get("url"), "status": p.get("status"),
                "title": p.get("title"), "metrics": p.get("metrics"),
                "metrics_source": p.get("metrics_source"), "recent_videos": (p.get("recent_videos") or [])[:3],
                "source_id": sid(p.get("url")), "notes": (p.get("notes") or [])[:1],
            }
            for p in (social.get("profiles") or [])[:8]
        ],
        "reputation": {
            "combined": reputation.get("combined"),
            "review_topics": reputation.get("review_topics"),
            "reviews_available": reputation.get("reviews_available"),
            "directories": [
                {"domain": d.get("domain"), "status": d.get("status"), "title": d.get("title"),
                 "snippet": d.get("snippet"), "rating": d.get("rating"), "review_count": d.get("review_count"),
                 "source_id": sid(d.get("url"))}
                for d in (reputation.get("directories") or [])[:4]
            ],
            "notes": reputation.get("notes"),
        },
        "competitors": {
            "primary_category": competitors.get("primary_category"),
            "search_area": competitors.get("search_area"),
            "competition_summary": competitors.get("comparison"),
            "list": [
                {"name": c.get("name"), "rating": c.get("rating"), "review_count": c.get("review_count"),
                 "distance_km": c.get("distance_km"), "categories": (c.get("categories") or [])[:3],
                 "website": c.get("website"), "price_hint": c.get("price_hint"),
                 "address": c.get("address"), "source_id": sid(c.get("maps_url") or c.get("source_url"))}
                for c in (competitors.get("competitors") or [])[:6]
            ],
        },
        "sentiment": {
            "method": sentiment.get("method"), "overall": sentiment.get("overall"),
            "summary": sentiment.get("summary"), "aspects": sentiment.get("aspects"),
            "themes": sentiment.get("themes"), "caveats": sentiment.get("caveats"),
            "samples": (sentiment.get("samples") or [])[:4],
            "ai_used": sentiment.get("ai_used"),
        },
        "conflicts": knowledge.get("conflicts"),
        "duplicates": knowledge.get("duplicates"),
        "gaps": knowledge.get("gaps"),
        "completeness": knowledge.get("completeness"),
        "recommendations": knowledge.get("recommendations"),
        "follow_up_searches": data.get("follow_up_searches") or [],
        "sources": [{"id": s["id"], "title": s["title"], "type": s["type"], "url": s["url"]} for s in sources],
    }


def _append_sources(report_text, sources):
    lines = [(report_text or "").rstrip(), "", "## Sources", ""]
    if not sources:
        lines.append("- No sources were recorded.")
    for source in sources:
        lines.append(f"- **[{source['id']}]** {source['title']} — {source['url']}")
    return "\n".join(lines).strip()


def _strip_ai_sources(report_text):
    """Drop a trailing AI-written Sources section (we append the canonical one)."""

    matches = list(re.finditer(
        r"(?m)^#{1,3}\s*(?:\d+[.)]\s*)?Sources\b.*$", report_text or "", re.IGNORECASE,
    ))
    if not matches:
        return report_text
    last = matches[-1]
    after = (report_text or "")[last.end():]
    if re.search(r"(?m)^#{1,3}\s*\d+[.)]\s+\S+", after):
        return report_text  # "Sources" was a mid-report heading, keep it
    return (report_text or "")[:last.start()].rstrip()


def _remove_code_from_report(report_text):
    """Keep user-facing reports focused on findings, not generated code."""

    kept, in_fence = [], False
    code_line = re.compile(
        r"^\s*(?:import\s|from\s+.+\s+import\s|def\s+\w+\s*\(|class\s+\w+\s*[:(]|"
        r"function\s+\w+\s*\(|(?:const|let|var)\s+\w+\s*=|<script\b|</script>|"
        r"SELECT\s+.+\s+FROM\s)", re.IGNORECASE,
    )
    for line in (report_text or "").splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or code_line.search(line):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def generate_ai_report(business, data, knowledge, max_tokens=2000):
    """Ask Groq for the final report. Returns (text, source)."""

    digest = _report_digest(business, data, knowledge)
    # Keep the prompt compact for free-tier TPM limits.
    digest["sources"] = digest["sources"][:14]
    digest["locations"] = digest["locations"][:2]
    digest["social_profiles"] = digest["social_profiles"][:4]
    digest["gaps"] = digest["gaps"][:6]
    digest["conflicts"] = digest["conflicts"][:5]
    digest["duplicates"] = digest["duplicates"][:3]
    if digest.get("website"):
        digest["website"]["pages"] = (digest["website"].get("pages") or [])[:4]
        digest["website"]["products"] = (digest["website"].get("products") or [])[:8]
        digest["website"]["website_features"] = (digest["website"].get("website_features") or [])[:8]
        digest["website"]["tech"] = (digest["website"].get("tech") or [])[:5]
    if digest.get("competitors"):
        digest["competitors"]["list"] = (digest["competitors"].get("list") or [])[:5]
    if digest.get("sentiment"):
        digest["sentiment"]["samples"] = (digest["sentiment"].get("samples") or [])[:2]
        digest["sentiment"]["aspects"] = (digest["sentiment"].get("aspects") or [])[:4]
    if digest.get("reputation"):
        digest["reputation"]["directories"] = (digest["reputation"].get("directories") or [])[:3]
        digest["reputation"]["notes"] = (digest["reputation"].get("notes") or [])[:2]
    completeness = digest.get("completeness") or {}
    prompt = (
        f"Write a complete professional business intelligence report for: {business}\n\n"
        "Use Markdown with these sections (use ## headings with numbers):\n"
        + "\n".join(f"{i + 1}. {section}" for i, section in enumerate(REPORT_SECTIONS))
        + "\n\nRequirements:\n"
        "- Every branch found must be covered with its address, phone, rating and hours.\n"
        "- Mark facts with their source IDs like [S1]. Only use source IDs present in the data.\n"
        "- Label inferences/AI conclusions as 'Estimate' or 'AI assessment'. Never present "
        "estimates as verified facts.\n"
        "- If data is missing (website, products, review text, social metrics), say so explicitly.\n"
        "- Use the products/prices only as listed; never invent products or prices.\n"
        "- Include concrete competitor comparisons and sentiment findings (noting sample limits).\n"
        "- Include the key conflicts and gaps, an overall completeness score, and 4-6 prioritized "
        "recommendations.\n"
        "- Do NOT write a Sources section (it is appended automatically). Do not use tables.\n"
        "- Do not include source code, code blocks, API payloads, or implementation snippets.\n"
        "- Keep it under 600 words, concise and executive-ready.\n\n"
        f"RESEARCH DATA (JSON):\n{json.dumps(digest, ensure_ascii=False, default=str)}"
    )
    try:
        text = (ask_ai(prompt, max_tokens=max_tokens, system=REPORT_SYSTEM, temperature=0.2) or "").strip()
    except Exception as error:
        logger.warning("AI report generation failed: %s", error)
        return None, "fallback"
    if len(text) < 200:
        logger.warning("AI report too short (%d chars), using fallback", len(text))
        return None, "fallback"
    text = _remove_code_from_report(_strip_ai_sources(text))
    text = _append_sources(text, knowledge.get("sources") or [])
    return text, "ai"


def fallback_report(business, data, knowledge):
    """Deterministic markdown report built only from collected evidence."""

    matches = unique_matches(data)
    website = data.get("website_analysis") if isinstance(data.get("website_analysis"), dict) else None
    social = data.get("social_research") or {}
    reputation = data.get("reputation") or {}
    competitors = data.get("competitors") or {}
    sentiment = data.get("sentiment") or {}
    sources = knowledge.get("sources") or []
    source_ids = {_norm_url(s["url"]): s["id"] for s in sources}
    completeness = knowledge.get("completeness") or {}
    name = (matches[0].get("name") if matches else None) or business

    def cite(url):
        sid = source_ids.get(_norm_url(url)) if url else None
        return f" [{sid}]" if sid else ""

    lines = [f"# Business Intelligence Report — {name}", ""]
    lines.append(f"*Prepared from public sources on {utcnow()[:10]} · Completeness {completeness.get('score', '?')}/100 · "
                 f"{len(matches)} location(s), {len(sources)} source(s). AI summary was unavailable, so this report was "
                 "assembled directly from verified structured data.*")
    lines.append("")

    # 1. Executive summary
    lines += ["## 1. Executive Summary", ""]
    if matches:
        first = matches[0]
        cats = ", ".join((first.get("categories") or [])[:5]) or "business"
        lines.append(f"- **{name}** is listed on Google Maps as *{cats}* with {len(matches)} location(s)"
                     + (f" in {first.get('neighborhood')}" if first.get("neighborhood") else "") + ".")
        combined = reputation.get("combined") or {}
        if combined.get("total_reviews"):
            lines.append(f"- Public Google reputation: average **{combined.get('average_rating')}★** across "
                         f"{combined.get('total_reviews')} ratings{cited_branch(matches, source_ids)}.")
    else:
        lines.append(f"- No Google Maps listing matched **{business}**. Findings below come from web research only.")
    if website and website.get("status") == "success":
        lines.append(f"- Official website analysed: {website.get('final_url') or website.get('website')} "
                     f"({website.get('page_count', 0)} pages, {len(website.get('products') or [])} products found)"
                     f"{cite(website.get('final_url') or website.get('website'))}.")
    elif website:
        lines.append(f"- Website listed in public sources is **unreachable**: {website.get('website')} ({website.get('error')}).")
    else:
        lines.append("- **No official website** was found in public sources.")
    profiles = social.get("profiles") or []
    if profiles:
        lines.append(f"- Social presence: {len(profiles)} public profile(s) — " +
                     ", ".join(p.get("platform") or "profile" for p in profiles) + ".")
    if competitors.get("competitors"):
        lines.append(f"- {len(competitors['competitors'])} nearby competitor(s) analysed; "
                     f"target rating {competitors.get('comparison', {}).get('target_avg_rating')}★ vs competitor average "
                     f"{competitors.get('comparison', {}).get('competitor_avg_rating')}★.")
    if sentiment.get("summary"):
        lines.append(f"- Sentiment ({sentiment.get('method')} — estimate): {sentiment['summary']}")
    lines.append("")

    # 2. Business profile & locations
    lines += ["## 2. Business Profile & Locations", ""]
    if matches:
        for index, loc in enumerate(matches, start=1):
            lines.append(f"### {index}. {loc.get('name') or 'Location'}{cite(loc.get('maps_url'))}")
            lines.append(f"- **Categories:** {', '.join(loc.get('categories') or []) or 'not found'}")
            lines.append(f"- **Address:** {loc.get('address') or 'not found'}")
            if loc.get("neighborhood") or loc.get("city"):
                lines.append(f"- **Area:** {', '.join(x for x in (loc.get('neighborhood'), loc.get('city')) if x)}")
            lines.append(f"- **Phone:** {loc.get('phone') or 'not found'}")
            if loc.get("rating") is not None:
                lines.append(f"- **Google rating:** {loc.get('rating')} / 5 ({loc.get('review_count') or '?'} reviews)"
                             f"{cite(loc.get('reviews_url') or loc.get('maps_url'))}")
            if loc.get("opening_hours"):
                lines.append(f"- **Hours:** {' | '.join(loc['opening_hours'])}")
            if loc.get("highlights"):
                lines.append(f"- **Highlights:** {', '.join(loc['highlights'][:10])}")
            if loc.get("review_topics"):
                lines.append(f"- **Review topics:** {', '.join(loc['review_topics'][:8])}")
            website_field = loc.get("website")
            if website_field:
                note = " *(social profile, not an official website)*" if is_social_url(website_field) else ""
                lines.append(f"- **Website field on Google Maps:** {website_field}{note}")
            lines.append("")
    else:
        lines += ["- No Google Maps business profile matched the query.", ""]

    # 3. Products pricing website
    lines += ["## 3. Products, Pricing & Website", ""]
    if website and website.get("status") == "success":
        details = website.get("business_details") or {}
        web_cite = cite(website.get("final_url") or website.get("website"))
        lines.append(f"- **Website:** {website.get('final_url') or website.get('website')}{web_cite} "
                     f"(discovered via {website.get('discovered_via')})")
        if details.get("title"):
            lines.append(f"- **Title:** {details['title']}")
        if details.get("description"):
            lines.append(f"- **Description:** {details['description']}")
        contacts = website.get("contacts") or {}
        if contacts.get("emails"):
            lines.append(f"- **Email:** {', '.join(contacts['emails'])}")
        if contacts.get("phones"):
            lines.append(f"- **Phone:** {', '.join(contacts['phones'])}")
        if contacts.get("addresses"):
            lines.append(f"- **Address on website:** {'; '.join(contacts['addresses'])}")
        if contacts.get("gstin"):
            lines.append(f"- **GSTIN:** {', '.join(contacts['gstin'])}")
        lines.append(f"- **Pages crawled:** {website.get('page_count', 0)} "
                     f"({', '.join(sorted({p.get('kind') or 'page' for p in website.get('pages') or [] if p.get('status') == 'success'}))})")
        products = website.get("products") or []
        if products:
            lines.append(f"- **Products / prices detected:** {len(products)} item(s), {website.get('price_count', 0)} with price (verified from website):")
            for product in products[:12]:
                price = _fmt_price(product)
                extras = [x for x in (price, product.get("availability"), product.get("brand")) if x]
                lines.append(f"  - {product.get('name')}" + (f" — {', '.join(extras)}" if extras else "")
                             + cite(product.get("source_url")))
        else:
            lines.append("- **Products / prices:** none found on the crawled public pages.")
        features = [f.get("feature") for f in website.get("website_features") or []]
        if features:
            lines.append(f"- **Website features:** {', '.join(features)}")
        auth = website.get("auth") or {}
        if auth.get("login_page") or auth.get("registration_page"):
            lines.append(f"- **Login page:** {auth.get('login_page') or 'not found'}" +
                         (f" ({'; '.join(auth.get('login_methods') or [])})" if auth.get("login_methods") else ""))
            lines.append(f"- **Registration page:** {auth.get('registration_page') or 'not found'}" +
                         (f" ({'; '.join(auth.get('registration_methods') or [])})" if auth.get("registration_methods") else ""))
            lines.append("- *Auth pages were inspected read-only; no login or registration was attempted.*")
        if website.get("tech"):
            lines.append(f"- **Detected technologies:** {', '.join(website['tech'])}")
        lines.append("")
    elif website:
        lines += [f"- **Website unreachable:** {website.get('website')} — {website.get('error')}.", ""]
    else:
        lines += ["- No official website was discovered from Google Maps or public web search.", ""]

    # 4. Digital & social
    lines += ["## 4. Digital & Social Presence", ""]
    if profiles:
        for profile in profiles:
            line = f"- **{profile.get('platform')}** — {profile.get('url')}{cite(profile.get('url'))} · status: {profile.get('status')}"
            if profile.get("metrics"):
                line += f" · public metrics: {', '.join(f'{v} {k}' for k, v in profile['metrics'].items())}"
            lines.append(line)
            if profile.get("description"):
                lines.append(f"  - Public description: {profile['description'][:220]}")
            for video in (profile.get("recent_videos") or [])[:3]:
                lines.append(f"  - Video: {video.get('title')} ({str(video.get('published') or '')[:10]})")
            for note in profile.get("notes") or []:
                lines.append(f"  - Note: {note}")
        lines.append("- *Only public profile pages/feeds were used; no login-walled content was accessed.*")
    else:
        lines.append("- No public social profiles were found.")
    lines.append("")

    # 5. Sentiment & reputation
    lines += ["## 5. Customer Sentiment & Reputation", ""]
    if reputation.get("combined", {}).get("total_reviews"):
        combined = reputation["combined"]
        lines.append(f"- **Google ratings:** {combined.get('average_rating')}★ average across {combined.get('branch_count')} listing(s), "
                     f"{combined.get('total_reviews')} total ratings (verified).")
    for entry in (reputation.get("google") or []):
        if entry.get("rating") is not None:
            lines.append(f"  - {entry.get('branch')}: {entry.get('rating')}★ ({entry.get('review_count') or '?'} reviews)"
                         + (f"; topics: {', '.join(entry.get('review_topics') or [])}" if entry.get("review_topics") else ""))
    if sentiment.get("method") != "insufficient_data":
        overall = sentiment.get("overall") or {}
        lines.append(f"- **Sentiment (estimate, {sentiment.get('method')}):** label **{overall.get('label')}**"
                     + (f", average rating {overall.get('average_rating')}" if overall.get("average_rating") else "")
                     + f". {sentiment.get('summary')}")
        for aspect in (sentiment.get("aspects") or [])[:5]:
            extra = f" — {aspect.get('topics')}" if aspect.get("topics") else ""
            lines.append(f"  - {aspect.get('aspect')}: {aspect.get('label')} ({aspect.get('mentions')} mention(s)){extra}")
        if sentiment.get("themes", {}).get("praise"):
            lines.append(f"- **Positive themes:** {', '.join(sentiment['themes']['praise'][:5])}")
        if sentiment.get("themes", {}).get("complaints"):
            lines.append(f"- **Negative themes:** {', '.join(sentiment['themes']['complaints'][:5])}")
        for caveat in (sentiment.get("caveats") or [])[:2]:
            lines.append(f"- *Caveat:* {caveat}")
    else:
        lines.append("- Sentiment analysis was not possible due to insufficient public data.")
    directories = reputation.get("directories") or []
    if directories:
        lines.append("- **Directory / third-party mentions (reported, not primary):**")
        for listing in directories:
            if listing.get("status") == "success":
                lines.append(f"  - {listing.get('domain')}: {listing.get('snippet') or listing.get('title')}{cite(listing.get('url'))}")
            else:
                lines.append(f"  - {listing.get('domain')}: {listing.get('status')} ({listing.get('error') or 'no access'})")
    lines.append("")

    # 6. Competitors
    lines += ["## 6. Competitive Landscape", ""]
    comparison = competitors.get("comparison") or {}
    comp_list = competitors.get("competitors") or []
    if comp_list:
        lines.append(f"- **Search area:** {competitors.get('search_area') or 'not found'} · "
                     f"**primary category:** {competitors.get('primary_category') or 'not found'}")
        for comp in comp_list:
            details = f"{comp.get('rating')}★ ({comp.get('review_count') or '?'} reviews)" if comp.get("rating") is not None else "no rating"
            distance = f", {comp['distance_km']} km away" if comp.get("distance_km") is not None else ""
            site = f", website: {comp['website']}" if comp.get("website") else ", no website listed"
            lines.append(f"- **{comp.get('name')}** — {details}{distance}{site}{cite(comp.get('maps_url') or comp.get('source_url'))}")
        for insight in comparison.get("insights") or []:
            lines.append(f"- *Assessment (estimate):* {insight}")
    else:
        lines.append("- No nearby competitors were identified.")
    lines.append("")

    # 7. Conflicts gaps
    lines += ["## 7. Conflicts, Data Gaps & Verification", ""]
    lines.append(f"- **Completeness:** {completeness.get('summary')}")
    conflicts = knowledge.get("conflicts") or []
    if conflicts:
        lines.append("- **Conflicts / inconsistencies:**")
        for conflict in conflicts:
            lines.append(f"  - [{conflict.get('severity', 'low').upper()}] {conflict.get('description')}")
    else:
        lines.append("- **Conflicts:** none detected across collected sources.")
    duplicates = knowledge.get("duplicates") or []
    if duplicates:
        lines.append(f"- **Repeated / duplicate items:** {len(duplicates)} noted (e.g. {duplicates[0].get('detail')})")
    gaps = knowledge.get("gaps") or []
    if gaps:
        lines.append("- **Missing or unverified information:**")
        for gap in gaps[:10]:
            lines.append(f"  - [{gap.get('severity', 'low').upper()}] {gap.get('description')}")
    notes = completeness.get("missing") or []
    if notes:
        lines.append(f"- **Partially covered areas:** {', '.join(notes)}")
    lines.append("")

    # 8. Recommendations
    lines += ["## 8. AI Recommendations", ""]
    recs = knowledge.get("recommendations") or []
    if recs:
        for index, rec in enumerate(recs, start=1):
            lines.append(f"{index}. **[{rec.get('priority', 'medium').upper()} · {rec.get('area')}]** {rec.get('action')} "
                         f"— *{rec.get('rationale')}*")
    else:
        lines.append("- No specific recommendations were generated.")
    lines.append("")

    return _append_sources("\n".join(lines).strip(), sources)


def cited_branch(matches, source_ids):
    ids = []
    for m in matches:
        sid = source_ids.get(_norm_url(m.get("maps_url")))
        if sid and sid not in ids:
            ids.append(sid)
    return f" [{', '.join(ids[:3])}]" if ids else ""


def build_knowledge(business, data, plan=None):
    """Build sources, evidence, conflicts, duplicates, gaps, completeness, recommendations."""

    collected_at = utcnow()
    sources = collect_sources(data)
    evidence = build_evidence(data, sources, collected_at)
    conflicts = detect_conflicts(data, collected_at)
    duplicates = detect_duplicates(data, collected_at)
    gaps = detect_gaps(business, data, plan)
    completeness = check_completeness(data, gaps, plan)
    recommendations = build_recommendations(data, gaps)
    return {
        "sources": sources,
        "evidence": evidence,
        "conflicts": conflicts,
        "duplicates": duplicates,
        "gaps": gaps,
        "completeness": completeness,
        "recommendations": recommendations,
    }


def build_statistics(data, knowledge):
    matches = unique_matches(data)
    website = data.get("website_analysis") if isinstance(data.get("website_analysis"), dict) else None
    evidence = knowledge.get("evidence") or []
    return {
        "branches": len(matches),
        "sources": len(knowledge.get("sources") or []),
        "evidence_items": len(evidence),
        "verified_facts": sum(1 for e in evidence if e.get("verification") == "verified"),
        "reported_facts": sum(1 for e in evidence if e.get("verification") == "reported"),
        "estimates": sum(1 for e in evidence if e.get("verification") == "estimate"),
        "conflicts": len(knowledge.get("conflicts") or []),
        "duplicates": len(knowledge.get("duplicates") or []),
        "gaps": len(knowledge.get("gaps") or []),
        "high_severity_gaps": sum(1 for g in knowledge.get("gaps") or [] if g.get("severity") == "high"),
        "pages_crawled": (website or {}).get("page_count", 0) if website and website.get("status") == "success" else 0,
        "products_found": len((website or {}).get("products") or []) if website and website.get("status") == "success" else 0,
        "prices_found": (website or {}).get("price_count", 0) if website and website.get("status") == "success" else 0,
        "social_profiles": len((data.get("social_research") or {}).get("profiles") or []),
        "competitors": len((data.get("competitors") or {}).get("competitors") or []),
        "completeness_score": (knowledge.get("completeness") or {}).get("score"),
        "directions": matches[0].get("neighborhood") if matches else None,
    }
