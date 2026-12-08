"""Live throughput counters in Redis: per-second buckets of lines ingested and lines processed."""

import json
import logging
import time
from typing import Any

from redis import Redis
from redis.exceptions import RedisError

from app.core.redis import events_channel, key

logger = logging.getLogger("lad.metrics")
KINDS = ("in", "out")


def record(redis: Redis, kind: str, n: int, now: float | None = None) -> None:
    if n <= 0:
        return
    sec = int(now if now is not None else time.time())
    k = key("rate", kind, sec)
    try:
        pipe = redis.pipeline()
        pipe.incrby(k, n)
        pipe.expire(k, 300)
        pipe.incrby(key("total", kind), n)
        pipe.execute()
    except RedisError:
        logger.warning("could not record throughput metric")


def series(redis: Redis, seconds: int = 60, now: float | None = None) -> list[dict[str, int]]:
    """Per-second counts for the last `seconds` complete seconds, oldest first."""
    end = int(now if now is not None else time.time()) - 1
    secs = list(range(end - seconds + 1, end + 1))
    values: dict[str, list[Any]] = {}
    for kind in KINDS:
        values[kind] = list(redis.mget([key("rate", kind, s) for s in secs]))
    return [{"t": s, "in": int(values["in"][i] or 0), "out": int(values["out"][i] or 0)} for i, s in enumerate(secs)]


def totals(redis: Redis) -> dict[str, int]:
    raw = redis.mget([key("total", k) for k in KINDS])
    return {k: int(v or 0) for k, v in zip(KINDS, raw, strict=True)}


def publish(redis: Redis, event: str, data: dict[str, Any]) -> None:
    try:
        redis.publish(events_channel(), json.dumps({"event": event, "data": data}, default=str))
    except RedisError:
        logger.warning("could not publish event", extra={"event": event})
