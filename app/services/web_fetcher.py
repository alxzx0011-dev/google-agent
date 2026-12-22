"""Safe public web fetching: HTML pages (HTTPX + optional Playwright) and images."""

import ipaddress
import logging
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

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

IMAGE_ACCEPT = "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"
BLOCKED_IMAGE_TYPES = (
    "image/svg+xml", "image/x-icon", "image/vnd.microsoft.icon",
)
MAX_IMAGE_BYTES = 3_000_000
IMAGE_TIMEOUT = 5.0
MAX_IMAGE_REDIRECTS = 4
REDIRECT_STATUSES = (301, 302, 303, 307, 308)

_pw_lock = threading.Lock()
_pw_state = {"calls": 0, "errors": 0}

# DNS checks can hang for 10s+ on dead domains; cap them with a short timeout
# and cache results so the same host is never resolved twice in one run.
_dns_cache = {}
_dns_lock = threading.Lock()
_dns_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="dns")
DNS_TIMEOUT_SECONDS = 1.0
DNS_CACHE_TTL = 300
DNS_FAIL_TTL = 60


def reset_playwright_budget():
    with _pw_lock:
        _pw_state["calls"] = 0
        _pw_state["errors"] = 0


def playwright_usage():
    with _pw_lock:
        return dict(_pw_state)


def _host_resolves_public(host):
    """Resolve a hostname with a short timeout; cache the verdict."""

    now = time.time()
    with _dns_lock:
        cached = _dns_cache.get(host)
        if cached and cached[1] > now:
            return cached[0]

    allowed = True
    try:
        infos = _dns_pool.submit(socket.getaddrinfo, host, None).result(
            timeout=DNS_TIMEOUT_SECONDS
        )
    except Exception:
        # DNS failure or timeout: block the dead host instead of letting a
        # later HTTP request hang for 10-40 seconds.
        allowed = False
        infos = []
        ttl = DNS_FAIL_TTL
    else:
        ttl = DNS_CACHE_TTL

    if allowed:
        for info in infos or []:
            try:
                address = ipaddress.ip_address(info[4][0])
            except (ValueError, IndexError, TypeError):
                continue
            if (
                address.is_private or address.is_loopback or address.is_link_local
                or address.is_reserved or address.is_multicast or address.is_unspecified
            ):
                allowed = False
                break

    now = time.time()
    with _dns_lock:
        if len(_dns_cache) > 1000:
            _dns_cache.clear()
        _dns_cache[host] = (allowed, now + ttl)
    return allowed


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
    return _host_resolves_public(host)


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


def _check_public_url(url):
    """Raise ValueError when a URL is not safe to fetch."""

    problem = validate_public_url(url)
    if problem:
        raise ValueError(problem)


def _image_request_headers(url):
    parsed = urlparse(url)
    return {
        **HEADERS,
        "Accept": IMAGE_ACCEPT,
        "Referer": f"{parsed.scheme}://{parsed.netloc}/",
    }


def _validate_image_type(content_type):
    """Return a clean raster image MIME type, or raise ValueError."""

    mime_type = (content_type or "").split(";")[0].strip().lower()
    if not mime_type.startswith("image/") or mime_type in BLOCKED_IMAGE_TYPES:
        raise ValueError("Not a supported image")
    return mime_type


def _read_image_body(response, max_bytes):
    """Read a response body while enforcing the image size limit."""

    try:
        declared_size = int(response.headers.get("content-length") or 0)
    except ValueError:
        declared_size = 0
    if declared_size > max_bytes:
        raise ValueError("Image too large")

    chunks, total_size = [], 0
    for chunk in response.iter_bytes():
        if not chunk:
            continue
        total_size += len(chunk)
        if total_size > max_bytes:
            raise ValueError("Image too large")
        chunks.append(chunk)

    if not chunks:
        raise ValueError("Empty image")
    return b"".join(chunks)


def _download_image(client, url, max_bytes):
    """Fetch one image hop. Returns (content, content_type, redirect_url)."""

    _check_public_url(url)
    with client.stream("GET", url, headers=_image_request_headers(url)) as response:
        if response.status_code in REDIRECT_STATUSES:
            location = response.headers.get("location")
            if not location:
                raise ValueError("Bad redirect")
            return None, "", urljoin(url, location)
        if response.status_code >= 400:
            raise ValueError(f"HTTP {response.status_code}")

        content_type = _validate_image_type(response.headers.get("content-type"))
        content = _read_image_body(response, max_bytes)
        return content, content_type, None


def fetch_public_image(url, timeout=IMAGE_TIMEOUT, max_bytes=MAX_IMAGE_BYTES):
    """Safely download a public raster image. Returns (bytes, content_type)."""

    _check_public_url(url)
    current_url = url

    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        for _ in range(MAX_IMAGE_REDIRECTS):
            content, content_type, redirected_url = _download_image(
                client, current_url, max_bytes,
            )
            if redirected_url is None:
                return content, content_type
            current_url = redirected_url

    raise ValueError("Too many redirects")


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
