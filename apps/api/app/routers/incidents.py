import math
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.errors import not_found
from app.core.ratelimit import rate_limit
from app.core.redis import get_redis
from app.deps import Analyst, CurrentUser, DbSession
from app.detection.context import build_context
from app.detection.engine import summarize_incident
from app.detection.summarizer import make_summarizer
from app.models import Anomaly, AnomalyKind, Incident, IncidentStatus, Severity, Signature, utcnow
from app.pipeline import metrics
from app.schemas import AnomalyOut, ChartSeries, EvidenceSamples, IncidentDetail, IncidentListItem, IncidentPatch, Paged

router = APIRouter(prefix="/incidents", tags=["incidents"])


def list_item(incident: Incident, anomaly_count: int, has_new: bool) -> IncidentListItem:
    return IncidentListItem(
        id=incident.id,
        title=incident.title,
        status=incident.status,
        severity=incident.severity,
        started_at=incident.started_at,
        last_activity_at=incident.last_activity_at,
        resolved_at=incident.resolved_at,
        services=list(incident.services),
        peak_score=incident.peak_score,
        anomaly_count=anomaly_count,
        has_new_signature=has_new,
        summary_source=incident.summary_source,
    )


def anomaly_stats(db: DbSession, ids: list[str]) -> dict[str, tuple[int, bool]]:
    rows = db.execute(
        select(Anomaly.incident_id, func.count(), func.bool_or(Anomaly.kind == AnomalyKind.NEW_SIGNATURE))
        .where(Anomaly.incident_id.in_(ids))
        .group_by(Anomaly.incident_id)
    ).all()
    return {str(r[0]): (int(r[1]), bool(r[2])) for r in rows}


@router.get("")
def list_incidents(
    _: CurrentUser,
    db: DbSession,
    status: IncidentStatus | None = None,
    severity: Severity | None = None,
    service: Annotated[str | None, Query(max_length=100)] = None,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=100)] = 20,
) -> dict[str, Any]:
    q = select(Incident)
    if status:
        q = q.where(Incident.status == status)
    if severity:
        q = q.where(Incident.severity == severity)
    if service:
        q = q.where(Incident.services.contains([service]))
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    incidents = db.scalars(q.order_by(Incident.started_at.desc(), Incident.id).offset((page - 1) * page_size).limit(page_size)).all()
    stats = anomaly_stats(db, [i.id for i in incidents])
    return {
        "data": [list_item(i, *stats.get(i.id, (0, False))) for i in incidents],
        **Paged(page=page, page_size=page_size, total=total, total_pages=max(1, math.ceil(total / page_size))).model_dump(),
    }


def detail(db: DbSession, incident: Incident) -> IncidentDetail:
    settings = get_settings()
    ctx = build_context(db, incident, settings.bucket_seconds)
    anomalies = db.scalars(select(Anomaly).where(Anomaly.incident_id == incident.id).order_by(Anomaly.start_bucket)).all()
    sigs = {s.id: s for s in db.scalars(select(Signature).where(Signature.id.in_([a.signature_id for a in anomalies])))}
    stats = anomaly_stats(db, [incident.id]).get(incident.id, (0, False))
    series = [
        ChartSeries(
            signature_id=f.id,
            template=f.template,
            service=f.service,
            level=f.level,
            role="anomalous",
            counts=f.series,
            expected=f.expected if not f.is_new else None,
            correlation=f.correlation,
        )
        for f in ctx.anomalous
    ] + [
        ChartSeries(
            signature_id=f.id,
            template=f.template,
            service=f.service,
            level=f.level,
            role="correlated",
            counts=f.series,
            expected=None,
            correlation=f.correlation,
        )
        for f in ctx.correlated
    ]
    return IncidentDetail(
        incident=list_item(incident, *stats),
        summary=incident.summary,
        summary_data=incident.summary_data,
        summary_model=incident.summary_model,
        summary_error=incident.summary_error,
        summary_generated_at=incident.summary_generated_at,
        anomalies=[
            AnomalyOut(
                id=a.id,
                kind=a.kind,
                signature_id=a.signature_id,
                template=sigs[a.signature_id].template,
                service=sigs[a.signature_id].service,
                level=sigs[a.signature_id].level,
                start_bucket=a.start_bucket,
                end_bucket=a.end_bucket,
                peak_bucket=a.peak_bucket,
                peak_count=a.peak_count,
                total_count=a.total_count,
                expected=a.expected,
                score=a.score,
                first_seen=sigs[a.signature_id].first_seen,
                details=a.details,
            )
            for a in anomalies
            if a.signature_id in sigs
        ],
        chart={
            "buckets": [b.isoformat() for b in ctx.buckets],
            "bucketSeconds": ctx.bucket_seconds,
            "start": ctx.started_at.isoformat(),
            "end": ctx.ended_at.isoformat(),
            "series": [s.model_dump(by_alias=True) for s in series],
            "deploys": [{"service": d.service, "at": d.at.isoformat(), "version": d.version} for d in ctx.deploys],
        },
        samples=[
            EvidenceSamples(signature_id=f.id, template=f.template, service=f.service, lines=f.samples) for f in ctx.anomalous if f.samples
        ],
    )


def _get(db: DbSession, incident_id: str) -> Incident:
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise not_found("Incident")
    return incident


@router.get("/{incident_id}", response_model=IncidentDetail)
def get_incident(incident_id: str, _: CurrentUser, db: DbSession) -> IncidentDetail:
    return detail(db, _get(db, incident_id))


@router.patch("/{incident_id}", response_model=IncidentDetail)
def update_incident(incident_id: str, body: IncidentPatch, user: Analyst, db: DbSession) -> IncidentDetail:
    incident = _get(db, incident_id)
    if incident.status != body.status:
        incident.status = body.status
        incident.resolved_at = utcnow() if body.status == IncidentStatus.RESOLVED else None
        incident.status_changed_by = user.id
        db.commit()
        metrics.publish(get_redis(), "incident.updated", {"id": incident.id})
    return detail(db, incident)


summary_limit = Depends(rate_limit("summary", lambda: get_settings().summary_rate_limit_per_minute))


@router.post("/{incident_id}/summary", response_model=IncidentDetail, dependencies=[summary_limit])
def regenerate_summary(incident_id: str, _: Analyst, db: DbSession) -> IncidentDetail:
    """Re-drafts the root-cause summary now (LLM when LLM_API_KEY is configured, otherwise local)."""
    settings = get_settings()
    incident = _get(db, incident_id)
    summarizer = make_summarizer(settings.llm_api_key, settings.llm_base_url, settings.llm_model, settings.llm_timeout_seconds)
    summarize_incident(db, incident, summarizer, settings.bucket_seconds, datetime.now(UTC))
    metrics.publish(get_redis(), "incident.updated", {"id": incident.id})
    return detail(db, incident)
