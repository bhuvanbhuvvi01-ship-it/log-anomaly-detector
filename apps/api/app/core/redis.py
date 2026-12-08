"""Redis clients and key naming. Every key, stream and channel is namespaced under REDIS_PREFIX."""

from functools import lru_cache

from redis import Redis
from redis.asyncio import Redis as AsyncRedis

from app.core.config import get_settings


@lru_cache
def get_redis() -> "Redis":
    return Redis.from_url(str(get_settings().redis_url), socket_timeout=5, socket_connect_timeout=2, decode_responses=True)


def make_async_redis() -> "AsyncRedis":
    return AsyncRedis.from_url(str(get_settings().redis_url), socket_connect_timeout=2, decode_responses=True)


def key(*parts: str | int) -> str:
    """`key("stream", "logs")` -> `lad:stream:logs`."""
    return ":".join([get_settings().redis_prefix, *(str(p) for p in parts)])


def stream_key() -> str:
    return key("stream", "logs")


def dead_letter_key() -> str:
    return key("stream", "dead")


def events_channel() -> str:
    return key("events")
