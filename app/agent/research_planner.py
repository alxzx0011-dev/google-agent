"""AI research planner with a deterministic heuristic fallback."""

import json
import logging
import re

from app.services.groq_service import ai_available, ask_json

logger = logging.getLogger(__name__)

ALLOWED_TOOLS = [
    "google_maps", "web_search", "website", "social", "reputation",
    "competitors", "sentiment",
]
REQUIRED_TOOLS = ["google_maps", "website", "competitors", "sentiment"]
PLANNER_SYSTEM = (
    "You are the planning module of a business intelligence agent. Decide the "
    "minimum effective set of research queries. Never invent facts about the "
    "business. Only use the business name/location provided by the user for the "
    "maps query; do not guess a city that was not given. Return ONLY JSON."
)


def _clean_query(value, limit=140):
    if not isinstance(value, str):
        return ""
    value = re.sub(r"\s+", " ", value).strip()
    return value[:limit]


def _clean_list(values, limit=4, query_limit=140):
    cleaned = []
    for value in values if isinstance(values, list) else []:
        query = _clean_query(value, query_limit)
        if query and query.lower() not in [q.lower() for q in cleaned]:
            cleaned.append(query)
        if len(cleaned) >= limit:
            break
    return cleaned


def _name_and_location(business):
    """Best-effort split of 'Name, City' or 'Name in City' without inventing data."""

    text = _clean_query(business, 300)
    name, location = text, ""
    if "," in text:
        parts = [p.strip() for p in text.split(",") if p.strip()]
        name, location = parts[0], ", ".join(parts[1:3])
    else:
        match = re.match(r"^(.+?)\s+(?:in|near|at)\s+(.+)$", text, re.IGNORECASE)
        if match:
            name, location = match.group(1).strip(), match.group(2).strip()
    return name, location


def heuristic_plan(business):
    business = _clean_query(business, 300)
    name_hint, location_hint = _name_and_location(business)
    maps_query = business
    web_queries = [
        business,
        f"{name_hint} official website",
        f"{name_hint} customer reviews",
        f"{name_hint} products prices",
    ]
    directory_queries = [
        f"{name_hint} justdial",
        f"{name_hint} dnb company profile",
    ]
    social_queries = [
        f'{name_hint} instagram',
        f'{name_hint} facebook',
        f'{name_hint} youtube',
    ]
    competitor_queries = []
    if location_hint:
        competitor_queries.append(f"{name_hint} competitors in {location_hint}")
    else:
        competitor_queries.append(f"{name_hint} nearby competitors")
    return {
        "planner": "heuristic",
        "business_query": business,
        "business_name_hint": name_hint,
        "location_hint": location_hint,
        "industry_hint": "",
        "depth": "standard",
        "tools": list(ALLOWED_TOOLS),
        "maps_query": maps_query,
        "web_queries": _clean_list(web_queries, 4),
        "directory_queries": _clean_list(directory_queries, 2),
        "social_queries": _clean_list(social_queries, 3),
        "competitor_queries": _clean_list(competitor_queries, 2),
        "notes": "Heuristic plan (AI planner unavailable or rejected output).",
    }


def build_plan(business, use_ai=True):
    """Ask Groq to plan research, with validation and a heuristic fallback."""

    business = _clean_query(business, 300)
    fallback = heuristic_plan(business)
    if not use_ai or not ai_available():
        return fallback

    prompt = (
        "Plan a business intelligence research run for the business below.\n"
        f"Business (from user): {business}\n\n"
        "Return a JSON object with exactly these keys:\n"
        "{\n"
        '  "business_name_hint": "likely business name from the user text",\n'
        '  "location_hint": "location from user text, empty if none given",\n'
        '  "industry_hint": "short industry guess if obvious, else empty",\n'
        '  "depth": "quick|standard|deep",\n'
        '  "tools": ["subset of: google_maps, web_search, website, social, reputation, competitors, sentiment"],\n'
        '  "maps_query": "short Google Maps query using the user text",\n'
        '  "web_queries": ["max 4 short search queries"],\n'
        '  "directory_queries": ["max 2 queries to find directory listings"],\n'
        '  "social_queries": ["max 3 queries to find social profiles"],\n'
        '  "competitor_queries": ["max 2 queries to find nearby competitors"],\n'
        '  "notes": "one short sentence on the plan"\n'
        "}\n"
        "Rules: include google_maps, website, competitors, sentiment in tools; "
        "keep queries specific and non-redundant; never fabricate a city or facts."
    )
    ai = ask_json(prompt, max_tokens=520, system=PLANNER_SYSTEM)
    if not isinstance(ai, dict):
        return fallback

    plan = dict(fallback)
    try:
        name_hint = _clean_query(ai.get("business_name_hint"), 120)
        location_hint = _clean_query(ai.get("location_hint"), 120)
        if name_hint:
            plan["business_name_hint"] = name_hint
        if location_hint:
            plan["location_hint"] = location_hint
        plan["industry_hint"] = _clean_query(ai.get("industry_hint"), 80)
        depth = ai.get("depth") if ai.get("depth") in ("quick", "standard", "deep") else "standard"
        plan["depth"] = depth

        tools = [t for t in (ai.get("tools") or []) if t in ALLOWED_TOOLS]
        for required in REQUIRED_TOOLS:
            if required not in tools:
                tools.append(required)
        if tools:
            plan["tools"] = tools

        maps_query = _clean_query(ai.get("maps_query"), 200)
        if maps_query:
            user_tokens = set(re.findall(r"[a-z0-9]+", business.lower()))
            maps_tokens = set(re.findall(r"[a-z0-9]+", maps_query.lower()))
            if user_tokens & maps_tokens:
                plan["maps_query"] = maps_query

        def apply_list(key, source_key, limit):
            if source_key in ai and isinstance(ai.get(source_key), list):
                plan[key] = _clean_list(ai.get(source_key), limit)

        apply_list("web_queries", "web_queries", 4)
        apply_list("directory_queries", "directory_queries", 2)
        apply_list("social_queries", "social_queries", 3)
        apply_list("competitor_queries", "competitor_queries", 2)

        # Align tool selection with the queries the AI actually planned.
        if plan["web_queries"] or plan["directory_queries"] or plan["social_queries"]:
            if "web_search" not in plan["tools"]:
                plan["tools"].append("web_search")
        if plan["social_queries"]:
            if "social" not in plan["tools"]:
                plan["tools"].append("social")
        if plan["directory_queries"] and "reputation" not in plan["tools"]:
            plan["tools"].append("reputation")

        notes = _clean_query(ai.get("notes"), 240)
        plan["notes"] = notes or "AI-generated research plan."
        plan["planner"] = "ai"
        return plan
    except Exception as error:  # pragma: no cover - defensive
        logger.warning("Planner output invalid, using heuristic plan: %s", error)
        return fallback


def plan_to_json(plan):
    return json.dumps(plan or {}, ensure_ascii=False)
