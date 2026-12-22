"""Free public web search via ddgs (DuckDuckGo) with an HTML fallback."""

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup

from app.services.cache import get, set as cache_set

logger = logging.getLogger(__name__)

SEARCH_TTL = 30 * 60
MIN_INTERVAL_SECONDS = 0.0
# Fast public engines that respond reliably through ddgs' HTTP client.
FAST_BACKENDS = "yahoo,startpage,brave,duckduckgo"
# Never let a single slow search engine hold up the whole research pipeline.
SEARCH_BATCH_DEADLINE = 2.5

_rate_lock = threading.Lock()
_last_call = {"ts": 0.0}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

SOCIAL_DOMAINS = (
    "facebook.com", "instagram.com", "twitter.com", "x.com", "linkedin.com",
    "youtube.com", "youtu.be", "tiktok.com", "wa.me", "whatsapp.com",
    "pinterest.com", "threads.net", "snapchat.com", "t.me",
)
DIRECTORY_DOMAINS = (
    "dnb.com", "wheree.com", "justdial.com", "indiamart.com", "yelp.com",
    "tripadvisor.com", "yellowpages", "sulekha.com", "tradeindia.com",
    "exportersindia.com", "zaubacorp.com", "tofler.in", "thecompanycheck.com",
    "ambitionbox.com", "glassdoor.com", "glassdoor.co.in", "indeed.com",
    "practo.com", "zomato.com", "swiggy.com", "makemytrip.com", "goibibo.com",
    "booking.com", "agoda.com", "trivago.com", "mapquest.com", "bbb.org",
    "trustpilot.com", "g2.com", "capterra.com", "clutch.co", "goodfirms.co",
    "wikipedia.org", "crunchbase.com", "bizapedia.com", "manta.com",
    "opencorporates.com", "facebook.com", "justdial", "99acres.com",
    "magicbricks.com", "olx.in", "quikr.com", "bing.com", "google.com",
    "wikiname", "yellow.place", "bizapedia", "companydetails.in",
    "gstsearch.in", "knowyourgst.com", "quickcompany.in", "mca.gov.in",
    "gst.gov.in", "indiafilings.com", "registrationwala.com", "taxheal.com",
    "signalhire.com", "zoominfo.com", "rocketreach.co", "apollo.io",
    "yelu.in", "findglocal.com", "storeboard.com", "yellowpages.co.in",
    "helloprofits", "bizcommunity", "cybo.com", "tuugo.in", "indiabizclub.com",
    "exportersindia", "fibre2fashion.com", "textileinfomedia.com",
    "tradeindia", "made-in-india.com", "connect2india.com", "seair.co.in",
    "mykhana.com", "magicpin.in", "eazydiner.com", "dineout.co.in",
)
NEWS_DOMAINS = (
    "news.google.com", "bbc.com", "bbc.co.uk", "cnn.com", "reuters.com",
    "ndtv.com", "timesofindia.indiatimes.com", "hindustantimes.com",
    "thehindu.com", "economictimes.indiatimes.com", "business-standard.com",
    "livemint.com", "medium.com", "quora.com", "reddit.com", "youtube.com",
    "patrika.com", "amarujala.com", "news18.com", "zeenews.india.com",
    "jagran.com", "bhaskar.com",
)


def domain_of(url):
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return ""
    return host[4:] if host.startswith("www.") else host


def _matches_domain(host, domains):
    return any(host == d or host.endswith("." + d) for d in domains)


def is_social_domain(host):
    return _matches_domain((host or "").lower(), SOCIAL_DOMAINS)


def is_directory_domain(host):
    return _matches_domain((host or "").lower(), DIRECTORY_DOMAINS)


def is_news_domain(host):
    return _matches_domain((host or "").lower(), NEWS_DOMAINS)


def classify_url(url):
    host = domain_of(url)
    if not host:
        return "other"
    if host == "google.com" or host.endswith(".google.com"):
        return "google_maps" if "/maps" in url else "search_engine"
    if host == "search.google.com":
        return "google_maps"
    if is_social_domain(host):
        return "social"
    if is_directory_domain(host):
        return "directory"
    if is_news_domain(host):
        return "news"
    return "website"


def _polite_pause():
    with _rate_lock:
        now = time.time()
        wait = MIN_INTERVAL_SECONDS - (now - _last_call["ts"])
        if wait > 0:
            time.sleep(wait)
        _last_call["ts"] = time.time()


def _clean_result(item):
    url = (item.get("href") or item.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return None
    parsed = urlparse(url)
    if not parsed.hostname:
        return None
    return {
        "title": (item.get("title") or "").strip()[:220],
        "url": url,
        "snippet": (item.get("body") or item.get("snippet") or "").strip()[:400],
        "domain": domain_of(url),
    }


def _ddgs_search(query, max_results):
    from ddgs import DDGS

    raw = []
    try:
        # Explicit fast engines (ddgs disables its "google" backend, and
        # "auto" waits on slow engines). With a 2s cap most queries return
        # in ~1.2-2s once enough results are collected.
        raw = DDGS(timeout=2).text(
            query, max_results=max_results, backend=FAST_BACKENDS,
        )
    except Exception as error:
        logger.info("DDGS fast backends failed for %r: %s", query, error)
    if not raw:
        try:
            raw = DDGS(timeout=1.2).text(query, max_results=max_results, backend="auto")
        except Exception as error:
            logger.info("DDGS auto fallback failed for %r: %s", query, error)
            raw = []
    results = []
    for item in raw or []:
        cleaned = _clean_result(item)
        if cleaned:
            results.append(cleaned)
    return results


def _ddg_html_search(query, max_results):
    """Fallback: parse DuckDuckGo's lightweight HTML results page."""

    _polite_pause()
    response = httpx.get(
        "https://html.duckduckgo.com/html/",
        params={"q": query},
        headers=HEADERS,
        timeout=2.5,
        follow_redirects=True,
    )
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")
    results = []
    for block in soup.select(".result"):
        link = block.select_one(".result__a")
        if not link or not link.get("href"):
            continue
        href = link["href"].strip()
        if href.startswith("//"):
            href = "https:" + href
        if "uddg=" in href:
            query_string = urlparse(href).query
            target = parse_qs(query_string).get("uddg", [""])[0]
            if target:
                href = unquote(target)
        snippet_node = block.select_one(".result__snippet")
        cleaned = _clean_result({
            "title": link.get_text(" ", strip=True),
            "href": href,
            "body": snippet_node.get_text(" ", strip=True) if snippet_node else "",
        })
        if cleaned and all(r["url"] != cleaned["url"] for r in results):
            results.append(cleaned)
        if len(results) >= max_results:
            break
    return results


def web_search(query, max_results=6):
    """Search the public web. Cached and rate limited. Never raises."""

    query = (query or "").strip()
    if not query:
        return {"query": query, "results": [], "status": "failed", "error": "Empty query"}

    max_results = max(1, min(int(max_results), 10))
    cache_key = ("websearch", query.lower(), max_results)
    cached = get(cache_key)
    if cached is not None:
        return cached

    errors = []
    results, source = [], None
    for method, label in ((_ddgs_search, "ddgs"), (_ddg_html_search, "duckduckgo-html")):
        if source is not None:
            break
        try:
            _polite_pause()
            results = method(query, max_results)
            source = label
            if not results:
                source = None
                errors.append(f"{label}: no results")
        except Exception as error:
            errors.append(f"{label}: {error}")
            logger.info("Web search method %s failed for %r: %s", label, query, error)

    if source is not None:
        result = {"query": query, "results": results, "status": "success", "source": source}
    else:
        result = {
            "query": query, "results": [], "status": "failed",
            "error": "; ".join(errors)[:300] or "Search failed",
        }

    ttl = SEARCH_TTL if result["status"] == "success" else 120
    cache_set(cache_key, result, ttl_seconds=ttl)
    return result


def search_many(queries, max_results=4, limit=6):
    """Run several searches in parallel, dedupe by URL, and flatten results."""

    unique_queries, seen_queries = [], set()
    for query in queries or []:
        query = str(query or "").strip()
        if not query or query.lower() in seen_queries:
            continue
        seen_queries.add(query.lower())
        unique_queries.append(query)
        if len(unique_queries) >= limit:
            break

    if not unique_queries:
        return {"queries": [], "results": [], "errors": [], "status": "no_results"}

    pool = ThreadPoolExecutor(
        max_workers=min(12, len(unique_queries)), thread_name_prefix="search"
    )
    future_to_query = {
        pool.submit(web_search, query, max_results): query for query in unique_queries
    }
    done, not_done = wait(future_to_query, timeout=SEARCH_BATCH_DEADLINE)
    for future in not_done:
        future.cancel()
    # Don't block on slow engines; their threads finish in the background.
    pool.shutdown(wait=False)

    flat, seen_urls, errors = [], set(), []
    for future in done:
        query = future_to_query[future]
        try:
            response = future.result()
        except Exception as error:
            errors.append({"query": query, "error": str(error)[:200]})
            continue
        if response.get("status") != "success":
            errors.append({"query": query, "error": response.get("error")})
            continue
        for item in response.get("results", []):
            normalized = item["url"].split("#")[0].rstrip("/")
            if normalized in seen_urls:
                continue
            seen_urls.add(normalized)
            flat.append({**item, "query": query})
    return {
        "queries": unique_queries,
        "results": flat,
        "errors": errors,
        "status": "success" if flat else ("failed" if errors else "no_results"),
    }
