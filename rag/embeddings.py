"""Embeddings: the offline fake, and any OpenAI-compatible endpoint (Google AI Studio, Ollama...).

``EMBEDDING_PROVIDER`` picks one. ``fake`` stays the default so the suite runs offline; ``openai``
talks to an OpenAI-compatible ``/embeddings`` endpoint, the same base URL the chat model uses.
The store asks for vectors through the async methods, so a real provider never blocks the loop.
"""

import asyncio
import hashlib
import json
import logging
import math
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from pydantic import SecretStr

DEFAULT_DIMENSIONS = 384
# Google's OpenAI-compatible /embeddings endpoint rejects more than 100 inputs in one request
# ("BatchEmbedContentsRequest.requests: at most 100 requests can be in one batch"), so a document
# set is sent in slices. 64 leaves room under the limit and keeps a retry cheap.
MAX_BATCH_SIZE = 100
DEFAULT_BATCH_SIZE = 64
# Google's free tier allows 100 embedding requests per minute per project, and one batch is one
# request, so a knowledge base larger than that waits for the window instead of failing the boot.
# The provider says how long to wait ("Please retry in 54.1s"); that number is used when present.
DEFAULT_RETRY_WAIT_SECONDS = 60.0
MAX_RETRY_WAIT_SECONDS = 120.0
MAX_ATTEMPTS = 4
RETRY_HINT = re.compile(r"retry in (\d+(?:\.\d+)?)\s*s", re.IGNORECASE)

logger = logging.getLogger("rag.embeddings")


async def _sleep(seconds: float) -> None:
    """Waits between attempts. A test replaces this so no real time is spent."""
    await asyncio.sleep(seconds)


def is_rate_limit(error: BaseException) -> bool:
    """True for a provider "slow down" answer: HTTP 429, or the text the client wraps it in."""
    if getattr(error, "status_code", None) == 429:
        return True
    if "ratelimit" in type(error).__name__.lower():
        return True
    text = str(error).lower()
    return "429" in text or "rate limit" in text or "resource_exhausted" in text


def retry_wait_seconds(error: BaseException, attempt: int) -> float:
    """How long to wait before trying the same batch again: the provider's hint, or a default."""
    match = RETRY_HINT.search(str(error))
    wait = float(match.group(1)) if match else DEFAULT_RETRY_WAIT_SECONDS * attempt
    return min(max(wait, 1.0), MAX_RETRY_WAIT_SECONDS)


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


class EmbeddingCache:
    """Vectors kept on disk, keyed by model, requested size and text.

    The in-memory store starts empty on every boot, so the knowledge base is re-embedded each time
    and a free-tier key pays for it again. One JSON line per text is append-only, so an interrupted
    run cannot corrupt earlier entries and the file stays easy to inspect or delete.
    """

    def __init__(self, path: str | os.PathLike[str] | None, *, model: str, dimensions: int = 0) -> None:
        self.path = Path(path) if path else None
        self.model = model
        self.dimensions = dimensions
        self.hits = 0
        self.misses = 0
        self._vectors: dict[str, list[float]] = {}
        self._loaded = False

    @property
    def enabled(self) -> bool:
        return self.path is not None

    def _key(self, text: str) -> str:
        raw = f"{self.model}\x00{self.dimensions}\x00{text}".encode()
        return hashlib.sha256(raw).hexdigest()

    def _load(self) -> None:
        if self._loaded or self.path is None:
            return
        self._loaded = True
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                        self._vectors[str(row["k"])] = list(row["v"])
                    except (ValueError, KeyError, TypeError):
                        continue  # a half-written line from an interrupted run
        except FileNotFoundError:
            return
        except OSError:
            logger.warning("embedding cache unreadable at %s; continuing without it", self.path)

    def get(self, text: str) -> list[float] | None:
        if self.path is None:
            return None
        self._load()
        vector = self._vectors.get(self._key(text))
        if vector is None:
            self.misses += 1
        else:
            self.hits += 1
        return vector

    def put(self, text: str, vector: Sequence[float]) -> None:
        if self.path is None:
            return
        self._load()
        key = self._key(text)
        self._vectors[key] = list(vector)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"k": key, "v": list(vector)}) + "\n")
        except OSError:
            logger.warning("could not write the embedding cache at %s", self.path)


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
        cache_path: str | os.PathLike[str] | None = "",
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
            # The retry loop below is the only retry: the client's own backoff would wait a time we
            # cannot see and hide how long the provider asked for.
            "max_retries": 0,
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
        self.cache = EmbeddingCache(cache_path, model=model, dimensions=output_dimensions)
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
        """Embed in batches of ``batch_size``, reusing anything already in the cache."""
        items = list(texts)
        if not items:
            return []
        vectors: list[list[float] | None] = [self.cache.get(text) for text in items]
        pending = [(index, text) for index, text in enumerate(items) if vectors[index] is None]
        if self.cache.enabled:
            logger.info(
                "embedding cache: %d hit(s), %d miss(es)", self.cache.hits, self.cache.misses
            )
        for start in range(0, len(pending), self.batch_size):
            batch = pending[start : start + self.batch_size]
            embedded = await self._embed_batch([text for _, text in batch])
            for (index, text), vector in zip(batch, embedded, strict=True):
                vectors[index] = vector
                self.cache.put(text, vector)
        done = [vector for vector in vectors if vector is not None]
        self._remember(done)
        return done

    async def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        """One request, retried while the provider says the free-tier window is full."""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                return await self._client.aembed_documents(texts)
            except Exception as exc:  # the retry decision needs the error itself
                if attempt == MAX_ATTEMPTS or not is_rate_limit(exc):
                    raise
                wait = retry_wait_seconds(exc, attempt)
                logger.warning(
                    "waiting %.0fs for the free-tier limit before retrying a batch of %d "
                    "(attempt %d of %d)",
                    wait,
                    len(texts),
                    attempt,
                    MAX_ATTEMPTS,
                )
                await _sleep(wait)
        raise RuntimeError("unreachable: the loop returns or raises")  # pragma: no cover

    async def aembed_query(self, text: str) -> list[float]:
        vectors = await self.aembed_documents([text])
        return vectors[0]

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
    cache_path: str | None = None,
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
            cache_path=cache_path if cache_path is not None else settings.embedding_cache_path,
        )

    raise ValueError(
        f"EMBEDDING_PROVIDER={name!r} is not implemented; use 'fake' or 'openai' "
        "(any OpenAI-compatible endpoint goes through 'openai')"
    )
