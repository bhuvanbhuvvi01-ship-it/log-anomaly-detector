"""Embedding-based signature merging (both vector backends), the registry's DB sync, and the full
seed scenario end to end (generator → parsers → Drain → aggregates → detector → summaries)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text

from app import seed
from app.core.db import get_sessionmaker
from app.detection.merger import merge_pass
from app.models import Anomaly, AnomalyKind, Incident, IncidentStatus, Signature
from app.pipeline.parsers import parse_lines
from app.pipeline.processor import BatchProcessor
from app.pipeline.registry import SignatureRegistry
from app.pipeline.vectorstore import PgVectorStore, PythonVectorStore, VectorStore, make_vector_store
from tests.conftest import pgvector_available

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def ingest(lines: list[str], service: str = "orders", registry: SignatureRegistry | None = None) -> SignatureRegistry:
    registry = registry or SignatureRegistry()
    BatchProcessor(get_sessionmaker(), registry, 60).process_records(parse_lines(lines, "plain", service, NOW).records)
    return registry


def stores() -> list[VectorStore]:
    return [PythonVectorStore(), *([PgVectorStore()] if pgvector_available() else [])]


@pytest.mark.parametrize("store", stores(), ids=lambda s: s.name)
def test_near_duplicates_merge_and_move_history(store: VectorStore) -> None:
    ingest(
        [
            "2026-12-06 10:00:00 ERROR Could not acquire connection from pool HikariPool-1 after 30000ms",
            "2026-12-06 10:00:30 ERROR Could not acquire connection from pool HikariPool-1 after 30000ms",
            "2026-12-06 11:00:00 ERROR Could not acquire a database connection from pool HikariPool-1 after 30000ms",
            "2026-12-06 11:01:00 ERROR Could not acquire a database connection from pool HikariPool-1 after 30000ms",
            "2026-12-06 11:01:00 ERROR GET failed with NullPointerException in pool handler",
            "2026-12-06 11:02:00 INFO Could not acquire connection from pool HikariPool-1 after 30000ms",  # other level
        ]
    )
    with get_sessionmaker()() as db:
        assert db.scalar(select(func.count()).select_from(Signature)) == 4
        decisions = merge_pass(db, store, threshold=0.8)
        assert len(decisions) == 1
        d = decisions[0]
        older = db.get(Signature, d.target_id)
        younger = db.get(Signature, d.source_id)
        assert older is not None and younger is not None
        assert older.template == "Could not acquire connection from pool HikariPool-<NUM> after <NUM>ms"
        assert younger.merged_into_id == older.id and younger.total_count == 0 and d.similarity >= 0.8
        assert older.total_count == 4
        assert db.scalar(text("SELECT sum(count) FROM signature_counts WHERE signature_id = :id"), {"id": older.id}) == 4
        assert db.scalar(text("SELECT count(*) FROM signature_counts WHERE signature_id = :id"), {"id": younger.id}) == 0
        assert merge_pass(db, store, threshold=0.8) == []  # watermark: nothing new to check


def test_merge_drops_false_new_signature_anomalies_and_workers_follow_aliases() -> None:
    reg = ingest(["2026-12-06 10:00:00 ERROR Could not acquire connection from pool HikariPool-1 after 30000ms"])
    ingest(["2026-12-06 11:00:00 ERROR Could not acquire a database connection from pool HikariPool-1 after 30000ms"], registry=reg)
    with get_sessionmaker()() as db:
        young = db.scalar(select(Signature).order_by(Signature.first_seen.desc()).limit(1))
        assert young is not None
        incident = Incident(title="x", started_at=NOW, last_activity_at=NOW, services=["orders"])
        db.add(incident)
        db.flush()
        db.add(
            Anomaly(
                incident_id=incident.id,
                signature_id=young.id,
                kind=AnomalyKind.NEW_SIGNATURE,
                start_bucket=NOW,
                end_bucket=NOW,
                peak_bucket=NOW,
                peak_count=1,
                total_count=1,
                expected=0,
                score=1,
            )
        )
        db.commit()
        assert len(merge_pass(db, PythonVectorStore(), threshold=0.8)) == 1
        assert db.scalar(select(func.count()).select_from(Anomaly)) == 0
        assert db.scalar(select(func.count()).select_from(Incident)) == 0  # emptied incident removed
    # A worker with a stale tree still writes to the alias's id; counts must land on the canonical one.
    ingest(["2026-12-06 11:05:00 ERROR Could not acquire a database connection from pool HikariPool-1 after 30000ms"], registry=reg)
    with get_sessionmaker()() as db:
        rows = db.execute(
            text("SELECT s.template, sum(c.count) FROM signature_counts c JOIN signatures s ON s.id = c.signature_id GROUP BY 1")
        ).all()
        assert rows == [("Could not acquire connection from pool HikariPool-<NUM> after <NUM>ms", 3)]


def test_registry_generalisation_is_persisted_and_shared() -> None:
    a = ingest(["2026-12-06 10:00:00 WARN Job run alpha finished"])
    a = ingest(["2026-12-06 10:00:01 WARN Job run beta finished"], registry=a)
    with get_sessionmaker()() as db:
        assert db.scalars(select(Signature.template)).all() == ["Job run <*> finished"]
    b = ingest(["2026-12-06 10:00:02 WARN Job run gamma finished"])  # fresh worker loads the tree from the DB
    with get_sessionmaker()() as db:
        assert db.scalars(select(Signature.total_count)).all() == [3]
    assert b is not a


def test_auto_backend_prefers_pgvector() -> None:
    with get_sessionmaker()() as db:
        assert make_vector_store(db, "python").name == "python"
        assert make_vector_store(db, "auto").name == ("pgvector" if pgvector_available() else "python")


def test_seed_detects_the_injected_incidents(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("SEED_PASSWORD", "Seed12345!")
    monkeypatch.setattr("sys.argv", ["seed", "--hours", "18", "--scale", "0.6"])
    seed.main()
    out = capsys.readouterr().out
    assert "Ingestion API key (shown once): lad_" in out
    with get_sessionmaker()() as db:
        incidents = db.scalars(select(Incident).order_by(Incident.started_at)).all()
        titles = [i.title for i in incidents]
        assert titles == [
            "Downstream latency / timeouts in inventory-service",
            "Database connection-pool exhaustion in orders-service",
            "Code regression (null dereference) in checkout-service",
        ], titles
        assert [i.status for i in incidents] == [IncidentStatus.RESOLVED, IncidentStatus.RESOLVED, IncidentStatus.OPEN]
        assert all(i.summary and not i.summary_stale for i in incidents)
        assert "checkout-service v2.14.0" in (incidents[2].summary or "")
        merged = db.scalar(select(Signature).where(Signature.merged_into_id.is_not(None)))
        assert merged is not None and "database connection" in merged.template
        assert incidents[1].last_activity_at - incidents[1].started_at >= timedelta(minutes=10)

    # Idempotent: a second run without --force changes nothing.
    seed.main()
    assert "skipping seed" in capsys.readouterr().out
