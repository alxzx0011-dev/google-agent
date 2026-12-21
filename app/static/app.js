const researchForm = document.getElementById("researchForm");
const businessInput = document.getElementById("businessInput");
const researchButton = document.getElementById("researchButton");
const loading = document.getElementById("loading");
const errorMessage = document.getElementById("errorMessage");
const reportSection = document.getElementById("reportSection");
const reportBusiness = document.getElementById("reportBusiness");
const reportMeta = document.getElementById("reportMeta");
const reportContent = document.getElementById("reportContent");
const structuredResults = document.getElementById("structuredResults");
const reportsList = document.getElementById("reportsList");
const totalReports = document.getElementById("totalReports");
const copyReportButton = document.getElementById("copyReportButton");
const clearHistoryButton = document.getElementById("clearHistoryButton");
const progressPanel = document.getElementById("progressPanel");
const progressDetails = document.getElementById("progressDetails");
const progressFill = progressPanel.querySelector(".progress-fill");
const downloadPdfButton = document.getElementById("downloadPdfButton");

let activeReportId = null;
let activeJobId = null;
let stopPolling = false;
let progressDismissed = false;

function renderProgress(progress = {}) {
    if (!progressDismissed) progressPanel.classList.remove("hidden");
    progressFill.style.width = `${Math.max(0, Math.min(100, Number(progress.percent) || 0))}%`;
    progressDetails.innerHTML = "";
    progressDetails.appendChild(makeElement("p", progress.message || "Researching…", "progress-message"));
    (progress.steps || []).forEach(step => {
        const row = makeElement("div", "", `progress-step status-${step.status || "pending"}`);
        row.append(makeElement("span", step.label || step.key), makeElement("small", step.status || "pending"));
        if (step.detail) row.appendChild(makeElement("p", step.detail));
        progressDetails.appendChild(row);
    });
}

async function pollResearchJob(jobId) {
    while (!stopPolling) {
        const response = await fetch(`/api/research/jobs/${encodeURIComponent(jobId)}`);
        const job = await response.json();
        if (!response.ok) throw new Error(job.detail || "Could not read research progress.");
        renderProgress(job.progress || {});
        if (job.status === "completed") return job.result;
        if (job.status === "failed") throw new Error(job.error || "Research failed.");
        await new Promise(resolve => setTimeout(resolve, 1100));
    }
    throw new Error("Research was stopped.");
}

function makeElement(tag, text = "", className = "") {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
}

function addField(container, label, value) {
    if (Array.isArray(value)) {
        value = value.filter(item => item !== null && item !== undefined && item !== "").join(", ");
    }
    if (value === undefined || value === null || value === "") return;

    const row = makeElement("div", "", "field");
    row.append(
        makeElement("span", label, "field-label"),
        makeElement("span", String(value), "field-value")
    );
    container.appendChild(row);
}

function addLink(container, url, text = "Open") {
    if (typeof url !== "string" || !/^https?:\/\//.test(url)) return;

    const anchor = makeElement("a", text, "external-link");
    anchor.href = url;
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    container.appendChild(anchor);
}

function createCard(title) {
    const card = makeElement("section", "", "data-card");
    card.appendChild(makeElement("h3", title, "data-card-title"));
    return card;
}

function formatCount(value) {
    const number = Number(value);
    return Number.isFinite(number) ? number.toLocaleString() : String(value ?? "?");
}

function socialLabel(url) {
    const hosts = {
        "facebook.com": "Facebook",
        "instagram.com": "Instagram",
        "twitter.com": "Twitter / X",
        "x.com": "Twitter / X",
        "linkedin.com": "LinkedIn",
        "youtube.com": "YouTube",
        "tiktok.com": "TikTok"
    };

    try {
        const host = new URL(url).hostname.replace(/^www\./, "");
        for (const [domain, label] of Object.entries(hosts)) {
            if (host === domain || host.endsWith(`.${domain}`)) return label;
        }
        return host;
    } catch (error) {
        return "Profile";
    }
}

function addSocialLinks(container, urls) {
    const seen = new Set();
    const links = makeElement("div", "", "social-links");
    const row = makeElement("div", "", "field");
    row.appendChild(makeElement("span", "Social", "field-label"));

    (urls || []).forEach(url => {
        if (typeof url !== "string" || !/^https?:\/\//.test(url) || seen.has(url)) return;
        seen.add(url);

        const anchor = makeElement("a", socialLabel(url), "social-link");
        anchor.href = url;
        anchor.target = "_blank";
        anchor.rel = "noopener noreferrer";
        links.appendChild(anchor);
    });

    if (links.childNodes.length) {
        row.appendChild(links);
        container.appendChild(row);
    }
}

function addTags(container, label, values) {
    const items = (values || [])
        .filter(value => typeof value === "string" && value.trim())
        .map(value => value.trim());
    if (!items.length) return;

    const row = makeElement("div", "", "field tag-field");
    row.appendChild(makeElement("span", label, "field-label"));

    const tags = makeElement("div", "", "tag-list");
    items.forEach(value => tags.appendChild(makeElement("span", value, "tag")));
    row.appendChild(tags);
    container.appendChild(row);
}

function allMapsMatches(results) {
    const seen = new Set();
    const matches = [];
    (results.google_maps_lookup || []).forEach(group => {
        if (!group || !Array.isArray(group.matches)) return;
        group.matches.forEach(match => {
            if (!match) return;
            const key = match.place_id || `${match.name}|${match.address}`;
            if (seen.has(key)) return;
            seen.add(key);
            matches.push(match);
        });
    });
    return matches;
}

function isSocialUrl(url) {
    if (typeof url !== "string") return false;
    try {
        const host = new URL(url).hostname.replace(/^www\./, "").toLowerCase();
        const socials = [
            "facebook.com", "instagram.com", "twitter.com", "x.com",
            "linkedin.com", "youtube.com", "youtu.be", "tiktok.com",
            "wa.me", "whatsapp.com", "pinterest.com", "threads.net",
            "snapchat.com"
        ];
        return socials.some(domain => host === domain || host.endsWith(`.${domain}`));
    } catch (error) {
        return false;
    }
}

function renderMapsMatch(container, match) {
    addField(container, "Name", match.name);
    addField(container, "Tagline", match.tagline);
    addField(container, "Category", (match.categories || []).join(", ") || match.category);
    addField(container, "Price", match.price_hint);
    addField(container, "Address", match.address);
    addField(
        container,
        "Area",
        [match.neighborhood, match.city].filter(Boolean).join(", ")
    );
    addField(container, "Timezone", match.timezone);
    if (match.latitude !== null && match.latitude !== undefined &&
        match.longitude !== null && match.longitude !== undefined) {
        addField(container, "Coordinates", `${match.latitude}, ${match.longitude}`);
    }
    addField(container, "Phone", match.phone);
    if (match.website) {
        addField(
            container,
            "Website on Google Maps",
            isSocialUrl(match.website)
                ? `${match.website} (social profile, not an official website)`
                : match.website
        );
    }

    if (match.rating !== null && match.rating !== undefined) {
        addField(container, "Google rating", `${match.rating} / 5`);
    }
    if (match.review_count !== null && match.review_count !== undefined) {
        addField(container, "Reviews", `${formatCount(match.review_count)} reviews`);
    }
    addField(container, "Status", match.current_status);
    if ((match.opening_hours || []).length) {
        addField(container, "Hours", match.opening_hours.join(" | "));
    }
    if ((match.special_hours || []).length) {
        addField(container, "Special hours", match.special_hours.join(" | "));
    }
    if ((match.photos || []).length) {
        addField(container, "Photos", `${match.photos.length} available`);
    }

    addTags(container, "Highlights", match.highlights);
    Object.entries(match.attributes || {}).forEach(([label, values]) => {
        addTags(container, label, values);
    });
    addTags(container, "Review topics", match.review_topics);

    const links = makeElement("div", "", "link-row");
    addLink(links, match.maps_url, "Open in Google Maps");
    addLink(links, match.reviews_url, "Read Google reviews");
    if (links.childNodes.length) container.appendChild(links);

    const gallery = makeElement("div", "", "photo-gallery");
    (match.photos || []).slice(0, 4).forEach(url => {
        if (typeof url !== "string" || !/^https?:\/\//.test(url)) return;

        const anchor = makeElement("a");
        anchor.href = url;
        anchor.target = "_blank";
        anchor.rel = "noopener noreferrer";

        const image = makeElement("img");
        image.src = url;
        image.alt = "Business photo";
        image.loading = "lazy";

        anchor.appendChild(image);
        gallery.appendChild(anchor);
    });
    if (gallery.childNodes.length) container.appendChild(gallery);
}

function renderSiteCard(site) {
    const schema = site.schema || {};
    const siteCard = createCard("Official Website Information");

    addField(siteCard, "Website", site.website);
    addField(siteCard, "Title", schema.name || site.site_name || site.business_name);
    addField(siteCard, "Language", (site.meta || {}).language);
    addField(siteCard, "Slogan", schema.slogan);
    addField(
        siteCard,
        "Description",
        schema.description || site.meta_description || site.description
    );
    addField(siteCard, "Category", schema.category);
    addField(siteCard, "Price range", schema.price_range);
    addField(siteCard, "Cuisines", schema.cuisines);
    addField(siteCard, "Founded", schema.founding_date);
    addField(siteCard, "Address", schema.address);
    addField(siteCard, "Phone", schema.telephone || (site.phones || []).join(", "));
    addField(siteCard, "Email", schema.email || (site.emails || []).join(", "));
    addField(siteCard, "Hours", schema.opening_hours);
    addField(siteCard, "Payments", schema.payment_accepted);
    addField(siteCard, "Currencies", schema.currencies_accepted);
    addField(siteCard, "Reservations", schema.accepts_reservations);
    addField(siteCard, "Menu", schema.menu);

    if (schema.aggregate_rating) {
        const rating = schema.aggregate_rating;
        addField(
            siteCard,
            "Website rating",
            `${rating.rating_value || "?"} / ${rating.best_rating || "5"} ` +
            `(${formatCount(rating.review_count || "?")} reviews)`
        );
    }

    const socials = [
        ...(site.social_links || []),
        ...(schema.same_as || [])
    ];
    if (socials.length) addSocialLinks(siteCard, socials);

    const usefulLinks = site.useful_links || {};
    const usefulRow = makeElement("div", "", "link-row");
    Object.entries(usefulLinks).forEach(([label, url]) => addLink(usefulRow, url, label));
    if (usefulRow.childNodes.length) siteCard.appendChild(usefulRow);

    addLink(siteCard, site.website, "Visit website");
    structuredResults.appendChild(siteCard);
}

function renderWebsiteAnalysis(analysis = {}) {
    if (!analysis || analysis.status !== "success") return;
    const card = createCard("What is inside the business website");
    const details = analysis.business_details || {};
    addField(card, "What the business offers", details.description || details.category);
    addField(card, "Website category", details.category);
    addField(card, "Public contact", [details.telephone, details.email].filter(Boolean).join(" · "));
    addField(card, "Public pages checked", analysis.page_count);

    const pages = (analysis.pages || []).filter(page => page.status === "success");
    if (pages.length) {
        addTags(card, "Pages found", pages.map(page => {
            const kind = page.kind ? page.kind[0].toUpperCase() + page.kind.slice(1) : "Page";
            let title = page.title || "Page";
            try { title = page.title || new URL(page.url).pathname || "Homepage"; } catch (_) { /* Keep generic title. */ }
            return `${kind}: ${title}`;
        }));
        const pageLinks = makeElement("div", "", "source-list");
        pages.forEach(page => addLink(pageLinks, page.url, page.title || page.kind || "Open page"));
        card.appendChild(pageLinks);
    }

    const features = (analysis.website_features || []).map(item => item.feature || item);
    if (features.length) addTags(card, "Website features", features);
    const products = (analysis.products || []).slice(0, 12);
    if (products.length) {
        const list = makeElement("div", "", "product-list");
        products.forEach(product => {
            const price = product.price
                ? ` · ${[product.currency, product.price].filter(Boolean).join(" ")}`
                : " · Price not listed";
            list.appendChild(makeElement("div", `${product.name || "Listed product"}${price}`, "product-item"));
        });
        card.appendChild(list);
    } else {
        addField(card, "Products and prices", "No public product prices were found on the pages checked.");
    }
    addField(card, "Account access", analysis.auth?.login_page ? "A public sign-in page is listed; no account was accessed." : "No sign-in page was found.");
    addField(card, "Sign-up", analysis.auth?.registration_page ? "A public registration page is listed; no form was submitted." : "No registration page was found.");
    addField(card, "What could improve", websiteNeeds(analysis));
    structuredResults.appendChild(card);
}

function websiteNeeds(analysis) {
    const needs = [];
    const details = analysis.business_details || {};
    if (!(details.telephone || analysis.contacts?.phones?.length)) needs.push("add a clear phone number");
    if (!(details.email || analysis.contacts?.emails?.length)) needs.push("publish a business email");
    if (!(analysis.products || []).some(product => product.price)) needs.push("show product or service prices");
    if (!(analysis.website_features || []).some(item => (item.feature || item).toLowerCase().includes("contact"))) {
        needs.push("make the contact or enquiry option easy to find");
    }
    return needs.length
        ? `Consider ${needs.join(", ")}.`
        : "Key contact and offer details are present; keep prices and business information current.";
}

function cleanReport(report) {
    const lines = [];
    let inCodeBlock = false;
    for (const rawLine of String(report || "").split(/\r?\n/)) {
        if (/^\s*```/.test(rawLine)) { inCodeBlock = !inCodeBlock; continue; }
        if (inCodeBlock) continue;
        if (/^\s*(import\s|from\s+.+\s+import\s|def\s+\w+\s*\(|class\s+\w+\s*[:(]|function\s+\w+\s*\(|const\s+\w+\s*=|let\s+\w+\s*=|var\s+\w+\s*=|<script\b|<\/script>|SELECT\s+.+\s+FROM\s)/i.test(rawLine)) continue;
        lines.push(rawLine.replace(/`([^`]+)`/g, "$1"));
    }
    return lines.join("\n").trim();
}

function renderReport(report) {
    reportContent.replaceChildren();
    const listItems = [];
    const flushList = () => {
        if (!listItems.length) return;
        const list = document.createElement("ul");
        listItems.splice(0).forEach(text => list.appendChild(makeElement("li", text.replace(/\*\*/g, ""))));
        reportContent.appendChild(list);
    };
    cleanReport(report).split(/\n/).forEach(line => {
        const value = line.trim();
        if (!value) { flushList(); return; }
        if (/^[-*+]\s+/.test(value)) { listItems.push(value.replace(/^[-*+]\s+/, "")); return; }
        flushList();
        const heading = value.match(/^#{1,3}\s+(.+)$/);
        if (heading) reportContent.appendChild(makeElement("h3", heading[1].replace(/\*\*/g, ""), "report-subheading"));
        else reportContent.appendChild(makeElement("p", value.replace(/\*\*/g, "")));
    });
    flushList();
}

function displayResearchData(results = {}) {
    structuredResults.innerHTML = "";

    // Google Maps business details for every branch found.
    const matches = allMapsMatches(results);
    if (matches.length) {
        matches.forEach((match, index) => {
            const title = index === 0
                ? "Google Maps Business Data"
                : `Google Maps — ${match.name || `Branch ${index + 1}`}`;
            const mapsCard = createCard(title);
            renderMapsMatch(mapsCard, match);
            structuredResults.appendChild(mapsCard);
        });
    } else {
        const mapsCard = createCard("Google Maps Business Data");
        mapsCard.appendChild(makeElement("p", "No Google Maps data found.", "empty-state"));
        structuredResults.appendChild(mapsCard);
    }

    // Official website information, when available.
    const sites = (results.extract_business_details || [])
        .filter(item => item && item.status === "success");
    sites.forEach(site => renderSiteCard(site));

    // Social and online presence summary (works even when no real website exists).
    const socialMap = new Map();
    const addProfile = (url, platform) => {
        if (typeof url !== "string" || !/^https?:\/\//.test(url) || socialMap.has(url)) return;
        socialMap.set(url, platform || socialLabel(url));
    };
    (results.social_profiles || []).forEach(profile => {
        if (profile && profile.url) addProfile(profile.url, profile.platform);
    });
    matches.forEach(match => {
        if (isSocialUrl(match.website)) addProfile(match.website);
    });
    sites.forEach(site => {
        [...(site.social_links || []), ...((site.schema || {}).same_as || [])]
            .forEach(url => addProfile(url));
    });

    if (socialMap.size || matches.length) {
        const presenceCard = createCard("Social & Online Presence");
        const websiteFields = matches
            .filter(match => match.website)
            .map(match => `${match.name}: ${match.website}`);
        if (websiteFields.length) {
            addField(presenceCard, "Website field on Google Maps", websiteFields.join(" | "));
        }
        if (!sites.length) {
            addField(
                presenceCard,
                "Official website",
                matches.some(match => isSocialUrl(match.website))
                    ? "No official website found — Google Maps links to a social profile"
                    : "Not found"
            );
        }
        if (socialMap.size) {
            const links = makeElement("div", "", "social-links");
            const row = makeElement("div", "", "field");
            row.appendChild(makeElement("span", "Social profiles", "field-label"));
            socialMap.forEach((label, url) => {
                const anchor = makeElement("a", label, "social-link");
                anchor.href = url;
                anchor.target = "_blank";
                anchor.rel = "noopener noreferrer";
                links.appendChild(anchor);
            });
            row.appendChild(links);
            presenceCard.appendChild(row);
        }
        structuredResults.appendChild(presenceCard);
    }

    const competitorData = results.competitors || {};
    const competitorCard = createCard("Competitor landscape");
    const comparison = competitorData.comparison || {};
    addField(competitorCard, "Search area", competitorData.search_area);
    addField(competitorCard, "Category", competitorData.primary_category);
    addField(competitorCard, "Target average rating", comparison.target_avg_rating);
    addField(competitorCard, "Competitor average rating", comparison.competitor_avg_rating);
    (competitorData.competitors || []).slice(0, 8).forEach(competitor => {
        const item = makeElement("div", "", "competitor-item");
        const name = makeElement("strong", competitor.name || "Competitor");
        item.appendChild(name);
        const facts = [competitor.rating != null ? `${competitor.rating}★` : "Rating unavailable"];
        if (competitor.review_count != null) facts.push(`${formatCount(competitor.review_count)} reviews`);
        if (competitor.distance_km != null) facts.push(`${competitor.distance_km} km`);
        item.appendChild(makeElement("span", facts.join(" · ")));
        addLink(item, competitor.maps_url || competitor.source_url, "Google Maps");
        if (competitor.website) addLink(item, competitor.website, "Website");
        competitorCard.appendChild(item);
    });
    if (competitorCard.childNodes.length > 1) structuredResults.appendChild(competitorCard);

    const sentiment = results.sentiment || {};
    const sentimentCard = createCard("Review sentiment");
    addField(sentimentCard, "Method", sentiment.method);
    addField(sentimentCard, "Overall", (sentiment.overall || {}).label);
    addField(sentimentCard, "Summary", sentiment.summary);
    addField(sentimentCard, "Evidence sample size", (sentiment.overall || {}).sample_size);
    if (sentiment.caveats && sentiment.caveats.length) addTags(sentimentCard, "Caveats", sentiment.caveats);
    if (sentimentCard.childNodes.length > 1) structuredResults.appendChild(sentimentCard);
}

function formatDate(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value || "");
    return date.toLocaleDateString(undefined, {
        day: "numeric",
        month: "short",
        year: "numeric"
    });
}

async function loadReports() {
    try {
        const response = await fetch("/api/reports");
        if (!response.ok) throw new Error("Could not load reports.");

        const reports = await response.json();
        totalReports.textContent = reports.length;
        clearHistoryButton.disabled = reports.length === 0;
        reportsList.innerHTML = "";

        if (!reports.length) {
            reportsList.appendChild(
                makeElement("p", "No reports yet. Search a business to create one.", "empty-state")
            );
            return;
        }

        reports.forEach(report => {
            const item = makeElement("div", "", "report-item");
            const info = makeElement("div", "", "report-item-info");
            info.append(
                makeElement("strong", report.business_name),
                makeElement("span", formatDate(report.created_at), "report-date")
            );

            const actions = makeElement("div", "", "report-actions");

            const viewButton = makeElement("button", "View", "view-button");
            viewButton.type = "button";
            viewButton.addEventListener("click", () => openReport(report.id));

            const deleteButton = makeElement("button", "", "delete-button");
            deleteButton.title = "Delete report";
            deleteButton.setAttribute("aria-label", `Delete report for ${report.business_name}`);
            deleteButton.innerHTML =
                '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
                'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
                '<path d="M3 6h18"></path>' +
                '<path d="M8 6V4h8v2"></path>' +
                '<path d="M19 6l-1 14H6L5 6"></path>' +
                '<path d="M10 11v6M14 11v6"></path>' +
                '</svg>';
            deleteButton.addEventListener("click", () => deleteReport(report.id, report.business_name));

            actions.append(viewButton, deleteButton);
            item.append(info, actions);
            reportsList.appendChild(item);
        });
    } catch (error) {
        clearHistoryButton.disabled = true;
        reportsList.innerHTML = "";
        reportsList.appendChild(makeElement("p", error.message, "empty-state error-text"));
    }
}

async function deleteReport(reportId, businessName) {
    if (!confirm(`Delete report "${businessName}"?`)) return;

    try {
        const response = await fetch(`/api/reports/${reportId}`, { method: "DELETE" });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Could not delete report.");

        if (String(activeReportId) === String(reportId)) {
            reportSection.classList.add("hidden");
            activeReportId = null;
        }
        await loadReports();
    } catch (error) {
        alert(error.message);
    }
}

async function showReport(report) {
    const reportId = report.report_id ?? report.id;
    activeReportId = reportId ?? null;
    const meta = [];
    if (reportId) meta.push(`Report #${reportId}`);
    if (report.created_at) meta.push(formatDate(report.created_at));

    reportBusiness.textContent = report.business_name;
    reportMeta.textContent = meta.join(" · ") || "Based on public Google Maps data";
    renderReport((report.report || "").trim() ||
        "No report text was saved for this entry. Check the research findings below.");
    downloadPdfButton.href = reportId ? `/api/reports/${reportId}/pdf` : "#";
    downloadPdfButton.hidden = !reportId;

    structuredResults.innerHTML = "";
    if (report.results && Object.keys(report.results).length) {
        displayResearchData(report.results);
        renderWebsiteAnalysis(report.results.website_analysis || {});
    } else {
        structuredResults.appendChild(
            makeElement("p", "Structured results are not stored in this report.", "empty-state")
        );
    }
    renderIntelligence(report.intelligence || {});

    reportSection.classList.remove("hidden");
    reportSection.scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderIntelligence(intelligence) {
    const completeness = intelligence.completeness || {};
    const competitors = intelligence.statistics || {};
    const sources = intelligence.sources || [];
    const card = createCard("Research quality & source links");
    if (completeness.score !== undefined) {
        addField(card, "Completeness", `${completeness.score}/100`);
    }
    addField(card, "Sources recorded", sources.length);
    addField(card, "Evidence-backed findings", (competitors.evidence_items ?? ""));
    const gaps = intelligence.gaps || [];
    addField(card, "Open research gaps", gaps.length);
    if (gaps.length) addTags(card, "Needs more verification", gaps.slice(0, 5).map(gap => gap.description || gap.field).filter(Boolean));
    const sourceList = makeElement("div", "", "source-list");
    sources.slice(0, 12).forEach(source => {
        if (!source.url) return;
        const link = makeElement("a", `${source.id || "Source"} · ${source.title || source.type || source.url}`, "external-link");
        link.href = source.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        sourceList.appendChild(link);
    });
    if (sourceList.childNodes.length) card.appendChild(sourceList);
    if (card.childNodes.length > 1) structuredResults.prepend(card);

    const recommendations = intelligence.recommendations || [];
    if (recommendations.length) {
        const recommendationCard = createCard("What this business should improve");
        recommendations.slice(0, 6).forEach(item => {
            const action = typeof item === "string" ? item : item.action || item.text || item.recommendation || "";
            if (!action) return;
            const recommendation = makeElement("div", "", "recommendation-item");
            recommendation.appendChild(makeElement("strong", action));
            if (item.rationale) recommendation.appendChild(makeElement("p", item.rationale));
            if (item.priority) recommendation.appendChild(makeElement("span", `${item.priority} priority`, `priority-${item.priority}`));
            recommendationCard.appendChild(recommendation);
        });
        if (recommendationCard.childNodes.length > 1) structuredResults.prepend(recommendationCard);
    }
}

async function openReport(reportId) {
    try {
        const response = await fetch(`/api/reports/${reportId}`);
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Could not open report.");
        await showReport(data);
    } catch (error) {
        alert(error.message);
    }
}

researchForm.addEventListener("submit", async event => {
    event.preventDefault();

    const business = businessInput.value.trim();
    if (business.length < 2) return;

    researchButton.disabled = true;
    loading.classList.remove("hidden");
    errorMessage.classList.add("hidden");
    reportSection.classList.add("hidden");

    try {
        const response = await fetch("/api/research/start", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ business })
        });
        const started = await response.json();
        if (!response.ok) throw new Error(started.detail || "Could not start research.");
        activeJobId = started.job_id;
        stopPolling = false;
        progressDismissed = false;
        const data = await pollResearchJob(activeJobId);
        activeJobId = null;

        await showReport(data);
        businessInput.value = "";
        await loadReports();
    } catch (error) {
        activeJobId = null;
        errorMessage.textContent = error.message;
        errorMessage.classList.remove("hidden");
    } finally {
        progressPanel.classList.add("hidden");
        researchButton.disabled = false;
        loading.classList.add("hidden");
    }
});

document.getElementById("closeProgressButton").addEventListener("click", () => {
    // Closing the panel only hides progress; it does not cancel the running research.
    progressDismissed = true;
    progressPanel.classList.add("hidden");
});

copyReportButton.addEventListener("click", async () => {
    const text = reportContent.textContent.trim();
    if (!text) return;

    const originalLabel = copyReportButton.textContent;
    try {
        if (navigator.clipboard && window.isSecureContext) {
            await navigator.clipboard.writeText(text);
        } else {
            const area = document.createElement("textarea");
            area.value = text;
            area.style.position = "fixed";
            area.style.opacity = "0";
            document.body.appendChild(area);
            area.select();
            document.execCommand("copy");
            area.remove();
        }
        copyReportButton.textContent = "Copied";
    } catch (error) {
        copyReportButton.textContent = "Copy failed";
    }

    setTimeout(() => {
        copyReportButton.textContent = originalLabel;
    }, 1500);
});

clearHistoryButton.addEventListener("click", async () => {
    if (!confirm("Clear all saved reports? This cannot be undone.")) return;

    try {
        const response = await fetch("/api/reports", { method: "DELETE" });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Could not clear history.");

        reportSection.classList.add("hidden");
        activeReportId = null;
        await loadReports();
    } catch (error) {
        alert(error.message);
    }
});

document.querySelectorAll(".chip[data-query]").forEach(chip => {
    chip.addEventListener("click", () => {
        businessInput.value = chip.dataset.query;
        businessInput.focus();
    });
});

document.getElementById("refreshButton").addEventListener("click", loadReports);
loadReports();
