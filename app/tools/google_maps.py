"""Google Maps public search lookup and place parsing (no API key)."""

import json
import re
import threading
from concurrent.futures import Future
from urllib.parse import quote_plus, unquote

import httpx

from app.services.cache import get, set as cache_set
from app.tools.google_maps_payload import MAPS_PB_SUFFIX as _MAPS_PB_SUFFIX


HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9"
}

SOURCE = "Google Maps public search page (free, no API key)"
CACHE_TTL_SECONDS = 30 * 60

_inflight = {}
_inflight_lock = threading.Lock()

PRICE_RE = re.compile(
    r"^(?:"
    r"[\$€£¥₹₩₪₫฿]{1,4}"
    r"|[\$€£¥₹₩₪₫฿]?\s?\d[\d.,]*"
    r"(?:\s?[–-]\s?[\$€£¥₹₩₪₫฿]?\d[\d.,]*)?"
    r")$"
)
SKIP_ATTRIBUTE_GROUPS = {"place page attributes"}


def _at(data, path, default=None):
    """Read a nested list/dict path safely."""

    for key in path:
        try:
            data = data[key]
        except (KeyError, IndexError, TypeError):
            return default
    return default if data is None else data


def _parse_hours(place):
    """Build readable opening-hour lines from Google's nested arrays."""

    hours = []

    for day in _at(place, [203, 0], []):
        day_name = _at(day, [0], "")
        slots = _at(day, [3], [])
        times = dict.fromkeys(
            _at(slot, [0], "") for slot in slots if _at(slot, [0], "")
        )

        if day_name and times:
            hours.append(f"{day_name}: {', '.join(times)}")

    return hours


def _parse_photos(place):
    """Find up to four Google-hosted business photos."""

    photos = []

    def collect(node):
        if len(photos) >= 4:
            return

        if isinstance(node, str) and node.startswith("http") and any(
            host in node for host in ("googleusercontent", "ggpht")
        ):
            photo_url = re.sub(r"=w\d+-h\d+.*$", "=w800-h600", node)
            if photo_url not in photos:
                photos.append(photo_url)
        elif isinstance(node, list):
            for item in node:
                collect(item)

    collect(_at(place, [37], []))
    return photos


def _parse_tagline(place):
    """Split Google's short place line into an editorial tagline or price hint."""

    value = _at(place, [88, 0], "")
    if not isinstance(value, str):
        return "", ""

    value = value.strip()
    if not value:
        return "", ""

    if PRICE_RE.fullmatch(value):
        return "", value
    return value, ""


def _parse_attributes(place):
    """Collect positive amenities, service options and accessibility labels."""

    groups = {}

    def add(group, value):
        if not isinstance(group, str) or not group.strip():
            return
        if not isinstance(value, str) or not value.strip():
            return

        group = group.strip()
        value = value.strip()
        bucket = groups.setdefault(group, [])
        if value not in bucket:
            bucket.append(value)

    for group in _at(place, [100, 1], []) or []:
        if not isinstance(group, list) or len(group) < 3:
            continue

        label = group[1]
        attrs = group[2]
        if not isinstance(label, str) or not isinstance(attrs, list):
            continue
        if label.strip().lower() in SKIP_ATTRIBUTE_GROUPS:
            continue

        for attr in attrs:
            if not isinstance(attr, list) or len(attr) < 3:
                continue

            name = attr[1]
            value = attr[2]
            flag = None
            if isinstance(value, list) and value:
                inner = value[1] if len(value) > 1 and isinstance(value[1], list) else None
                if inner and isinstance(inner[0], list) and inner[0]:
                    flag = inner[0][0]
                else:
                    flag = value[0]
            if flag == 1:
                add(label, name)

    for item in _at(place, [64, 2], []) or []:
        if isinstance(item, list) and len(item) > 3 and item[3] == 1:
            add("Hotel amenities", item[2])

    hotel_class = _at(place, [64, 3], "")
    if isinstance(hotel_class, str) and hotel_class:
        add("Hotel class", hotel_class)

    for item in _at(place, [196, 1], []) or []:
        if (
            isinstance(item, list)
            and len(item) > 1
            and isinstance(item[1], list)
            and item[1]
        ):
            add("Highlights", item[1][0])

    return {
        label: values[:10]
        for label, values in groups.items()
        if values
    }


def _flatten_attributes(attributes):
    """Return one short flat list of the most useful business highlights."""

    highlights = []
    ordered = []
    if "Highlights" in attributes:
        ordered.append(attributes["Highlights"])
    ordered.extend(values for label, values in attributes.items() if label != "Highlights")

    for values in ordered:
        for value in values:
            if value not in highlights:
                highlights.append(value)
    return highlights[:16]


def _parse_special_hours(place):
    """Read upcoming holiday or event hours (for example Christmas Eve)."""

    specials = []

    for day in _at(place, [203, 0], []) or []:
        if not isinstance(day, list) or len(day) < 7:
            continue

        label = day[6]
        if not isinstance(label, list) or not label:
            continue

        name = label[1] if len(label) > 1 and isinstance(label[1], str) else label[0]
        if not isinstance(name, str) or not name.strip():
            continue

        slots = day[3] if isinstance(day[3], list) else []
        time = "Closed"
        if slots and isinstance(slots[0], list) and slots[0]:
            time = slots[0][0] if isinstance(slots[0][0], str) else "Closed"

        day_name = day[0] if isinstance(day[0], str) else ""
        text = f"{name.strip()} ({day_name}): {time}" if day_name else f"{name.strip()}: {time}"
        if text not in specials:
            specials.append(text)

    return specials[:6]


def _parse_review_topics(place):
    """Read the topics Google highlights from customer reviews."""

    topics = []

    for item in _at(place, [153, 0], []) or []:
        if not isinstance(item, list) or len(item) < 2:
            continue

        topic = item[1]
        if isinstance(topic, str) and topic.strip() and topic.strip() not in topics:
            topics.append(topic.strip())

    return topics[:8]


def _parse_place(place):
    """Convert one raw Google Maps place node into a clean dictionary."""

    name = place[11].strip()
    place_id = _at(place, [78], "")
    website = _at(place, [7, 0], "")
    categories = _at(place, [13], [])
    rating = _at(place, [4, 7])
    review_count = _at(place, [4, 8])
    tagline, price_hint = _parse_tagline(place)
    attributes = _parse_attributes(place)

    return {
        "name": name,
        "categories": categories if isinstance(categories, list) else [],
        "category": categories[0] if isinstance(categories, list) and categories else "",
        "tagline": tagline,
        "price_hint": price_hint,
        "address": _at(place, [39]) or _at(place, [18], ""),
        "neighborhood": _at(place, [14], ""),
        "city": _at(place, [166], ""),
        "timezone": _at(place, [30], ""),
        "phone": _at(place, [178, 0, 0], ""),
        "website": website if isinstance(website, str) else "",
        "rating": rating if isinstance(rating, (int, float)) else None,
        "review_count": review_count if isinstance(review_count, int) else None,
        "reviews_url": _at(place, [4, 3, 0], ""),
        "opening_hours": _parse_hours(place),
        "special_hours": _parse_special_hours(place),
        "current_status": _at(place, [203, 1, 4, 0], ""),
        "latitude": _at(place, [9, 2]),
        "longitude": _at(place, [9, 3]),
        "place_id": place_id if isinstance(place_id, str) else "",
        "maps_url": (
            f"https://www.google.com/maps/place/?q=place_id:{place_id}"
            if isinstance(place_id, str) and place_id
            else f"https://www.google.com/maps/search/{quote_plus(name)}"
        ),
        "photos": _parse_photos(place),
        "logo": _at(place, [157], ""),
        "attributes": attributes,
        "highlights": _flatten_attributes(attributes),
        "review_topics": _parse_review_topics(place),
        "source": SOURCE
    }


def _fetch_places(query):
    """Fetch search results from the public Google Maps JSON endpoint.

    The static pb template suffix lives in ``google_maps_payload.py``.
    """

    q = quote_plus(query)
    url = (
        "https://www.google.com/search?tbm=map&authuser=0&hl=en&gl=us"
        f"&q={q}&pb=%211s{q}{_MAPS_PB_SUFFIX}"
    )
    response = httpx.get(
        url,
        headers={**HEADERS, "Referer": "https://www.google.com/maps/"},
        timeout=6,
        follow_redirects=True,
    )
    response.raise_for_status()

    body = response.text.lstrip()
    if body.startswith(")]}'"):
        body = body[4:].lstrip()

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        start = body.find("[")
        payload = json.loads(body[start:]) if start != -1 else []

    places, seen = [], set()

    def walk(node):
        if isinstance(node, list):
            is_place = (
                len(node) > 39
                and isinstance(node[11], str)
                and node[11].strip()
                and isinstance(node[2], list)
                and (isinstance(node[39], str) or isinstance(node[18], str))
            )

            if is_place:
                key = (node[11], _at(node, [39], ""))
                if key not in seen:
                    seen.add(key)
                    places.append(node)
                return

            for item in node:
                walk(item)

    walk(payload)
    return places


def google_maps_lookup(query, limit=5):
    """Look up a business using the free public Google Maps page (no API key)."""

    if not query or not query.strip():
        raise ValueError("Query is required")

    query = unquote(query.strip())[:300]
    limit = max(1, min(int(limit), 10))

    cache_key = ("google_maps", query.lower(), limit)
    cached = get(cache_key)
    if cached is not None:
        return cached

    # Single-flight: if the same lookup is already in progress (e.g. a
    # prefetched competitor query), wait for that future instead of firing a
    # duplicate Google request.
    with _inflight_lock:
        existing = _inflight.get(cache_key)
        if existing is not None:
            owner = False
            future = existing
        else:
            owner = True
            future = Future()
            _inflight[cache_key] = future

    if not owner:
        try:
            return future.result(timeout=12)
        except Exception:
            pass
        cached = get(cache_key)
        if cached is not None:
            return cached

    try:
        try:
            raw_places = _fetch_places(query)
            last_error = None
        except (httpx.HTTPError, ValueError) as error:
            raw_places = []
            last_error = error

        result = {
            "query": query,
            "matches": [_parse_place(place) for place in raw_places[:limit]],
            "source": SOURCE,
            "status": "success" if raw_places else "no_results"
        }
        if last_error is not None and not raw_places:
            result["status"] = "failed"
            result["error"] = f"Google Maps request failed: {last_error}"
    except Exception as error:
        result = {
            "query": query,
            "matches": [],
            "source": SOURCE,
            "status": "failed",
            "error": f"Google Maps request failed: {error}"
        }

    cache_set(cache_key, result, ttl_seconds=CACHE_TTL_SECONDS)
    if owner:
        with _inflight_lock:
            _inflight.pop(cache_key, None)
        future.set_result(result)
    return result
