"""HTTP fetching: HTTPX + BeautifulSoup first, lazy Playwright only if needed."""

import ipaddress
import logging
import socket
import threading
import time
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from app.services.cache import get, set as cache_set

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

MAX_TEXT_LENGTH = 15000
MAX_HTML_BYTES = 2_500_000
HTML_TTL = 600
FAILURE_TTL = 120
PLAYWRIGHT_LIMIT = 3
ALLOWED_CONTENT_TYPES = (
    "text/html", "application/xhtml", "text/xml", "application/xml",
    "application/json", "text/plain",
)

_pw_lock = threading.Lock()
_pw_state = {"calls": 0, "errors": 0}


def reset_playwright_budget():
    with _pw_lock:
        _pw_state["calls"] = 0
        _pw_state["errors"] = 0


def playwright_usage():
    with _pw_lock:
        return dict(_pw_state)


def _is_public_host(hostname):
    """Reject localhost and private/link-local targets (basic SSRF guard)."""

    host = (hostname or "").strip("[]").lower().rstrip(".")
    if not host:
        return False
    if host in ("localhost", "localhost.localdomain") or host.endswith(
        (".local", ".internal", ".localhost", ".home", ".lan")
    ):
        return False
    try:
        literal = ipaddress.ip_address(host)
        return not (
            literal.is_private or literal.is_loopback or literal.is_link_local
            or literal.is_reserved or literal.is_multicast or literal.is_unspecified
        )
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        # Let the HTTP client surface the DNS error; the address is not local.
        return True
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if (
            address.is_private or address.is_loopback or address.is_link_local
            or address.is_reserved or address.is_multicast or address.is_unspecified
        ):
            return False
    return True


def validate_public_url(url):
    """Return an error string when a URL is not a safe public http(s) URL."""

    if not isinstance(url, str) or not url.strip():
        return "Empty URL"
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return "Not an http(s) URL"
    if not _is_public_host(parsed.hostname):
        return "Refusing to fetch a non-public address"
    return None


def fetch_html(url, use_cache=True, max_bytes=MAX_HTML_BYTES, timeout=8.0, headers=None):
    """Download an HTML page with httpx. Results (including failures) are cached."""

    key = ("html", url)
    if use_cache:
        cached = get(key)
        if cached is not None:
            return cached

    problem = validate_public_url(url)
    if problem:
        result = {"url": url, "status": "failed", "error": problem}
        cache_set(key, result, ttl_seconds=FAILURE_TTL)
        return result

    started = time.time()
    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=timeout,
            headers={**HEADERS, **(headers or {})},
            max_redirects=6,
        ) as client:
            with client.stream("GET", url) as response:
                final_url = str(response.url)
                status_code = response.status_code
                content_type = (response.headers.get("content-type") or "").lower()

                final_host = urlparse(final_url).hostname
                if not _is_public_host(final_host):
                    result = {
                        "url": url, "final_url": final_url, "status": "failed",
                        "error": "Redirected to a non-public address",
                    }
                elif status_code >= 400:
                    result = {
                        "url": url, "final_url": final_url, "status": "failed",
                        "status_code": status_code,
                        "error": f"HTTP {status_code}",
                    }
                elif content_type and not any(
                    content_type.startswith(kind) for kind in ALLOWED_CONTENT_TYPES
                ):
                    result = {
                        "url": url, "final_url": final_url, "status": "failed",
                        "status_code": status_code,
                        "error": f"Unsupported content type: {content_type.split(';')[0]}",
                    }
                else:
                    chunks, total, truncated = [], 0, False
                    for chunk in response.iter_bytes():
                        if not chunk:
                            continue
                        remaining = max_bytes - total
                        if remaining <= 0:
                            truncated = True
                            break
                        if len(chunk) > remaining:
                            chunks.append(chunk[:remaining])
                            total = max_bytes
                            truncated = True
                            break
                        chunks.append(chunk)
                        total += len(chunk)
                    raw = b"".join(chunks)
                    encoding = response.charset_encoding or "utf-8"
                    try:
                        html_text = raw.decode(encoding, errors="replace")
                    except LookupError:
                        html_text = raw.decode("utf-8", errors="replace")
                    result = {
                        "url": url,
                        "final_url": final_url,
                        "status": "success",
                        "status_code": status_code,
                        "content_type": content_type.split(";")[0],
                        "html": html_text,
                        "bytes": len(raw),
                        "truncated": truncated,
                        "elapsed_ms": int((time.time() - started) * 1000),
                    }
    except httpx.TimeoutException:
        result = {"url": url, "status": "failed", "error": "Request timed out"}
    except httpx.TooManyRedirects:
        result = {"url": url, "status": "failed", "error": "Too many redirects"}
    except httpx.HTTPError as error:
        result = {"url": url, "status": "failed", "error": f"Request failed: {error}"}
    except Exception as error:  # pragma: no cover - defensive
        result = {"url": url, "status": "failed", "error": f"Request failed: {error}"}

    ttl = HTML_TTL if result.get("status") == "success" else FAILURE_TTL
    cache_set(key, result, ttl_seconds=ttl)
    return result


def _make_soup(html, parser="lxml"):
    try:
        return BeautifulSoup(html, parser)
    except Exception:
        return BeautifulSoup(html, "html.parser")


def fetch_page(url, use_cache=True):
    """Return the visible text and title of a public web page."""

    page = fetch_html(url, use_cache=use_cache)
    if page.get("status") != "success":
        return page

    try:
        soup = _make_soup(page["html"])
        for tag in soup(["script", "style", "noscript", "nav", "footer", "svg"]):
            tag.decompose()
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        h1 = " ".join(
            node.get_text(" ", strip=True) for node in soup.find_all("h1")[:3]
        ).strip()
        meta_desc = ""
        meta = soup.find("meta", attrs={"name": "description"}) or soup.find(
            "meta", attrs={"property": "og:description"}
        )
        if meta and meta.get("content"):
            meta_desc = meta["content"].strip()
        text = soup.get_text(" ", strip=True)
        return {
            "url": url,
            "final_url": page.get("final_url", url),
            "title": title,
            "h1": h1,
            "meta_description": meta_desc,
            "text": text[:MAX_TEXT_LENGTH],
            "status": "success",
        }
    except Exception as error:
        return {"url": url, "status": "failed", "error": f"Could not parse page: {error}"}


def needs_js_rendering(page):
    """Heuristic: is the page an empty JS shell that needs a real browser?"""

    if not isinstance(page, dict) or page.get("status") != "success":
        return False
    html = page.get("html") or ""
    if not html:
        return False
    try:
        soup = _make_soup(html)
        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()
        text = soup.get_text(" ", strip=True)
    except Exception:
        text = ""

    lowered_html = html.lower()
    lowered_text = text.lower()

    if "enable javascript" in lowered_text and len(text) < 800:
        return True
    if len(text) >= 450:
        return False

    shell_markers = (
        'id="root"', "id='root'", 'id="app"', "id='app'", "__next_data__",
        "ng-app", "data-reactroot", "window.__nuxt__", 'id="__next"',
    )
    if any(marker in lowered_html for marker in shell_markers) and len(text) < 450:
        return True
    script_count = lowered_html.count("<script")
    if len(text) < 120 and script_count >= 3:
        return True
    return False


def playwright_fetch(url, timeout_ms=12000):
    """Render a single public page with headless Chromium (budgeted, lazy)."""

    problem = validate_public_url(url)
    if problem:
        return {"url": url, "status": "failed", "error": problem, "used_playwright": True}

    key = ("html-pw", url)
    cached = get(key)
    if cached is not None:
        return cached

    with _pw_lock:
        if _pw_state["calls"] >= PLAYWRIGHT_LIMIT:
            return {
                "url": url, "status": "skipped", "used_playwright": False,
                "error": "JavaScript rendering budget reached for this run",
            }
        _pw_state["calls"] += 1

    started = time.time()
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
            )
            try:
                context = browser.new_context(
                    user_agent=HEADERS["User-Agent"],
                    locale="en-US",
                    viewport={"width": 1280, "height": 900},
                )
                page = context.new_page()

                def _route(route):
                    if route.request.resource_type in ("image", "media", "font"):
                        route.abort()
                    else:
                        route.continue_()

                page.route("**/*", _route)
                response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                try:
                    page.wait_for_load_state("networkidle", timeout=2500)
                except Exception:
                    pass
                page.wait_for_timeout(800)
                html_text = page.content()
                final_url = page.url or url
                status_code = response.status if response else 200
            finally:
                browser.close()

        result = {
            "url": url,
            "final_url": final_url,
            "status": "success",
            "status_code": status_code,
            "html": html_text,
            "used_playwright": True,
            "elapsed_ms": int((time.time() - started) * 1000),
        }
        cache_set(key, result, ttl_seconds=HTML_TTL)
        return result
    except Exception as error:
        with _pw_lock:
            _pw_state["errors"] += 1
        logger.warning("Playwright render failed for %s: %s", url, error)
        result = {
            "url": url, "status": "failed", "used_playwright": True,
            "error": f"Browser render failed: {str(error)[:180]}",
        }
        cache_set(key, result, ttl_seconds=FAILURE_TTL)
        return result


def smart_fetch_html(url, allow_playwright=True, timeout=8.0):
    """Fetch a page with httpx; use Playwright only when JS rendering is needed."""

    page = fetch_html(url, timeout=timeout)
    if page.get("status") == "success":
        if allow_playwright and needs_js_rendering(page):
            rendered = playwright_fetch(url)
            if rendered.get("status") == "success":
                rendered["needs_javascript"] = True
                return rendered
            page = dict(page)
            page["needs_javascript"] = True
        return page

    error_text = (page.get("error") or "").lower()
    # Never burn a browser on DNS failures / non-existent domains.
    if allow_playwright and not any(
        marker in error_text
        for marker in ("name or service", "nodename", "no address", "unsupported content type",
                       "non-public", "timed out")
    ):
        rendered = playwright_fetch(url)
        if rendered.get("status") == "success":
            rendered["needs_javascript"] = True
            return rendered

    return page
