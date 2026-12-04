"""Embeddings: the offline fake, and any OpenAI-compatible endpoint (Google AI Studio, Ollama...).

``EMBEDDING_PROVIDER`` picks one. ``fake`` stays the default so the suite runs offline; ``openai``
talks to an OpenAI-compatible ``/embeddings`` endpoint, the same base URL the chat model uses.
The store asks for vectors through the async methods, so a real provider never blocks the loop.
"""

import hashlib
import math
from collections.abc import Sequence
from typing import Any, Protocol

from pydantic import SecretStr

DEFAULT_DIMENSIONS = 384
# Google's OpenAI-compatible /embeddings endpoint rejects more than 100 inputs in one request
# ("BatchEmbedContentsRequest.requests: at most 100 requests can be in one batch"), so a document
# set is sent in slices. 64 leaves room under the limit and keeps a retry cheap.
MAX_BATCH_SIZE = 100
DEFAULT_BATCH_SIZE = 64
FAKE_PROVIDER = "fake"
OPENAI_PROVIDER = "openai"
PROVIDERS = (FAKE_PROVIDER, OPENAI_PROVIDER)


class Embeddings(Protocol):
    """What the vector store needs. ``get_dimensions`` is async because a real model answers it."""

    def embed_query(self, text: str) -> list[float]: ...

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def aembed_query(self, text: str) -> list[float]: ...

    async def aembed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def get_dimensions(self) -> int: ...


class FakeEmbeddings:
    """Hashed bag-of-words vectors. No network, no model, same output on every machine.

    Each word is hashed (blake2b, not ``hash()``, which changes per process) into one of
    ``dimensions`` buckets with a +/- sign, then the vector is scaled to length 1. Texts that
    share words point in similar directions, which is all the offline demo needs.
    """

    def __init__(self, dimensions: int = DEFAULT_DIMENSIONS) -> None:
        self.dimensions = dimensions

    def embed_query(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        from rag.text import tokenize

        for token in tokenize(text):
            digest = hashlib.blake2b(token.encode(), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "big") % self.dimensions
            vector[bucket] += 1.0 if digest[4] % 2 == 0 else -1.0
        norm = math.sqrt(sum(v * v for v in vector))
        return [v / norm for v in vector] if norm else vector

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.embed_query(text) for text in texts]

    async def aembed_query(self, text: str) -> list[float]:
        return self.embed_query(text)

    async def aembed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self.embed_documents(texts)

    async def get_dimensions(self) -> int:
        return self.dimensions


class OpenAICompatibleEmbeddings:
    """A real embedding model behind an OpenAI-compatible ``/embeddings`` endpoint.

    Works with Google AI Studio (``https://generativelanguage.googleapis.com/v1beta/openai/``,
    model ``gemini-embedding-2``), a local Ollama server, or OpenAI itself. The vector size is read
    from the first response instead of being configured, so a collection is always created with
    the size the model really produces.

    Documents are embedded in batches of ``batch_size`` (at most ``MAX_BATCH_SIZE``), because the
    providers cap how many inputs one request may carry and a whole knowledge base is far past it.
    """

    def __init__(
        self,
        *,
        model: str,
        base_url: str = "",
        api_key: str = "",
        output_dimensions: int = 0,
        timeout: float = 30.0,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        if not model:
            raise ValueError(
                "EMBEDDING_MODEL must be set when EMBEDDING_PROVIDER=openai "
                "(for Google AI Studio use gemini-embedding-2)"
            )
        if not api_key:
            raise ValueError("set EMBEDDING_API_KEY or LLM_API_KEY when EMBEDDING_PROVIDER=openai")
        try:
            from langchain_openai import OpenAIEmbeddings
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError(
                "EMBEDDING_PROVIDER=openai needs the OpenAI client: run `uv sync --extra openai`"
            ) from exc

        options: dict[str, Any] = {
            "model": model,
            "api_key": SecretStr(api_key),
            "timeout": timeout,
            # LangChain tokenises for OpenAI and sends token ids by default. Third-party
            # OpenAI-compatible endpoints expect raw strings, so that step is turned off.
            "check_embedding_ctx_length": False,
        }
        if base_url:
            options["base_url"] = base_url
        if output_dimensions:
            options["dimensions"] = output_dimensions
        self.model = model
        self.base_url = base_url
        self.requested_dimensions = output_dimensions
        self.batch_size = max(1, min(int(batch_size), MAX_BATCH_SIZE))
        self._client = OpenAIEmbeddings(**options)
        self._dimensions: int | None = output_dimensions or None

    def _remember(self, vectors: Sequence[Sequence[float]]) -> None:
        """Learn the vector size from the provider, and refuse to mix two sizes silently."""
        if not vectors:
            return
        size = len(vectors[0])
        if self.requested_dimensions and size != self.requested_dimensions:
            raise ValueError(
                f"EMBEDDING_OUTPUT_DIMENSIONS={self.requested_dimensions} but {self.model} "
                f"returned {size} values; remove the setting or pick the size the model supports"
            )
        if self._dimensions is None:
            self._dimensions = size
        elif size != self._dimensions:
            raise ValueError(
                f"{self.model} returned {size}-dimensional vectors after {self._dimensions}-"
                "dimensional ones; the index must be rebuilt from scratch"
            )

    def embed_query(self, text: str) -> list[float]:
        vectors = self.embed_documents([text])
        return vectors[0]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        import asyncio

        return asyncio.run(self.aembed_documents(texts))

    async def aembed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed in batches: one request per ``batch_size`` inputs, in the order given."""
        items = list(texts)
        if not items:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(items), self.batch_size):
            vectors.extend(await self._client.aembed_documents(items[start : start + self.batch_size]))
        self._remember(vectors)
        return vectors

    async def aembed_query(self, text: str) -> list[float]:
        vector = await self._client.aembed_query(text)
        self._remember([vector])
        return vector

    async def get_dimensions(self) -> int:
        if self._dimensions is None:
            await self.aembed_query("ping")
        return int(self._dimensions or 0)


def get_embeddings(
    provider: str | None = None,
    dimensions: int | None = None,
    *,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    output_dimensions: int | None = None,
) -> Embeddings:
    """The embeddings for the configured provider. ``fake`` needs nothing; ``openai`` needs a key."""
    from app.core.config import get_settings

    settings = get_settings()
    name = (provider if provider is not None else settings.embedding_provider).strip().lower()

    if name in ("", FAKE_PROVIDER):
        return FakeEmbeddings(dimensions or settings.embedding_dimensions)

    if name == OPENAI_PROVIDER:
        return OpenAICompatibleEmbeddings(
            model=model if model is not None else settings.embedding_model,
            base_url=base_url if base_url is not None else settings.embedding_endpoint(),
            api_key=api_key if api_key is not None else settings.embedding_key(),
            output_dimensions=(
                output_dimensions
                if output_dimensions is not None
                else settings.embedding_output_dimensions
            ),
        )

    raise ValueError(
        f"EMBEDDING_PROVIDER={name!r} is not implemented; use 'fake' or 'openai' "
        "(any OpenAI-compatible endpoint goes through 'openai')"
    )
