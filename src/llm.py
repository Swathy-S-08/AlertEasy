"""Groq LLM helper for AlertEasy with token usage tracking and empty-output retry."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from dotenv import load_dotenv
from groq import Groq

DEFAULT_MODEL = "openai/gpt-oss-20b"
logger = logging.getLogger(__name__)


class DailyLimitError(RuntimeError):
    """Raised when the Groq daily token limit (429) or local daily budget is reached."""


@dataclass
class GroqCallResult:
    text: str
    total_tokens: int
    finish_reason: str = ""
    retried: bool = False


def _is_daily_limit_error(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    if status == 429 and any(tok in text for tok in ("day", "daily", "tpd", "tokens per day", "quota")):
        return True
    return "tokens per day" in text or "daily limit" in text


def _extract_tokens(response: Any, prompt: str, text: str) -> int:
    usage = getattr(response, "usage", None)
    total_tokens = int(getattr(usage, "total_tokens", 0) or 0)
    if total_tokens == 0:
        total_tokens = max(1, (len(prompt) + len(text)) // 4)
    return total_tokens


def _call_groq_once(
    client: Groq,
    prompt: str,
    model: str,
    max_completion_tokens: Optional[int] = None,
    reasoning_effort: Optional[str] = None,
) -> Tuple[str, int, str]:
    kwargs: Dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
    }
    if max_completion_tokens is not None:
        kwargs["max_completion_tokens"] = max_completion_tokens
    if reasoning_effort is not None:
        kwargs["reasoning_effort"] = reasoning_effort

    try:
        response = client.chat.completions.create(**kwargs)
    except Exception as exc:
        if reasoning_effort is not None and "reasoning_effort" in str(exc).lower():
            kwargs.pop("reasoning_effort", None)
            response = client.chat.completions.create(**kwargs)
        elif _is_daily_limit_error(exc):
            raise DailyLimitError(f"Groq daily limit reached (429): {exc}") from exc
        else:
            raise

    choice = response.choices[0]
    text = (choice.message.content or "").strip()
    finish_reason = str(getattr(choice, "finish_reason", "") or "")
    tokens = _extract_tokens(response, prompt, text)
    return text, tokens, finish_reason


def ask_groq_detailed(
    prompt: str,
    model: Optional[str] = None,
    *,
    max_completion_tokens: int = 512,
) -> GroqCallResult:
    """Call Groq and retry once with higher max_completion_tokens and low reasoning_effort if empty."""
    load_dotenv()
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not set. Add it to .env or your environment.")
    client = Groq(api_key=api_key)
    target_model = model or os.getenv("GROQ_MODEL", DEFAULT_MODEL)

    text, tokens, finish_reason = _call_groq_once(
        client,
        prompt,
        target_model,
        max_completion_tokens=max_completion_tokens,
    )
    if text:
        return GroqCallResult(text=text, total_tokens=tokens, finish_reason=finish_reason, retried=False)

    logger.warning(
        "Groq returned empty content (finish_reason=%s); retrying with max_completion_tokens=2048, reasoning_effort=low",
        finish_reason,
    )
    retry_text, retry_tokens, retry_finish = _call_groq_once(
        client,
        prompt,
        target_model,
        max_completion_tokens=max(2048, max_completion_tokens * 2),
        reasoning_effort="low",
    )
    return GroqCallResult(
        text=retry_text,
        total_tokens=tokens + retry_tokens,
        finish_reason=retry_finish or finish_reason,
        retried=True,
    )


def ask_groq_with_usage(prompt: str, model: str | None = None) -> Tuple[str, int]:
    """Send a prompt to Groq and return `(text, total_tokens)`."""
    res = ask_groq_detailed(prompt, model=model)
    return res.text, res.total_tokens


def ask_groq(prompt: str, model: str | None = None) -> str:
    """Send a prompt to the Groq chat API and return the assistant message content."""
    text, _tokens = ask_groq_with_usage(prompt, model=model)
    return text
