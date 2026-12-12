from types import SimpleNamespace

import pytest

from src.common import helper


class FakeAPIError(Exception):
    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code
        self.response = SimpleNamespace(status_code=status_code, headers={})


def response(content="OK", finish_reason="stop"):
    usage = SimpleNamespace(model_dump=lambda: {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9})
    choice = SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice], usage=usage)


def test_ask_groq_returns_raw_content_finish_reason_and_usage(monkeypatch):
    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return response("  OK  ", "stop")

    monkeypatch.setattr(helper, "_groq_client", SimpleNamespace(chat=SimpleNamespace(completions=Completions())))
    result = helper.ask_groq("test", model="openai/gpt-oss-20b")
    assert result.content == "  OK  "
    assert result.finish_reason == "stop"
    assert result.usage["total_tokens"] == 9
    assert calls[0]["max_completion_tokens"] >= 2000
    assert calls[0]["reasoning_effort"] == "low"


def test_empty_content_raises_with_finish_reason(monkeypatch):
    class Completions:
        def create(self, **kwargs):
            return response("", "length")

    monkeypatch.setattr(helper, "_groq_client", SimpleNamespace(chat=SimpleNamespace(completions=Completions())))
    with pytest.raises(helper.GroqCallError, match="empty content") as exc:
        helper.ask_groq("test")
    assert exc.value.finish_reason == "length"
    assert exc.value.usage["total_tokens"] == 9


def test_transient_errors_retry_with_exponential_backoff(monkeypatch):
    delays, attempts = [], []
    monkeypatch.setenv("GROQ_MAX_API_ATTEMPTS", "3")

    class Completions:
        def create(self, **kwargs):
            attempts.append(kwargs)
            if len(attempts) < 3:
                raise FakeAPIError("server temporarily unavailable", 503)
            return response()

    monkeypatch.setattr(helper, "_groq_client", SimpleNamespace(chat=SimpleNamespace(completions=Completions())))
    monkeypatch.setattr(helper.time, "sleep", delays.append)
    result = helper.ask_groq("test")
    assert result.content == "OK"
    assert len(attempts) == 3
    assert delays == [0.5, 1.0]
    assert len(result.api_errors) == 2


def test_daily_token_limit_is_deferred_without_repeated_calls(monkeypatch):
    attempts = []

    class Completions:
        def create(self, **kwargs):
            attempts.append(kwargs)
            raise FakeAPIError("TPD tokens per day. Please try again in 11m29.5s.", 429)

    monkeypatch.setattr(helper, "_groq_client", SimpleNamespace(chat=SimpleNamespace(completions=Completions())))
    with pytest.raises(helper.GroqCallError) as exc:
        helper.ask_groq("test")
    assert exc.value.terminal
    assert exc.value.retry_after_seconds == pytest.approx(689.5)
    assert len(attempts) == 1
