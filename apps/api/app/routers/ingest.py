import json
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import ValidationError
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.core.errors import AppError, bad_request, unavailable
from app.core.ratelimit import hit
from app.core.redis import dead_letter_key, get_redis, stream_key
from app.deps import IngestPrincipal, ingest_principal
from app.pipeline import metrics
from app.pipeline.parsers import FORMATS
from app.pipeline.streams import LogStream
from app.schemas import SERVICE_RE, IngestJson, IngestOut

router = APIRouter(tags=["ingestion"])

_backlog_cache: tuple[float, int] = (0.0, 0)


def get_stream() -> LogStream:
    s = get_settings()
    return LogStream(get_redis(), stream_key(), s.consumer_group, dead_letter_key(), s.stream_maxlen)


def current_backlog(stream: LogStream) -> int:
    """Consumer-group backlog, cached for one second so a hot ingestion path costs one XINFO per second."""
    global _backlog_cache
    now = time.monotonic()
    if now - _backlog_cache[0] > 1.0:
        _backlog_cache = (now, stream.backlog())
    return _backlog_cache[1]


async def _read_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise AppError(413, "PAYLOAD_TOO_LARGE", f"Batch exceeds {limit} bytes")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise AppError(413, "PAYLOAD_TOO_LARGE", f"Batch exceeds {limit} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/ingest", status_code=202, response_model=IngestOut)
async def ingest(
    request: Request,
    principal: Annotated[IngestPrincipal, Depends(ingest_principal)],
    format: Annotated[str | None, Query(description="auto | json | nginx | apache | syslog | plain")] = None,
    service: Annotated[str | None, Query(max_length=100, description="Default service for lines that don't name one")] = None,
) -> IngestOut:
    """Accepts a batch of log lines and appends it to the Redis stream for asynchronous processing.

    Bodies: `text/plain` or `application/x-ndjson` (one line per log line), or JSON
    `{"lines": [...]} | {"events": [{...}]}` with optional `format` / `service`.
    Returns 202 with the stream entry id; 503 + Retry-After when the pipeline is backlogged.
    """
    settings = get_settings()
    hit("ingest", principal.id, settings.ingest_rate_limit_per_minute)
    body = await _read_body(request, settings.ingest_max_bytes)
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()

    fmt: str = format or "auto"
    svc = service
    if ctype == "application/json":
        try:
            payload = IngestJson.model_validate_json(body)
        except ValidationError as exc:
            details = [
                {"path": ".".join(str(p) for p in e["loc"]), "message": e["msg"].removeprefix("Value error, ")} for e in exc.errors()
            ]
            raise AppError(400, "VALIDATION_ERROR", "Request validation failed", details) from exc
        if payload.events is not None:
            lines = [json.dumps(e, separators=(",", ":"), default=str) for e in payload.events]
            fmt = payload.format or format or "json"
        else:
            lines = list(payload.lines or [])
            fmt = payload.format or fmt
        svc = payload.service or svc
    elif ctype in ("", "text/plain", "application/x-ndjson", "application/jsonl", "application/octet-stream"):
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise bad_request("Body must be UTF-8 text") from exc
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if ctype in ("application/x-ndjson", "application/jsonl") and format is None:
            fmt = "json"
    else:
        raise AppError(415, "UNSUPPORTED_MEDIA_TYPE", "Use text/plain, application/x-ndjson or application/json")

    if fmt not in FORMATS:
        raise AppError(
            400, "VALIDATION_ERROR", "Request validation failed", [{"path": "format", "message": f"Must be one of {', '.join(FORMATS)}"}]
        )
    if svc is not None and not SERVICE_RE.match(svc):
        raise AppError(400, "VALIDATION_ERROR", "Request validation failed", [{"path": "service", "message": "Invalid service name"}])
    lines = [ln for ln in lines if ln.strip()]
    if not lines:
        raise AppError(400, "VALIDATION_ERROR", "Request validation failed", [{"path": "lines", "message": "The batch is empty"}])
    if len(lines) > settings.ingest_max_lines:
        raise AppError(413, "PAYLOAD_TOO_LARGE", f"Batch has {len(lines)} lines; the limit is {settings.ingest_max_lines}")

    stream = get_stream()
    try:
        backlog = current_backlog(stream)
        if backlog >= settings.ingest_max_backlog:
            raise unavailable("BACKPRESSURE", "The processing pipeline is behind; retry shortly", 5)
        entry_id = stream.publish(
            {
                "v": 1,
                "format": fmt,
                "service": svc or "unknown",
                "received_at": f"{time.time():.3f}",
                "source": principal.id,
                "encoding": "json",
                "lines": json.dumps(lines, ensure_ascii=False),
                "n": len(lines),
            }
        )
    except RedisError as exc:
        raise unavailable("STREAM_UNAVAILABLE", "The ingestion stream is unavailable; retry shortly", 5) from exc
    metrics.record(get_redis(), "in", len(lines))
    return IngestOut(accepted=len(lines), entry_id=entry_id, backlog=backlog + 1)
