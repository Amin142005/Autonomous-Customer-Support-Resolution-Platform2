"""Fixed-window rate limit per client, backed by Redis (N2).

One counter per ``(client, minute)``. The first hit in a window sets a 60-second expiry, so keys
clean themselves up. If Redis is unreachable the request is still counted, by a small in-process
counter, and the fallback is logged once: the console keeps answering, and a login endpoint never
turns into an unlimited guessing loop because the cache went away. If even that counter cannot
answer, an auth request is refused (503) while everything else is still served. Health probes are
never limited.
"""

import json
import logging
import time
from collections.abc import Callable
from typing import Any

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.core.redis import get_redis

WINDOW_SECONDS = 60
EXEMPT_PREFIXES = ("/health",)
# Where an unlimited request would mean unlimited password guesses: these fail closed.
AUTH_PATHS = ("/api/v1/auth/login", "/api/v1/auth/demo-login", "/api/v1/auth/register")
_logger = logging.getLogger("app.middleware.rate_limit")


def client_key(scope: Scope) -> str:
    """Client identity: the first ``X-Forwarded-For`` hop (behind a load balancer) or the socket IP."""
    for name, value in scope.get("headers", []):
        if name.lower() == b"x-forwarded-for":
            first = value.decode("latin-1").split(",")[0].strip()
            if first:
                return first
    client = scope.get("client")
    return client[0] if client else "unknown"


def is_auth_path(path: str) -> bool:
    """True for the sign-in routes that must never be reachable without a working counter."""
    return path.rstrip("/") in AUTH_PATHS


class InProcessWindowCounter:
    """Counts requests in this process when Redis cannot.

    Same key shape as the Redis counter, so a client that is over the limit stays over it while
    the cache is down. Keys from an older window are dropped when the minute changes.
    """

    MAX_KEYS = 4096

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._window: int | None = None

    async def hit(self, key: str, window: int) -> int:
        if window != self._window or len(self._counts) > self.MAX_KEYS:
            self._counts.clear()
            self._window = window
        self._counts[key] = self._counts.get(key, 0) + 1
        return self._counts[key]


async def _send_json(
    send: Send, status_code: int, detail: str, headers: list[tuple[bytes, bytes]] | None = None
) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                *(headers or []),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class RateLimitMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        limit: int | None = None,
        redis_factory: Callable[[], Any] = get_redis,
        clock: Callable[[], float] = time.time,
        fallback: InProcessWindowCounter | None = None,
    ) -> None:
        self.app = app
        self._limit = limit
        self._redis_factory = redis_factory
        self._clock = clock
        self._fallback = fallback if fallback is not None else InProcessWindowCounter()
        self._fallback_logged = False

    def _current_limit(self) -> int:
        return self._limit if self._limit is not None else get_settings().rate_limit_per_minute

    async def _hit(self, key: str, window: int) -> int:
        try:
            redis = self._redis_factory()
            count = await redis.incr(key)
            if count == 1:
                await redis.expire(key, WINDOW_SECONDS + 5)
            return int(count)
        except Exception as exc:  # noqa: BLE001 - a cache outage must not stop counting
            if not self._fallback_logged:
                self._fallback_logged = True
                _logger.warning(
                    "rate limiter: redis unavailable (%s); counting in this process until it "
                    "returns",
                    type(exc).__name__,
                )
            return await self._fallback.hit(key, window)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"].startswith(EXEMPT_PREFIXES):
            await self.app(scope, receive, send)
            return

        limit = self._current_limit()
        now = self._clock()
        window = int(now // WINDOW_SECONDS)
        retry_after = int(WINDOW_SECONDS - (now % WINDOW_SECONDS)) or 1
        try:
            count = await self._hit(f"rl:{client_key(scope)}:{window}", window)
        except Exception:  # no counter at all: refuse the auth request, serve the rest
            _logger.exception("rate limiter unavailable; refusing an auth request")
            if is_auth_path(scope["path"]):
                await _send_json(send, 503, "Rate limiting unavailable")
                return
            await self.app(scope, receive, send)
            return

        remaining = max(limit - count, 0)
        if count > limit:
            await _send_json(
                send,
                429,
                "Rate limit exceeded",
                [
                    (b"retry-after", str(retry_after).encode("ascii")),
                    (b"x-ratelimit-limit", str(limit).encode("ascii")),
                    (b"x-ratelimit-remaining", b"0"),
                ],
            )
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-RateLimit-Limit"] = str(limit)
                headers["X-RateLimit-Remaining"] = str(remaining)
            await send(message)

        await self.app(scope, receive, send_with_headers)
