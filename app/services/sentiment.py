"""Customer review sentiment analysis (deterministic lexicon + optional Groq AI)."""

import logging
import re
from datetime import datetime, timezone

from app.services.groq_service import ai_available, ask_json

logger = logging.getLogger(__name__)

POSITIVE_WORDS = {
    "great", "excellent", "amazing", "awesome", "good", "best", "nice", "lovely",
    "helpful", "friendly", "quality", "comfortable", "affordable", "reasonable",
    "genuine", "authentic", "love", "loved", "happy", "satisfied", "recommend",
    "recommended", "worth", "superb", "fantastic", "wonderful", "perfect",
    "clean", "fast", "polite", "variety", "collection", "durable", "premium",
    "beautiful", "stylish", "trendy", "value", "excellent", "courteous",
    "knowledgeable", "responsive", "trustworthy", "reliable", "spacious",
}
NEGATIVE_WORDS = {
    "bad", "worst", "poor", "rude", "expensive", "overpriced", "fake", "duplicate",
    "damaged", "broken", "slow", "late", "dirty", "unhelpful", "disappointing",
    "disappointed", "terrible", "horrible", "avoid", "scam", "fraud", "defective",
    "unprofessional", "crowded", "smelly", "refund", "issue", "problem",
    "complaint", "waiting", "arrogant", "misleading", "cheated", "low quality",
    "not good", "won't recommend", "never again", "waste", "pathetic",
}
NEGATIONS = {"not", "no", "never", "isn't", "wasn't", "aren't", "weren't", "don't",
             "didn't", "doesn't", "won't", "can't", "cannot", "hardly", "without"}

ASPECTS = {
    "Product Quality": (
        "quality", "durable", "material", "genuine", "authentic", "fake",
        "defective", "damaged", "comfortable", "fit", "finish", "stitching",
    ),
    "Price & Value": (
        "price", "prices", "expensive", "overpriced", "cheap", "affordable",
        "reasonable", "value", "discount", "cost", "budget", "sale",
    ),
    "Service & Staff": (
        "staff", "service", "helpful", "friendly", "rude", "polite", "behaviour",
        "behavior", "response", "support", "owner", "manager", "salesman",
    ),
    "Collection & Variety": (
        "collection", "variety", "range", "stock", "options", "designs",
        "models", "brands", "latest", "trendy", "styles",
    ),
    "Location & Store": (
        "location", "store", "shop", "parking", "ambience", "ambiance", "clean",
        "crowded", "spacious", "easy to find", "showroom",
    ),
    "Delivery & Online": (
        "delivery", "online", "shipping", "order", "whatsapp", "website",
        "refund", "return", "packaging", "courier",
    ),
}


def _utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _tokens(text):
    return re.findall(r"[a-z']+", (text or "").lower())


def score_text(text):
    """Lexicon sentiment: returns (score -1..1, positive_hits, negative_hits)."""

    tokens = _tokens(text)
    positive, negative = 0, 0
    lowered = (text or "").lower()
    for word in POSITIVE_WORDS:
        if " " in word:
            if word in lowered:
                positive += 1
            continue
        for index, token in enumerate(tokens):
            if token != word:
                continue
            negated = any(t in NEGATIONS for t in tokens[max(0, index - 2):index])
            if negated:
                negative += 1
            else:
                positive += 1
    for word in NEGATIVE_WORDS:
        if " " in word:
            if word in lowered:
                negative += 1
            continue
        for index, token in enumerate(tokens):
            if token != word:
                continue
            negated = any(t in NEGATIONS for t in tokens[max(0, index - 2):index])
            if negated:
                positive += 1
            else:
                negative += 1
    total = positive + negative
    if total == 0:
        return 0.0, 0, 0
    return (positive - negative) / max(total, 2), positive, negative


def _label(score):
    if score > 0.15:
        return "positive"
    if score < -0.15:
        return "negative"
    return "neutral"


def _aspect_breakdown(samples):
    breakdown = {}
    for aspect, keywords in ASPECTS.items():
        mentions, positive, negative = 0, 0, 0
        aspect_scores = []
        for sample in samples:
            text = (sample.get("text") or "").lower()
            if not any(keyword in text for keyword in keywords):
                continue
            mentions += 1
            score = sample.get("score", 0.0)
            aspect_scores.append(score)
            if sample.get("sentiment") == "positive" or score > 0.1:
                positive += 1
            elif sample.get("sentiment") == "negative" or score < -0.1:
                negative += 1
        if mentions:
            avg = sum(aspect_scores) / len(aspect_scores)
            if avg > 0.15:
                label = "positive"
            elif avg < -0.15:
                label = "negative"
            else:
                label = "neutral"
            breakdown[aspect] = {
                "mentions": mentions,
                "positive": positive,
                "negative": negative,
                "score": round(avg, 2),
                "label": label,
            }
    return [
        {"aspect": aspect, **values}
        for aspect, values in sorted(
            breakdown.items(), key=lambda item: item[1]["mentions"], reverse=True
        )
    ]


def _topics_aspects(review_topics):
    """Map Google review topic chips onto aspect buckets without inventing text."""

    if not review_topics:
        return []
    buckets = {}
    for topic in review_topics:
        lowered = topic.lower()
        best = None
        for aspect, keywords in ASPECTS.items():
            if any(keyword in lowered for keyword in keywords):
                best = aspect
                break
        if best is None:
            best = "Other mentioned topics"
        buckets.setdefault(best, []).append(topic)
    return [
        {
            "aspect": aspect,
            "mentions": len(topics),
            "positive": 0,
            "negative": 0,
            "score": 0.0,
            "label": "topic-only",
            "topics": topics[:6],
        }
        for aspect, topics in buckets.items()
    ]


def analyze_sentiment(business_name, review_samples=None, review_topics=None,
                      branch_ratings=None, use_ai=True):
    """Analyze sentiment from review texts when available, else rating + topics.

    review_samples: list of {text, source, source_url, rating?}
    branch_ratings: list of {rating, review_count}
    """

    review_samples = [s for s in (review_samples or []) if (s.get("text") or "").strip()]
    review_topics = [t for t in (review_topics or []) if isinstance(t, str) and t.strip()]
    branch_ratings = [
        b for b in (branch_ratings or [])
        if isinstance(b.get("rating"), (int, float)) and isinstance(b.get("review_count"), (int, float))
    ]

    result = {
        "business": business_name,
        "analyzed_at": _utcnow(),
        "method": "insufficient_data",
        "ai_used": False,
        "overall": {
            "label": "unknown",
            "score": None,
            "sample_size": len(review_samples),
            "positive_pct": None,
            "negative_pct": None,
            "neutral_pct": None,
        },
        "samples": [],
        "aspects": [],
        "themes": {"praise": [], "complaints": []},
        "summary": "",
        "caveats": [],
    }

    # 1) Text-based sentiment (customer reviews or accessible public snippets)
    if review_samples:
        scored = []
        for sample in review_samples[:25]:
            text = sample["text"].strip()
            score, pos, neg = score_text(text)
            rating = sample.get("rating")
            if isinstance(rating, (int, float)):
                score = max(-1.0, min(1.0, score + (0.25 if rating >= 4 else -0.25 if rating <= 2 else 0.0)))
            scored.append({
                "text": text[:400],
                "source": sample.get("source") or "public source",
                "source_url": sample.get("source_url"),
                "source_type": sample.get("source_type") or "public_text",
                "rating": rating,
                "score": round(score, 2),
                "sentiment": _label(score),
                "confidence": round(min(1.0, 0.45 + 0.1 * (pos + neg)), 2),
                "positive_hits": pos,
                "negative_hits": neg,
            })

        counts = {"positive": 0, "negative": 0, "neutral": 0}
        for item in scored:
            counts[item["sentiment"]] += 1
        total = len(scored)
        avg = sum(item["score"] for item in scored) / total
        overall_label = _label(avg) if total else "neutral"
        if counts["positive"] and counts["negative"] and counts["positive"] >= total * 0.4 and counts["negative"] >= total * 0.4:
            overall_label = "mixed"
        result["method"] = "review_text_lexicon"
        result["samples"] = scored
        result["overall"] = {
            "label": overall_label,
            "score": round(avg, 2),
            "sample_size": total,
            "positive_pct": round(counts["positive"] * 100 / total, 1),
            "negative_pct": round(counts["negative"] * 100 / total, 1),
            "neutral_pct": round(counts["neutral"] * 100 / total, 1),
        }
        result["aspects"] = _aspect_breakdown(scored)

        # Optional Groq refinement / summary
        if use_ai and ai_available():
            ai_payload = {
                "business": business_name,
                "samples": [
                    {"index": i, "text": item["text"][:260], "source": item["source"]}
                    for i, item in enumerate(scored[:12])
                ],
            }
            prompt = (
                "Analyze customer sentiment for this business using ONLY the supplied "
                "public text samples. Do not invent reviews or facts. Return a JSON object:\n"
                '{"overall_summary": "2 sentences", "praise": ["short theme"], '
                '"complaints": ["short theme"], "aspect_notes": [{"aspect": "name", "summary": "short"}], '
                '"samples": [{"index": 0, "sentiment": "positive|negative|neutral|mixed"}]}\n\n'
                f"DATA:\n{ai_payload}"
            )
            ai = ask_json(prompt, max_tokens=700,
                          system="You are a customer-insights analyst. Use only the given text. Return JSON.")
            if ai:
                result["ai_used"] = True
                result["method"] = "review_text_lexicon+ai"
                result["summary"] = str(ai.get("overall_summary") or "").strip()[:600]
                result["themes"]["praise"] = [
                    str(x)[:140] for x in (ai.get("praise") or []) if isinstance(x, str)
                ][:6]
                result["themes"]["complaints"] = [
                    str(x)[:140] for x in (ai.get("complaints") or []) if isinstance(x, str)
                ][:6]
                notes = {
                    str(n.get("aspect", "")).lower(): str(n.get("summary", ""))[:220]
                    for n in (ai.get("aspect_notes") or [])
                    if isinstance(n, dict) and n.get("aspect")
                }
                for aspect in result["aspects"]:
                    note = notes.get(aspect["aspect"].lower())
                    if note:
                        aspect["summary"] = note
        if not result["summary"]:
            if result["overall"]["label"] == "positive":
                result["summary"] = (
                    f"Sentiment across {total} public text sample(s) is mostly positive "
                    f"(average score {round(avg, 2)})."
                )
            elif result["overall"]["label"] == "negative":
                result["summary"] = (
                    f"Sentiment across {total} public text sample(s) leans negative "
                    f"(average score {round(avg, 2)})."
                )
            else:
                result["summary"] = (
                    f"Sentiment across {total} public text sample(s) is mixed or neutral "
                    f"(average score {round(avg, 2)})."
                )
        if not result["themes"]["praise"]:
            result["themes"]["praise"] = [
                aspect["aspect"] for aspect in result["aspects"]
                if aspect["label"] == "positive"
            ][:5]
        if not result["themes"]["complaints"]:
            result["themes"]["complaints"] = [
                aspect["aspect"] for aspect in result["aspects"]
                if aspect["label"] == "negative"
            ][:5]
        result["caveats"].append(
            "Sentiment is derived from the available public text samples; it may not "
            "represent all customers."
        )
        if len(review_samples) < 5:
            result["caveats"].append(
                f"Small sample ({len(review_samples)} text source(s)); treat percentages as indicative only."
            )
        return result

    # 2) No review text: rating + Google review topic chips only
    if branch_ratings:
        total_reviews = sum(int(b["review_count"]) for b in branch_ratings)
        weighted = sum(float(b["rating"]) * int(b["review_count"]) for b in branch_ratings)
        avg_rating = weighted / total_reviews if total_reviews else (
            sum(float(b["rating"]) for b in branch_ratings) / len(branch_ratings)
        )
        label = "positive" if avg_rating >= 4.0 else "mixed" if avg_rating >= 3.0 else "negative"
        result["method"] = "google_rating_and_topics"
        result["overall"] = {
            "label": label,
            "score": round((avg_rating - 3.0) / 2.0, 2),
            "average_rating": round(avg_rating, 2),
            "total_ratings": total_reviews,
            "sample_size": 0,
            "positive_pct": None,
            "negative_pct": None,
            "neutral_pct": None,
        }
        result["aspects"] = _topics_aspects(review_topics)
        topic_text = ", ".join(review_topics[:6]) if review_topics else "none listed"
        result["summary"] = (
            f"Based on {total_reviews} public Google ratings across "
            f"{len(branch_ratings)} listing(s), the average rating is {avg_rating:.2f}/5 "
            f"({label}). Customer review text was not accessible from public pages; "
            f"Google-highlighted review topics: {topic_text}."
        )
        if review_topics:
            result["themes"]["praise"] = review_topics[:6]
        result["caveats"].append(
            "No customer review text was publicly accessible; sentiment reflects "
            "aggregate ratings and Google-highlighted topic chips, not full reviews."
        )
        return result

    # 3) Nothing available
    result["summary"] = "Insufficient public review or rating data to analyze sentiment."
    result["caveats"].append("No ratings, review topics or review text were available.")
    return result
