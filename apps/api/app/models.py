import secrets
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import BigInteger, DateTime, Enum, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, REAL
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(12).replace('-', 'a').replace('_', 'b')}"


def utcnow() -> datetime:
    return datetime.now(UTC)


class Role(StrEnum):
    ADMIN = "ADMIN"
    ANALYST = "ANALYST"
    VIEWER = "VIEWER"


ROLE_RANK = {Role.VIEWER: 1, Role.ANALYST: 2, Role.ADMIN: 3}


class IncidentStatus(StrEnum):
    OPEN = "OPEN"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    RESOLVED = "RESOLVED"


class AnomalyKind(StrEnum):
    SPIKE = "SPIKE"
    NEW_SIGNATURE = "NEW_SIGNATURE"


class Severity(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("usr"))
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[Role] = mapped_column(Enum(Role, name="role"), default=Role.VIEWER)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApiKey(Base):
    """Ingestion credential. Only a SHA-256 hash of the key is stored; the plaintext is shown once."""

    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("key"))
    name: Mapped[str] = mapped_column(String(100))
    prefix: Mapped[str] = mapped_column(String(20))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Signature(Base):
    """A log template mined by Drain: one recurring message shape for one service at one level."""

    __tablename__ = "signatures"
    __table_args__ = (
        UniqueConstraint("service", "level", "template_hash", name="signatures_identity_key"),
        Index("signatures_last_seen_idx", "last_seen"),
        Index("signatures_merged_into_idx", "merged_into_id"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("sig"))
    service: Mapped[str] = mapped_column(String(100))
    level: Mapped[str] = mapped_column(String(10))
    kind: Mapped[str] = mapped_column(String(10))  # "http" (access logs) or "app"
    template: Mapped[str] = mapped_column(Text)
    template_hash: Mapped[str] = mapped_column(String(40))
    token_count: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[list[float]] = mapped_column(ARRAY(REAL))
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    total_count: Mapped[int] = mapped_column(BigInteger, default=0)
    merged_into_id: Mapped[str | None] = mapped_column(ForeignKey("signatures.id", ondelete="SET NULL"))
    merged_similarity: Mapped[float | None] = mapped_column(Float)
    merged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SignatureCount(Base):
    """Per-signature event count in one fixed-width time bucket."""

    __tablename__ = "signature_counts"
    __table_args__ = (Index("signature_counts_bucket_idx", "bucket"),)

    signature_id: Mapped[str] = mapped_column(ForeignKey("signatures.id", ondelete="CASCADE"), primary_key=True)
    bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    count: Mapped[int] = mapped_column(Integer)


class SignatureFacet(Base):
    """Counts of an attribute value (HTTP status, endpoint, host, version) per signature per bucket."""

    __tablename__ = "signature_facets"
    __table_args__ = (Index("signature_facets_bucket_idx", "bucket"),)

    signature_id: Mapped[str] = mapped_column(ForeignKey("signatures.id", ondelete="CASCADE"), primary_key=True)
    bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    facet: Mapped[str] = mapped_column(String(20), primary_key=True)
    value: Mapped[str] = mapped_column(String(200), primary_key=True)
    count: Mapped[int] = mapped_column(Integer)


class Sample(Base):
    """A few raw example lines per signature per bucket (capped), used as evidence."""

    __tablename__ = "samples"
    __table_args__ = (Index("samples_signature_bucket_idx", "signature_id", "bucket"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    signature_id: Mapped[str] = mapped_column(ForeignKey("signatures.id", ondelete="CASCADE"))
    bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    line: Mapped[str] = mapped_column(Text)


class ProcessedEntry(Base):
    """Stream entry ids whose effects are committed: makes at-least-once delivery effectively-once."""

    __tablename__ = "processed_entries"

    stream_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Incident(Base):
    """A group of co-occurring anomalies with a drafted root-cause summary."""

    __tablename__ = "incidents"
    __table_args__ = (Index("incidents_started_idx", "started_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("inc"))
    title: Mapped[str] = mapped_column(String(300))
    status: Mapped[IncidentStatus] = mapped_column(Enum(IncidentStatus, name="incident_status"), default=IncidentStatus.OPEN)
    severity: Mapped[Severity] = mapped_column(Enum(Severity, name="severity"), default=Severity.MEDIUM)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    services: Mapped[list[str]] = mapped_column(JSONB, default=list)
    peak_score: Mapped[float] = mapped_column(Float, default=0)
    summary: Mapped[str | None] = mapped_column(Text)
    summary_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    summary_source: Mapped[str | None] = mapped_column(String(20))
    summary_model: Mapped[str | None] = mapped_column(String(100))
    summary_error: Mapped[str | None] = mapped_column(String(300))
    summary_generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    summary_stale: Mapped[bool] = mapped_column(default=True)
    status_changed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    anomalies: Mapped[list["Anomaly"]] = relationship(back_populates="incident", order_by="Anomaly.start_bucket")


class Anomaly(Base):
    """One signature misbehaving: a spike episode (consecutive anomalous buckets) or a never-seen-before signature."""

    __tablename__ = "anomalies"
    __table_args__ = (
        Index("anomalies_signature_idx", "signature_id", "kind"),
        Index("anomalies_incident_idx", "incident_id"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("anm"))
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    signature_id: Mapped[str] = mapped_column(ForeignKey("signatures.id", ondelete="CASCADE"))
    kind: Mapped[AnomalyKind] = mapped_column(Enum(AnomalyKind, name="anomaly_kind"))
    start_bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    peak_bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    peak_count: Mapped[int] = mapped_column(Integer)
    total_count: Mapped[int] = mapped_column(Integer)
    expected: Mapped[float] = mapped_column(Float)
    score: Mapped[float] = mapped_column(Float)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    incident: Mapped[Incident] = relationship(back_populates="anomalies")
    signature: Mapped[Signature] = relationship()


class KeyValue(Base):
    """Small durable state: detector cursor, detector configuration overrides."""

    __tablename__ = "kv"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    updated_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
