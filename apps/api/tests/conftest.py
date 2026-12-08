"""Test setup: a dedicated PostgreSQL database and a Redis key namespace (`lad:test:*`) that is the only
thing the suite ever deletes. Runs against real PostgreSQL (with pgvector when available) and real Redis."""

import os

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/logs_test")
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/5")

# Must be set before any app module reads settings.
os.environ.update(
    ENVIRONMENT="test",
    DATABASE_URL=TEST_DATABASE_URL,
    REDIS_URL=TEST_REDIS_URL,
    REDIS_PREFIX="lad:test",
    JWT_SECRET="test-secret-test-secret-test-secret-123",
    RATE_LIMIT_PER_MINUTE="100000",
    AUTH_RATE_LIMIT_PER_MINUTE="100000",
    INGEST_RATE_LIMIT_PER_MINUTE="100000",
    SUMMARY_RATE_LIMIT_PER_MINUTE="100000",
    PIPELINE_IN_PROCESS="false",
    CLAIM_IDLE_MS="0",
    DETECTOR_GRACE_SECONDS="0",
    LLM_API_KEY="",
)
os.environ.pop("LLM_API_KEY", None)

from collections.abc import Iterator  # noqa: E402

import psycopg  # noqa: E402
import pytest  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from alembic import command  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import get_engine, sqlalchemy_url  # noqa: E402
from app.core.redis import get_redis  # noqa: E402
from app.main import create_app  # noqa: E402

HERE = os.path.dirname(__file__)
TABLES = "anomalies, incidents, samples, signature_facets, signature_counts, signatures, processed_entries, kv, api_keys, users"


def clear_redis() -> None:
    r = get_redis()
    keys = list(r.scan_iter(match="lad:test:*", count=1000))
    if keys:
        r.delete(*keys)


@pytest.fixture(scope="session", autouse=True)
def database() -> None:
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    cfg = Config(os.path.join(HERE, "..", "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(HERE, "..", "alembic"))
    cfg.set_main_option("sqlalchemy.url", sqlalchemy_url(TEST_DATABASE_URL))
    command.upgrade(cfg, "head")


@pytest.fixture(autouse=True)
def clean_state() -> Iterator[None]:
    with get_engine().begin() as c:
        c.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    clear_redis()
    get_settings.cache_clear()
    yield


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as c:
        yield c


def register(client: TestClient, email: str, password: str = "Passw0rd!") -> dict[str, str]:
    res = client.post("/api/auth/register", json={"email": email, "name": email.split("@")[0], "password": password})
    assert res.status_code == 201, res.text
    body = res.json()
    return {"token": body["token"], "id": body["user"]["id"], "role": body["user"]["role"]}


def auth(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}


def promote(client: TestClient, admin_token: str, user_id: str, role: str) -> None:
    res = client.patch(f"/api/users/{user_id}/role", json={"role": role}, headers=auth(admin_token))
    assert res.status_code == 200, res.text


def pgvector_available() -> bool:
    with psycopg.connect(TEST_DATABASE_URL) as conn:
        return conn.execute("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')").fetchone() == (True,)
