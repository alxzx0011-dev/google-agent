"""Extract structured business details from public website HTML and schema.org."""

import json
import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from app.services.web_fetcher import fetch_html, fetch_page


SOCIALS = (
    "facebook.com", "instagram.com", "twitter.com", "x.com",
    "linkedin.com", "youtube.com", "tiktok.com", "wa.me",
    "whatsapp.com", "pinterest.com", "threads.net", "snapchat.com"
)


def is_social_url(url):
    """True when a URL points to a social profile rather than a business site."""

    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return any(host == social or host.endswith("." + social) for social in SOCIALS)
SKIP_TYPES = {"webpage", "website", "breadcrumblist", "listitem", "person"}
LINK_KEYWORDS = (
    ("Menu", ("menu",)),
    ("Order online", ("order", "delivery", "takeout", "pickup")),
    ("Reservations", ("reservation", "reserve")),
    ("Contact", ("contact",)),
    ("About", ("about",)),
    ("Careers", ("career", "jobs", "hiring")),
    ("Gift cards", ("gift card", "giftcard")),
    ("Catering", ("catering",))
)


def _clean(value):
    if isinstance(value, str):
        return re.sub(r"\s+", " ", value).strip()
    if isinstance(value, dict):
        return _clean(value.get("name") or value.get("value"))
    if isinstance(value, list):
        return ", ".join(filter(None, (_clean(v) for v in value)))
    return "" if value is None else str(value)


def _url_value(value):
    """Read a URL from a string, object or list."""

    if isinstance(value, str):
        return _clean(value)
    if isinstance(value, dict):
        return _clean(value.get("url") or value.get("contentUrl") or value.get("name"))
    if isinstance(value, list) and value:
        return _url_value(value[0])
    return ""


def _hours(value):
    """Read opening hours from a string or schema openingHoursSpecification."""

    if isinstance(value, str):
        return _clean(value)
    if isinstance(value, list):
        parts = []
        for item in value:
            if not isinstance(item, dict):
                continue

            days = _clean(item.get("dayOfWeek"))
            opens = _clean(item.get("opens"))
            closes = _clean(item.get("closes"))
            if days and opens and closes:
                parts.append(f"{days}: {opens}–{closes}")
            elif days:
                parts.append(days)

        return "; ".join(parts)
    return _clean(value)


def _address(value):
    if isinstance(value, str):
        return _clean(value)
    if isinstance(value, dict):
        return ", ".join(filter(None, [
            _clean(value.get(k)) for k in
            ("streetAddress", "addressLocality", "addressRegion", "postalCode", "addressCountry")
        ]))
    return ""


def _nodes(node):
    if isinstance(node, list):
        for item in node:
            yield from _nodes(item)
    elif isinstance(node, dict):
        yield node
        if "@graph" in node:
            yield from _nodes(node["@graph"])


def _meta(soup, base_url=""):
    """Read common meta description / Open Graph values."""

    found = {}

    for tag_name, key in (
        ("description", "meta_description"),
        ("keywords", "keywords"),
        ("og:title", "og_title"),
        ("og:description", "og_description"),
        ("og:site_name", "og_site_name"),
        ("og:type", "og_type"),
        ("og:url", "og_url"),
        ("og:image", "og_image"),
        ("twitter:description", "twitter_description"),
    ):
        tag = soup.find("meta", attrs={"name": tag_name}) or soup.find(
            "meta", attrs={"property": tag_name}
        )
        if tag and tag.get("content"):
            found[key] = _clean(tag["content"])

    canonical = soup.find("link", attrs={"rel": "canonical"})
    if canonical and canonical.get("href"):
        found["canonical"] = urljoin(base_url, canonical["href"].strip())

    html_tag = soup.find("html")
    if html_tag and html_tag.get("lang"):
        found["language"] = _clean(html_tag["lang"])

    return found


def _schema(html, base_url):
    """Extract schema.org LocalBusiness/Organization fields."""

    found = {}
    soup = BeautifulSoup(html, "html.parser")

    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except Exception:
            continue

        for node in _nodes(data):
            types = node.get("@type", "")
            types = [str(t).lower() for t in types] if isinstance(types, list) else [str(types).lower()]
            if any(t in SKIP_TYPES for t in types) and len(types) == 1:
                continue

            for key, value in (
                ("name", _clean(node.get("name"))),
                ("description", _clean(node.get("description"))),
                ("slogan", _clean(node.get("slogan"))),
                ("address", _address(node.get("address"))),
                ("telephone", _clean(node.get("telephone"))),
                ("email", _clean(node.get("email"))),
                ("website", _url_value(node.get("url"))),
                ("category", _clean(node.get("@type"))),
                ("price_range", _clean(node.get("priceRange"))),
                ("cuisines", _clean(node.get("servesCuisine"))),
                ("payment_accepted", _clean(node.get("paymentAccepted"))),
                ("currencies_accepted", _clean(node.get("currenciesAccepted"))),
                ("menu", _url_value(node.get("menu") or node.get("hasMenu"))),
                ("accepts_reservations", _clean(node.get("acceptsReservations"))),
                ("image", _url_value(node.get("image"))),
                ("logo", _url_value(node.get("logo"))),
                ("founding_date", _clean(node.get("foundingDate"))),
                ("founder", _clean(node.get("founder"))),
                ("awards", _clean(node.get("award"))),
                ("area_served", _clean(node.get("areaServed"))),
                ("number_of_employees", _clean(node.get("numberOfEmployees"))),
                ("keywords", _clean(node.get("keywords"))),
                ("has_map", _url_value(node.get("hasMap"))),
                ("opening_hours", _hours(node.get("openingHours") or node.get("openingHoursSpecification"))),
            ):
                if value and not found.get(key):
                    found[key] = value

            geo = node.get("geo")
            if isinstance(geo, dict) and "geo" not in found:
                latitude = _clean(geo.get("latitude"))
                longitude = _clean(geo.get("longitude"))
                if latitude and longitude:
                    found["geo"] = f"{latitude}, {longitude}"

            same_as = node.get("sameAs")
            if same_as:
                links = same_as if isinstance(same_as, list) else [same_as]
                found.setdefault("same_as", [])
                for link in links:
                    link = _clean(link)
                    if link.startswith(("http://", "https://")) and link not in found["same_as"]:
                        found["same_as"].append(link)

            rating = node.get("aggregateRating")
            if isinstance(rating, dict) and "aggregate_rating" not in found:
                found["aggregate_rating"] = {
                    "rating_value": _clean(rating.get("ratingValue")),
                    "review_count": _clean(rating.get("reviewCount") or rating.get("ratingCount")),
                    "best_rating": _clean(rating.get("bestRating"))
                }

    return found, soup


def _useful_links(soup, base_url):
    """Find practical same-site links such as Menu, Order online or Contact."""

    base_host = (urlparse(base_url).hostname or "").lower()
    found = {}

    for link in soup.find_all("a", href=True):
        href = link["href"].strip()
        if not href or href.startswith(("mailto:", "tel:", "#", "javascript:")):
            continue

        absolute = urljoin(base_url, href)
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            continue

        host = (parsed.hostname or "").lower()
        if base_host and host != base_host and not host.endswith("." + base_host):
            continue

        haystack = f"{link.get_text(' ', strip=True)} {href}".lower()
        for label, tokens in LINK_KEYWORDS:
            if label in found:
                continue
            if any(re.search(rf"\b{re.escape(token)}s?\b", haystack) for token in tokens):
                found[label] = absolute

    return found


def extract_business_details(url):
    """Fetch a website and return concise business info (free, cached)."""

    if is_social_url(url):
        return {
            "website": url,
            "final_url": url,
            "business_name": "",
            "site_name": "",
            "meta_description": "",
            "description": "",
            "page_content": "",
            "schema": {},
            "meta": {},
            "emails": [],
            "phones": [],
            "social_links": [url],
            "useful_links": {},
            "status": "skipped",
            "reason": "Social media profile, not an official business website"
        }

    page = fetch_page(url)
    if page["status"] != "success":
        return page

    html_page = fetch_html(url)
    schema, soup = {}, BeautifulSoup("", "html.parser")
    if html_page["status"] == "success":
        schema, soup = _schema(html_page["html"], html_page.get("final_url", url))

    base_url = page.get("final_url", url)
    meta = _meta(soup, base_url)
    emails, phones, socials = [], [], []

    for link in soup.find_all("a", href=True):
        href = link["href"].strip()
        if href.lower().startswith("mailto:"):
            email = href.split(":", 1)[1].split("?")[0].strip()
            if email and email not in emails:
                emails.append(email)
        elif href.lower().startswith("tel:"):
            phone = _clean(href.split(":", 1)[1])
            if phone and phone not in phones:
                phones.append(phone)
        elif href.startswith(("http://", "https://")):
            host = urlparse(href).hostname or ""
            if any(host.endswith(s) for s in SOCIALS) and href not in socials:
                socials.append(href)

    for link in schema.get("same_as", []):
        if link not in socials:
            socials.append(link)

    descriptive_text = (
        schema.get("description")
        or meta.get("meta_description")
        or meta.get("og_description")
        or ""
    )

    return {
        "website": url,
        "final_url": base_url,
        "business_name": page["title"],
        "site_name": meta.get("og_site_name") or schema.get("name") or page["title"],
        "meta_description": meta.get("meta_description") or meta.get("og_description") or "",
        "description": descriptive_text or page["text"][:500],
        "page_content": page["text"][:2000],
        "schema": schema,
        "meta": meta,
        "emails": emails[:3],
        "phones": phones[:3],
        "social_links": socials[:5],
        "useful_links": _useful_links(soup, base_url),
        "status": "success"
    }
