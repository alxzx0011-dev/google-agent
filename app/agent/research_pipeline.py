"""Main research pipeline: plans, runs tools in parallel and saves the report."""

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from app.agent.research_planner import build_plan
from app.agent.job_manager import NullTracker
from app.agent.report_builder import (
    ai_gap_review, build_knowledge, build_recommendations, build_statistics,
    check_completeness, fallback_report, generate_ai_report, utcnow,
)
from app.database.database import get_report_meta, save_report
from app.services.groq_service import get_usage, reset_usage
from app.services.sentiment import analyze_sentiment
from app.services.web_fetcher import playwright_usage, reset_playwright_budget
from app.tools.business_details import is_social_url
from app.tools.competitors import research_competitors
from app.tools.google_maps import google_maps_lookup
from app.tools.reputation import research_reputation
from app.tools.social_research import _clean_url, _handle, _platform, research_social
from app.tools.web_search import domain_of, is_social_domain, search_many, web_search
from app.tools.website_analyzer import analyze_business_website

logger = logging.getLogger(__name__)

LOCATION_LIMIT = 5
MAX_SEARCH_QUERIES = 10
# AI gap review adds an extra sequential LLM call and consumes free-tier TPM
# that the final report needs; keep heuristic gaps by default for speed.
ENABLE_AI_GAP_REVIEW = (os.getenv("ENABLE_AI_GAP_REVIEW") or "").strip().lower() in ("1", "true", "yes")


def _query_covered(query, executed):
    """True when a follow-up query concept was already searched by a probe."""

    q = " ".join((query or "").lower().split())
    if not q:
        return True
    executed = [e for e in executed if e]
    if q in executed:
        return True
    if "email" in q and any("email" in e for e in executed):
        return True
    if "official website" in q and any("official website" in e for e in executed):
        return True
    if "review" in q and any("review" in e for e in executed):
        return True
    if "product" in q and any("product" in e for e in executed):
        return True
    if "gst" in q and any("gst" in e for e in executed):
        return True
    return False


def _prefetch_maps(query, limit=8):
    """Warm the Maps cache in the background for a planned competitor query."""

    try:
        google_maps_lookup(query, limit)
    except Exception:
        pass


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


def run_research_pipeline(business, progress=None, user_id=None):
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
        # 1-2. AI planning + Google Maps lookup — run together right away.
        #      The raw business query starts immediately; if the AI plan
        #      suggests a different maps query, that lookup runs in parallel.
        # ------------------------------------------------------------------
        tracker.start("planning", "AI is reading the request and planning the research…")
        tracker.start("google_maps", f"Looking up “{business}” on Google Maps…")
        tools_used.append("google_maps_lookup")

        phase1 = ThreadPoolExecutor(max_workers=3, thread_name_prefix="plan-maps")
        plan_future = phase1.submit(build_plan, business, use_ai=True)
        raw_maps_future = phase1.submit(google_maps_lookup, business, LOCATION_LIMIT)

        plan = plan_future.result()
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

        maps_query = (plan.get("maps_query") or business).strip() or business
        plan_maps_future = None
        if maps_query.lower() != business.lower():
            tracker.set_message(f"Looking up “{maps_query}” on Google Maps…")
            plan_maps_future = phase1.submit(google_maps_lookup, maps_query, LOCATION_LIMIT)

        # Prefetch planner competitor queries on Google Maps immediately so the
        # competitor task joins the in-flight lookup instead of waiting again.
        for comp_query in (plan.get("competitor_queries") or [])[:2]:
            if isinstance(comp_query, str) and comp_query.strip():
                threading.Thread(
                    target=_prefetch_maps, args=(comp_query.strip(), 8), daemon=True,
                ).start()

        # ------------------------------------------------------------------
        # 3-8. Search starts as soon as the plan is ready (overlapping Maps),
        #      then website, competitors, social, reputation & sentiment run
        #      together in one pool as soon as their minimum inputs exist.
        # ------------------------------------------------------------------
        web_queries, social_queries, directory_queries = [], [], []
        if "web_search" in tools:
            web_queries = list(plan.get("web_queries") or [])
        if "social" in tools:
            social_queries = list(plan.get("social_queries") or [])
        if "reputation" in tools:
            directory_queries = list(plan.get("directory_queries") or [])
        # Keep one business-specific slice from each source class, plus common
        # gap probes (website/email/reviews) so the later gap step is already
        # answered by the first parallel batch instead of a second search wave.
        probe_queries = [
            f"{skill_name} official website",
            f"{skill_name} email address",
            f"{skill_name} customer reviews",
            f"{skill_name} products price list",
            f"{skill_name} GST number legal name",
        ]
        search_queries, seen_search_queries = [], set()
        for query in (web_queries[:3] + social_queries[:1] + directory_queries[:1] + probe_queries):
            q = str(query or "").strip()
            if not q or q.lower() in seen_search_queries:
                continue
            seen_search_queries.add(q.lower())
            search_queries.append(q)
            if len(search_queries) >= MAX_SEARCH_QUERIES:
                break

        with ThreadPoolExecutor(max_workers=10, thread_name_prefix="research") as pool:
            tasks = {}

            # Web searches: queries inside search_many also run in parallel.
            search_future = None
            if search_queries and "web_search" in tools:
                tracker.start("web_search", f"Running {len(search_queries)} targeted public web searches in parallel…")
                tools_used.append("web_search")
                search_future = pool.submit(search_many, search_queries, 5, MAX_SEARCH_QUERIES)
                tasks[search_future] = "web_search"
            elif "web_search" in tools:
                tracker.skip("web_search", "The plan did not include web search queries")
            else:
                tracker.skip("web_search", "AI planner decided web search is not required")

            # Collect Maps results that started in phase 1 (searches keep running).
            ordered_lookups = []
            if plan_maps_future is not None:
                ordered_lookups.append(plan_maps_future)
            ordered_lookups.append(raw_maps_future)
            for future in ordered_lookups:
                try:
                    maps_result = future.result()
                except Exception as error:
                    record_error("google_maps_lookup", error)
                    continue
                if maps_result and maps_result not in data["google_maps_lookup"]:
                    data["google_maps_lookup"].append(maps_result)
            phase1.shutdown(wait=False)

            matches = _matches(data)
            if matches:
                tracker.complete("google_maps", f"{len(matches)} Google Business listing(s) matched")
            else:
                tracker.complete("google_maps", "No Google Maps listing matched — continuing with web research")

            # Use the official Maps name (plus query) for matching/deduping later steps.
            display_name = matches[0].get("name") if matches else skill_name
            match_name_full = " ".join(x for x in (business, matches[0].get("name") if matches else "") if x)

            # Website: if Maps already has a website, start immediately;
            # otherwise wait only for the search future, then run.
            if "website" in tools:
                tracker.start("website", "Discovering the official website and crawling public pages…")
                tools_used.append("website_analyzer")

                def _website_job():
                    has_maps_site = any(
                        m.get("website") and not is_social_url(m.get("website")) for m in matches
                    )
                    search_results = []
                    if not has_maps_site and search_future is not None:
                        try:
                            search_results = (search_future.result() or {}).get("results") or []
                        except Exception:
                            search_results = []
                    return analyze_business_website(
                        match_name_full or display_name, matches, search_results,
                    )

                website_future = pool.submit(_website_job)
                tasks[website_future] = "website"
            else:
                tracker.skip("website", "Skipped by research plan")

            # Competitors: depends only on Maps matches + plan -> immediate.
            if "competitors" in tools:
                tracker.start("competitors", "Searching Google Maps for nearby competitors…")
                tools_used.append("competitors_research")
                competitors_future = pool.submit(
                    research_competitors, display_name, matches, plan=plan,
                )
                tasks[competitors_future] = "competitors"
            else:
                tracker.skip("competitors", "Skipped by research plan")

            # Social: starts as soon as search results exist (no website wait).
            if "social" in tools:
                tracker.start("social", "Checking public social profiles (no login bypass)…")
                tools_used.append("social_research")

                def _social_job():
                    search_results = []
                    if search_future is not None:
                        try:
                            search_results = (search_future.result() or {}).get("results") or []
                        except Exception:
                            search_results = []
                    seeds = _seed_social_profiles(matches, None)
                    return research_social(display_name, seeds, matches, search_results)

                social_future = pool.submit(_social_job)
                tasks[social_future] = "social"
            else:
                tracker.skip("social", "AI planner decided social research is not required")

            # Reputation: Google entries from matches + directories from search.
            tracker.start("reputation", "Collecting public ratings, review topics and directory listings…")
            tools_used.append("reputation_research")

            def _reputation_job():
                search_results = []
                if search_future is not None:
                    try:
                        search_results = (search_future.result() or {}).get("results") or []
                    except Exception:
                        search_results = []
                return research_reputation(
                    display_name, matches,
                    search_results if "reputation" in tools else [],
                    None,
                )

            reputation_future = pool.submit(_reputation_job)
            tasks[reputation_future] = "reputation"

            # Sentiment: waits only for reputation future, runs with the rest.
            tracker.start("sentiment", "Analyzing customer sentiment from public evidence…")
            tools_used.append("sentiment_analysis")

            def _sentiment_job():
                reputation_data = {}
                try:
                    reputation_data = reputation_future.result() or {}
                except Exception:
                    reputation_data = {}
                review_samples = reputation_data.get("review_samples") or []
                review_topics = reputation_data.get("review_topics") or []
                branch_ratings = [
                    {"rating": m.get("rating"), "review_count": m.get("review_count")}
                    for m in matches if isinstance(m.get("rating"), (int, float))
                ]
                return analyze_sentiment(
                    display_name, review_samples=review_samples, review_topics=review_topics,
                    branch_ratings=branch_ratings, use_ai=("sentiment" in tools),
                )

            sentiment_future = pool.submit(_sentiment_job)
            tasks[sentiment_future] = "sentiment"

            for future in as_completed(tasks):
                key = tasks[future]
                if key == "web_search":
                    try:
                        search = future.result()
                        data["search_results"] = search["results"]
                        data["search_queries"] = search["queries"]
                        if search.get("errors"):
                            errors.extend({"tool": "web_search", **err} for err in search["errors"][:3])
                        tracker.complete(
                            "web_search",
                            f"{len(search['results'])} unique public result(s) from {len(search['queries'])} query(ies)"
                            + (f" · {len(search.get('errors') or [])} query failure(s)" if search.get("errors") else ""),
                        )
                    except Exception as error:
                        record_error("web_search", error)
                        tracker.fail("web_search", str(error)[:160])

                elif key == "website":
                    try:
                        website_analysis = future.result()
                    except Exception as error:
                        record_error("website_analyzer", error)
                        website_analysis = None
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

                elif key == "competitors":
                    try:
                        competitors = future.result()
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

                elif key == "social":
                    try:
                        social = future.result()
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

                elif key == "reputation":
                    try:
                        reputation = future.result()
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

                elif key == "sentiment":
                    try:
                        sentiment = future.result()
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

        # Add social links discovered on the official website. They are added
        # as profile records without another network fetch (the main social
        # task already fetched profiles found via Maps/search).
        web_analysis = data.get("website_analysis")
        if "social" in tools and isinstance(web_analysis, dict) and web_analysis.get("status") == "success":
            social_now = data.get("social_research") or {}
            merged = list(social_now.get("profiles") or [])
            existing_urls = {p.get("url") for p in merged}
            added = False
            for seed in _seed_social_profiles(matches, web_analysis):
                raw_url = seed.get("url")
                url = _clean_url(raw_url)
                if not url or url in existing_urls:
                    continue
                source = seed.get("source") or "Official website"
                merged.append({
                    "platform": _platform(url),
                    "url": url,
                    "handle": _handle(url),
                    "source": source,
                    "sources": [source],
                    "status": "unverified",
                    "accessible": None,
                    "login_walled": False,
                    "title": "",
                    "description": "",
                    "metrics": {},
                    "metrics_source": None,
                    "recent_videos": [],
                    "rss_feed": None,
                    "profile_links": [],
                    "collected_at": utcnow(),
                    "notes": ["Link found on the official website (not fetched again for speed)."],
                })
                existing_urls.add(url)
                added = True
            if added:
                status_counts = {}
                for profile in merged:
                    status = profile.get("status") or "unknown"
                    status_counts[status] = status_counts.get(status, 0) + 1
                social_now["profiles"] = merged
                social_now["profile_count"] = len(merged)
                social_now["status_counts"] = status_counts
                social_now["platforms"] = sorted(
                    {p.get("platform") for p in merged if p.get("platform")}
                )
                data["social_research"] = social_now
                data["social_profiles"] = [
                    {"platform": p.get("platform"), "url": p.get("url"), "source": p.get("source")}
                    for p in merged
                ]

        # Merge website schema rating note into reputation (website may have
        # finished after reputation started).
        rep_now = data.get("reputation")
        web_now = data.get("website_analysis")
        if isinstance(rep_now, dict) and isinstance(web_now, dict) and web_now.get("status") == "success":
            schema_rating = ((web_now.get("schema") or {}).get("aggregate_rating") or {})
            if schema_rating.get("rating_value"):
                note = (
                    f"Official website schema.org aggregate rating: {schema_rating.get('rating_value')} "
                    f"({schema_rating.get('review_count') or '?'} reviews) — treated as reported by the business."
                )
                notes = rep_now.setdefault("notes", [])
                if note not in notes:
                    notes.append(note)

        # ------------------------------------------------------------------
        # 9. AI gap review + targeted follow-up searches
        # ------------------------------------------------------------------
        tracker.start("gaps", "Checking research completeness and probing remaining gaps…")
        preliminary = build_knowledge(business, data, plan)
        if ENABLE_AI_GAP_REVIEW:
            try:
                gap_review = ai_gap_review(display_name, data, preliminary["gaps"])
            except Exception as error:
                record_error("ai_gap_review", error)
                gap_review = {"ai_used": False, "additional_gaps": [], "recommendations": [],
                              "completeness_notes": [], "error": str(error)[:200]}
        else:
            gap_review = {"ai_used": False, "additional_gaps": [], "recommendations": [],
                          "completeness_notes": [], "error": None}
        ai_gaps = gap_review.get("additional_gaps") or []

        follow_ups, executed_queries = [], set()
        executed_queries = {q.lower() for q in (data.get("search_queries") or []) if q}
        follow_up_targets = []
        covered_queries = set()
        seen_follow_queries = set()
        for gap in (list(preliminary["gaps"]) + ai_gaps):
            query = (gap.get("suggested_query") or "").strip()
            if not query or query.lower() in seen_follow_queries:
                continue
            if query.lower() in executed_queries:
                continue
            seen_follow_queries.add(query.lower())
            if _query_covered(query, executed_queries):
                covered_queries.add(query.lower())
                follow_ups.append({
                    "query": query, "reason": gap.get("description", "")[:160],
                    "status": "covered", "results_count": 0,
                    "outcome": "Covered by the initial parallel search batch",
                })
                continue
            follow_up_targets.append({"query": query, "reason": gap.get("description", "")[:160]})
        follow_up_targets = follow_up_targets[:2]
        executed_queries.update(covered_queries)
        did_followup_search = bool(follow_up_targets and "web_search" in tools)
        if did_followup_search:
            tools_used.append("web_search_followup")

        def _safe_search(target):
            try:
                return web_search(target["query"], max_results=5)
            except Exception as error:
                return {"status": "failed", "error": str(error), "results": []}

        followup_new_items = []
        if follow_up_targets and "web_search" in tools:
            # Use the same fast, deadline-bounded parallel search as the main
            # phase so an uncovered follow-up never stalls the pipeline.
            follow_queries = [t["query"] for t in follow_up_targets]
            follow_result = search_many(follow_queries, max_results=5, limit=len(follow_queries))
            by_query = {q: [] for q in follow_queries}
            for item in follow_result.get("results") or []:
                query = item.get("query")
                if query in by_query:
                    by_query[query].append({**item, "follow_up": True})
            error_map = {
                e.get("query"): e.get("error") for e in follow_result.get("errors") or []
            }
            for target in follow_up_targets:
                query = target["query"]
                executed_queries.add(query.lower())
                new_items = by_query.get(query, [])
                count = len(new_items)
                followup_new_items.extend(new_items)
                data["search_results"] = _merge_search_results(data["search_results"], new_items)
                status = "success" if new_items else ("failed" if query in error_map else "skipped")
                follow_ups.append({
                    "query": query, "reason": target["reason"], "status": status,
                    "results_count": count, "error": error_map.get(query),
                })
                if new_items:
                    data["search_queries"].append(query)

        data["follow_up_searches"] = follow_ups

        # Follow-up refreshes (website retry, new social links, new directories)
        # run in parallel only when there is something new to look up.
        website_now = data.get("website_analysis")
        website_ok_now = bool(isinstance(website_now, dict) and website_now.get("status") == "success")
        followup_has_social = any(
            is_social_domain(domain_of(item.get("url") or "")) for item in followup_new_items
        )
        need_website_retry = bool(did_followup_search and not website_ok_now and "website" in tools)
        need_social_refresh = bool(followup_new_items and followup_has_social and "social" in tools)
        need_rep_refresh = bool(
            followup_new_items and "reputation" in tools
            and not (data.get("reputation") or {}).get("directory_count_accessible")
        )

        if need_website_retry or need_social_refresh or need_rep_refresh:
            refresh_tasks = {}
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix="followup-refresh") as pool:
                if need_website_retry:
                    refresh_tasks[pool.submit(
                        analyze_business_website,
                        match_name_full or display_name, matches, data["search_results"],
                        2, 3.0,
                    )] = "website"
                if need_social_refresh:
                    refresh_tasks[pool.submit(
                        research_social, display_name,
                        _seed_social_profiles(matches, data.get("website_analysis")),
                        matches, data["search_results"],
                    )] = "social"
                if need_rep_refresh:
                    refresh_tasks[pool.submit(
                        research_reputation, display_name, matches,
                        data["search_results"], data.get("website_analysis"),
                    )] = "reputation"

                for future in as_completed(refresh_tasks):
                    kind = refresh_tasks[future]
                    try:
                        value = future.result()
                    except Exception as error:
                        record_error(f"{kind}_followup", error)
                        continue
                    if kind == "website" and value and value.get("status") == "success":
                        data["website_analysis"] = value
                        legacy = value.get("legacy")
                        if isinstance(legacy, dict) and legacy.get("status") == "success":
                            existing_sites = {s.get("website") for s in data["extract_business_details"] if isinstance(s, dict)}
                            if legacy.get("website") not in existing_sites:
                                data["extract_business_details"].append(legacy)
                        follow_ups.append({
                            "query": "(follow-up outcome)", "reason": "Official website discovered from follow-up research",
                            "status": "success", "results_count": 1,
                            "outcome": f"Analysed {value.get('website')} ({value.get('page_count', 0)} pages)",
                        })
                        website_ok_now = True
                    elif kind == "social":
                        old_social = data.get("social_research") or {}
                        if value.get("profile_count", 0) >= old_social.get("profile_count", 0):
                            data["social_research"] = value
                            data["social_profiles"] = [
                                {"platform": p.get("platform"), "url": p.get("url"), "source": p.get("source")}
                                for p in value.get("profiles") or []
                            ]
                    elif kind == "reputation":
                        data["reputation"] = value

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
        report, report_source = generate_ai_report(display_name, data, knowledge, max_tokens=1500)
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
            user_id=user_id,
        )
        report_meta = get_report_meta(report_id) or {}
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
            "created_at": report_meta.get("created_at"),
            "updated_at": report_meta.get("updated_at"),
            "search_count": report_meta.get("search_count"),
        }
    except Exception as error:
        tracker.fail("report", f"Research failed: {error}")
        logger.exception("Agent run failed: %s", error)
        raise
