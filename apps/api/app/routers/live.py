import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.core.errors import AppError
from app.core.redis import events_channel, make_async_redis
from app.deps import user_from_request
from app.pipeline import metrics

router = APIRouter(tags=["live"])
RATE_INTERVAL = 2.0


def sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'), default=str)}\n\n"


async def _rate_payload() -> dict[str, Any]:
    from app.core.redis import get_redis

    def read() -> dict[str, Any]:
        r = get_redis()
        points = metrics.series(r, 60)
        return {"series": points, "totals": metrics.totals(r)}

    return await asyncio.to_thread(read)


@router.get("/live")
async def live(request: Request) -> StreamingResponse:
    """Server-Sent Events for the dashboard:

    * `rate`: per-second ingested/processed line counts for the last minute (every 2 s)
    * `incident.created` / `incident.updated` / `signatures.merged`: relayed from the pipeline via Redis pub/sub
    """

    # Authenticate with a short-lived session: an SSE connection must not pin a pooled DB connection.
    def authenticate() -> bool:
        with get_sessionmaker()() as db:
            return user_from_request(request, db) is not None

    if not await asyncio.to_thread(authenticate):
        raise AppError(401, "UNAUTHORIZED", "Authentication required")
    interval = 0.2 if get_settings().environment == "test" else RATE_INTERVAL

    async def generate() -> AsyncIterator[str]:
        redis = make_async_redis()
        pubsub = redis.pubsub()
        try:
            await pubsub.subscribe(events_channel())
            yield "retry: 3000\n\n"
            yield sse("hello", {"ok": True})
            next_rate = 0.0
            loop = asyncio.get_running_loop()
            while not await request.is_disconnected():
                now = loop.time()
                if now >= next_rate:
                    try:
                        yield sse("rate", await _rate_payload())
                    except RedisError:
                        yield sse("rate", {"series": [], "totals": {}})
                    next_rate = now + interval
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=min(interval, 1.0))
                if msg and msg.get("type") == "message":
                    try:
                        payload = json.loads(msg["data"])
                        yield sse(str(payload["event"]), payload.get("data", {}))
                    except (ValueError, KeyError, TypeError):
                        continue
        finally:
            await pubsub.unsubscribe()
            await pubsub.aclose()
            await redis.aclose()

    return StreamingResponse(generate(), media_type="text/event-stream", headers={"cache-control": "no-cache", "x-accel-buffering": "no"})
