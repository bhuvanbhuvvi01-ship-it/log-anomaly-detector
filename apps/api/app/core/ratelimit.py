import time
from collections.abc import Callable

from fastapi import Request
from redis.exceptions import RedisError

from app.core.errors import AppError
from app.core.redis import get_redis, key


def now() -> float:
    """Clock used for rate-limit windows (a seam for tests)."""
    return time.time()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def hit(scope: str, identity: str, limit: int) -> None:
    """Fixed one-minute window shared across replicas via Redis. Raises a 429 AppError when exceeded.

    Fails open if Redis is unavailable: rate limiting protects the service but must not take it down.
    """
    current = now()
    window = int(current // 60)
    k = key("rl", scope, identity, window)
    try:
        pipe = get_redis().pipeline()
        pipe.incr(k)
        pipe.expire(k, 61)
        count = int(pipe.execute()[0])
    except RedisError:
        return
    if count > limit:
        retry = 60 - int(current % 60)
        raise AppError(429, "RATE_LIMITED", f"Too many requests; retry in {retry}s", {"retryAfter": retry})


def rate_limit(scope: str, limit: Callable[[], int]) -> Callable[[Request], None]:
    """FastAPI dependency: per-client-IP limit for a route group."""

    def dependency(request: Request) -> None:
        hit(scope, client_ip(request), limit())

    return dependency
