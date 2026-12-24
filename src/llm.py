"""Groq LLM helper for AlertEasy with optional token usage tracking."""

from __future__ import annotations

import os
from typing import Tuple

from dotenv import load_dotenv
from groq import Groq

DEFAULT_MODEL = "llama-3.1-8b-instant"


class DailyLimitError(RuntimeError):
    """Raised when the Groq daily token limit (429) or local daily budget is reached."""


def _is_daily_limit_error(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    if status == 429 and any(tok in text for tok in ("day", "daily", "tpd", "tokens per day", "quota")):
        return True
    return "tokens per day" in text or "daily limit" in text


def ask_groq_with_usage(prompt: str, model: str | None = None) -> Tuple[str, int]:
    """Send a prompt to Groq and return `(text, total_tokens)`."""
    load_dotenv()
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not set. Add it to .env or your environment.")
    client = Groq(api_key=api_key)
    try:
        response = client.chat.completions.create(
            model=model or os.getenv("GROQ_MODEL", DEFAULT_MODEL),
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
        )
    except Exception as exc:
        if _is_daily_limit_error(exc):
            raise DailyLimitError(f"Groq daily limit reached (429): {exc}") from exc
        raise

    text = (response.choices[0].message.content or "").strip()
    usage = getattr(response, "usage", None)
    total_tokens = int(getattr(usage, "total_tokens", 0) or 0)
    if total_tokens == 0:
        # Conservative fallback estimate (~4 chars/token) if provider omits usage metadata.
        total_tokens = max(1, (len(prompt) + len(text)) // 4)
    return text, total_tokens


def ask_groq(prompt: str, model: str | None = None) -> str:
    """Send a prompt to the Groq chat API and return the assistant message content."""
    text, _tokens = ask_groq_with_usage(prompt, model=model)
    return text
