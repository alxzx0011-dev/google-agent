"""Master AI agent orchestrator: plans, researches, verifies, critiques and reports."""

import logging
import time

from app.agent.planner import build_plan
from app.agent.progress import NullTracker
from app.agent.synthesizer import (
    ai_gap_review, build_knowledge, build_recommendations, build_statistics,
    check_completeness, fallback_report, generate_ai_report, utcnow,
)
from app.database.db import save_report
from app.services.groq_service import get_usage, reset_usage
from app.services.sentiment import analyze_sentiment
from app.services.web_service import playwright_usage, reset_playwright_budget
from app.tools.business_details import is_social_url
from app.tools.competitors import research_competitors
from app.tools.google_maps import google_maps_lookup
from app.tools.reputation import research_reputation
from app.tools.social_research import research_social
from app.tools.web_search import search_many, web_search
from app.tools.website_analyzer import analyze_business_website

logger = logging.getLogger(__name__)

LOCATION_LIMIT = 5
MAX_SEARCH_QUERIES = 5


def _matches(data):
    """Return every unique place found across all lookup groups."""

    matches, seen = [], set()
    for group in data.get("google_maps_lookup", []):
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


def _seed_social_profiles(matches, website_analysis):
    seeds = []
    for match in matches:
        website = match.get("website") or ""
        if website and is_social_url(website):
            seeds.append({
                "url": website,
                "source": f"Google Maps website field ({match.get('name') or 'location'})",
            })
    if isinstance(website_analysis, dict) and website_analysis.get("status") == "success":
        for url in (website_analysis.get("contacts") or {}).get("social_links") or []:
            seeds.append({"url": url, "source": f"Official website {website_analysis.get('website')}"})
        for url in website_analysis.get("social_links") or []:
            if not any(seed["url"] == url for seed in seeds):
                seeds.append({"url": url, "source": f"Official website {website_analysis.get('website')}"})
        schema = website_analysis.get("schema") or {}
        for url in schema.get("same_as") or []:
            if not any(seed["url"] == url for seed in seeds):
                seeds.append({"url": url, "source": f"Website schema.org sameAs ({website_analysis.get('website')})"})
    legacy = (website_analysis or {}).get("legacy") if isinstance(website_analysis, dict) else None
    if isinstance(legacy, dict) and legacy.get("status") == "success":
        for url in legacy.get("social_links") or []:
            if not any(seed["url"] == url for seed in seeds):
                seeds.append({"url": url, "source": f"Official website {legacy.get('website')}"})
    return seeds


def _merge_search_results(existing, new_items):
    seen = {str(item.get("url", "")).split("#")[0].rstrip("/").lower() for item in existing}
    merged = list(existing)
    for item in new_items:
        key = str(item.get("url", "")).split("#")[0].rstrip("/").lower()
        if key and key not in seen:
            seen.add(key)
            merged.append(item)
    return merged


def run_agent(business, progress=None):
    """Run the full business intelligence pipeline and save the report."""

    tracker = progress or NullTracker()
    started = time.time()
    business = (business or "").strip()
    if len(business) < 2:
        raise ValueError("Business name must be at least 2 characters")

    reset_usage()
    reset_playwright_budget()

    data = {
        "original_request": business,
        "google_maps_lookup": [],
        "extract_business_details": [],
        "social_profiles": [],
        "tool_errors": [],
        "plan": None,
        "search_results": [],
        "search_queries": [],
        "website_analysis": None,
        "social_research": None,
        "reputation": None,
        "competitors": None,
        "sentiment": None,
        "follow_up_searches": [],
        "sources": [],
        "evidence": [],
        "conflicts": [],
        "duplicates": [],
        "gaps": [],
        "completeness": {},
        "recommendations": [],
    }
    errors = data["tool_errors"]
    tools_used = []

    def record_error(tool, error, **extra):
        errors.append({"tool": tool, "error": str(error)[:300], **extra})
        logger.warning("[%s] %s", tool, error)

    try:
        # ------------------------------------------------------------------
        # 1. AI research planning
        # ------------------------------------------------------------------
        tracker.start("planning", "AI is reading the request and planning the research…")
        plan = build_plan(business, use_ai=True)
        data["plan"] = plan
        tools = list(plan.get("tools") or [])
        skill_name = plan.get("business_name_hint") or business
        tracker.complete(
            "planning",
            f"{'AI' if plan.get('planner') == 'ai' else 'Rule-based'} plan · "
            f"{len(plan.get('web_queries') or [])} web, {len(plan.get('social_queries') or [])} social, "
            f"{len(plan.get('competitor_queries') or [])} competitor queries",
        )
        logger.info("Plan for %r: %s", business, plan.get("planner"))

        # ------------------------------------------------------------------
        # 2. Google Maps / Google Business lookup
        # ------------------------------------------------------------------
        tracker.start("google_maps", f"Looking up “{plan.get('maps_query') or business}” on Google Maps…")
        tools_used.append("google_maps_lookup")
        try:
            maps_result = google_maps_lookup(plan.get("maps_query") or business, LOCATION_LIMIT)
            data["google_maps_lookup"].append(maps_result)
        except Exception as error:
            record_error("google_maps_lookup", error)
        matches = _matches(data)
        if not matches and (plan.get("maps_query") or business) != business:
            try:
                data["google_maps_lookup"].append(google_maps_lookup(business, LOCATION_LIMIT))
                matches = _matches(data)
            except Exception as error:
                record_error("google_maps_lookup", error)
        if matches:
            tracker.complete("google_maps", f"{len(matches)} Google Business listing(s) matched")
        else:
            tracker.complete("google_maps", "No Google Maps listing matched — continuing with web research")

        # Use the official Maps name (plus query) for matching/deduping later steps.
        display_name = matches[0].get("name") if matches else skill_name
        match_name_full = " ".join(x for x in (business, matches[0].get("name") if matches else "") if x)

        # ------------------------------------------------------------------
        # 3. Web & directory search (AI decides queries; capped + cached)
        # ------------------------------------------------------------------
        web_queries, social_queries, directory_queries = [], [], []
        if "web_search" in tools:
            web_queries = list(plan.get("web_queries") or [])
        if "social" in tools:
            social_queries = list(plan.get("social_queries") or [])
        if "reputation" in tools:
            directory_queries = list(plan.get("directory_queries") or [])
        # Keep one business-specific slice from each source class so the search
        # budget adds coverage instead of spending the first slots on one list.
        search_queries = (web_queries[:3] + social_queries[:1] + directory_queries[:1])[:MAX_SEARCH_QUERIES]

        if search_queries and "web_search" in tools:
            tracker.start("web_search", f"Running {len(search_queries)} targeted public web searches…")
            tools_used.append("web_search")
            search = search_many(search_queries, max_results=5, limit=MAX_SEARCH_QUERIES)
            data["search_results"] = search["results"]
            data["search_queries"] = search["queries"]
            if search.get("errors"):
                errors.extend({"tool": "web_search", **err} for err in search["errors"][:3])
            tracker.complete(
                "web_search",
                f"{len(search['results'])} unique public result(s) from {len(search['queries'])} query(ies)"
                + (f" · {len(search.get('errors') or [])} query failure(s)" if search.get("errors") else ""),
            )
        elif "web_search" in tools:
            tracker.skip("web_search", "The plan did not include web search queries")
        else:
            tracker.skip("web_search", "AI planner decided web search is not required")

        # ------------------------------------------------------------------
        # 4. Official website discovery + crawl
        # ------------------------------------------------------------------
        tracker.start("website", "Discovering the official website and crawling public pages…")
        website_analysis = None
        if "website" in tools:
            tools_used.append("website_analyzer")
            try:
                website_analysis = analyze_business_website(match_name_full or display_name, matches, data["search_results"])
            except Exception as error:
                record_error("website_analyzer", error)
            if website_analysis:
                data["website_analysis"] = website_analysis
                legacy = website_analysis.get("legacy")
                if isinstance(legacy, dict) and legacy.get("status") == "success":
                    data["extract_business_details"].append(legacy)
                if website_analysis.get("status") == "success":
                    tracker.complete(
                        "website",
                        f"{website_analysis.get('final_url')} — {website_analysis.get('page_count', 0)} page(s), "
                        f"{len(website_analysis.get('products') or [])} product(s), "
                        f"{website_analysis.get('playwright_pages', 0)} JS-rendered page(s)",
                    )
                else:
                    tracker.complete(
                        "website",
                        f"Listed website unreachable ({website_analysis.get('website')}: {website_analysis.get('error')})",
                    )
            else:
                tracker.complete("website", "No official website could be verified — recorded as a research gap")
        else:
            tracker.skip("website", "Skipped by research plan")

        # ------------------------------------------------------------------
        # 5. Social profile research
        # ------------------------------------------------------------------
        if "social" in tools:
            tracker.start("social", "Checking public social profiles (no login bypass)…")
            tools_used.append("social_research")
            try:
                seeds = _seed_social_profiles(matches, website_analysis)
                social = research_social(display_name, seeds, matches, data["search_results"])
                data["social_research"] = social
                data["social_profiles"] = [
                    {"platform": p.get("platform"), "url": p.get("url"), "source": p.get("source")}
                    for p in social.get("profiles") or []
                ]
                accessible = sum(1 for p in social.get("profiles") or [] if p.get("accessible"))
                tracker.complete(
                    "social",
                    f"{social.get('profile_count', 0)} profile(s) found · {accessible} publicly accessible · "
                    f"{sum(1 for p in social.get('profiles') or [] if p.get('status') == 'login_wall')} login-walled",
                )
            except Exception as error:
                record_error("social_research", error)
                tracker.fail("social", str(error)[:160])
        else:
            tracker.skip("social", "AI planner decided social research is not required")

        # ------------------------------------------------------------------
        # 6. Reputation (ratings, review topics, public directories)
        # ------------------------------------------------------------------
        tracker.start("reputation", "Collecting public ratings, review topics and directory listings…")
        tools_used.append("reputation_research")
        try:
            rep_search = data["search_results"] if "reputation" in tools else []
            reputation = research_reputation(display_name, matches, rep_search, website_analysis)
            data["reputation"] = reputation
            combined = reputation.get("combined") or {}
            tracker.complete(
                "reputation",
                f"{combined.get('total_reviews', 0)} Google ratings · "
                f"{reputation.get('directory_count_accessible', 0)} accessible directory page(s) · "
                f"review text {'available' if reputation.get('reviews_available') else 'not public'}",
            )
        except Exception as error:
            record_error("reputation_research", error)
            data["reputation"] = {"google": [], "directories": [], "combined": {}, "review_topics": [],
                                  "review_samples": [], "reviews_available": False, "notes": []}
            tracker.fail("reputation", str(error)[:160])

        # ------------------------------------------------------------------
        # 7. Competitor analysis
        # ------------------------------------------------------------------
        if "competitors" in tools:
            tracker.start("competitors", "Searching Google Maps for nearby competitors…")
            tools_used.append("competitors_research")
            try:
                competitors = research_competitors(display_name, matches, plan=plan)
                data["competitors"] = competitors
                comparison = competitors.get("comparison") or {}
                tracker.complete(
                    "competitors",
                    f"{competitors.get('competitor_count', 0)} nearby competitor(s) in "
                    f"{competitors.get('search_area') or 'the local area'} · "
                    f"target {comparison.get('target_avg_rating')}★ vs competitors {comparison.get('competitor_avg_rating')}★",
                )
            except Exception as error:
                record_error("competitors_research", error)
                data["competitors"] = {"competitors": [], "comparison": {}, "competitor_count": 0, "errors": []}
                tracker.fail("competitors", str(error)[:160])
        else:
            tracker.skip("competitors", "Skipped by research plan")

        # ------------------------------------------------------------------
        # 8. Sentiment analysis
        # ------------------------------------------------------------------
        tracker.start("sentiment", "Analyzing customer sentiment from public evidence…")
        tools_used.append("sentiment_analysis")
        try:
            reputation = data.get("reputation") or {}
            review_samples = reputation.get("review_samples") or []
            review_topics = reputation.get("review_topics") or []
            branch_ratings = [
                {"rating": m.get("rating"), "review_count": m.get("review_count")}
                for m in matches if isinstance(m.get("rating"), (int, float))
            ]
            sentiment = analyze_sentiment(
                display_name, review_samples=review_samples, review_topics=review_topics,
                branch_ratings=branch_ratings, use_ai=("sentiment" in tools),
            )
            data["sentiment"] = sentiment
            overall = sentiment.get("overall") or {}
            tracker.complete(
                "sentiment",
                f"Method: {sentiment.get('method')} · label: {overall.get('label')}"
                + (" · AI-assisted" if sentiment.get("ai_used") else ""),
            )
        except Exception as error:
            record_error("sentiment_analysis", error)
            data["sentiment"] = {"method": "insufficient_data", "overall": {"label": "unknown"},
                                 "summary": "Sentiment analysis failed.", "aspects": [], "caveats": []}
            tracker.fail("sentiment", str(error)[:160])

        # ------------------------------------------------------------------
        # 9. AI gap review + targeted follow-up searches
        # ------------------------------------------------------------------
        tracker.start("gaps", "Checking research completeness and probing remaining gaps…")
        preliminary = build_knowledge(business, data, plan)
        try:
            gap_review = ai_gap_review(display_name, data, preliminary["gaps"])
        except Exception as error:
            record_error("ai_gap_review", error)
            gap_review = {"ai_used": False, "additional_gaps": [], "recommendations": [],
                          "completeness_notes": [], "error": str(error)[:200]}
        ai_gaps = gap_review.get("additional_gaps") or []

        follow_ups, executed_queries = [], set()
        follow_up_targets = []
        seen_follow_queries = set()
        for gap in (list(preliminary["gaps"]) + ai_gaps):
            query = (gap.get("suggested_query") or "").strip()
            if not query or query.lower() in seen_follow_queries:
                continue
            if query.lower() in {q.lower() for q in data.get("search_queries") or []}:
                continue
            seen_follow_queries.add(query.lower())
            follow_up_targets.append({"query": query, "reason": gap.get("description", "")[:160]})
        follow_up_targets = follow_up_targets[:2]
        if follow_up_targets and "web_search" in tools:
            tools_used.append("web_search_followup")
        for target in follow_up_targets:
            if "web_search" not in tools:
                break
            query = target["query"]
            try:
                response = web_search(query, max_results=5)
            except Exception as error:
                response = {"status": "failed", "error": str(error), "results": []}
            executed_queries.add(query.lower())
            new_items = []
            for item in response.get("results") or []:
                new_items.append({**item, "query": query, "follow_up": True})
            count = len(new_items)
            data["search_results"] = _merge_search_results(data["search_results"], new_items)
            follow_ups.append({
                "query": query, "reason": target["reason"], "status": response.get("status"),
                "results_count": count, "error": response.get("error"),
            })
            if response.get("status") == "success":
                data["search_queries"].append(query)

        data["follow_up_searches"] = follow_ups

        # If follow-ups / AI gap review revealed a website where none was found, try once more.
        website_now = data.get("website_analysis")
        website_ok_now = bool(isinstance(website_now, dict) and website_now.get("status") == "success")
        if follow_ups and not website_ok_now and "website" in tools:
            try:
                retry_website = analyze_business_website(
                    match_name_full or display_name, matches, data["search_results"],
                )
                if retry_website and retry_website.get("status") == "success":
                    data["website_analysis"] = retry_website
                    legacy = retry_website.get("legacy")
                    if isinstance(legacy, dict) and legacy.get("status") == "success":
                        existing_sites = {s.get("website") for s in data["extract_business_details"] if isinstance(s, dict)}
                        if legacy.get("website") not in existing_sites:
                            data["extract_business_details"].append(legacy)
                    follow_ups.append({
                        "query": "(follow-up outcome)", "reason": "Official website discovered from follow-up research",
                        "status": "success", "results_count": 1,
                        "outcome": f"Analysed {retry_website.get('website')} ({retry_website.get('page_count', 0)} pages)",
                    })
                    website_ok_now = True
            except Exception as error:
                record_error("website_analyzer_followup", error)

        # Re-run social/reputation lightly if follow-ups added new candidate results.
        if follow_ups and "social" in tools:
            try:
                old_social = data.get("social_research") or {}
                seeds = _seed_social_profiles(matches, data.get("website_analysis"))
                refreshed_social = research_social(
                    display_name, seeds, matches, data["search_results"],
                )
                if refreshed_social.get("profile_count", 0) >= old_social.get("profile_count", 0):
                    data["social_research"] = refreshed_social
                    data["social_profiles"] = [
                        {"platform": p.get("platform"), "url": p.get("url"), "source": p.get("source")}
                        for p in refreshed_social.get("profiles") or []
                    ]
            except Exception as error:
                record_error("social_research_followup", error)
        if follow_ups and "reputation" in tools and not (data.get("reputation") or {}).get("directory_count_accessible"):
            try:
                refreshed_rep = research_reputation(
                    display_name, matches, data["search_results"], data.get("website_analysis"),
                )
                data["reputation"] = refreshed_rep
            except Exception as error:
                record_error("reputation_research_followup", error)

        searched_lower = executed_queries
        for gap in ai_gaps:
            query = (gap.get("suggested_query") or "").strip().lower()
            if query and query in searched_lower:
                gap["auto_searched"] = True
                gap["follow_up_done"] = True
        tracker.complete(
            "gaps",
            f"AI gap review: {'used' if gap_review.get('ai_used') else 'heuristic only'} · "
            f"{len(follow_ups)} follow-up search(es) executed, {len(ai_gaps)} extra gap(s) identified",
        )

        # ------------------------------------------------------------------
        # 10. Synthesis: sources, evidence, conflicts, gaps, completeness
        # ------------------------------------------------------------------
        tracker.start("synthesis", "Building the evidence register and checking conflicts…")
        knowledge = build_knowledge(business, data, plan)
        merged_gaps = list(knowledge["gaps"])
        existing_fields = {g.get("field") for g in merged_gaps}
        existing_descriptions = {(g.get("description") or "").lower()[:60] for g in merged_gaps}
        for gap in ai_gaps:
            if gap.get("field") in existing_fields:
                continue
            if (gap.get("description") or "").lower()[:60] in existing_descriptions:
                continue
            merged_gaps.append(gap)
            existing_fields.add(gap.get("field"))
        severity_rank = {"high": 0, "medium": 1, "low": 2}
        merged_gaps.sort(key=lambda g: severity_rank.get(g.get("severity"), 3))
        merged_gaps = merged_gaps[:16]
        data["gaps"] = merged_gaps
        completeness = check_completeness(data, merged_gaps, plan)
        completeness["follow_ups_executed"] = len(follow_ups)
        completeness["ai_gap_review_used"] = bool(gap_review.get("ai_used"))
        data["completeness"] = completeness
        knowledge["completeness"] = completeness
        knowledge["gaps"] = merged_gaps
        recommendations = build_recommendations(data, merged_gaps, gap_review.get("recommendations"))
        data["recommendations"] = recommendations
        knowledge["recommendations"] = recommendations
        data["sources"] = knowledge["sources"]
        data["evidence"] = knowledge["evidence"]
        data["conflicts"] = knowledge["conflicts"]
        data["duplicates"] = knowledge["duplicates"]

        logger.info(
            "[SYNTHESIS] sources=%d evidence=%d conflicts=%d gaps=%d completeness=%s",
            len(knowledge["sources"]), len(knowledge["evidence"]), len(knowledge["conflicts"]),
            len(merged_gaps), completeness.get("score"),
        )
        tracker.complete(
            "synthesis",
            f"{len(knowledge['sources'])} sources · {len(knowledge['evidence'])} evidence items · "
            f"{len(knowledge['conflicts'])} conflict(s) · completeness {completeness.get('score')}/100",
        )

        # ------------------------------------------------------------------
        # 11. Final report (AI with deterministic fallback)
        # ------------------------------------------------------------------
        tracker.start("report", "Writing the final business intelligence report…")
        report, report_source = generate_ai_report(display_name, data, knowledge, max_tokens=2400)
        if not report or len(report.strip()) < 300:
            report = fallback_report(display_name, data, knowledge)
            report_source = "fallback"
        data["report_source"] = report_source

        duration = round(time.time() - started, 2)
        ai_usage = get_usage()
        pw_usage = playwright_usage()
        execution = {
            "planner": plan.get("planner"),
            "tools_used": tools_used,
            "search_queries": data.get("search_queries") or [],
            "follow_up_searches": [
                {"query": f.get("query"), "status": f.get("status"),
                 "results_count": f.get("results_count"), "outcome": f.get("outcome")}
                for f in follow_ups
            ],
            "ai_calls": ai_usage.get("calls", 0),
            "ai_failures": ai_usage.get("failures", 0),
            "ai_json_calls": ai_usage.get("json_calls", 0),
            "ai_gap_review_used": bool(gap_review.get("ai_used")),
            "sentiment_ai_used": bool((data.get("sentiment") or {}).get("ai_used")),
            "playwright_pages_rendered": pw_usage.get("calls", 0),
            "playwright_errors": pw_usage.get("errors", 0),
            "http_fetches": "HTTPX + BeautifulSoup first; Playwright used only for JS-rendered public pages",
            "report_source": "Groq AI (evidence-grounded)" if report_source == "ai" else "Deterministic fallback (structured evidence)",
            "report_source_key": report_source,
            "duration_seconds": duration,
            "data_policy": [
                "Only public pages and public Google Maps listings were used.",
                "No login, CAPTCHA or authentication bypass was attempted.",
                "Search results are cached and rate-limited; Playwright rendering is budgeted.",
                "Every structured finding stores its source URL, timestamp and verification status.",
            ],
        }
        statistics = build_statistics(data, knowledge)
        intelligence = {
            "generated_at": utcnow(),
            "duration_seconds": duration,
            "plan": plan,
            "completeness": completeness,
            "conflicts": knowledge["conflicts"],
            "duplicates": knowledge["duplicates"],
            "gaps": merged_gaps,
            "recommendations": recommendations,
            "statistics": statistics,
            "execution": execution,
            "gap_review": {
                "ai_used": bool(gap_review.get("ai_used")),
                "notes": gap_review.get("completeness_notes") or [],
                "error": gap_review.get("error"),
            },
            "report_source": report_source,
            "sources": [{"id": s["id"], "title": s["title"], "type": s["type"], "url": s["url"]}
                        for s in knowledge["sources"]],
        }

        report_business_name = (matches[0].get("name") if matches else None) or display_name or business
        report_id = save_report(
            business_name=report_business_name,
            user_prompt=business,
            report=report,
            results=data,
            intelligence=intelligence,
            status="completed",
            duration_seconds=duration,
        )
        tracker.complete(
            "report",
            f"Report #{report_id} saved · {execution['report_source']} · {len(report.split())} words · {duration}s",
        )
        tracker.set_message("Research complete — report ready.")
        logger.info(
            "[DONE] report=%s business=%r duration=%ss source=%s ai_calls=%s",
            report_id, report_business_name, duration, report_source, ai_usage.get("calls"),
        )
        return {
            "report_id": report_id,
            "business_name": report_business_name,
            "report": report,
            "results": data,
            "intelligence": intelligence,
            "duration_seconds": duration,
        }
    except Exception as error:
        tracker.fail("report", f"Research failed: {error}")
        logger.exception("Agent run failed: %s", error)
        raise
