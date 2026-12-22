/* Dashboard frontend: research form, live progress, report cards and saved businesses */

// ── Elements ──────────────────────────────────────────────────
const $ = id => document.getElementById(id);

const sidebar = $("sidebar");
const reportsList = $("reportsList");
const totalReports = $("totalReports");
const clearHistoryButton = $("clearHistoryButton");
const researchForm = $("researchForm");
const businessInput = $("businessInput");
const researchButton = $("researchButton");
const welcome = $("welcome");
const activity = $("activity");
const activityMessage = $("activityMessage");
const activitySteps = $("activitySteps");
const errorMessage = $("errorMessage");
const reportSection = $("reportSection");
const reportBusiness = $("reportBusiness");
const reportMeta = $("reportMeta");
const reportContent = $("reportContent");
const structuredResults = $("structuredResults");

let activeReportId = null;
let pollTimer = null;

// ── Helpers ───────────────────────────────────────────────────
function make(tag, text = "", className = "") {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
}

async function api(url, options = {}, timeoutMs = 30000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
        const response = await fetch(url, { ...options, signal: controller.signal });
        const data = await response.json().catch(() => ({}));
        if (response.status === 401) {
            window.location.href = "/login";
            throw new Error("Please sign in to continue.");
        }
        if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
        return data;
    } catch (error) {
        if (error.name === "AbortError") throw new Error("Request timed out. Please try again.");
        throw error;
    } finally {
        clearTimeout(timer);
    }
}

function field(container, label, value) {
    if (Array.isArray(value)) value = value.filter(Boolean).join(", ");
    if (value === undefined || value === null || value === "") return;
    const row = make("div", "", "field");
    row.append(make("span", label, "field-label"), make("span", String(value), "field-value"));
    container.appendChild(row);
}

function safeUrl(url) {
    return typeof url === "string" && /^https?:\/\//.test(url) ? url : "";
}

function link(container, url, text) {
    url = safeUrl(url);
    if (!url) return;
    const a = make("a", text, "link");
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    container.appendChild(a);
}

function tagList(container, label, values) {
    const items = (Array.isArray(values) ? values : [])
        .map(v => (typeof v === "string" ? v.trim() : ""))
        .filter(Boolean);
    if (!items.length) return;
    const row = make("div", "", "field");
    row.append(make("span", label, "field-label"));
    const tags = make("div", "", "tags");
    items.forEach(item => tags.appendChild(make("span", item, "tag")));
    row.appendChild(tags);
    container.appendChild(row);
}

function isSocialUrl(url) {
    try {
        const host = new URL(url).hostname.replace(/^www\./, "").toLowerCase();
        return ["facebook.com", "instagram.com", "twitter.com", "x.com", "linkedin.com",
            "youtube.com", "youtu.be", "tiktok.com", "wa.me", "whatsapp.com", "pinterest.com",
            "threads.net", "snapchat.com"].some(d => host === d || host.endsWith(`.${d}`));
    } catch { return false; }
}

function socialLabel(url) {
    const hosts = {
        "facebook.com": "Facebook", "instagram.com": "Instagram", "twitter.com": "Twitter / X",
        "x.com": "Twitter / X", "linkedin.com": "LinkedIn", "youtube.com": "YouTube",
        "youtu.be": "YouTube", "tiktok.com": "TikTok", "wa.me": "WhatsApp",
        "whatsapp.com": "WhatsApp", "pinterest.com": "Pinterest", "threads.net": "Threads",
        "snapchat.com": "Snapchat",
    };
    try {
        const host = new URL(url).hostname.replace(/^www\./, "").toLowerCase();
        for (const [domain, label] of Object.entries(hosts)) {
            if (host === domain || host.endsWith(`.${domain}`)) return label;
        }
        return host;
    } catch { return "Profile"; }
}

function card(title) {
    const c = make("section", "", "card");
    c.appendChild(make("h3", title, "card-title"));
    return c;
}

// ── Markdown → HTML (headings, tables, lists, bold, links) ────
function escapeHtml(text) {
    return String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function inlineMd(text) {
    let out = escapeHtml(text);
    out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(
        /\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g,
        '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
    );
    out = out.replace(
        /(^|[\s(])(https?:\/\/[^\s<)"']+[^\s<).,;"'])/g,
        '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>'
    );
    return out;
}

function splitRow(line) {
    return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(cell => cell.trim());
}

function markdownToHtml(markdown) {
    const lines = String(markdown || "").replace(/\r/g, "").split("\n");
    const html = [];
    let i = 0;

    const isTableStart = idx =>
        lines[idx]?.includes("|") &&
        idx + 1 < lines.length &&
        lines[idx + 1].includes("|") &&
        /^\s*\|?[\s:|-]*-[\s:|-]*\|?\s*$/.test(lines[idx + 1]);

    const isListLine = line => /^\s*(?:[-*]|\d+\.)\s+/.test(line);
    const isBlockStart = idx =>
        /^#{1,4}\s/.test(lines[idx]) ||
        /^[-*_]{3,}\s*$/.test(lines[idx]) ||
        isListLine(lines[idx]) ||
        isTableStart(idx);

    while (i < lines.length) {
        const line = lines[i];

        if (!line.trim()) { i++; continue; }

        const heading = line.match(/^(#{1,4})\s+(.*)$/);
        if (heading) {
            const level = heading[1].length;
            html.push(`<h${level}>${inlineMd(heading[2])}</h${level}>`);
            i++;
            continue;
        }

        if (/^[-*_]{3,}\s*$/.test(line)) { html.push("<hr>"); i++; continue; }

        if (isTableStart(i)) {
            const headers = splitRow(line);
            i += 2;
            const rows = [];
            while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
                rows.push(splitRow(lines[i]));
                i++;
            }
            html.push(
                '<div class="md-table-wrap"><table><thead><tr>' +
                headers.map(h => `<th>${inlineMd(h)}</th>`).join("") +
                "</tr></thead><tbody>" +
                rows.map(row => "<tr>" + row.map(cell => `<td>${inlineMd(cell)}</td>`).join("") + "</tr>").join("") +
                "</tbody></table></div>"
            );
            continue;
        }

        if (isListLine(line)) {
            const ordered = /^\s*\d+\.\s+/.test(line);
            const items = [];
            while (i < lines.length && isListLine(lines[i])) {
                const item = lines[i].replace(/^\s*(?:[-*]|\d+\.)\s+/, "");
                items.push(`<li>${inlineMd(item)}</li>`);
                i++;
            }
            const tag = ordered ? "ol" : "ul";
            html.push(`<${tag}>${items.join("")}</${tag}>`);
            continue;
        }

        const paragraph = [];
        while (i < lines.length && lines[i].trim() && !isBlockStart(i)) {
            paragraph.push(lines[i].trim());
            i++;
        }
        if (paragraph.length) html.push(`<p>${inlineMd(paragraph.join(" "))}</p>`);
    }
    return html.join("");
}

// ── Structured result cards ───────────────────────────────────
function mapsMatches(results) {
    const seen = new Set();
    const out = [];
    (results.google_maps_lookup || []).forEach(group => {
        (group?.matches || []).forEach(m => {
            if (!m) return;
            const key = m.place_id || `${m.name}|${m.address}`;
            if (!seen.has(key)) { seen.add(key); out.push(m); }
        });
    });
    return out;
}

function renderMapsCard(match, index, total) {
    const c = card(total > 1 ? `Google Maps — ${match.name || `Branch ${index + 1}`}` : "Google Maps Business Data");
    field(c, "Name", match.name);
    field(c, "Tagline", match.tagline);
    field(c, "Category", (match.categories || []).join(", ") || match.category);
    field(c, "Price", match.price_hint);
    field(c, "Address", match.address);
    field(c, "Area", [match.neighborhood, match.city].filter(Boolean).join(", "));
    field(c, "Timezone", match.timezone);
    if (match.latitude != null && match.longitude != null) {
        field(c, "Coordinates", `${match.latitude}, ${match.longitude}`);
    }
    field(c, "Phone", match.phone);
    if (match.website) {
        field(c, "Website", isSocialUrl(match.website) ? `${match.website} (social, not official)` : match.website);
    }
    if (match.rating != null) field(c, "Rating", `${match.rating} / 5`);
    if (match.review_count != null) {
        field(c, "Reviews", `${Number(match.review_count).toLocaleString()} reviews`);
    }
    field(c, "Status", match.current_status);
    field(c, "Hours", (match.opening_hours || []).join(" | "));
    field(c, "Special hours", (match.special_hours || []).join(" | "));
    if ((match.photos || []).length) field(c, "Photos", `${match.photos.length} available`);

    tagList(c, "Highlights", match.highlights);
    Object.entries(match.attributes || {}).forEach(([label, values]) => tagList(c, label, values));
    tagList(c, "Review topics", match.review_topics);

    const links = make("div", "", "link-row");
    link(links, match.maps_url, "Open in Google Maps ↗");
    link(links, match.reviews_url, "Google reviews ↗");
    link(links, safeUrl(match.website) && isSocialUrl(match.website) ? match.website : "", "Social profile ↗");
    if (links.childNodes.length) c.appendChild(links);

    const gallery = make("div", "", "gallery");
    (match.photos || []).slice(0, 4).forEach(url => {
        url = safeUrl(url);
        if (!url) return;
        const a = make("a");
        a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer";
        const img = make("img"); img.src = url; img.alt = "Business photo"; img.loading = "lazy";
        a.appendChild(img); gallery.appendChild(a);
    });
    if (gallery.childNodes.length) c.appendChild(gallery);
    return c;
}

function imageProxyUrl(url) {
    url = safeUrl(url);
    return url ? `/api/proxy/image?url=${encodeURIComponent(url)}` : "";
}

function officialImage(url, alt) {
    const direct = safeUrl(url);
    const img = make("img");
    img.alt = alt || "Official page image";
    img.loading = "lazy";
    img.referrerPolicy = "no-referrer";
    if (!direct) return img;
    img.src = imageProxyUrl(direct);
    let usedDirect = false;
    img.addEventListener("error", () => {
        if (!usedDirect) {
            usedDirect = true;
            img.src = direct;
        } else {
            const holder = img.closest(".about-media") || img.closest("a");
            if (holder) holder.remove();
            else img.remove();
        }
    });
    return img;
}

function collectAboutImages(analysis, legacy) {
    const images = [];
    const seen = new Set();
    const items = [...(analysis.images || []), ...(legacy.images || [])];

    items.forEach(item => {
        const url = safeUrl(typeof item === "string" ? item : item?.url);
        if (!url || seen.has(url)) return;
        seen.add(url);
        images.push({
            url,
            alt: typeof item === "object" ? item.alt || "" : "",
            source: typeof item === "object" ? item.source || "" : "",
        });
    });
    return images;
}

function aboutMetaLine(about, pageUrl) {
    const parts = [];
    if (about.page_kind === "about") parts.push("About page");
    else if (about.page_kind) parts.push("Homepage");

    if (pageUrl) {
        try {
            parts.push(new URL(pageUrl).hostname.replace(/^www\./, ""));
        } catch { /* ignore invalid URL */ }
    }
    return parts.join(" · ");
}

function aboutFigure(cover, title) {
    const figure = make("figure", "", "about-media about-cover");
    figure.appendChild(officialImage(cover, `${title} — official page image`));
    figure.appendChild(make("figcaption", "Image from the official page", "about-caption"));
    return figure;
}

function aboutCopy({title, about, description, pageText, headings, pageUrl, mainWebsite}) {
    const copy = make("div", "", "about-copy");
    copy.appendChild(make("div", title, "about-title"));

    const metaLine = aboutMetaLine(about, pageUrl);
    if (metaLine) copy.appendChild(make("div", metaLine, "item-sub"));

    if (description) copy.appendChild(make("p", description, "about-lead"));

    if (pageText && pageText !== description) {
        copy.appendChild(make("h4", "What this page says", "about-section-title"));
        copy.appendChild(make("p", pageText, "about-text"));
    }

    if (headings.length) {
        const row = make("div", "", "about-headings");
        row.appendChild(make("span", "Page headings", "field-label"));
        const tags = make("div", "", "tags");
        headings.forEach(heading => tags.appendChild(make("span", heading, "tag")));
        row.appendChild(tags);
        copy.appendChild(row);
    }

    const links = make("div", "", "link-row");
    if (pageUrl) {
        const label = about.page_kind === "about" ? "Read About page ↗" : "Open official page ↗";
        link(links, pageUrl, label);
    }
    if (mainWebsite && mainWebsite !== pageUrl) {
        link(links, mainWebsite, "Visit website ↗");
    }
    if (links.childNodes.length) copy.appendChild(links);
    return copy;
}

function aboutGallery(images, cover, title) {
    const galleryImages = images.filter(item => item.url !== cover).slice(0, 6);
    if (!galleryImages.length) return null;

    const wrapper = make("div");
    wrapper.appendChild(make(
        "h4",
        `More images from the page (${galleryImages.length})`,
        "about-section-title",
    ));

    const gallery = make("div", "", "about-gallery");
    galleryImages.forEach(item => {
        const a = make("a");
        a.href = item.url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.title = item.alt || "Open image";
        a.appendChild(officialImage(item.url, item.alt || `${title} — page image`));
        gallery.appendChild(a);
    });
    wrapper.appendChild(gallery);
    return wrapper;
}

function renderAboutCard(results, sites) {
    const analysis = results.website_analysis;
    if (!analysis || analysis.status !== "success") return null;

    const legacy = sites.find(site => site.website === analysis.website) || sites[0] || {};
    const about = analysis.about_page || legacy.about_page || {};
    const schema = analysis.schema || {};
    const details = analysis.business_details || {};

    const title = about.title || schema.name || legacy.site_name || details.title || analysis.website;
    const description = String(
        about.description || details.description || schema.description
        || legacy.description || legacy.meta_description || ""
    ).trim();
    const pageText = String(about.text || "").trim();
    const pageUrl = safeUrl(about.url || analysis.website || legacy.website);
    const mainWebsite = safeUrl(analysis.website || legacy.website);
    const images = collectAboutImages(analysis, legacy);
    const cover = safeUrl(analysis.cover_image || legacy.cover_image)
        || (images[0] && images[0].url) || safeUrl(analysis.logo || legacy.logo);
    const headings = (Array.isArray(about.headings) ? about.headings : [])
        .map(heading => String(heading || "").trim())
        .filter(Boolean)
        .slice(0, 6);

    if (!cover && !description && !pageText && !headings.length) return null;

    const aboutCard = card("About Official Page");
    aboutCard.classList.add("card-wide");

    const layout = make("div", "", "about-layout" + (cover ? "" : " about-no-image"));
    if (cover) layout.appendChild(aboutFigure(cover, title));
    layout.appendChild(aboutCopy({
        title, about, description, pageText, headings, pageUrl, mainWebsite,
    }));
    aboutCard.appendChild(layout);

    const gallery = aboutGallery(images, cover, title);
    if (gallery) aboutCard.appendChild(gallery);
    return aboutCard;
}

function renderSiteCard(site) {
    const s = site.schema || {};
    const c = card("Official Website");
    field(c, "Website", site.website);
    field(c, "Title", s.name || site.site_name);
    field(c, "Language", (site.meta || {}).language);
    field(c, "Slogan", s.slogan);
    field(c, "About", s.description || site.meta_description || site.description);
    field(c, "Category", s.category);
    field(c, "Price range", s.price_range);
    field(c, "Cuisines", s.cuisines);
    field(c, "Founded", s.founding_date);
    field(c, "Address", s.address);
    field(c, "Phone", s.telephone || (site.phones || []).join(", "));
    field(c, "Email", s.email || (site.emails || []).join(", "));
    field(c, "Hours", s.opening_hours);
    field(c, "Payments", s.payment_accepted);
    field(c, "Currencies", s.currencies_accepted);
    field(c, "Reservations", s.accepts_reservations);
    field(c, "Menu", s.menu);
    if (s.aggregate_rating) {
        field(c, "Website rating",
            `${s.aggregate_rating.rating_value || "?"} / ${s.aggregate_rating.best_rating || 5} ` +
            `(${Number(s.aggregate_rating.review_count || 0).toLocaleString()} reviews)`);
    }
    if (Array.isArray(site.products) && site.products.length) {
        const names = site.products
            .map(p => (typeof p === "string" ? p : p?.name))
            .filter(Boolean);
        if (names.length) field(c, "Products", names.slice(0, 20).join(", "));
    }

    const socials = [...new Set([...(site.social_links || []), ...(s.same_as || [])])];
    if (socials.length) {
        const row = make("div", "", "field");
        row.append(make("span", "Social", "field-label"));
        const links = make("div", "", "social-links");
        socials.forEach(url => {
            url = safeUrl(url);
            if (!url) return;
            const a = make("a", socialLabel(url), "social-link");
            a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer";
            links.appendChild(a);
        });
        if (links.childNodes.length) { row.appendChild(links); c.appendChild(row); }
    }

    const useful = make("div", "", "link-row");
    Object.entries(site.useful_links || {}).forEach(([label, url]) => link(useful, url, `${label} ↗`));
    link(useful, site.website, "Visit website ↗");
    if (useful.childNodes.length) c.appendChild(useful);
    return c;
}

function renderSocialCard(results, matches, sites) {
    const profiles = new Map();
    const add = (url, label) => {
        url = safeUrl(url);
        if (!url || profiles.has(url)) return;
        profiles.set(url, label || socialLabel(url));
    };
    (results.social_profiles || []).forEach(p => p?.url && add(p.url, p.platform));
    (results.social_research?.profiles || []).forEach(p => p?.url && add(p.url, p.platform));
    matches.forEach(m => m.website && isSocialUrl(m.website) && add(m.website));
    sites.forEach(site => {
        [...(site.social_links || []), ...((site.schema || {}).same_as || [])].forEach(u => add(u));
    });
    if (!profiles.size) return null;

    const c = card(`Social Profiles (${profiles.size})`);
    const links = make("div", "", "social-links");
    profiles.forEach((label, url) => {
        const a = make("a", label, "social-link");
        a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer";
        a.title = url;
        links.appendChild(a);
    });
    c.appendChild(links);

    // Extra public details collected per profile (followers, bio, etc.)
    (results.social_research?.profiles || []).forEach(p => {
        const bits = [];
        if (p.status) bits.push(p.status.replace(/_/g, " "));
        if (p.followers) bits.push(`${Number(p.followers).toLocaleString()} followers`);
        if (p.bio) bits.push(p.bio);
        if (!bits.length && !p.url) return;
        const row = make("div", "", "item-row");
        const strong = make("strong", p.platform || socialLabel(p.url));
        row.appendChild(strong);
        if (p.url) {
            row.appendChild(make("div", "", "item-sub"));
            link(row.lastChild, p.url, p.url + " ↗");
        }
        if (bits.length) row.appendChild(make("div", p.bio ? bits[bits.length - 1] : bits.join(" · "), "item-sub"));
        c.appendChild(row);
    });
    return c;
}

function renderCompetitorsCard(results) {
    const comp = results.competitors || {};
    const list = comp.competitors || [];
    if (!list.length) return null;

    const c = card(`Nearby Competitors (${list.length})`);
    if (comp.search_area) field(c, "Area", comp.search_area);
    const cmp = comp.comparison || {};
    if (cmp.target_avg_rating != null || cmp.competitor_avg_rating != null) {
        field(c, "Rating", `Target ${cmp.target_avg_rating ?? "?"}★ vs competitors ${cmp.competitor_avg_rating ?? "?"}★`);
    }
    (cmp.insights || []).forEach(text => field(c, "Insight", text));

    list.forEach(item => {
        const row = make("div", "", "item-row");
        const strong = make("strong", item.name || "Competitor");
        row.appendChild(strong);

        const details = [];
        if (item.rating != null) details.push(`${item.rating}★`);
        if (item.review_count != null) details.push(`${Number(item.review_count).toLocaleString()} reviews`);
        if (item.distance_km != null) details.push(`${item.distance_km} km`);
        if (item.category) details.push(item.category);
        if (details.length) row.appendChild(make("div", details.join(" · "), "item-sub"));
        if (item.address) row.appendChild(make("div", item.address, "item-sub"));

        const links = make("div", "", "link-row");
        link(links, item.maps_url || item.source_url, "Maps ↗");
        link(links, item.website, "Website ↗");
        if (links.childNodes.length) row.appendChild(links);
        c.appendChild(row);
    });
    return c;
}

function renderSourcesCard(results, intelligence) {
    const seen = new Set();
    const sources = [];
    const addSource = (url, title, type) => {
        url = safeUrl(url);
        if (!url || seen.has(url)) return;
        seen.add(url);
        sources.push({ url, title: title || url, type: type || "" });
    };
    (intelligence?.sources || []).forEach(s => addSource(s.url, s.title, s.type));
    (results.sources || []).forEach(s => addSource(s.url, s.title, s.type));
    (results.reputation?.directories || []).forEach(d => addSource(d.url, d.title || d.domain || d.url, "directory"));
    (results.google_maps_lookup || []).forEach(group => {
        (group?.matches || []).forEach(m => {
            addSource(m.maps_url, `${m.name || "Business"} — Google Maps`, "maps");
            addSource(m.reviews_url, `${m.name || "Business"} — Google reviews`, "reviews");
            if (m.website) addSource(m.website, `${m.name || "Business"} — Website`, "website");
        });
    });

    if (!sources.length) return null;
    const c = card(`All Sources & Links (${sources.length})`);
    sources.forEach(s => {
        const row = make("div", "", "item-row");
        link(row, s.url, s.title + " ↗");
        if (s.type) row.appendChild(make("div", s.type, "item-sub"));
        c.appendChild(row);
    });
    return c;
}

function renderResults(report) {
    structuredResults.innerHTML = "";
    const results = report.results || {};
    const matches = mapsMatches(results);
    const sites = (results.extract_business_details || []).filter(item => item?.status === "success");

    if (matches.length) {
        matches.forEach((m, i) => structuredResults.appendChild(renderMapsCard(m, i, matches.length)));
    } else {
        structuredResults.appendChild(card("Google Maps — no listing found"));
    }
    const aboutCard = renderAboutCard(results, sites);
    if (aboutCard) structuredResults.appendChild(aboutCard);
    sites.forEach(site => structuredResults.appendChild(renderSiteCard(site)));

    const socialCard = renderSocialCard(results, matches, sites);
    if (socialCard) structuredResults.appendChild(socialCard);

    const compCard = renderCompetitorsCard(results);
    if (compCard) structuredResults.appendChild(compCard);

    const sourcesCard = renderSourcesCard(results, report.intelligence);
    if (sourcesCard) structuredResults.appendChild(sourcesCard);
}

// ── Report display ────────────────────────────────────────────
function formatDate(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleDateString(undefined, {day: "numeric", month: "short", year: "numeric"});
}

function formatDateTime(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleString(undefined, {
        day: "numeric", month: "short", year: "numeric",
        hour: "2-digit", minute: "2-digit",
    });
}

function businessInitial(name) {
    const cleaned = String(name || "").trim();
    return cleaned ? cleaned.charAt(0).toUpperCase() : "B";
}

function showReport(report) {
    activeReportId = report.report_id ?? report.id ?? null;
    reportBusiness.textContent = report.business_name || "Business";
    const meta = [];
    const updated = report.updated_at || report.created_at;
    if (updated) meta.push(`Updated ${formatDateTime(updated)}`);
    if (report.duration_seconds) meta.push(`${Number(report.duration_seconds).toFixed(1)}s research time`);
    if (report.search_count > 1) meta.push(`Researched ${report.search_count}×`);
    reportMeta.textContent = meta.join(" · ");

    const text = (report.report || "").trim();
    reportContent.innerHTML = text
        ? markdownToHtml(text)
        : '<p class="empty-note">No report text saved.</p>';

    renderResults(report);
    reportSection.classList.remove("hidden");
    welcome.classList.add("hidden");
    activity.classList.add("hidden");
    reportSection.scrollIntoView({ behavior: "smooth", block: "start" });
}

function hideReport() {
    reportSection.classList.add("hidden");
    activeReportId = null;
}

// ── Activity / progress ───────────────────────────────────────
function renderSteps(steps = []) {
    activitySteps.innerHTML = "";
    steps.forEach(step => {
        activitySteps.appendChild(
            make("li", `${step.label} — ${step.detail || step.status}`, step.status)
        );
    });
}

function showError(message) {
    errorMessage.textContent = message;
    errorMessage.classList.remove("hidden");
    activity.classList.add("hidden");
}

// ── Research flow (background job + polling) ──────────────────
async function startResearch(business) {
    errorMessage.classList.add("hidden");
    hideReport();
    welcome.classList.add("hidden");
    activity.classList.remove("hidden");
    activityMessage.textContent = "Starting research…";
    activitySteps.innerHTML = "";
    researchButton.disabled = true;

    try {
        const start = await api("/api/research/start", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ business }),
        });
        await pollJob(start.job_id);
    } catch (error) {
        showError(error.message);
        welcome.classList.remove("hidden");
    } finally {
        researchButton.disabled = false;
    }
}

function pollJob(jobId) {
    return new Promise((resolve, reject) => {
        const deadline = Date.now() + 5 * 60 * 1000;

        const tick = async () => {
            if (Date.now() > deadline) {
                clearInterval(pollTimer);
                reject(new Error("Research is taking too long. Please try again."));
                return;
            }
            try {
                const job = await api(`/api/research/jobs/${jobId}`, {}, 15000);
                activityMessage.textContent = job.progress?.message || job.status;
                renderSteps(job.progress?.steps || []);

                if (job.status === "completed" && job.result) {
                    clearInterval(pollTimer);
                    showReport(job.result);
                    await loadHistory();
                    resolve();
                } else if (job.status === "failed") {
                    clearInterval(pollTimer);
                    reject(new Error(job.error || "Research failed."));
                }
            } catch (error) {
                clearInterval(pollTimer);
                reject(error);
            }
        };

        tick();
        pollTimer = setInterval(tick, 2000);
    });
}

// ── Saved businesses sidebar ──────────────────────────────────
function businessListItem(report) {
    const item = make("div", "", "report-item" + (report.id === activeReportId ? " active" : ""));
    item.addEventListener("click", () => openReport(report.id));

    item.appendChild(make("span", businessInitial(report.business_name), "report-item-avatar"));

    const main = make("span", "", "report-item-main");
    const name = make("span", report.business_name, "report-item-name");
    name.title = report.business_name;
    main.appendChild(name);

    const bits = [];
    if (report.search_count > 1) bits.push(`Researched ${report.search_count}×`);
    const date = formatDate(report.updated_at || report.created_at);
    if (date) bits.push(`Updated ${date}`);
    if (bits.length) {
        const sub = make("span", bits.join(" · "), "report-item-sub");
        sub.title = report.user_prompt || report.business_name;
        main.appendChild(sub);
    }
    item.appendChild(main);

    const del = make("button", "✕", "report-item-delete");
    del.type = "button";
    del.title = "Delete saved business";
    del.addEventListener("click", event => {
        event.stopPropagation();
        deleteReport(report.id, report.business_name);
    });
    item.appendChild(del);
    return item;
}

async function loadHistory() {
    try {
        const [reports, me] = await Promise.all([
            api("/api/reports"),
            api("/api/auth/me").catch(() => null),
        ]);
        if (me) {
            $("userName").textContent = me.name;
            $("userAvatar").textContent = businessInitial(me.name || "U");
        }
        totalReports.textContent = me?.businesses ?? reports.length;
        clearHistoryButton.disabled = reports.length === 0;
        reportsList.innerHTML = "";

        if (!reports.length) {
            reportsList.appendChild(make(
                "p",
                "No saved businesses yet. Research a business to add it here.",
                "empty-note",
            ));
            return;
        }
        reports.forEach(report => reportsList.appendChild(businessListItem(report)));
    } catch (error) {
        reportsList.innerHTML = "";
        reportsList.appendChild(make("p", error.message, "empty-note"));
    }
}

async function openReport(reportId) {
    try {
        showReport(await api(`/api/reports/${reportId}`));
        loadHistory();
    } catch (error) {
        alert(error.message);
    }
}

async function deleteReport(reportId, businessName) {
    if (!confirm(`Remove "${businessName}" from saved businesses?`)) return;
    try {
        await api(`/api/reports/${reportId}`, { method: "DELETE" });
        if (String(activeReportId) === String(reportId)) hideReport();
        await loadHistory();
    } catch (error) {
        alert(error.message);
    }
}

function toggleSidebar(force) {
    const hide = force !== undefined ? force : !sidebar.classList.contains("hidden");
    sidebar.classList.toggle("hidden", hide);
}

// ── Events ────────────────────────────────────────────────────
researchForm.addEventListener("submit", event => {
    event.preventDefault();
    const business = businessInput.value.trim();
    if (business.length < 2) return;
    businessInput.value = "";
    startResearch(business);
});

document.querySelectorAll(".chip[data-query]").forEach(chip => {
    chip.addEventListener("click", () => {
        businessInput.value = chip.dataset.query;
        businessInput.focus();
    });
});

$("toggleSidebarButton").addEventListener("click", () => toggleSidebar(false));
$("closeSidebarButton").addEventListener("click", () => toggleSidebar(true));
$("newResearchButton").addEventListener("click", () => {
    toggleSidebar(true);
    hideReport();
    welcome.classList.remove("hidden");
    businessInput.focus();
});

clearHistoryButton.addEventListener("click", async () => {
    if (!confirm("Clear all saved businesses? This cannot be undone.")) return;
    try {
        await api("/api/reports", { method: "DELETE" });
        hideReport();
        await loadHistory();
    } catch (error) {
        alert(error.message);
    }
});

$("copyReportButton").addEventListener("click", async () => {
    const text = reportContent.innerText.trim();
    if (!text) return;
    try {
        await navigator.clipboard.writeText(text);
    } catch {
        const area = document.createElement("textarea");
        area.value = text;
        area.style.position = "fixed";
        document.body.appendChild(area);
        area.select();
        document.execCommand("copy");
        area.remove();
    }
});

$("downloadReportButton").addEventListener("click", () => {
    if (!activeReportId) return;
    window.open(`/api/reports/${activeReportId}/pdf`, "_blank");
});

$("logoutButton").addEventListener("click", async () => {
    try {
        await fetch("/api/auth/logout", { method: "POST" });
    } finally {
        window.location.href = "/login";
    }
});

// ── Init ──────────────────────────────────────────────────────
toggleSidebar(window.innerWidth < 720);
api("/api/auth/me")
    .then(loadHistory)
    .catch(() => {});
