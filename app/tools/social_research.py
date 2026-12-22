"""Public social profile research (Instagram, Facebook, YouTube, LinkedIn, etc.).

Only public pages and public feeds are inspected. No login, no paywall or
authentication bypass, no private endpoints, no Playwright on login-walled
social networks.
"""

import logging
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from app.services.cache import get, set as cache_set
from app.services.web_fetcher import HEADERS, fetch_html
from app.tools.business_details import is_social_url
from app.tools.web_search import domain_of, is_social_domain

logger = logging.getLogger(__name__)

MAX_PROFILES = 8
SOCIAL_STOPWORDS = {
    "the", "and", "for", "with", "pvt", "private", "ltd", "limited", "llp", "inc",
    "co", "company", "official", "page", "near", "in", "at", "of", "by", "a", "an",
}
LOGIN_WALL_PATTERNS = (
    "log in to continue", "log in or sign up", "login • instagram", "log in to instagram",
    "see more of", "you must log in", "sign in to continue", "join now to see",
    "create new account", "forgot account", "sign up for facebook", "log into facebook",
    "sign in | linkedin", "login to linkedin", "sign in to linkedin", "login • threads",
    "accept all cookies", "before you continue to youtube",
)
FOLLOWER_RE = re.compile(
    r"([\d][\d.,]*\s?[KMB]?)\s*(followers|follower|likes|liked by|subscribers|subscriber|posts|following)\b",
    re.IGNORECASE,
)


def _utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _platform(url):
    host = domain_of(url)
    labels = (
        ("instagram.com", "Instagram"), ("facebook.com", "Facebook"), ("fb.com", "Facebook"),
        ("youtube.com", "YouTube"), ("youtu.be", "YouTube"), ("linkedin.com", "LinkedIn"),
        ("twitter.com", "Twitter / X"), ("x.com", "Twitter / X"), ("tiktok.com", "TikTok"),
        ("wa.me", "WhatsApp"), ("whatsapp.com", "WhatsApp"), ("pinterest.", "Pinterest"),
        ("threads.net", "Threads"), ("snapchat.com", "Snapchat"), ("t.me", "Telegram"),
    )
    for domain, label in labels:
        if host == domain or host.endswith("." + domain):
            return label
    return "Social profile"


def _handle(url):
    parsed = urlparse(url)
    path = (parsed.path or "").strip("/")
    if not path:
        return ""
    if "youtube.com" in (parsed.hostname or "") and path.startswith(("channel/", "c/")):
        return path.split("/")[-1]
    return path.split("/")[0].lstrip("@")[:60]


def _clean_url(url):
    if not isinstance(url, str):
        return ""
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    if not is_social_domain(domain_of(url)):
        return ""
    path = (parsed.path or "").strip("/")
    # Reject bare platform homepages and generic login/share URLs — they are
    # not business profiles (common in website footers).
    if not path or path.lower() in (
        "i/flow/login", "login", "signup", "sign-up", "accounts/login",
        "share", "sharer", "intent/tweet",
    ):
        return ""
    keep_query = ""
    if path.lower() == "profile.php":
        # Facebook's numeric profile URL needs its id query parameter.
        from urllib.parse import parse_qs
        profile_id = parse_qs(parsed.query).get("id", [""])[0].strip()
        if not profile_id:
            return ""
        keep_query = f"?id={profile_id}"
    elif "youtube.com/watch" in url:
        from urllib.parse import parse_qs
        video_id = parse_qs(parsed.query).get("v", [""])[0]
        keep_query = f"?v={video_id}" if video_id else ""
    return f"{parsed.scheme}://{parsed.netloc.lower()}{parsed.path.rstrip('/')}" + keep_query


def _name_tokens(business_name):
    words = re.findall(r"[a-z0-9]+", (business_name or "").lower())
    return [w for w in dict.fromkeys(words) if len(w) >= 2 and w not in SOCIAL_STOPWORDS]


def _matches_business(url, text, tokens):
    if not tokens:
        return True
    haystack = f"{url} {text}".lower()
    hits = [t for t in tokens if t in haystack]
    if len(hits) >= 2:
        return True
    return any(len(t) >= 5 and t in haystack for t in hits)


GENERIC_PLATFORM_TITLES = {
    "instagram", "instagram • instagram", "login • instagram", "threads", "threads • log in",
    "facebook", "log in to facebook", "log into facebook", "facebook – log in or sign up",
    "linkedin", "sign in | linkedin", "login | linkedin",
}


def _login_wall(title, text, final_url):
    combined = f"{title} {text[:2500]}".lower()
    if any(pattern in combined for pattern in LOGIN_WALL_PATTERNS):
        return True
    parsed = urlparse(final_url)
    path = (parsed.path or "").lower()
    if any(part in path for part in ("/login", "/signin", "/sign-in", "/accounts/login", "/checkpoint")):
        return True
    # Logged-out social networks often serve an empty app shell with only a
    # generic platform title. Treat that as a login wall instead of reporting
    # the profile as publicly accessible with no data.
    host = (parsed.hostname or "").lower()
    title_norm = re.sub(r"\s+", " ", (title or "").strip().lower())
    body = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())
    body = re.sub(r"\s+", " ", body).strip()
    has_metric_words = any(
        word in body for word in ("follower", "following", "posts", "subscribers", "likes")
    )
    # --- Instagram / Threads refined login‑wall detection ---
    # If the title is the platform name alone with no metric words and very
    # short body, treat as a login wall (empty shell).  Also handle title
    # patterns that include the platform name with arrows/spaces.
    instagram_title_patterns = (
        "", "instagram", "threads", "login • instagram", "threads • log in",
        "instagram •", "threads •", "instagram.com", "threads.net",
    )
    if (
        (host.endswith("instagram.com") or host.endswith("threads.net"))
        and title_norm in instagram_title_patterns
        and not has_metric_words
        and len(body) <= 60
    ):
        return True
    # --- Facebook login‑wall detection (improved) ---
    # Distinguish a genuine login wall from an HTTP 400 error page or a
    # generic Facebook homepage.  Only treat as login wall when the title
    # explicitly indicates a login prompt; a plain "facebook" title without
    # additional login cues is no longer sufficient since Facebook may return
    # a 400 error with a generic title.
    if host.endswith(("facebook.com", "fb.com")) and title_norm in (
        "log in to facebook", "log into facebook", "facebook – log in or sign up"
    ):
        return True
    # A bare "facebook" title is no longer classified as a login wall; the
    # caller (_research_profile) will handle the 400‑retry logic separately.
    if host.endswith(("facebook.com", "fb.com")) and title_norm == "facebook":
        # If the body is very short (likely an error shell), still flag it.
        if len(body) <= 30:
            return True
    if host.endswith("linkedin.com") and title_norm in ("", "linkedin", "sign in | linkedin", "login | linkedin"):
        return True
    return False


def _extract_meta(html):
    soup = BeautifulSoup(html, "lxml")
    data = {"title": "", "og_title": "", "description": "", "og_description": "", "og_url": ""}
    if soup.title:
        data["title"] = re.sub(r"\s+", " ", soup.title.get_text(" ", strip=True))[:220]
    for key in ("og:title", "og:description", "og:url"):
        tag = soup.find("meta", attrs={"property": key})
        if tag and tag.get("content"):
            data[key.replace("og:", "og_")] = re.sub(r"\s+", " ", tag["content"]).strip()[:500]
    desc = soup.find("meta", attrs={"name": "description"})
    if desc and desc.get("content"):
        data["description"] = re.sub(r"\s+", " ", desc["content"]).strip()[:500]
    return data


def _parse_metrics(text):
    metrics = {}
    for value, label in FOLLOWER_RE.findall(text or ""):
        label = label.lower()
        key = {
            "follower": "followers", "followers": "followers",
            "likes": "likes", "liked by": "likes",
            "subscribers": "subscribers", "subscriber": "subscribers",
            "posts": "posts", "following": "following",
        }.get(label)
        if key and key not in metrics:
            metrics[key] = value.replace(" ", "").strip()
    return metrics


def _youtube_channel_id(html, url):
    if "youtube.com/channel/" in url:
        return _handle(url)
    patterns = (
        r'"channelId":"(UC[\w-]{20,})"',
        r'"externalId":"(UC[\w-]{20,})"',
        r'channel_id=(UC[\w-]{20,})',
        r'<meta itemprop="identifier" content="(UC[\w-]{20,})"',
    )
    for pattern in patterns:
        match = re.search(pattern, html or "")
        if match:
            return match.group(1)
    return ""


def _youtube_rss(channel_id):
    """Read YouTube's public channel RSS feed (latest videos, no API key)."""

    if not channel_id:
        return None
    cache_key = ("youtube-rss", channel_id)
    cached = get(cache_key)
    if cached is not None:
        return cached
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    try:
        response = httpx.get(url, headers=HEADERS, timeout=12.0, follow_redirects=True)
        response.raise_for_status()
        root = ET.fromstring(response.text)
    except Exception as error:
        logger.info("YouTube RSS failed for %s: %s", channel_id, error)
        result = {"status": "failed", "error": str(error)[:160]}
        cache_set(cache_key, result, ttl_seconds=300)
        return result

    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
        "media": "http://search.yahoo.com/mrss/",
        "yt2": "http://www.youtube.com/xml/schemas/2015",
    }
    title = root.findtext("atom:title", default="", namespaces=ns)
    author = root.findtext("atom:author/atom:name", default="", namespaces=ns)
    entries = []
    for entry in root.findall("atom:entry", ns)[:6]:
        stats = entry.find("media:group/media:community/media:statistics", ns)
        entries.append({
            "title": (entry.findtext("atom:title", default="", namespaces=ns) or "")[:180],
            "url": entry.findtext("atom:link", default="", namespaces=ns) or "",
            "published": entry.findtext("atom:published", default="", namespaces=ns) or "",
            "views": stats.get("views") if stats is not None else None,
        })
    result = {
        "status": "success",
        "channel_id": channel_id,
        "channel_title": title,
        "author": author,
        "feed_url": url,
        "videos": entries,
    }
    cache_set(cache_key, result, ttl_seconds=1800)
    return result


def _research_profile(url, source):
    collected_at = _utcnow()
    profile = {
        "platform": _platform(url),
        "url": url,
        "handle": _handle(url),
        "source": source,
        "status": "unavailable",
        "accessible": False,
        "login_walled": False,
        "title": "",
        "description": "",
        "metrics": {},
        "metrics_source": None,
        "recent_videos": [],
        "rss_feed": None,
        "profile_links": [],
        "collected_at": collected_at,
        "notes": [],
    }

    page = fetch_html(url, timeout=2.5)
    if page.get("status") != "success" and profile["platform"] == "Facebook":
        # Facebook sometimes returns HTTP 400 unless standard browser navigation
        # headers are present. Retry once with ordinary public navigation headers.
        page = fetch_html(
            url,
            use_cache=False,
            timeout=2.5,
            headers={
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Site": "none",
                "Sec-Fetch-User": "?1",
                "Upgrade-Insecure-Requests": "1",
            },
        )
    if page.get("status") == "success":
        html_text = page.get("html") or ""
        final_url = page.get("final_url") or url
        meta = _extract_meta(html_text)
        title = meta.get("og_title") or meta.get("title") or ""
        description = meta.get("og_description") or meta.get("description") or ""
        try:
            soup = BeautifulSoup(html_text, "lxml")
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            visible = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))[:2500]
        except Exception:
            visible = ""
        walled = _login_wall(title, f"{description} {visible}", final_url)
        if walled and title.strip().lower() in GENERIC_PLATFORM_TITLES:
            # Generic "Instagram"/"Facebook" shell title carries no profile info.
            title = ""

        profile["title"] = title[:200]
        profile["description"] = description[:400]
        profile["login_walled"] = walled

        metric_haystack = " ".join([title, description, visible if not walled else ""])
        metrics = _parse_metrics(metric_haystack)
        if not walled:
            metrics.update({k: v for k, v in _parse_metrics(visible).items() if k not in metrics})

        # YouTube public RSS feed works even when the page is consent-walled.
        if profile["platform"] == "YouTube":
            channel_id = _youtube_channel_id(html_text, final_url)
            if not channel_id and "/watch" not in final_url:
                channel_id = _youtube_channel_id(html_text, url)
            rss = _youtube_rss(channel_id) if channel_id else None
            if rss:
                profile["rss_feed"] = rss.get("feed_url")
                if rss.get("status") == "success":
                    profile["recent_videos"] = rss.get("videos") or []
                    if rss.get("channel_title"):
                        profile["title"] = profile["title"] or rss["channel_title"]
                    profile["status"] = "public_feed"
                    profile["accessible"] = True
                    profile["metrics_source"] = "public_youtube_rss_feed"
                    profile["notes"].append(
                        "Channel title and latest uploads collected from YouTube's public RSS feed."
                    )
                else:
                    profile["notes"].append(f"YouTube RSS feed unavailable: {rss.get('error')}")
            if not profile["accessible"]:
                if metrics:
                    profile["status"] = "public_metadata"
                    profile["accessible"] = True
                    profile["metrics_source"] = "public_page_metadata"
                elif walled:
                    profile["status"] = "login_wall"
                    profile["notes"].append(
                        "Public page shows a consent/login wall; no content or metrics extracted."
                    )
                else:
                    profile["status"] = "public_page"
                    profile["accessible"] = True
                    profile["notes"].append("Public page fetched but no follower metrics were exposed.")
        else:
            if walled:
                if metrics:
                    profile["status"] = "public_metadata"
                    profile["accessible"] = True
                    profile["metrics_source"] = "public_page_metadata"
                    profile["notes"].append(
                        "Profile is login-walled; only publicly exposed metadata was recorded."
                    )
                else:
                    profile["status"] = "login_wall"
                    profile["notes"].append(
                        "Profile content requires login. The agent does not log in or bypass "
                        "authentication, so follower counts and posts were not collected."
                    )
            elif metrics or title or description:
                profile["status"] = "public_metadata"
                profile["accessible"] = True
                profile["metrics_source"] = "public_page_metadata"
            else:
                profile["status"] = "public_page"
                profile["accessible"] = True
                profile["notes"].append("Public page fetched; limited structured metadata available.")
        profile["metrics"] = metrics
    else:
        error = page.get("error") or "Fetch failed"
        profile["status"] = "unavailable"
        profile["notes"].append(f"Public page could not be fetched: {error}")

    return profile


def research_social(business_name, seed_profiles=None, matches=None, search_results=None):
    """Research public social profiles for the business. Never raises."""

    collected_at = _utcnow()
    tokens = _name_tokens(business_name)
    targets, order = {}, []

    def add(url, source):
        cleaned = _clean_url(url)
        if not cleaned:
            return
        # Skip individual posts/videos as profile targets
        if "youtube.com/watch" in cleaned or "/p/" in cleaned or "/reel/" in cleaned or "/status/" in cleaned:
            return
        if cleaned in targets:
            sources = targets[cleaned]["sources"]
            if source not in sources:
                sources.append(source)
            return
        targets[cleaned] = {"url": cleaned, "sources": [source], "platform": _platform(cleaned)}
        order.append(cleaned)

    for match in matches or []:
        website = match.get("website") or ""
        if website and is_social_url(website):
            add(website, f"Google Maps website field ({match.get('name') or 'location'})")
    for profile in seed_profiles or []:
        if isinstance(profile, dict) and profile.get("url"):
            add(profile["url"], profile.get("source") or "Business website / linked profile")
    for item in search_results or []:
        url = item.get("url") or ""
        host = domain_of(url)
        if not host or not is_social_domain(host):
            continue
        text_for_match = " ".join([item.get("title") or "", item.get("snippet") or "", url])
        if _matches_business(url, text_for_match, tokens):
            add(url, f"Web search result ({item.get('query') or 'social search'})")

    targets_list = [targets[url] for url in order[:MAX_PROFILES]]
    profiles = []
    if targets_list:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {
                pool.submit(_research_profile, target["url"], ", ".join(target["sources"][:2])): target
                for target in targets_list
            }
            for future in as_completed(futures):
                target = futures[future]
                try:
                    profile = future.result()
                except Exception as error:  # pragma: no cover - defensive
                    profile = {
                        "platform": target["platform"], "url": target["url"],
                        "handle": _handle(target["url"]), "source": target["sources"][0],
                        "status": "unavailable", "accessible": False, "login_walled": False,
                        "title": "", "description": "", "metrics": {},
                        "metrics_source": None, "recent_videos": [], "rss_feed": None,
                        "profile_links": [], "collected_at": collected_at,
                        "notes": [f"Research failed: {error}"],
                    }
                profile["sources"] = target["sources"]
                profiles.append(profile)
    # Keep stable ordering by input order
    order_index = {url: index for index, url in enumerate(order)}
    profiles.sort(key=lambda p: order_index.get(p["url"], 999))

    status_counts = {}
    for profile in profiles:
        status_counts[profile["status"]] = status_counts.get(profile["status"], 0) + 1

    return {
        "business": business_name,
        "collected_at": collected_at,
        "profiles": profiles,
        "profile_count": len(profiles),
        "status_counts": status_counts,
        "platforms": sorted({p["platform"] for p in profiles}),
        "policy_notes": [
            "Only public profile pages and public RSS feeds were inspected.",
            "No login, sign-up, CAPTCHA bypass or private API was used.",
        ],
        "status": "success" if profiles else "no_profiles_found",
    }
