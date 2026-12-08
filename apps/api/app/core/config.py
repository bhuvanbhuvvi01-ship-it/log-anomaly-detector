from functools import lru_cache
from typing import Literal

from pydantic import Field, PostgresDsn, RedisDsn
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, loaded from environment variables (and a .env file if present)."""

    model_config = SettingsConfigDict(env_file=("../../.env", ".env"), extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    database_url: PostgresDsn
    redis_url: RedisDsn
    jwt_secret: str = Field(min_length=32)
    cors_origins: str = "http://localhost:3600"

    # Every Redis key, stream and pub/sub channel lives under this prefix.
    redis_prefix: str = Field(default="lad", pattern=r"^[a-z0-9:_-]{1,40}$")

    # ---- ingestion ----
    ingest_max_lines: int = Field(default=5_000, ge=1, le=100_000)
    ingest_max_bytes: int = Field(default=2 * 1024 * 1024, ge=1024)
    # Backpressure: reject new batches with 503 + Retry-After once this many stream entries are unprocessed.
    ingest_max_backlog: int = Field(default=20_000, ge=10)
    # Safety cap on the stream length (approximate MAXLEN trimming); backpressure keeps it from being reached.
    stream_maxlen: int = Field(default=200_000, ge=1_000)

    # ---- stream consumers ----
    consumer_group: str = "processors"
    consumer_batch: int = Field(default=200, ge=1, le=10_000)
    consumer_block_ms: int = Field(default=2_000, ge=10)
    claim_idle_ms: int = Field(default=30_000, ge=0)
    max_deliveries: int = Field(default=5, ge=1)
    registry_sync_seconds: float = Field(default=15.0, gt=0)

    # ---- pipeline / detection ----
    pipeline_in_process: bool = False
    bucket_seconds: int = Field(default=60, ge=10, le=3600)
    detector_interval_seconds: float = Field(default=10.0, gt=0)
    # A bucket is evaluated only once it closed this many seconds ago (allows for late lines).
    detector_grace_seconds: int = Field(default=15, ge=0)
    retention_days: int = Field(default=14, ge=1)
    vector_backend: Literal["auto", "pgvector", "python"] = "auto"

    # ---- drain ----
    drain_depth: int = Field(default=4, ge=3, le=10)
    drain_similarity: float = Field(default=0.5, gt=0, le=1)
    drain_max_children: int = Field(default=100, ge=2)

    # ---- optional OpenAI-compatible LLM summarizer ----
    llm_api_key: str | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = Field(default=20.0, gt=0)

    # ---- rate limits (requests per minute) ----
    rate_limit_per_minute: int = Field(default=300, ge=1)
    auth_rate_limit_per_minute: int = Field(default=10, ge=1)
    ingest_rate_limit_per_minute: int = Field(default=600, ge=1)
    summary_rate_limit_per_minute: int = Field(default=10, ge=1)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg,unused-ignore]
