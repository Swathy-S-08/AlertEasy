import os
import re
import time
from math import ceil
from threading import Lock
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import dotenv

dotenv.load_dotenv(Path(__file__).resolve().parents[2] / ".env")

_embed_model = None
_groq_client = None
_request_history: list[tuple[float, int]] = []
_request_history_lock = Lock()

DEFAULT_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "BAAI/bge-m3")


@dataclass
class GroqResponse:
    content: str
    finish_reason: str | None
    usage: dict[str, Any] | None
    api_errors: list[str] = field(default_factory=list)


class GroqCallError(RuntimeError):
    def __init__(self, message: str, *, raw_content: str | None = None, finish_reason: str | None = None, usage: dict[str, Any] | None = None, api_error: str | None = None, api_errors: list[str] | None = None, terminal: bool = False, retry_after_seconds: float | None = None, limit_type: str | None = None) -> None:
        super().__init__(message)
        self.raw_content = raw_content
        self.finish_reason = finish_reason
        self.usage = usage
        self.api_error = api_error
        self.api_errors = api_errors or []
        self.terminal = terminal
        self.retry_after_seconds = retry_after_seconds
        self.limit_type = limit_type


def embed_texts(texts: list[str]) -> list[list[float]]:
    global _embed_model
    if _embed_model is None:
        from sentence_transformers import SentenceTransformer

        _embed_model = SentenceTransformer(EMBEDDING_MODEL)
    vectors = _embed_model.encode(texts, normalize_embeddings=True)
    return vectors.tolist()


def _usage_dict(usage: Any) -> dict[str, Any] | None:
    if usage is None:
        return None
    if hasattr(usage, "model_dump"):
        return usage.model_dump()
    if isinstance(usage, dict):
        return usage
    return {key: getattr(usage, key) for key in ("completion_tokens", "prompt_tokens", "total_tokens") if hasattr(usage, key)}


def _is_retryable(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if status is None and getattr(exc, "response", None) is not None:
        status = getattr(exc.response, "status_code", None)
    if status in {408, 409, 425, 429} or (isinstance(status, int) and status >= 500):
        return True
    return type(exc).__name__ in {"APIConnectionError", "APITimeoutError", "TimeoutException", "ConnectError", "ReadTimeout", "RemoteProtocolError"}


def _retry_after_seconds(exc: Exception) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", {}) if response is not None else {}
    value = headers.get("retry-after") if hasattr(headers, "get") else None
    if value:
        try:
            return max(0.0, float(value))
        except ValueError:
            pass
    message = str(exc)
    match = re.search(r"try again in\s+(?:(\d+)m)?\s*([\d.]+)s", message, re.I)
    if match:
        return int(match.group(1) or 0) * 60 + float(match.group(2))
    return None


def _reserve_tpm(prompt: str) -> None:
    budget = max(1000, int(os.environ.get("GROQ_TPM_BUDGET", "7000")))
    expected_output = max(100, int(os.environ.get("GROQ_EXPECTED_OUTPUT_TOKENS", "500")))
    estimate = ceil(len(prompt.encode("utf-8")) / 3) + expected_output
    if estimate > budget:
        return
    while True:
        with _request_history_lock:
            now = time.monotonic()
            _request_history[:] = [(stamp, amount) for stamp, amount in _request_history if now - stamp < 60]
            used = sum(amount for _stamp, amount in _request_history)
            if used + estimate <= budget:
                _request_history.append((now, estimate))
                return
            wait = max(0.1, _request_history[0][0] + 60 - now) if _request_history else 1.0
        time.sleep(min(wait, 60.0))


def ask_groq(prompt: str, model: str | None = None) -> GroqResponse:
    global _groq_client
    if _groq_client is None:
        api_key = os.environ.get("GROQ_API_KEY")
        if not api_key:
            raise RuntimeError(f"Groq model {model or DEFAULT_MODEL}: set GROQ_API_KEY before calling ask_groq().")

        from groq import Groq

        # Keep retry policy here, where attempts and error details are captured consistently.
        _groq_client = Groq(api_key=api_key, max_retries=0)
    active_model = model or DEFAULT_MODEL
    params: dict[str, Any] = {
        "model": active_model,
        "temperature": 0.0,
        "max_completion_tokens": int(os.environ.get("GROQ_MAX_COMPLETION_TOKENS", "2000")),
        "messages": [{"role": "user", "content": prompt}],
    }
    if active_model in {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}:
        params["reasoning_effort"] = os.environ.get("GROQ_REASONING_EFFORT", "low")
        params["include_reasoning"] = False

    api_errors: list[str] = []
    max_attempts = max(1, int(os.environ.get("GROQ_MAX_API_ATTEMPTS", "1")))
    for attempt in range(max_attempts):
        try:
            _reserve_tpm(prompt)
            resp = _groq_client.chat.completions.create(**params)
            choice = resp.choices[0]
            content = choice.message.content
            finish_reason = choice.finish_reason
            usage = _usage_dict(resp.usage)
            if content is None or not content.strip():
                raise GroqCallError(
                    f"Groq model {active_model} returned empty content (finish_reason={finish_reason!r}).",
                    raw_content=content,
                    finish_reason=finish_reason,
                    usage=usage,
                    api_errors=api_errors,
                )
            return GroqResponse(content=content, finish_reason=finish_reason, usage=usage, api_errors=api_errors)
        except GroqCallError:
            raise
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc!r}"
            api_errors.append(detail)
            retry_after = _retry_after_seconds(exc)
            quota_exhausted = "tokens per day" in str(exc).casefold() or "tpd" in str(exc).casefold()
            minute_limited = "tokens per minute" in str(exc).casefold() or "requests per minute" in str(exc).casefold() or "rpm" in str(exc).casefold() or "tpm" in str(exc).casefold()
            limit_name = "daily token limit (TPD)" if quota_exhausted else ("per-minute rate limit" if minute_limited else None)
            max_wait = float(os.environ.get("GROQ_MAX_RETRY_WAIT_SECONDS", "30"))
            delay = retry_after if retry_after is not None else min(0.5 * (2 ** attempt), 8.0)
            if _is_retryable(exc) and not quota_exhausted and delay <= max_wait and attempt + 1 < max_attempts:
                time.sleep(delay)
                continue
            raise GroqCallError(
                f"Groq model {active_model} request failed after {attempt + 1} attempt(s)" + (f" due to {limit_name}" if limit_name else "") + f": {detail}" + (f"; reset/retry after {retry_after:.1f}s" if retry_after is not None else ""),
                api_error=detail,
                api_errors=api_errors,
                terminal=quota_exhausted or (retry_after is not None and retry_after > max_wait),
                retry_after_seconds=retry_after,
                limit_type=limit_name,
            ) from exc
    raise GroqCallError("Groq request exhausted its retry budget.", api_errors=api_errors)
