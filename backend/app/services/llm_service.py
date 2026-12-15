"""Thin wrapper around the OpenAI chat completions API."""

from __future__ import annotations

import json
import logging
import os
import time
from contextvars import ContextVar

logger = logging.getLogger(__name__)

_LAST_LLM_TIMING: ContextVar[dict[str, int]] = ContextVar(
    "last_llm_timing",
    default={},
)


def get_last_llm_timing() -> dict[str, int]:
    """Return request/parse timings for the current async context."""
    return dict(_LAST_LLM_TIMING.get())

def _get_api_key() -> str | None:
    return os.environ.get("OPENAI_API_KEY", "") or None


async def call_llm(system_prompt: str, user_prompt: str) -> dict | None:
    """Send a chat completion request and return parsed JSON, or None on failure."""
    api_key = _get_api_key()
    if not api_key:
        logger.info("OPENAI_API_KEY not set — skipping AI analysis.")
        return None

    # Lazy import so the app still starts even if openai isn't installed
    try:
        import httpx
    except ImportError:
        logger.warning("httpx not available for LLM call.")
        return None

    url = "https://api.openai.com/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": "gpt-4o-mini",
        "temperature": 0.3,
        "max_tokens": 2500,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }

    request_started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()

        response_received = time.perf_counter()
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            # Fallback: strip markdown fences and try again
            content = content.strip()
            if content.startswith("```json"):
                content = content[7:]
            elif content.startswith("```"):
                content = content[3:]
            if content.endswith("```"):
                content = content[:-3]
            parsed = json.loads(content.strip())
        parsed_at = time.perf_counter()
        _LAST_LLM_TIMING.set({
            "model_request_ms": int((response_received - request_started) * 1000),
            "output_parsing_ms": int((parsed_at - response_received) * 1000),
        })
        return parsed

    except httpx.TimeoutException:
        _LAST_LLM_TIMING.set({
            "model_request_ms": int((time.perf_counter() - request_started) * 1000),
            "output_parsing_ms": 0,
        })
        logger.warning("LLM request timed out.")
        return None
    except Exception as exc:
        _LAST_LLM_TIMING.set({
            "model_request_ms": int((time.perf_counter() - request_started) * 1000),
            "output_parsing_ms": 0,
        })
        logger.warning("LLM call failed: %s", type(exc).__name__)
        return None
