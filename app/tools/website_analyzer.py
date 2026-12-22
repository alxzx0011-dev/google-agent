"""Official website discovery and crawling: about text, images, contacts and products."""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from app.services.web_fetcher import (
    fetch_html, needs_js_rendering, smart_fetch_html, validate_public_url,
)
from app.tools.business_details import _meta, _schema, extract_business_details, is_social_url
from app.tools.web_search import (
    classify_url, domain_of, is_directory_domain, is_news_domain, is_social_domain,
)

logger = logging.getLogger(__name__)

MAX_PAGES = 4
MAX_PRODUCTS = 30
MAX_TEXT_PER_PAGE = 5000
MAX_PAGE_BYTES_TEXT = 12000
MAX_IMAGES_PER_PAGE = 10
MAX_IMAGES_TOTAL = 8
MAX_PAGE_HEADINGS = 8
MIN_IMAGE_DIMENSION = 55

UNSAFE_IMAGE_PREFIXES = ("data:", "blob:", "javascript:", "#")
UNSAFE_IMAGE_EXTENSIONS = (".svg", ".ico")
BAD_IMAGE_HINTS = (
    "sprite", "pixel", "tracking", "1x1", "spacer", "blank.gif",
    "transparent.png", "placeholder", "favicon", "loader", "loading",
    "emoji", "gravatar",
)
IMAGE_TAG_ATTRIBUTES = ("src", "data-src", "data-lazy-src", "data-original")
NAVIGATION_TAGS = (
    "script", "style", "noscript", "svg", "template", "nav",
    "header", "footer", "aside", "form",
)

NAME_STOPWORDS = {
    "the", "and", "for", "with", "from", "pvt", "private", "ltd", "limited", "llp",
    "inc", "co", "company", "india", "indian", "official", "website", "near", "best",
    "top", "shop", "store", "online", "services", "service", "solutions", "group",
    "enterprises", "enterprise", "traders", "trading", "export", "exports", "luxury",
    "in", "of", "at", "by", "a", "an", "new", "old", "and", "&",
}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
PHONE_TEL_RE = re.compile(r"^\+?[\d\s().\-]{8,18}$")
IN_PHONE_RE = re.compile(r"(?:\+?91[\s\-]?)?[6-9]\d{9}\b")
INTL_PHONE_RE = re.compile(r"\+\d{1,3}[\s.\-]?(?:\(?\d{2,5}\)?[\s.\-]?){1,4}\d{2,5}")
GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]\b")
PRICE_RE = re.compile(
    r"(?:₹|Rs\.?|INR|\$|€|£|USD)\s?\d[\d,]*(?:\.\d{1,2})?"
    r"|\b\d[\d,]*(?:\.\d{1,2})?\s?(?:INR|USD|₹)\b",
    re.IGNORECASE,
)

PAGE_KEYWORDS = {
    "about": ("about", "about-us", "aboutus", "our-story", "who-we-are", "company"),
    "contact": ("contact", "contact-us", "contactus", "reach-us", "support"),
    "products": ("product", "products", "shop", "store", "collection", "collections",
                 "catalog", "catalogue", "category", "categories", "brands", "new-arrivals"),
    "login": ("login", "log-in", "signin", "sign-in", "member-login", "my-account", "account"),
    "register": ("register", "registration", "signup", "sign-up", "create-account"),
    "faq": ("faq", "faqs", "frequently-asked"),
    "blog": ("blog", "news", "press", "articles"),
    "terms": ("terms", "privacy", "policy", "shipping", "return", "refund"),
}
PAGE_PRIORITY = {"about": 1, "contact": 2, "products": 3, "login": 4, "register": 5,
                 "faq": 6, "blog": 7, "terms": 8}
SKIP_LINK_TOKENS = (
    "logout", "log-out", "add-to-cart", "add_to_cart", "cart?", "checkout", "wp-login",
    "wp-admin", "javascript:", "mailto:", "tel:", "whatsapp", "wa.me", "facebook.com",
    "instagram.com", "youtube.com", "twitter.com", "x.com", "linkedin.com",
    "pinterest.", "tiktok.com", ".pdf", ".jpg", ".jpeg", ".png", ".webp", ".svg",
    ".zip", ".mp4", ".css", ".js", ".xml", "#", "share=", "replytocom",
)
FEATURE_PATTERNS = {
    "Login / account area": r"\b(log ?in|sign ?in|member login|my account)\b",
    "Registration / sign-up": r"\b(register|sign ?up|create (an )?account|new account)\b",
    "Shopping cart": r"\b(add to cart|view cart|shopping cart|your cart)\b",
    "Online checkout / orders": r"\b(checkout|place order|order now|buy now)\b",
    "Wishlist / favourites": r"\b(wishlist|wish list|favourites?|saved items)\b",
    "Product search": r"\b(search products|search our|search the store|search for products)\b",
    "WhatsApp contact / chat": r"(wa\.me|whatsapp\.com|chat on whatsapp|whatsapp us|\bwhatsapp\b)",
    "Contact / enquiry form": r"\b(send (us )?(a )?message|enquiry form|contact form|submit enquiry|get in touch)\b",
    "Newsletter subscription": r"\b(newsletter|subscribe to|subscribe now)\b",
    "Online booking / appointments": r"\b(book (now|an? appointment)|reserve now|reservation|appointment)\b",
    "Customer reviews / testimonials": r"\b(customer reviews?|testimonials?|write a review|rated by)\b",
    "Blog / news section": r"\b(blog|latest news|articles|press release)\b",
    "Live chat": r"\b(live chat|chat with us|chat now)\b",
    "Store locator / branches": r"\b(store locator|find a store|our stores|our branches|find us)\b",
    "Payment gateway / online payment": r"\b(pay online|payment gateway|razorpay|payu|stripe|paypal|instamojo|cash on delivery|cod available)\b",
    "Multi-language support": r"\b(english|हिन्दी|hindi|français|español|deutsch)\b",
}
TECH_PATTERNS = (
    ("Shopify", r"cdn\.shopify\.com|shopify\.theme|myshopify\.com"),
    ("WooCommerce", r"woocommerce"),
    ("WordPress", r"wp-content|wp-includes"),
    ("Wix", r"wixstatic\.com|wix\.com|wix-code"),
    ("Squarespace", r"squarespace\.com|static1\.squarespace"),
    ("Magento", r"magento|mage/cookies"),
    ("Next.js", r"__next_data__|/_next/static"),
    ("React", r"data-reactroot|react\.production|reactdom"),
    ("DotPe / GoKwik", r"dotpe\.in|gokwik|shopify-checkout|shopify_pay"),
    ("Razorpay", r"razorpay"),
    ("Google Analytics / GTM", r"googletagmanager\.com|gtag\(|google-analytics\.com"),
    ("Cloudflare", r"cloudflare\.com|cf-ray|__cf_chl"),
    ("Meta Pixel", r"connect\.facebook\.net|fbq\("),
    ("WhatsApp widget", r"wa\.me|api\.whatsapp\.com"),
)


def _text(value, limit=None):
    if not isinstance(value, str):
        return ""
    value = re.sub(r"\s+", " ", value).strip()
    return value[:limit] if limit else value


def _normalize_page_url(url):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    path = parsed.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query = parsed.query
    if query and re.search(r"(add-to-cart|add_to_cart|replytocom|share=)", query, re.I):
        return ""
    if len(query) > 120:
        query = ""
    return f"{parsed.scheme}://{parsed.netloc.lower()}{path}" + (f"?{query}" if query else "")


def _site_root(url):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def business_tokens(business_name):
    words = re.findall(r"[a-z0-9]+", (business_name or "").lower())
    return [w for w in dict.fromkeys(words) if len(w) >= 2 and w not in NAME_STOPWORDS]


def _looks_like_business(text, tokens):
    hay = (text or "").lower()
    return [t for t in tokens if t in hay]


def _iter_jsonld(data):
    if isinstance(data, list):
        for item in data:
            yield from _iter_jsonld(item)
    elif isinstance(data, dict):
        yield data
        graph = data.get("@graph")
        if isinstance(graph, (list, dict)):
            yield from _iter_jsonld(graph)
        for key in ("hasPart", "mainEntity", "itemListElement", "isPartOf"):
            nested = data.get(key)
            if isinstance(nested, (list, dict)):
                yield from _iter_jsonld(nested)


def _types_of(node):
    types = node.get("@type", "")
    if isinstance(types, list):
        return [str(t).lower() for t in types]
    return [str(types).lower()]


def _price_from_offer(offer):
    if not isinstance(offer, dict):
        return {}
    offers = offer.get("offers") if "offers" in offer else offer
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    if not isinstance(offers, dict):
        return {}
    price = offers.get("price") or offers.get("lowPrice") or offers.get("highPrice")
    if isinstance(price, dict):
        price = price.get("value") or price.get("price")
    currency = offers.get("priceCurrency") or offers.get("currency")
    availability = offers.get("availability") or ""
    if isinstance(availability, str):
        availability = availability.rsplit("/", 1)[-1].replace("InStock", "In stock").replace("OutOfStock", "Out of stock")
    return {
        "price": _text(str(price)) if price not in (None, "") else "",
        "currency": _text(str(currency)).upper() if currency else "",
        "availability": _text(str(availability)),
    }


def _products_from_jsonld(soup, page_url):
    products = []
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except Exception:
            continue
        for node in _iter_jsonld(data):
            types = _types_of(node)
            if not any(t in ("product", "individualproduct", "productgroup", "someproducts") for t in types):
                continue
            name = _text(str(node.get("name") or ""), 140)
            if not name:
                continue
            offer = _price_from_offer(node)
            brand = node.get("brand")
            if isinstance(brand, dict):
                brand = brand.get("name")
            rating = node.get("aggregateRating") if isinstance(node.get("aggregateRating"), dict) else {}
            availability = offer.get("availability") or ""
            if not availability:
                raw_avail = node.get("offers")
                if isinstance(raw_avail, dict) and isinstance(raw_avail.get("availability"), str):
                    availability = raw_avail["availability"].rsplit("/", 1)[-1]
            products.append({
                "name": name,
                "price": offer.get("price", ""),
                "currency": offer.get("currency", ""),
                "availability": availability,
                "brand": _text(str(brand or ""), 60),
                "category": _text(str(node.get("category") or ""), 80),
                "description": _text(str(node.get("description") or ""), 240),
                "rating": _text(str(rating.get("ratingValue") or "")),
                "review_count": _text(str(rating.get("reviewCount") or rating.get("ratingCount") or "")),
                "source_url": page_url,
                "extraction": "json-ld",
            })
    return products


def _products_from_html(soup, page_url):
    """Heuristic product/price scraping from visible DOM (only clear product cards)."""

    products = []

    # itemprop=price nodes
    for node in soup.find_all(attrs={"itemprop": "price"})[:40]:
        value = node.get("content") or node.get_text(" ", strip=True)
        if not value:
            continue
        card = node.find_parent(["li", "article", "div", "section"]) or node
        name_node = card.find(["h1", "h2", "h3", "h4", "h5", "a"])
        name = _text(name_node.get_text(" ", strip=True) if name_node else "", 100)
        price_text = _text(value, 30)
        products.append({
            "name": name or f"Product priced {price_text}",
            "price": price_text,
            "currency": "",
            "availability": "",
            "brand": "", "category": "", "description": "",
            "rating": "", "review_count": "",
            "source_url": page_url,
            "extraction": "microdata",
        })

    card_pattern = re.compile(r"product|item-card|grid-product|product-card|card-product", re.I)
    checked = 0
    for node in soup.find_all(["li", "div", "article", "section"], class_=card_pattern):
        if checked >= 250 or len(products) >= 40:
            break
        checked += 1
        classes = " ".join(node.get("class") or []).lower()
        if any(bad in classes for bad in ("product-grid", "products-grid", "product-list", "collection")):
            continue
        card_text = _text(node.get_text(" ", strip=True), 220)
        if not (6 <= len(card_text) <= 180):
            continue
        match = PRICE_RE.search(card_text)
        if not match:
            continue
        heading = node.find(["h1", "h2", "h3", "h4", "h5", "h6"])
        name = _text(heading.get_text(" ", strip=True), 100) if heading else ""
        if not name:
            image = node.find("img")
            name = _text((image.get("alt") or "") if image else "", 100)
        if not name:
            name = _text(card_text[:match.start()].strip(" -|,:·"), 90)
        if not name:
            continue
        products.append({
            "name": name,
            "price": match.group(0).strip(),
            "currency": "",
            "availability": "",
            "brand": "", "category": "", "description": "",
            "rating": "", "review_count": "",
            "source_url": page_url,
            "extraction": "html-card",
        })
    return products


def _clean_phone(raw):
    digits = re.sub(r"\D", "", raw or "")
    if not (8 <= len(digits) <= 15):
        return ""
    return _text(raw, 30)


def _extract_contacts(soup, page_url, text):
    emails, phones, socials = [], [], []

    def add_phone(raw):
        cleaned = _clean_phone(raw)
        if not cleaned:
            return
        digits = re.sub(r"\D", "", cleaned)
        if any(re.sub(r"\D", "", existing).endswith(digits[-10:]) for existing in phones):
            return
        phones.append(cleaned)

    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        lowered = href.lower()
        if lowered.startswith("mailto:"):
            email = href.split(":", 1)[1].split("?")[0].strip().lower()
            if EMAIL_RE.fullmatch(email) and email not in emails:
                emails.append(email)
        elif lowered.startswith("tel:"):
            add_phone(href.split(":", 1)[1])
        elif lowered.startswith(("http://", "https://")):
            host = domain_of(href)
            if is_social_domain(host):
                clean = re.sub(r"[?#].*$", "", href).rstrip("/").lower()
                if clean and clean not in socials:
                    socials.append(clean)

    for match in EMAIL_RE.findall(text or ""):
        email = match.lower().strip(".")
        if email.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js")):
            continue
        if email.startswith(("user@", "name@", "email@", "example@")) or "example.com" in email:
            continue
        if email not in emails:
            emails.append(email)
        if len(emails) >= 6:
            break

    if len(phones) < 4:
        for match in IN_PHONE_RE.findall(text or ""):
            add_phone(match)
            if len(phones) >= 5:
                break
    if len(phones) < 3:
        for match in INTL_PHONE_RE.findall((text or "")[:6000]):
            add_phone(match)
            if len(phones) >= 4:
                break

    return emails[:5], phones[:5], socials[:8]


def _visible_text(soup, limit=MAX_TEXT_PER_PAGE):
    clone = BeautifulSoup(str(soup), "lxml")
    for tag in clone(["script", "style", "noscript", "svg", "template"]):
        tag.decompose()
    return _text(clone.get_text(" ", strip=True), limit)


def _main_text(soup, limit=1800):
    """Return readable page copy without navigation, header or footer."""

    clone = BeautifulSoup(str(soup), "lxml")
    for tag in clone(NAVIGATION_TAGS):
        tag.decompose()

    main = clone.find("main") or clone.find("article") or clone.find(attrs={"role": "main"})
    text = _text((main or clone).get_text(" ", strip=True), limit)
    if len(text) < 80:
        text = _text(clone.get_text(" ", strip=True), limit)
    return text


def _clean_image_url(raw_url, base_url):
    """Turn a page image reference into a safe absolute raster URL."""

    if not isinstance(raw_url, str):
        return ""
    raw_url = raw_url.strip().strip("\"'")
    if not raw_url or raw_url.startswith(UNSAFE_IMAGE_PREFIXES):
        return ""
    if raw_url.startswith("//"):
        raw_url = "https:" + raw_url

    try:
        absolute = urljoin(base_url, raw_url)
    except Exception:
        return ""

    parsed = urlparse(absolute)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    if parsed.path.lower().endswith(UNSAFE_IMAGE_EXTENSIONS):
        return ""

    lowered = absolute.lower()
    if any(hint in lowered for hint in BAD_IMAGE_HINTS):
        return ""
    return absolute


def _largest_srcset_url(srcset):
    """Pick the largest candidate from an HTML srcset attribute."""

    if not isinstance(srcset, str):
        return ""
    candidates = [part.strip().split()[0] for part in srcset.split(",") if part.strip()]
    return candidates[-1] if candidates else ""


def _schema_image_urls(value):
    """Normalize schema.org image/logo values into a short list of URLs."""

    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [value.get("url") or value.get("contentUrl") or ""]
    if isinstance(value, list):
        urls = []
        for item in value[:2]:
            if isinstance(item, dict):
                urls.append(item.get("url") or item.get("contentUrl") or "")
            else:
                urls.append(item)
        return urls
    return []


def _image_tag_url(image_tag):
    """Read the best available image URL from an <img> tag."""

    for attribute in IMAGE_TAG_ATTRIBUTES:
        if image_tag.get(attribute):
            return image_tag[attribute]
    return (
        _largest_srcset_url(image_tag.get("srcset"))
        or _largest_srcset_url(image_tag.get("data-srcset"))
    )


def _image_dimension(value):
    return int(re.sub(r"[^\d]", "", str(value or "")) or 0)


def _is_logo_tag(image_tag):
    haystack = " ".join(str(part) for part in (
        image_tag.get("class") or [],
        image_tag.get("id") or "",
        image_tag.get("alt") or "",
        image_tag.get("src") or "",
        image_tag.get("data-src") or "",
    )).lower()
    return "logo" in haystack


def _is_tiny_image_tag(image_tag):
    width = _image_dimension(image_tag.get("width"))
    height = _image_dimension(image_tag.get("height"))
    return bool(
        (width and width <= MIN_IMAGE_DIMENSION)
        or (height and height <= MIN_IMAGE_DIMENSION)
    )


def _collect_images(soup, page_url, meta, schema, limit=MAX_IMAGES_PER_PAGE):
    """Collect real page images: Open Graph, schema, logo and content images."""

    images, seen_urls = [], set()
    logo_url = ""

    def add(raw_url, alt="", source="img", is_logo=False):
        nonlocal logo_url
        url = _clean_image_url(raw_url, page_url)
        if not url:
            return
        if is_logo and not logo_url:
            logo_url = url
        if url in seen_urls:
            return
        seen_urls.add(url)
        images.append({"url": url, "alt": _text(alt, 120), "source": source})

    # Open Graph / Twitter preview images have the highest priority.
    for key in ("og_image", "og_image_secure_url", "og_image_url", "twitter_image"):
        add(meta.get(key), "", key)
    for property_name in (
        "og:image", "og:image:secure_url", "og:image:url",
        "twitter:image", "twitter:image:src",
    ):
        tag = soup.find("meta", attrs={"property": property_name}) or soup.find(
            "meta", attrs={"name": property_name}
        )
        if tag and tag.get("content"):
            add(tag["content"], "", property_name)

    image_src = soup.find("link", attrs={"rel": lambda rel: rel and "image_src" in rel})
    if image_src and image_src.get("href"):
        add(image_src["href"], "", "image_src")

    for field_name in ("image", "logo"):
        for raw_url in _schema_image_urls(schema.get(field_name)):
            add(raw_url, "", f"schema_{field_name}", is_logo=(field_name == "logo"))

    for image_tag in soup.find_all("img"):
        is_logo = _is_logo_tag(image_tag)
        if not is_logo and _is_tiny_image_tag(image_tag):
            continue
        raw_url = _image_tag_url(image_tag)
        if raw_url:
            add(
                raw_url,
                image_tag.get("alt") or "",
                "logo" if is_logo else "img",
                is_logo=is_logo,
            )

    return images[:limit], logo_url


def _parse_page(html_text, page_url):
    try:
        soup = BeautifulSoup(html_text, "lxml")
    except Exception:
        soup = BeautifulSoup(html_text, "html.parser")

    title = _text(soup.title.get_text(" ", strip=True) if soup.title else "", 220)
    meta = _meta(soup, page_url)
    h1 = [_text(node.get_text(" ", strip=True), 160) for node in soup.find_all("h1")[:4]]
    headings = [
        _text(node.get_text(" ", strip=True), 120)
        for node in soup.find_all(["h2", "h3"])[:20]
    ]
    text = _visible_text(soup)
    main_text = _main_text(soup)
    emails, phones, socials = _extract_contacts(soup, page_url, text)
    schema, _ = _schema(html_text, page_url)
    images, logo = _collect_images(soup, page_url, meta, schema)

    products = _products_from_jsonld(soup, page_url) + _products_from_html(soup, page_url)

    gstin = GSTIN_RE.findall((html_text or "").upper())[:3]
    address_tag = soup.find("address")
    address_text = _text(address_tag.get_text(" ", strip=True), 240) if address_tag else ""

    links = []
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        absolute = urljoin(page_url, href)
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            continue
        links.append({
            "url": absolute,
            "text": _text(anchor.get_text(" ", strip=True), 80),
            "href": href,
        })

    return {
        "url": page_url,
        "title": title,
        "meta": meta,
        "h1": h1,
        "headings": [h for h in headings if h][:16],
        "text": text,
        "main_text": main_text,
        "images": images,
        "logo": logo,
        "emails": emails,
        "phones": phones,
        "socials": socials,
        "schema": schema,
        "products": products,
        "gstin": [g.strip() for g in gstin if g],
        "address_text": address_text,
        "links": links,
        "html": html_text,
        "soup": soup,
    }


def _word_tokens(value):
    return re.findall(r"[a-z0-9]+", (value or "").lower())


def _contains_phrase(haystack_tokens, phrase):
    """True when the phrase's words appear contiguously in the token list."""

    phrase_tokens = _word_tokens(phrase)
    if not phrase_tokens or len(phrase_tokens) > len(haystack_tokens):
        return False
    width = len(phrase_tokens)
    return any(
        haystack_tokens[index:index + width] == phrase_tokens
        for index in range(len(haystack_tokens) - width + 1)
    )


def _classify_link(link_url, link_text, base_url):
    base_host = _site_root(base_url)
    target_host = _site_root(link_url)
    if not target_host or target_host != base_host:
        return None
    lowered = (link_url + " " + (link_text or "")).lower()
    if any(token in lowered for token in SKIP_LINK_TOKENS):
        return None
    path = (urlparse(link_url).path or "").lower().rstrip("/")
    # Use tokenization that keeps hyphenated words together (e.g. "self-help")
    # so that "_contains_phrase" does not match "help" as a standalone token
    # when it is part of a larger compound word, avoiding false positives such as
    # "self-help" matching a contact keyword or product slugs containing "catalog".
    def _tokenize(text):
        return re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", text.lower())
    path_tokens = _tokenize(path)
    text_tokens = _tokenize(link_text)
    for kind in ("login", "register", "about", "contact", "products", "faq", "blog", "terms"):
        tokens = PAGE_KEYWORDS[kind]
        matched = False
        for token in tokens:
            if _contains_phrase(path_tokens, token) or _contains_phrase(text_tokens, token):
                # Remove ambiguous "help" keyword that could be part of a larger
                # word or cause false classification.
                if token == "help":
                    continue
                matched = True
                break
        if matched:
            return kind
    return None


def _detect_features(pages):
    features = {}
    for page in pages:
        text_lower = (page.get("text") or "").lower()
        links_lower = " ".join(
            (link.get("href") or "") + " " + (link.get("text") or "") for link in page.get("links", [])
        ).lower()
        haystack = text_lower + " " + links_lower
        for label, pattern in FEATURE_PATTERNS.items():
            if label in features:
                continue
            if re.search(pattern, haystack, re.IGNORECASE):
                features[label] = page["url"]
    return [{"feature": label, "evidence_url": url} for label, url in features.items()]


def _detect_tech(pages):
    html_all = " ".join((page.get("html") or "") for page in pages).lower()
    if not html_all:
        return []
    return [label for label, pattern in TECH_PATTERNS if re.search(pattern, html_all)]


def _analyze_auth(login_page, register_page, pages):
    result = {
        "login_page": login_page,
        "registration_page": register_page,
        "login_methods": [],
        "registration_methods": [],
        "form_fields": [],
        "notes": [
            "Public login/registration pages were inspected read-only; no login, "
            "sign-up or form submission was attempted."
        ],
    }
    for kind, url in (("login", login_page), ("register", register_page)):
        if not url:
            continue
        page = next((p for p in pages if p.get("url") == url), None)
        if not page:
            continue
        text = (page.get("text") or "").lower()
        soup = page.get("soup")
        fields = []
        if soup is not None:
            scope = soup.find("form") or soup
            for field in scope.find_all(["input", "select"])[:12]:
                field_type = (field.get("type") or field.get("name") or "").lower()
                if field_type in ("hidden", "submit", "button"):
                    continue
                label = field.get("name") or field.get("placeholder") or field.get("id") or field_type
                if label and label not in fields:
                    fields.append(_text(label, 40))
        methods = []
        if "otp" in text or "one time password" in text or "one-time password" in text:
            methods.append("OTP / one-time password")
        if "password" in text:
            methods.append("Password login")
        if any(key in text for key in ("google", "continue with google", "sign in with google")):
            methods.append("Google sign-in option mentioned")
        if "facebook" in text:
            methods.append("Facebook login option mentioned")
        if "whatsapp" in text:
            methods.append("WhatsApp-based flow mentioned")
        if any(key in text for key in ("mobile number", "phone number", "enter mobile", "enter your number")) or any(
            f in ("tel", "mobile", "phone") for f in fields
        ):
            methods.append("Mobile number")
        if not methods and fields:
            methods.append("Form fields: " + ", ".join(fields[:5]))
        key = "login_methods" if kind == "login" else "registration_methods"
        result[key] = list(dict.fromkeys(methods))[:5]
        for field in fields:
            if field not in result["form_fields"]:
                result["form_fields"].append(field)
        result["form_fields"] = result["form_fields"][:12]
    return result


def _merge_products(pages):
    merged, seen = [], set()
    for page in pages:
        for product in page.get("products") or []:
            name_key = re.sub(r"\s+", " ", (product.get("name") or "").lower()).strip()
            price_key = re.sub(r"[^\d.]", "", product.get("price") or "")
            key = (name_key, price_key)
            if not name_key or key in seen:
                continue
            seen.add(key)
            products_clean = {k: v for k, v in product.items() if k != "soup"}
            merged.append(products_clean)
            if len(merged) >= MAX_PRODUCTS:
                return merged
    return merged


def _merge_contacts(pages):
    emails, phones, socials, addresses, gstins = [], [], [], [], []
    for page in pages:
        for email in page.get("emails") or []:
            if email not in emails:
                emails.append(email)
        for phone in page.get("phones") or []:
            digits = re.sub(r"\D", "", phone)
            if phone not in phones and not any(re.sub(r"\D", "", p).endswith(digits[-10:]) for p in phones):
                phones.append(phone)
        for url in page.get("socials") or []:
            clean = re.sub(r"[?#].*$", "", url).rstrip("/")
            if clean and clean not in socials:
                socials.append(clean)
        if page.get("address_text") and page["address_text"] not in addresses:
            addresses.append(page["address_text"])
        for gst in page.get("gstin") or []:
            if gst not in gstins:
                gstins.append(gst)
    return {
        "emails": emails[:5],
        "phones": phones[:5],
        "social_links": socials[:10],
        "addresses": addresses[:3],
        "gstin": gstins[:3],
    }


def _page_text(page):
    """Return the best readable text available for a crawled page."""

    return page.get("main_text") or page.get("text") or ""


def _merge_page_images(fetched_pages, limit=MAX_IMAGES_TOTAL):
    """Merge page images in crawl order, skipping duplicates."""

    images, seen_urls, logo = [], set(), ""

    for page in fetched_pages:
        if not logo and page.get("logo"):
            logo = page["logo"]

        for image in page.get("images") or []:
            url = image.get("url")
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            images.append({
                "url": url,
                "alt": image.get("alt") or "",
                "source": image.get("source") or "img",
                "page": page.get("url"),
            })
            if len(images) >= limit:
                return images, logo

    return images, logo


def _meta_description(meta, limit=500):
    """Read the first available description from page meta tags."""

    return _text(
        meta.get("og_description")
        or meta.get("meta_description")
        or meta.get("twitter_description")
        or "",
        limit,
    )


def _unique_page_headings(page, limit=MAX_PAGE_HEADINGS):
    """Return unique page headings in display order."""

    headings = []
    candidates = list(page.get("h1") or []) + list(page.get("headings") or [])
    for value in candidates:
        cleaned = _text(value, 120)
        if cleaned and cleaned not in headings:
            headings.append(cleaned)
    return headings[:limit]


def _pick_about_page(fetched_pages):
    """Prefer the longest About page; fall back to the homepage."""

    if not fetched_pages:
        return None

    about_pages = [
        page for page in fetched_pages
        if page.get("kind") == "about" and len(_page_text(page).strip()) > 40
    ]
    if about_pages:
        return max(about_pages, key=lambda page: len(_page_text(page)))
    return fetched_pages[0]


def _build_about_page(fetched_pages):
    """Extract what the official About page (or homepage) says."""

    page = _pick_about_page(fetched_pages)
    if not page:
        return None

    return {
        "url": page.get("url"),
        "title": page.get("title") or "",
        "description": _meta_description(page.get("meta") or {}),
        "text": _text(_page_text(page), 1200),
        "headings": _unique_page_headings(page),
        "page_kind": page.get("kind") or "homepage",
    }


def analyze_website(url, business_name, discovered_via="google_maps",
                    max_pages=None, fetch_timeout=4.0):
    """Crawl and analyze a few public pages of an official business website."""

    page_limit = max_pages or MAX_PAGES

    analysis = {
        "website": url,
        "final_url": url,
        "status": "failed",
        "discovered_via": discovered_via,
        "business_name_matched": False,
        "pages": [],
        "page_count": 0,
        "business_details": {},
        "schema": {},
        "meta": {},
        "contacts": {"emails": [], "phones": [], "social_links": [], "addresses": [], "gstin": []},
        "products": [],
        "price_count": 0,
        "website_features": [],
        "auth": {"login_page": None, "registration_page": None, "login_methods": [],
                 "registration_methods": [], "form_fields": [], "notes": []},
        "tech": [],
        "useful_links": {},
        "social_links": [],
        "images": [],
        "cover_image": "",
        "logo": "",
        "about_page": None,
        "playwright_pages": 0,
        "errors": [],
        "legacy": None,
        "collected_at": None,
    }

    problem = validate_public_url(url)
    if problem:
        analysis["error"] = problem
        analysis["errors"].append({"url": url, "error": problem})
        return analysis

    tokens = business_tokens(business_name)
    homepage = smart_fetch_html(url, allow_playwright=True, timeout=fetch_timeout)
    if homepage.get("status") != "success":
        analysis["error"] = homepage.get("error") or "Website could not be fetched"
        analysis["errors"].append({"url": url, "error": analysis["error"]})
        return analysis

    final_home = homepage.get("final_url") or url
    analysis["final_url"] = final_home
    base_host = _site_root(final_home)

    queue, seen = [], set()
    home_key = _normalize_page_url(final_home)
    seen.add(home_key)

    def enqueue(links, base):
        candidates = []
        for link in links:
            page_url = _normalize_page_url(urljoin(base, link["href"]))
            if not page_url or page_url in seen:
                continue
            if _site_root(page_url) != base_host:
                continue
            kind = _classify_link(page_url, link.get("text"), base)
            if not kind:
                continue
            priority = PAGE_PRIORITY.get(kind, 9)
            candidates.append((priority, len(page_url), page_url, kind))
        candidates.sort()
        for priority, _length, page_url, kind in candidates:
            if page_url in seen:
                continue
            if any(q[2] == page_url for q in queue):
                continue
            queue.append((priority, kind, page_url))

    fetched_pages = []

    def consume(page_html, page_url, kind, used_pw, source="httpx"):
        try:
            parsed = _parse_page(page_html, page_url)
        except Exception as error:
            analysis["errors"].append({"url": page_url, "error": f"Parse failed: {error}"})
            return None
        meta = parsed.get("meta") or {}
        page_summary = {
            "url": page_url,
            "title": parsed["title"],
            "kind": kind,
            "status": "success",
            "used_playwright": bool(used_pw),
            "text_length": len(parsed["text"]),
            "products_found": len(parsed["products"]),
            "emails": parsed["emails"],
            "phones": parsed["phones"],
            "description": _meta_description(meta, 400),
            "text_excerpt": _text(_page_text(parsed), 420),
            "images_found": len(parsed.get("images") or []),
            "fetch_method": "playwright" if used_pw else source,
        }
        analysis["pages"].append(page_summary)
        parsed["kind"] = kind
        fetched_pages.append(parsed)
        if kind != "login" and kind != "register":
            pass
        enqueue(parsed["links"], page_url)
        return parsed

    first_parsed = consume(
        homepage["html"], final_home, "homepage", homepage.get("used_playwright"), "httpx",
    )
    if first_parsed is None:
        analysis["error"] = "Homepage could not be parsed"
        return analysis

    # Fetch a small batch of public pages concurrently to keep the crawl fast.
    while queue and len(analysis["pages"]) < page_limit:
        queue.sort()
        remaining = page_limit - len(analysis["pages"])
        batch, retained = [], []
        while queue and len(batch) < min(4, remaining):
            candidate = queue.pop(0)
            if candidate[2] in seen:
                continue
            seen.add(candidate[2])
            batch.append(candidate)
        retained.extend(queue)
        queue[:] = retained
        if not batch:
            break

        def fetch_candidate(candidate):
            _priority, kind, page_url = candidate
            try:
                return candidate, smart_fetch_html(page_url, allow_playwright=False, timeout=fetch_timeout)
            except Exception as error:
                return candidate, {"url": page_url, "status": "failed", "error": str(error)}

        with ThreadPoolExecutor(max_workers=min(4, len(batch))) as executor:
            responses = list(executor.map(fetch_candidate, batch))
        for (_priority, kind, page_url), page_response in responses:
            if page_response.get("status") != "success":
                message = page_response.get("error") or "Fetch failed"
                analysis["pages"].append({
                    "url": page_url, "title": "", "kind": kind, "status": "failed",
                    "used_playwright": bool(page_response.get("used_playwright")),
                    "text_length": 0, "products_found": 0, "error": message,
                })
                analysis["errors"].append({"url": page_url, "error": message})
                continue
            actual_url = page_response.get("final_url") or page_url
            if _site_root(actual_url) != base_host:
                continue
            consume(page_response["html"], page_url, kind, page_response.get("used_playwright"), "httpx")

    analysis["page_count"] = len(analysis["pages"])
    analysis["playwright_pages"] = sum(1 for p in analysis["pages"] if p.get("used_playwright"))
    analysis["status"] = "success"

    combined_text = " ".join((p.get("text") or "") for p in fetched_pages)
    matched = _looks_like_business(
        " ".join([first_parsed["title"], (first_parsed["meta"] or {}).get("meta_description", ""), combined_text[:4000]]),
        tokens,
    )
    analysis["business_name_matched"] = bool(matched) if tokens else True

    # Official page story + real page images for the "About Official Page" card.
    page_images, page_logo = _merge_page_images(fetched_pages)
    analysis["images"] = page_images
    analysis["logo"] = page_logo or ""
    analysis["cover_image"] = page_images[0]["url"] if page_images else (analysis["logo"] or "")
    analysis["about_page"] = _build_about_page(fetched_pages)

    # Legacy-compatible business_details via existing extractor (HTML is cached).
    try:
        legacy = extract_business_details(url)
    except Exception as error:
        logger.info("Legacy extractor failed for %s: %s", url, error)
        legacy = {"website": url, "status": "failed", "error": str(error)}
    analysis["legacy"] = legacy

    # Merge base schema from homepage + legacy.
    base_schema = dict(first_parsed.get("schema") or {})
    for key, value in ((legacy.get("schema") or {}) if isinstance(legacy, dict) else {}).items():
        if value and not base_schema.get(key):
            base_schema[key] = value
    analysis["schema"] = base_schema
    analysis["meta"] = first_parsed.get("meta") or {}
    analysis["business_details"] = {
        "title": base_schema.get("name") or (legacy or {}).get("site_name") or first_parsed.get("title"),
        "description": base_schema.get("description") or (legacy or {}).get("description")
        or (legacy or {}).get("meta_description") or (first_parsed.get("meta") or {}).get("meta_description", ""),
        "category": base_schema.get("category"),
        "price_range": base_schema.get("price_range"),
        "founding_date": base_schema.get("founding_date"),
        "address": base_schema.get("address"),
        "telephone": base_schema.get("telephone"),
        "email": base_schema.get("email"),
        "opening_hours": base_schema.get("opening_hours"),
        "payment_accepted": base_schema.get("payment_accepted"),
        "currencies_accepted": base_schema.get("currencies_accepted"),
        "accepts_reservations": base_schema.get("accepts_reservations"),
        "menu": base_schema.get("menu"),
        "aggregate_rating": base_schema.get("aggregate_rating"),
        "slogan": base_schema.get("slogan"),
        "founder": base_schema.get("founder"),
        "geo": base_schema.get("geo"),
    }

    contacts = _merge_contacts(fetched_pages)
    # enrich from legacy extractor
    if isinstance(legacy, dict):
        for email in legacy.get("emails") or []:
            if email not in contacts["emails"]:
                contacts["emails"].append(email)
        for phone in legacy.get("phones") or []:
            digits = re.sub(r"\D", "", phone)
            if not any(re.sub(r"\D", "", p).endswith(digits[-10:]) for p in contacts["phones"]):
                contacts["phones"].append(phone)
        for social in legacy.get("social_links") or []:
            if social not in contacts["social_links"]:
                contacts["social_links"].append(social)
    schema_email = base_schema.get("email")
    if schema_email and "@" in schema_email and schema_email.lower() not in [e.lower() for e in contacts["emails"]]:
        contacts["emails"].insert(0, schema_email.lower().strip())
    schema_phone = base_schema.get("telephone")
    if schema_phone and not any(re.sub(r"\D", "", p).endswith(re.sub(r"\D", "", schema_phone)[-10:]) for p in contacts["phones"]):
        contacts["phones"].insert(0, schema_phone)
    contacts["emails"] = contacts["emails"][:5]
    contacts["phones"] = contacts["phones"][:5]
    contacts["social_links"] = contacts["social_links"][:10]
    analysis["contacts"] = contacts
    analysis["social_links"] = contacts["social_links"]

    products = _merge_products(fetched_pages)
    analysis["products"] = products
    analysis["price_count"] = sum(1 for p in products if p.get("price"))

    analysis["website_features"] = _detect_features(fetched_pages)
    analysis["tech"] = _detect_tech(fetched_pages)

    login_url = register_url = None
    for page in analysis["pages"]:
        if page["kind"] == "login" and page["status"] == "success" and not login_url:
            login_url = page["url"]
        if page["kind"] == "register" and page["status"] == "success" and not register_url:
            register_url = page["url"]
    auth = _analyze_auth(login_url, register_url, fetched_pages)
    # Also note login/register links that exist even if page fetch failed.
    for page in fetched_pages:
        for link in page.get("links", []):
            href = (link.get("href") or "").lower()
            text = (link.get("text") or "").lower()
            absolute = _normalize_page_url(urljoin(page["url"], link["href"]))
            if _site_root(absolute) != base_host:
                continue
            if not auth["login_page"] and re.search(r"login|sign-?in|member-login|my-account", href + " " + text):
                auth["login_page"] = absolute
                if not any("login" in note.lower() for note in auth["notes"]):
                    auth["notes"].append(f"Login link detected on {page['url']} (page not fetched within crawl budget).")
            if not auth["registration_page"] and re.search(r"register|sign-?up|create-account", href + " " + text):
                auth["registration_page"] = absolute
    analysis["auth"] = auth

    useful = {}
    if isinstance(legacy, dict):
        useful = legacy.get("useful_links") or {}
    for page in analysis["pages"]:
        if page["status"] != "success":
            continue
        kind = page["kind"]
        if kind == "products":
            continue  # chosen below using product counts and catalog hints
        label = {"about": "About", "contact": "Contact",
                 "login": "Login", "register": "Register", "faq": "FAQ", "blog": "Blog",
                 "terms": "Policies"}.get(kind)
        if label and label not in useful:
            useful[label] = page["url"]

    product_pages = [
        page for page in analysis["pages"]
        if page.get("kind") == "products" and page.get("status") == "success"
    ]
    if product_pages:
        catalog_hint = re.compile(
            r"shop|store|products?|catalog|catalogue|collections?|categor(?:y|ies)|brands|new.?arrivals",
            re.IGNORECASE,
        )

        def rank_product_page(page):
            text = f"{page.get('url') or ''} {page.get('title') or ''}"
            return (
                page.get("products_found") or 0,
                1 if catalog_hint.search(text) else 0,
                -len(page.get("url") or ""),
            )

        best = max(product_pages, key=rank_product_page)
        best_text = f"{best.get('url') or ''} {best.get('title') or ''}"
        if best.get("products_found") or catalog_hint.search(best_text):
            useful["Shop / Products"] = best["url"]
    analysis["useful_links"] = useful

    # Build a legacy-compatible entry so existing UI code can render a website card.
    legacy_card = dict(legacy) if isinstance(legacy, dict) else {}
    legacy_card.update({
        "website": url,
        "final_url": final_home,
        "status": "success",
        "site_name": (legacy_card.get("site_name") or base_schema.get("name")
                      or first_parsed.get("title") or domain_of(url)),
        "business_name": legacy_card.get("business_name") or first_parsed.get("title") or "",
        "meta_description": legacy_card.get("meta_description")
        or (first_parsed.get("meta") or {}).get("meta_description", ""),
        "description": (legacy_card.get("description")
                        or analysis["business_details"].get("description") or "")[:600],
        "schema": base_schema,
        "meta": {**(legacy_card.get("meta") or {}), **(first_parsed.get("meta") or {})},
        "emails": contacts["emails"][:3],
        "phones": contacts["phones"][:3],
        "social_links": contacts["social_links"][:5],
        "useful_links": {k: v for k, v in useful.items()
                         if k in ("Menu", "Order online", "Reservations", "Contact", "About",
                                  "Careers", "Gift cards", "Catering")},
        "pages_crawled": len(analysis["pages"]),
        "products_found": len(products),
        "login_page": auth["login_page"],
        "registration_page": auth["registration_page"],
        "images": analysis["images"],
        "cover_image": analysis["cover_image"],
        "logo": analysis["logo"],
        "about_page": analysis["about_page"],
    })
    analysis["legacy"] = legacy_card
    return analysis


def discover_official_website(business_name, matches=None, search_results=None):
    """Find the most likely official website from Maps fields and web search results."""

    tokens = business_tokens(business_name)
    candidates, seen_roots = [], set()

    def add_candidate(url, via, score, source_type):
        normalized = _normalize_page_url(url)
        if not normalized or validate_public_url(normalized):
            return
        root = _site_root(normalized)
        if any(existing["root"] == root for existing in candidates):
            return
        candidates.append({
            "url": normalized, "root": root, "via": via, "score": score,
            "source_type": source_type, "status": "unverified", "error": None,
        })

    for match in matches or []:
        website = match.get("website") or ""
        if website and not is_social_url(website):
            add_candidate(website, f"Google Maps website field ({match.get('name') or 'location'})",
                          100, "google_maps")

    for item in search_results or []:
        url = item.get("url") or ""
        if classify_url(url) != "website":
            continue
        host = domain_of(url)
        if not host or is_directory_domain(host) or is_news_domain(host) or is_social_domain(host):
            continue
        haystack = " ".join([host, item.get("title") or "", item.get("snippet") or "", url]).lower()
        overlap = [t for t in tokens if t in haystack]
        if not overlap:
            continue
        compact_host = host.replace("-", "").replace(".", "")
        domain_hit = any(t in compact_host for t in tokens if len(t) >= 3 or t.isdigit())
        score = len(overlap) * 2 + (3 if domain_hit else 0)
        # Require either a domain match or at least two token overlaps; avoids random mentions.
        if not (domain_hit or len(overlap) >= 2) or len(overlap) < 1:
            continue
        # Avoid obvious unrelated leading hosts like "best-..." unless another token is present.
        add_candidate(url, "Web search result", score, "web_search")

    candidates.sort(key=lambda item: (-item["score"], len(item["url"])))
    checked = []
    for candidate in candidates[:2]:
        url = candidate["url"]
        page = smart_fetch_html(url, allow_playwright=False, timeout=4.0)
        entry = {k: v for k, v in candidate.items() if k != "root"}
        checked.append(entry)
        if page.get("status") != "success":
            entry["status"] = "unreachable"
            entry["error"] = page.get("error") or "Fetch failed"
            continue
        try:
            parsed = _parse_page(page["html"], page.get("final_url") or url)
        except Exception as error:
            entry["status"] = "unreachable"
            entry["error"] = f"Parse failed: {error}"
            continue
        haystack = " ".join([parsed["title"], (parsed["meta"] or {}).get("meta_description", ""),
                             parsed["text"][:3000]]).lower()
        overlap = [t for t in tokens if t in haystack]
        if tokens and not overlap and candidate["source_type"] == "web_search":
            entry["status"] = "rejected"
            entry["error"] = "Page content does not mention the business"
            continue
        entry["status"] = "found"
        entry["final_url"] = page.get("final_url") or url
        entry["title"] = parsed["title"]
        return {
            "url": candidate["url"],
            "via": candidate["via"],
            "status": "found",
            "verified": True,
            "source_type": candidate["source_type"],
            "candidates": checked,
        }

    # No verified site. Surface an unreachable map website if one existed.
    unreachable = next(
        (c for c in checked if c.get("status") == "unreachable" and c.get("source_type") == "google_maps"),
        None,
    )
    if unreachable:
        return {
            "url": unreachable["url"], "via": unreachable["via"], "status": "unreachable",
            "verified": False, "error": unreachable.get("error"),
            "source_type": unreachable.get("source_type"), "candidates": checked,
        }
    return {
        "url": None, "via": None, "status": "not_found", "verified": False,
        "candidates": checked,
    }


def analyze_business_website(business_name, matches=None, search_results=None,
                             max_pages=None, fetch_timeout=4.0):
    """Discover and analyze the official website. Returns analysis dict or None."""

    discovery = discover_official_website(business_name, matches, search_results)
    if discovery["status"] == "found":
        analysis = analyze_website(business_name=business_name, url=discovery["url"],
                                   discovered_via=discovery["via"],
                                   max_pages=max_pages, fetch_timeout=fetch_timeout)
        analysis["discovery"] = discovery
        return analysis
    if discovery["status"] == "unreachable":
        return {
            "website": discovery["url"],
            "final_url": discovery["url"],
            "status": "failed",
            "discovered_via": discovery["via"],
            "error": discovery.get("error") or "Website could not be fetched",
            "discovery": discovery,
            "pages": [], "page_count": 0, "business_details": {}, "schema": {}, "meta": {},
            "contacts": {"emails": [], "phones": [], "social_links": [], "addresses": [], "gstin": []},
            "products": [], "price_count": 0, "website_features": [],
            "auth": {"login_page": None, "registration_page": None, "login_methods": [],
                     "registration_methods": [], "form_fields": [],
                     "notes": ["Website listed in public sources is unreachable."]},
            "tech": [], "useful_links": {}, "social_links": [],
            "images": [], "cover_image": "", "logo": "", "about_page": None,
            "playwright_pages": 0,
            "errors": [{"url": discovery["url"], "error": discovery.get("error") or "Website could not be fetched"}],
            "legacy": None,
        }
    return None
