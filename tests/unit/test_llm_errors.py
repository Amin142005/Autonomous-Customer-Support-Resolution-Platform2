"""The provider's own error, and the structured-output fallback.

Compatibility endpoints often reject one structured-output shape and accept another, and
langchain collapses a 5xx into a bare class name. Both cost a demo run, so both are covered here
with a fake chat model: no network, no key.
"""

import pytest
from app.core.llm import STRUCTURED_METHODS, LLMError, call_structured, provider_error_detail
from pydantic import BaseModel


class Reply(BaseModel):
    answer: str


class ProviderError(Exception):
    """What an openai client error looks like: a status code and a JSON body."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status
        self.body = {"error": {"message": message, "status": "UNAVAILABLE"}}


class _Runnable:
    async def ainvoke(self, messages: object) -> dict:
        return {"parsed": Reply(answer="pong"), "raw": None}


class FakeLLM:
    """``with_structured_output`` that rejects some methods, like a compatibility endpoint."""

    def __init__(self, rejected: set[str] | None = None) -> None:
        self.rejected = rejected or set()
        self.calls: list[str] = []

    def with_structured_output(self, schema, include_raw=False, method="json_schema"):
        self.calls.append(method)
        if method in self.rejected:
            raise ProviderError(400, f"{method} is not supported")
        return _Runnable()


def test_provider_error_detail_keeps_status_and_message():
    detail = provider_error_detail(
        ProviderError(503, "The model is overloaded.  Please try again later.")
    )
    assert "HTTP 503" in detail
    assert "overloaded" in detail
    assert "  " not in detail  # whitespace is collapsed


def test_provider_error_detail_without_a_body():
    assert provider_error_detail(RuntimeError("boom")) == "RuntimeError: boom"


async def test_a_rejected_schema_shape_falls_back_to_tool_calling(monkeypatch):
    fake = FakeLLM(rejected={"json_schema"})
    monkeypatch.setattr("app.core.llm.is_fake_provider", lambda: False)
    monkeypatch.setattr("app.core.llm.get_llm", lambda: fake)

    result = await call_structured(
        Reply, system="s", user="u", offline=lambda: Reply(answer="pong")
    )

    assert result.output.answer == "pong"
    assert fake.calls[:2] == ["json_schema", "function_calling"]


async def test_when_every_method_fails_the_error_carries_the_provider_message(monkeypatch):
    fake = FakeLLM(rejected=set(STRUCTURED_METHODS))
    monkeypatch.setattr("app.core.llm.is_fake_provider", lambda: False)
    monkeypatch.setattr("app.core.llm.get_llm", lambda: fake)

    with pytest.raises(LLMError) as excinfo:
        await call_structured(Reply, system="s", user="u", offline=lambda: Reply(answer="pong"))

    assert "HTTP 400" in str(excinfo.value)
    assert "not supported" in str(excinfo.value)
    assert fake.calls == list(STRUCTURED_METHODS)
