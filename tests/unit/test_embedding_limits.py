"""The two things that break a real key on a free tier: the per-minute limit, and paying again
for the same text on every boot.

The provider is a local stub, so no key and no network: it answers 429 a set number of times
before it succeeds and records every request. ``rag.embeddings._sleep`` is replaced, so the tests
never actually wait.
"""

import json
import math
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Self

import pytest

import rag.embeddings as embeddings_module
from rag.embeddings import (
    MAX_ATTEMPTS,
    MAX_RETRY_WAIT_SECONDS,
    OpenAICompatibleEmbeddings,
    retry_wait_seconds,
)

STUB_DIMS = 6


def _vector(text: str, dims: int = STUB_DIMS) -> list[float]:
    seed = sum(ord(char) * (index + 1) for index, char in enumerate(text)) or 1
    raw = [float((seed * (index + 3)) % 17) - 8.0 for index in range(dims)]
    norm = math.sqrt(sum(value * value for value in raw)) or 1.0
    return [value / norm for value in raw]


class _Stub:
    """OpenAI-compatible /embeddings that answers 429 for the first ``rate_limit_first`` calls."""

    def __init__(self, *, rate_limit_first: int = 0, message: str = "slow down") -> None:
        self.rate_limit_first = rate_limit_first
        self.message = message
        self.requests: list[list[str]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                texts = body.get("input")
                if isinstance(texts, str):
                    texts = [texts]
                texts = [str(item) for item in (texts or [])]
                outer.requests.append(texts)
                if len(outer.requests) <= outer.rate_limit_first:
                    self._send(
                        429,
                        {
                            "error": {
                                "code": 429,
                                "status": "RESOURCE_EXHAUSTED",
                                "message": outer.message,
                            }
                        },
                    )
                    return
                data = [
                    {"object": "embedding", "index": index, "embedding": _vector(text)}
                    for index, text in enumerate(texts)
                ]
                self._send(200, {"object": "list", "model": "stub", "data": data})

            def _send(self, code: int, payload: dict) -> None:
                raw = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args: object) -> None:
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture
def waits(monkeypatch) -> list[float]:
    """Every delay the retry asked for, instead of sleeping for real."""
    recorded: list[float] = []

    async def _record(seconds: float) -> None:
        recorded.append(seconds)

    monkeypatch.setattr(embeddings_module, "_sleep", _record)
    return recorded


def _embeddings(stub: _Stub, **kwargs) -> OpenAICompatibleEmbeddings:
    return OpenAICompatibleEmbeddings(
        model="stub-model", base_url=stub.base_url, api_key="stub-key", **kwargs
    )


async def test_a_rate_limited_batch_waits_the_suggested_time_and_retries(waits):
    hint = "Resource exhausted. Please retry in 54.1s."
    with _Stub(rate_limit_first=1, message=hint) as stub:
        vectors = await _embeddings(stub).aembed_documents(["one", "two"])
    assert len(vectors) == 2
    assert len(stub.requests) == 2, "the batch was sent again after the wait"
    assert waits == [54.1], f"waited {waits}"


async def test_without_a_hint_it_waits_a_minute(waits):
    with _Stub(rate_limit_first=1, message="429 Too Many Requests") as stub:
        await _embeddings(stub).aembed_documents(["one"])
    assert waits == [60.0]


async def test_a_huge_hint_is_capped(waits):
    with _Stub(rate_limit_first=1, message="quota exceeded, retry in 9999s") as stub:
        await _embeddings(stub).aembed_documents(["one"])
    assert waits == [MAX_RETRY_WAIT_SECONDS]


async def test_it_gives_up_after_the_attempt_limit(waits):
    with _Stub(rate_limit_first=99, message="retry in 1s") as stub, pytest.raises(Exception) as caught:
        await _embeddings(stub).aembed_documents(["one"])
    assert "429" in str(caught.value)
    assert len(stub.requests) == MAX_ATTEMPTS
    assert len(waits) == MAX_ATTEMPTS - 1


def test_the_wait_is_read_from_the_message():
    class RateLimited(Exception):
        pass

    assert retry_wait_seconds(RateLimited("Please retry in 12s"), attempt=1) == 12.0
    assert retry_wait_seconds(RateLimited("no hint here"), attempt=2) == 120.0
    assert retry_wait_seconds(RateLimited("retry in 0.1s"), attempt=1) == 1.0


async def test_vectors_are_reused_from_the_disk_cache(tmp_path: Path):
    cache = tmp_path / "embedding_cache.jsonl"
    with _Stub() as stub:
        first = await _embeddings(stub, cache_path=cache).aembed_documents(["one", "two"])
        assert len(stub.requests) == 1
        second = await _embeddings(stub, cache_path=cache).aembed_documents(["one", "two"])
        assert len(stub.requests) == 1, "a second run must not call the provider again"
    assert second == first
    lines = [line for line in cache.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert json.loads(lines[0])["v"] == pytest.approx(first[0])


async def test_only_the_new_texts_are_embedded(tmp_path: Path):
    cache = tmp_path / "embedding_cache.jsonl"
    with _Stub() as stub:
        await _embeddings(stub, cache_path=cache).aembed_documents(["one", "two"])
        await _embeddings(stub, cache_path=cache).aembed_documents(["one", "two", "three"])
    assert stub.requests[-1] == ["three"], "the cached texts stay on disk"


async def test_the_cache_is_off_without_a_path():
    with _Stub() as stub:
        client = _embeddings(stub)
        await client.aembed_documents(["one"])
        await client.aembed_documents(["one"])
    assert len(stub.requests) == 2


async def test_a_different_model_does_not_reuse_vectors(tmp_path: Path):
    cache = tmp_path / "embedding_cache.jsonl"
    with _Stub() as stub:
        await _embeddings(stub, cache_path=cache).aembed_documents(["one"])
        other = OpenAICompatibleEmbeddings(
            model="another-model", base_url=stub.base_url, api_key="stub-key", cache_path=cache
        )
        await other.aembed_documents(["one"])
    assert len(stub.requests) == 2


async def test_a_corrupt_cache_line_is_skipped(tmp_path: Path):
    cache = tmp_path / "embedding_cache.jsonl"
    cache.write_text('{"k": "half', encoding="utf-8")
    with _Stub() as stub:
        vectors = await _embeddings(stub, cache_path=cache).aembed_documents(["one"])
    assert len(vectors) == 1
    assert len(stub.requests) == 1
