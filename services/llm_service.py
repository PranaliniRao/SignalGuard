"""
LLM Service — single integration point for Groq.
All agents call call_llm() from here. No other file imports the Groq SDK.
To swap providers in future, only this file needs to change.
"""

import os
import re
import threading
import time
from dotenv import load_dotenv
from groq import Groq
from config import get_llm_temperature

load_dotenv()

_MODEL_NAME = "openai/gpt-oss-120b"
_client: Groq | None = None
_usage_lock = threading.Lock()


def _empty_usage() -> dict:
    return {
        "requests": 0,
        "retries": 0,
        "retry_causes": {
            "http_429": 0,
            "empty_response": 0,
            "json_parse_failure": 0,
            "other_error": 0,
        },
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "latency_seconds": 0.0,
    }


_usage_stats = _empty_usage()


def reset_usage_stats() -> None:
    """Reset per-sample LLM usage counters."""
    global _usage_stats
    with _usage_lock:
        _usage_stats = _empty_usage()


def get_usage_stats() -> dict:
    """Return a copy of the current LLM usage counters."""
    with _usage_lock:
        return {
            **{k: v for k, v in _usage_stats.items() if k != "retry_causes"},
            "retry_causes": dict(_usage_stats["retry_causes"]),
            "latency_seconds": round(_usage_stats["latency_seconds"], 4),
        }


def record_parse_retry() -> None:
    """Record a JSON parse retry triggered by BaseAgent/Judge/MetaJudge."""
    with _usage_lock:
        _usage_stats["retries"] += 1
        _usage_stats["retry_causes"]["json_parse_failure"] += 1

# ---------------------------------------------------------------------------
# Safe error handling
# Raw provider errors (rate-limit text, org ids, request payloads, config hints)
# must never reach reports, agent output or the frontend. Technical detail is
# kept on the exception (`detail`) and printed to the backend log only; users
# only ever see `public_message`.
# ---------------------------------------------------------------------------

PUBLIC_UNAVAILABLE = "The AI analysis service is temporarily unavailable. Please try again later."
PUBLIC_BUSY = "The AI analysis service is busy. Please try again in a moment."
PUBLIC_NOT_CONFIGURED = "The AI analysis service is not configured correctly."
PUBLIC_STEP_FAILED = "This analysis step could not be completed."

_SECRET_PATTERNS = (
    re.compile(r"gsk_[A-Za-z0-9]+"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+"),
    re.compile(r"(?i)(api[_\- ]?key|authorization)\s*[=:]\s*\S+"),
)


def redact(text) -> str:
    """Strip API keys / tokens from text before it is logged or stored."""
    result = str(text)
    key = os.getenv("GROQ_API_KEY")
    if key:
        result = result.replace(key, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        result = pattern.sub("[REDACTED]", result)
    return result


class LLMServiceError(RuntimeError):
    """LLM call failed. ``str(exc)`` is the SAFE public message; technical
    detail lives in ``exc.detail`` (redacted) for backend logs only."""

    def __init__(self, public_message: str = PUBLIC_UNAVAILABLE, detail: str = ""):
        super().__init__(public_message)
        self.public_message = public_message
        self.detail = redact(detail)


def public_error(exc: BaseException) -> str:
    """User-safe message for any exception (never the raw exception text)."""
    return getattr(exc, "public_message", None) or PUBLIC_STEP_FAILED


def error_detail(exc: BaseException) -> str:
    """Technical, redacted detail for BACKEND LOGS ONLY."""
    detail = getattr(exc, "detail", "") or f"{type(exc).__name__}: {exc}"
    return redact(detail)


def _classify(exc: BaseException) -> str:
    code = getattr(exc, "status_code", None)
    if code == 429:
        return PUBLIC_BUSY
    if code in (401, 403):
        return PUBLIC_NOT_CONFIGURED
    return PUBLIC_UNAVAILABLE


def _get_client() -> Groq:
    global _client
    if _client is None:
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            raise EnvironmentError(
                "GROQ_API_KEY not found. Add GROQ_API_KEY=<your_key> to your .env file."
            )
        _client = Groq(api_key=api_key)
        print(f"[LLM Service] Groq client initialized ({_MODEL_NAME})")
    return _client


def call_llm(prompt: str) -> str:
    """
    Send a prompt to Groq and return the generated text.
    Retries once on failure. Never returns None.
    """
    if not prompt or not prompt.strip():
        raise ValueError("[LLM Service] Prompt must not be empty.")

    try:
        client = _get_client()
    except EnvironmentError as e:
        print(f"[LLM Service] Configuration error: {redact(e)}")
        raise LLMServiceError(PUBLIC_NOT_CONFIGURED, detail=str(e)) from None

    temperature = get_llm_temperature()
    for attempt in range(1, 3):
        t = time.perf_counter()
        try:
            with _usage_lock:
                _usage_stats["requests"] += 1
                if attempt > 1:
                    _usage_stats["retries"] += 1
            response = client.chat.completions.create(
                model=_MODEL_NAME,
                messages=[{"role": "user", "content": prompt}],
                temperature=temperature,
            )
            elapsed = time.perf_counter() - t
            with _usage_lock:
                _usage_stats["latency_seconds"] += elapsed
                usage = getattr(response, "usage", None)
                if usage is not None:
                    _usage_stats["prompt_tokens"] += int(getattr(usage, "prompt_tokens", 0) or 0)
                    _usage_stats["completion_tokens"] += int(getattr(usage, "completion_tokens", 0) or 0)
                    _usage_stats["total_tokens"] += int(getattr(usage, "total_tokens", 0) or 0)
            print(f"[LLM Service] Response received in {elapsed:.2f}s (attempt {attempt})")

            text = response.choices[0].message.content
            if not text or not text.strip():
                with _usage_lock:
                    _usage_stats["retry_causes"]["empty_response"] += 1
                raise ValueError("Groq returned an empty response.")
            return text.strip()

        except Exception as e:
            elapsed = time.perf_counter() - t
            code = getattr(e, "status_code", None)
            with _usage_lock:
                _usage_stats["latency_seconds"] += elapsed
                if code == 429:
                    _usage_stats["retry_causes"]["http_429"] += 1
                elif "empty response" not in str(e).lower():
                    _usage_stats["retry_causes"]["other_error"] += 1
            print(f"[LLM Service] Attempt {attempt} failed: {redact(e)}")
            if attempt == 2:
                raise LLMServiceError(
                    _classify(e), detail=f"LLM call failed after 2 attempts: {type(e).__name__}: {e}"
                ) from e
