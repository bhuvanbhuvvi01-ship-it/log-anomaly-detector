import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator
from pydantic.alias_generators import to_camel

from app.models import AnomalyKind, IncidentStatus, Role, Severity
from app.pipeline.parsers import LogFormat


class ApiModel(BaseModel):
    """Response models: snake_case in Python, camelCase on the wire."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True, alias_generator=to_camel, serialize_by_alias=True)


class StrictIn(BaseModel):
    """Request models: unknown fields are rejected, camelCase accepted."""

    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)


# ---------------------------------------------------------------- auth & users


class RegisterIn(StrictIn):
    email: EmailStr
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("password")
    @classmethod
    def strong_enough(cls, v: str) -> str:
        if not any(c.isalpha() for c in v) or not any(c.isdigit() for c in v):
            raise ValueError("Password must contain a letter and a number")
        return v

    @field_validator("email")
    @classmethod
    def lower(cls, v: str) -> str:
        return v.lower()

    @field_validator("name")
    @classmethod
    def strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name is required")
        return v


class LoginIn(StrictIn):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UserOut(ApiModel):
    id: str
    email: str
    name: str
    role: Role
    created_at: datetime


class SessionOut(ApiModel):
    token: str
    user: UserOut


class RoleIn(StrictIn):
    role: Role


# ---------------------------------------------------------------- API keys


class ApiKeyIn(StrictIn):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name is required")
        return v


class ApiKeyOut(ApiModel):
    id: str
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class ApiKeyCreated(ApiModel):
    api_key: ApiKeyOut
    key: str = Field(description="The plaintext key. Shown once; store it now.")


# ---------------------------------------------------------------- ingestion

SERVICE_RE = re.compile(r"^[A-Za-z0-9][\w.\-/]{0,99}$")


class IngestJson(StrictIn):
    """JSON body for /api/ingest. Either `lines` (raw log lines) or `events` (structured objects)."""

    lines: list[str] | None = Field(default=None, max_length=100_000)
    events: list[dict[str, Any]] | None = Field(default=None, max_length=100_000)
    format: LogFormat | None = None
    service: str | None = Field(default=None, max_length=100)

    @field_validator("service")
    @classmethod
    def service_name(cls, v: str | None) -> str | None:
        if v is not None and not SERVICE_RE.match(v):
            raise ValueError("Service must start with a letter or digit and contain only letters, digits, '.', '-', '_' or '/'")
        return v

    @model_validator(mode="after")
    def one_of(self) -> "IngestJson":
        if (self.lines is None) == (self.events is None):
            raise ValueError("Provide exactly one of 'lines' or 'events'")
        if not (self.lines or self.events):
            raise ValueError("The batch is empty")
        return self


class IngestOut(ApiModel):
    accepted: int
    entry_id: str
    backlog: int


# ---------------------------------------------------------------- signatures


class SignatureOut(ApiModel):
    id: str
    service: str
    level: str
    kind: str
    template: str
    token_count: int
    first_seen: datetime
    last_seen: datetime
    total_count: int
    merged_into_id: str | None
    merged_similarity: float | None


class SignatureListItem(SignatureOut):
    window_count: int = 0
    series: list[int] = Field(default_factory=list)
    similarity: float | None = None
    alias_count: int = 0
    open_anomalies: int = 0


class FacetValue(ApiModel):
    value: str
    count: int


class SampleOut(ApiModel):
    ts: datetime
    line: str


class SimilarOut(ApiModel):
    id: str
    template: str
    service: str
    level: str
    similarity: float


class AnomalyBrief(ApiModel):
    id: str
    incident_id: str
    kind: AnomalyKind
    start_bucket: datetime
    end_bucket: datetime
    peak_count: int
    expected: float
    score: float


class SeriesPoint(ApiModel):
    t: datetime
    count: int


class SignatureDetail(ApiModel):
    signature: SignatureOut
    window_count: int
    step_seconds: int
    series: list[SeriesPoint]
    facets: dict[str, list[FacetValue]]
    samples: list[SampleOut]
    similar: list[SimilarOut]
    aliases: list[SignatureOut]
    anomalies: list[AnomalyBrief]
    vector_backend: str


# ---------------------------------------------------------------- incidents


class IncidentListItem(ApiModel):
    id: str
    title: str
    status: IncidentStatus
    severity: Severity
    started_at: datetime
    last_activity_at: datetime
    resolved_at: datetime | None
    services: list[str]
    peak_score: float
    anomaly_count: int
    has_new_signature: bool
    summary_source: str | None


class AnomalyOut(ApiModel):
    id: str
    kind: AnomalyKind
    signature_id: str
    template: str
    service: str
    level: str
    start_bucket: datetime
    end_bucket: datetime
    peak_bucket: datetime
    peak_count: int
    total_count: int
    expected: float
    score: float
    first_seen: datetime
    details: dict[str, Any]


class ChartSeries(ApiModel):
    signature_id: str
    template: str
    service: str
    level: str
    role: Literal["anomalous", "correlated"]
    counts: list[int]
    expected: float | None
    correlation: float | None


class EvidenceSamples(ApiModel):
    signature_id: str
    template: str
    service: str
    lines: list[str]


class IncidentDetail(ApiModel):
    incident: IncidentListItem
    summary: str | None
    summary_data: dict[str, Any] | None
    summary_model: str | None
    summary_error: str | None
    summary_generated_at: datetime | None
    anomalies: list[AnomalyOut]
    chart: dict[str, Any]
    samples: list[EvidenceSamples]


class IncidentPatch(StrictIn):
    status: IncidentStatus


# ---------------------------------------------------------------- shared


class Paged(ApiModel):
    page: int
    page_size: int
    total: int
    total_pages: int
