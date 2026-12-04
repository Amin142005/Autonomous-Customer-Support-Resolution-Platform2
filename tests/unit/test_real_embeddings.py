"""EMBEDDING_PROVIDER=openai: a real model behind an OpenAI-compatible endpoint.

No key and no network: the transport is checked against a local stub server that speaks the same
``/embeddings`` protocol, so the request shape, the vector size and the mismatch guard are all
covered offline. The live Google call is ``scripts/check_embeddings.py --call``.
"""

import base64
import json
import math
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self

import pytest
from app.core.config import Settings, get_settings

from rag.chunking import Chunk
from rag.embeddings import (
    DEFAULT_BATCH_SIZE,
    MAX_BATCH_SIZE,
    FakeEmbeddings,
    OpenAICompatibleEmbeddings,
    get_embeddings,
)
from rag.vector_store import InMemoryVectorStore, get_vector_store, reset_vector_store

STUB_DIMS = 6


def _vector(text: str, dims: int) -> list[float]:
    """Deterministic, text-dependent unit vector: the same text always embeds the same way."""
    seed = sum(ord(char) * (index + 1) for index, char in enumerate(text)) or 1
    raw = [float((seed * (index + 3)) % 17) - 8.0 for index in range(dims)]
    norm = math.sqrt(sum(value * value for value in raw)) or 1.0
    return [value / norm for value in raw]


class _StubEmbeddingsServer:
    """A tiny OpenAI-compatible ``POST /v1/embeddings`` endpoint."""

    def __init__(self, dims: int = STUB_DIMS, status: int = 200) -> None:
        self.dims = dims
        self.status = status
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append(body)
                if outer.status != 200:
                    self._send(outer.status, {"error": {"message": "stub failure"}})
                    return
                texts = body.get("input")
                if isinstance(texts, str):
                    texts = [texts]
                data = []
                for index, text in enumerate(texts or []):
                    values = _vector(str(text), outer.dims)
                    item: dict = {"object": "embedding", "index": index}
                    if body.get("encoding_format") == "base64":
                        item["embedding"] = base64.b64encode(
                            struct.pack(f"<{len(values)}f", *values)
                        ).decode()
                    else:
                        item["embedding"] = values
                    data.append(item)
                self._send(
                    200,
                    {
                        "object": "list",
                        "model": body.get("model", "stub"),
                        "data": data,
                        "usage": {"prompt_tokens": 1, "total_tokens": 1},
                    },
                )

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


def _chunk(chunk_id: str, text: str) -> Chunk:
    return Chunk(
        id=chunk_id,
        article_id="article-1",
        slug="mfa-recovery",
        title="MFA recovery",
        category="technical",
        heading="Steps",
        content=text,
        ordinal=0,
    )


@pytest.fixture(autouse=True)
def _fresh_settings():
    get_settings.cache_clear()
    reset_vector_store()
    yield
    get_settings.cache_clear()
    reset_vector_store()


def test_default_provider_stays_the_offline_fake():
    embeddings = get_embeddings()
    assert isinstance(embeddings, FakeEmbeddings)
    assert embeddings.dimensions == 384


def test_missing_model_or_key_is_named_in_the_error():
    with pytest.raises(ValueError, match="EMBEDDING_MODEL"):
        OpenAICompatibleEmbeddings(model="", api_key="key")
    with pytest.raises(ValueError, match="EMBEDDING_API_KEY"):
        OpenAICompatibleEmbeddings(model="gemini-embedding-2", api_key="")


def test_openai_compatible_model_round_trip():
    with _StubEmbeddingsServer() as stub:
        embeddings = OpenAICompatibleEmbeddings(
            model="stub-model", base_url=stub.base_url, api_key="stub-key"
        )
        vectors = embeddings.embed_documents(["first text", "second text"])
        assert [len(vector) for vector in vectors] == [STUB_DIMS, STUB_DIMS]

        # Third-party endpoints want raw strings, not OpenAI token ids.
        sent = stub.requests[0]["input"]
        assert isinstance(sent, list) and all(isinstance(item, str) for item in sent)
        assert stub.requests[0]["model"] == "stub-model"

        # The size is learned from the response, and asking again costs no extra call.
        assert embeddings._dimensions == STUB_DIMS
        assert len(stub.requests) == 1


async def test_dimensions_are_reported_without_a_second_call():
    with _StubEmbeddingsServer() as stub:
        embeddings = OpenAICompatibleEmbeddings(
            model="stub-model", base_url=stub.base_url, api_key="stub-key"
        )
        assert await embeddings.get_dimensions() == STUB_DIMS
        assert len(stub.requests) == 1


async def test_store_follows_the_size_the_model_returns():
    with _StubEmbeddingsServer() as stub:
        embeddings = OpenAICompatibleEmbeddings(
            model="stub-model", base_url=stub.base_url, api_key="stub-key"
        )
        store = InMemoryVectorStore(embeddings)
        chunks = [
            _chunk("c1", "reset the authenticator"),
            _chunk("c2", "change the billing address"),
        ]
        assert await store.add_documents(chunks) == 2
        hits = await store.search("authenticator", top_k=2)
        assert hits and all(math.isfinite(hit.score) for hit in hits)
        assert len(hits[0].chunk.text) > 0


async def test_a_knowledge_base_is_embedded_in_batches():
    """Google rejects more than 100 inputs per request; a whole article set must still go through."""
    with _StubEmbeddingsServer() as stub:
        embeddings = OpenAICompatibleEmbeddings(
            model="stub-model", base_url=stub.base_url, api_key="stub-key"
        )
        store = InMemoryVectorStore(embeddings)
        chunks = [_chunk(f"c{index}", f"article text number {index}") for index in range(130)]
        assert await store.add_documents(chunks) == 130

        sizes = [len(request["input"]) for request in stub.requests]
        assert len(sizes) > 1, "one request for 130 inputs is what the provider refused"
        assert max(sizes) <= MAX_BATCH_SIZE
        sent = [text for request in stub.requests for text in request["input"]]
        assert sent == [chunk.text for chunk in chunks]
        assert await store.count() == 130


def test_batch_size_is_clamped_to_the_provider_limit():
    default = OpenAICompatibleEmbeddings(model="stub-model", api_key="stub-key")
    assert default.batch_size == DEFAULT_BATCH_SIZE
    too_big = OpenAICompatibleEmbeddings(model="stub-model", api_key="stub-key", batch_size=500)
    assert too_big.batch_size == MAX_BATCH_SIZE
    too_small = OpenAICompatibleEmbeddings(model="stub-model", api_key="stub-key", batch_size=0)
    assert too_small.batch_size == 1


async def test_an_empty_document_set_costs_no_request():
    with _StubEmbeddingsServer() as stub:
        embeddings = OpenAICompatibleEmbeddings(
            model="stub-model", base_url=stub.base_url, api_key="stub-key"
        )
        assert await embeddings.aembed_documents([]) == []
        assert stub.requests == []


def test_requested_size_must_match_what_the_model_returns():
    with _StubEmbeddingsServer() as stub:
        embeddings = OpenAICompatibleEmbeddings(
            model="stub-model",
            base_url=stub.base_url,
            api_key="stub-key",
            output_dimensions=STUB_DIMS + 2,
        )
        with pytest.raises(ValueError, match="EMBEDDING_OUTPUT_DIMENSIONS"):
            embeddings.embed_documents(["first text"])


def test_a_provider_error_surfaces_as_an_error():
    with _StubEmbeddingsServer(status=500) as stub:
        embeddings = OpenAICompatibleEmbeddings(
            model="stub-model", base_url=stub.base_url, api_key="stub-key"
        )
        with pytest.raises(Exception):  # noqa: B017 - the client's own error type is enough
            embeddings.embed_documents(["first text"])


def test_settings_fall_back_to_the_llm_key_and_base_url():
    settings = Settings(
        _env_file=None,
        llm_api_key="llm-key",
        openai_base_url="https://example.test/v1",
    )
    assert settings.embedding_key() == "llm-key"
    assert settings.embedding_endpoint() == "https://example.test/v1"

    override = Settings(
        _env_file=None,
        llm_api_key="llm-key",
        openai_base_url="https://example.test/v1",
        embedding_api_key="embed-key",
        embedding_base_url="https://embed.test/v1",
    )
    assert override.embedding_key() == "embed-key"
    assert override.embedding_endpoint() == "https://embed.test/v1"


async def test_vector_store_is_built_from_the_configured_provider(monkeypatch):
    store = get_vector_store()
    assert isinstance(store, InMemoryVectorStore)
    assert isinstance(store.embeddings, FakeEmbeddings)

    with _StubEmbeddingsServer() as stub:
        monkeypatch.setenv("EMBEDDING_PROVIDER", "openai")
        monkeypatch.setenv("EMBEDDING_MODEL", "gemini-embedding-2")
        monkeypatch.setenv("EMBEDDING_API_KEY", "stub-key")
        monkeypatch.setenv("EMBEDDING_BASE_URL", stub.base_url)
        monkeypatch.setenv("EMBEDDING_CACHE_PATH", "")
        get_settings.cache_clear()
        reset_vector_store()

        live = get_vector_store()
        assert isinstance(live.embeddings, OpenAICompatibleEmbeddings)
        assert await live.add_documents([_chunk("c1", "reset the authenticator")]) == 1
        assert await live.count() == 1
        assert await live.embeddings.get_dimensions() == STUB_DIMS
