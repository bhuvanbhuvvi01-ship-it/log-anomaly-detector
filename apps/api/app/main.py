import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import get_settings
from app.core.db import get_engine, get_sessionmaker
from app.core.errors import AppError
from app.core.logging import configure_logging
from app.core.ratelimit import rate_limit
from app.core.redis import get_redis
from app.routers import api_keys, auth, incidents, ingest, live, overview, signatures, users

logger = logging.getLogger("lad")


def _error(status: int, code: str, message: str, details: Any = None, headers: dict[str, str] | None = None) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": code, "message": message}}
    if details is not None:
        body["error"]["details"] = details
    return JSONResponse(status_code=status, content=body, headers=headers)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    runner = None
    if settings.pipeline_in_process:
        from app.runner import PipelineRunner

        runner = PipelineRunner(settings, get_sessionmaker(), get_redis())
        runner.start()
    try:
        yield
    finally:
        if runner is not None:
            runner.stop()


def create_app() -> FastAPI:
    settings = get_settings()
    if settings.environment != "test":
        configure_logging(settings.log_level)
    app = FastAPI(
        title="Log Anomaly Detector API",
        version="1.0.0",
        description="Semantic log anomaly detection: ingestion over Redis Streams, Drain template mining, "
        "embedding-based signature merging, robust spike detection and drafted root-cause summaries.",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["authorization", "content-type", "x-api-key"],
    )

    @app.exception_handler(AppError)
    async def app_error(_: Request, exc: AppError) -> JSONResponse:
        headers = (
            {"retry-after": str(exc.details["retryAfter"])}
            if exc.status_code in (429, 503) and isinstance(exc.details, dict) and "retryAfter" in exc.details
            else None
        )
        return _error(exc.status_code, exc.code, exc.message, exc.details, headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {
                "path": ".".join(str(p) for p in e["loc"] if p not in ("body", "query", "path")),
                "message": e["msg"].removeprefix("Value error, "),
            }
            for e in exc.errors()
        ]
        return _error(400, "VALIDATION_ERROR", "Request validation failed", details)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        return _error(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error", exc_info=exc)
        return _error(500, "INTERNAL_ERROR", "Internal server error")

    @app.get("/health", tags=["health"])
    def health() -> JSONResponse:
        """Liveness + dependency check. Deliberately reveals nothing beyond ok / unavailable."""
        try:
            with get_engine().connect() as c:
                c.execute(text("select 1"))
            get_redis().ping()
        except (SQLAlchemyError, RedisError, OSError):
            return JSONResponse(status_code=503, content={"status": "unavailable"})
        return JSONResponse(content={"status": "ok"})

    limited = [Depends(rate_limit("api", lambda: get_settings().rate_limit_per_minute))]
    for r in (auth.router, users.router, api_keys.router, signatures.router, incidents.router, overview.router, live.router):
        app.include_router(r, prefix="/api", dependencies=limited)
    # Ingestion has its own per-key limit (applied inside the route).
    app.include_router(ingest.router, prefix="/api")
    return app


app = create_app()
