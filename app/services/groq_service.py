"""Groq AI wrapper with lazy client, JSON mode, retries and safe failures."""

import json
import logging
import os
import re
import threading
import time

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

_client = None
_client_key = None
_client_lock = threading.Lock()
_usage_lock = threading.Lock()
_usage = {"calls": 0, "failures": 0, "json_calls": 0}

DEFAULT_SYSTEM = (
    "You are a senior business intelligence analyst. Use ONLY the evidence "
    "provided. Never invent facts, reviews, prices, phone numbers or metrics. "
    "Clearly distinguish verified facts from estimates or unverified claims. "
    "Write clear, concise, professional English."
)

MAX_TOKENS_LIMIT = 4096


def _api_key():
    return (os.getenv("GROQ_API_KEY") or "").strip()


def _model():
    return (os.getenv("GROQ_MODEL") or "").strip()


def ai_available():
    """True when both the API key and model are configured."""

    return bool(_api_key() and _model())


def _get_client():
    global _client, _client_key
    key = _api_key()
    if not key:
        raise RuntimeError("GROQ_API_KEY is missing in .env")
    if _client is not None and _client_key == key:
        return _client
    with _client_lock:
        if _client is None or _client_key != key:
            from groq import Groq
            # Automatic retries are disabled to avoid wasting free quota.
            _client = Groq(api_key=key, max_retries=0, timeout=20)
            _client_key = key
    return _client


def reset_usage():
    with _usage_lock:
        _usage["calls"] = 0
        _usage["failures"] = 0
        _usage["json_calls"] = 0


def get_usage():
    with _usage_lock:
        return dict(_usage)


def _bump(field, amount=1):
    with _usage_lock:
        _usage[field] = _usage.get(field, 0) + amount


def _friendly_error(error):
    """Convert Groq/network exceptions into short readable messages."""

    name = type(error).__name__
    message = str(error)
    lowered = message.lower()

    if "rate" in name.lower() or "429" in message or "quota" in lowered:
        if "413" in message or "too large" in lowered:
            return (
                "Groq request was too large for the free tokens-per-minute "
                "limit. Wait a minute and retry."
            )
        return (
            "Groq API quota exhausted or rate limited. Wait for the quota "
            "reset or use a model with available quota."
        )
    if "authentication" in name.lower() or "401" in message or "invalid api key" in lowered:
        return "Groq API key is invalid. Check GROQ_API_KEY in .env."
    if "timeout" in name.lower() or "timed out" in lowered:
        return "Groq request timed out. Try again in a moment."
    if "connection" in name.lower():
        return "Could not connect to the Groq API. Check your internet connection."
    return f"Groq error ({name}): {message[:240]}"


def _create_completion(messages, max_tokens, temperature, json_mode):
    from groq import RateLimitError  # local import keeps module importable without groq

    client = _get_client()
    model = _model()
    if not model:
        raise RuntimeError("GROQ_MODEL is missing in .env")

    kwargs = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max(32, min(int(max_tokens), MAX_TOKENS_LIMIT)),
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    # gpt-oss models spend hidden tokens on reasoning; keep effort low for speed
    # and to reserve the token budget for the actual JSON/Markdown answer.
    if "gpt-oss" in model.lower():
        kwargs["reasoning_effort"] = (os.getenv("GROQ_REASONING_EFFORT") or "low").strip().lower()

    transient_retried = False
    rate_retried = False
    tried_plain = False
    attempts = 0
    while attempts < 3:
        attempts += 1
        try:
            _bump("calls")
            return client.chat.completions.create(**kwargs)
        except RateLimitError as error:
            # Free-tier tokens-per-minute limits usually reset within seconds.
            # Wait once when Groq tells us a short retry delay is enough.
            match = re.search(r"try again in\s+([\d.]+)\s*s", str(error), re.IGNORECASE)
            if not rate_retried and match:
                wait_seconds = float(match.group(1))
                if 0 < wait_seconds <= 2:
                    rate_retried = True
                    logger.warning(
                        "Groq rate limit hit; waiting %.1fs before one retry", wait_seconds + 1
                    )
                    time.sleep(wait_seconds + 0.25)
                    continue
            _bump("failures")
            raise RuntimeError(_friendly_error(error)) from error
        except Exception as error:
            text = f"{type(error).__name__} {error}".lower()
            transient = any(
                token in text
                for token in ("timeout", "timed out", "connection", "502", "503", "504", "overloaded")
            )
            if transient and not transient_retried:
                transient_retried = True
                logger.warning("Groq transient error, retrying once: %s", error)
                time.sleep(0.25)
                continue
            # 413: request larger than the free tokens-per-minute limit — not retryable.
            if "413" in text or "too large" in text or "exceeds" in text:
                _bump("failures")
                raise RuntimeError(
                    "Groq request was too large for the free tokens-per-minute "
                    "limit. Wait a minute and retry, or lower GROQ_MODEL's reasoning effort."
                ) from error
            # json_mode may be rejected by some models; retry once as plain text.
            if json_mode and not tried_plain:
                tried_plain = True
                logger.warning("Groq JSON mode rejected, retrying as plain text: %s", error)
                kwargs.pop("response_format", None)
                json_mode = False
                continue
            _bump("failures")
            raise RuntimeError(_friendly_error(error)) from error

    _bump("failures")
    raise RuntimeError("Groq request failed after retries")


def ask_ai(prompt, max_tokens=1800, system=None, temperature=0.2, json_mode=False):
    """Ask Groq for a plain text response. Raises RuntimeError on failure."""

    messages = [
        {"role": "system", "content": system or DEFAULT_SYSTEM},
        {"role": "user", "content": prompt},
    ]
    response = _create_completion(messages, max_tokens, temperature, json_mode)
    try:
        content = response.choices[0].message.content or ""
    except (AttributeError, IndexError, TypeError):
        content = ""
    return content.strip()


def _strip_code_fences(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def ask_json(prompt, max_tokens=1400, system=None, temperature=0.15):
    """Ask Groq for a JSON object. Returns a dict or None (never raises)."""

    if not ai_available():
        return None

    if "json" not in prompt.lower():
        prompt = prompt + "\n\nRespond with a single valid JSON object."

    system_text = (system or DEFAULT_SYSTEM) + " Return ONLY valid JSON, no markdown commentary."

    try:
        _bump("json_calls")
        raw = ask_ai(
            prompt,
            max_tokens=max_tokens,
            system=system_text,
            temperature=temperature,
            json_mode=True,
        )
    except Exception as error:
        logger.warning("Groq JSON call failed: %s", error)
        return None

    if not raw:
        return None

    cleaned = _strip_code_fences(raw)
    for candidate in (cleaned, _extract_json_object(cleaned)):
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            return data
        if isinstance(data, list):
            return {"items": data}

    logger.warning("Groq returned non-JSON content: %s", cleaned[:200])
    return None


def _extract_json_object(text):
    """Pull the first balanced JSON object out of noisy text."""

    if not text:
        return None
    start = text.find("{")
    if start == -1:
        return None
    depth, in_string, escaped = 0, False, False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    return None
