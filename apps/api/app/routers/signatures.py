import math
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import bad_request, not_found
from app.deps import CurrentUser, DbSession
from app.models import Anomaly, Incident, IncidentStatus, Signature, SignatureCount
from app.pipeline.embedding import embed
from app.pipeline.masking import mask
from app.pipeline.parsers import LEVELS
from app.pipeline.vectorstore import VectorFilter, make_vector_store
from app.queries import pick_step, signature_series, time_axis
from app.schemas import (
    AnomalyBrief,
    FacetValue,
    Paged,
    SampleOut,
    SeriesPoint,
    SignatureDetail,
    SignatureListItem,
    SignatureOut,
    SimilarOut,
)

router = APIRouter(prefix="/signatures", tags=["signatures"])
Hours = Annotated[int, Query(ge=1, le=24 * 14)]
SPARK_POINTS = 24
# Below this cosine a "match" is hashing noise rather than shared vocabulary or concepts.
MIN_SEMANTIC_SIMILARITY = 0.1


def _decorate(db: Session, sigs: list[Signature], hours: int, now: datetime) -> list[SignatureListItem]:
    ids = [s.id for s in sigs]
    step = pick_step(hours, get_settings().bucket_seconds, SPARK_POINTS)
    axis = time_axis(now, hours, step)
    series = signature_series(db, ids, axis, step)
    aliases = dict(
        db.execute(
            select(Signature.merged_into_id, func.count()).where(Signature.merged_into_id.in_(ids)).group_by(Signature.merged_into_id)
        )
        .tuples()
        .all()
    )
    open_counts = dict(
        db.execute(
            select(Anomaly.signature_id, func.count())
            .join(Incident)
            .where(Anomaly.signature_id.in_(ids), Incident.status != IncidentStatus.RESOLVED)
            .group_by(Anomaly.signature_id)
        )
        .tuples()
        .all()
    )
    return [
        SignatureListItem.model_validate(
            {
                **SignatureOut.model_validate(s).model_dump(),
                "window_count": sum(series[s.id]),
                "series": series[s.id],
                "alias_count": aliases.get(s.id, 0),
                "open_anomalies": open_counts.get(s.id, 0),
            }
        )
        for s in sigs
    ]


@router.get("/facets")
def facets(_: CurrentUser, db: DbSession) -> dict[str, Any]:
    rows = db.execute(
        text("SELECT service, level, count(*) FROM signatures WHERE merged_into_id IS NULL GROUP BY service, level ORDER BY service")
    ).all()
    services = sorted({str(r[0]) for r in rows})
    levels: dict[str, int] = {}
    for _, level, n in rows:
        levels[str(level)] = levels.get(str(level), 0) + int(n)
    return {"services": services, "levels": [{"level": lv, "count": levels.get(lv, 0)} for lv in LEVELS]}


@router.get("")
def list_signatures(
    _: CurrentUser,
    db: DbSession,
    q: Annotated[str | None, Query(max_length=300)] = None,
    semantic: bool = False,
    service: Annotated[str | None, Query(max_length=100)] = None,
    level: Annotated[Literal["DEBUG", "INFO", "WARN", "ERROR", "FATAL"] | None, Query()] = None,
    kind: Annotated[Literal["http", "app"] | None, Query()] = None,
    sort: Literal["volume", "recent", "new", "total"] = "volume",
    hours: Hours = 24,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=100)] = 25,
) -> dict[str, Any]:
    """Signature explorer. `semantic=true` ranks by embedding similarity to `q` (vector search);
    otherwise `q` is a case-insensitive substring filter on the template."""
    now = datetime.now(UTC)
    if semantic:
        if not q or not q.strip():
            raise bad_request("Semantic search needs a query (q)")
        store = make_vector_store(db, get_settings().vector_backend)
        hits = store.nearest(db, embed(mask(q)), k=min(page * page_size, 100), where=VectorFilter(service=service, level=level, kind=kind))
        hits = [h for h in hits if h[1] >= MIN_SEMANTIC_SIMILARITY][(page - 1) * page_size : page * page_size]
        by_id = {s.id: s for s in db.scalars(select(Signature).where(Signature.id.in_([h[0] for h in hits])))}
        sigs = [by_id[h[0]] for h in hits if h[0] in by_id]
        items = _decorate(db, sigs, hours, now)
        sims = dict(hits)
        for item in items:
            item.similarity = round(sims[item.id], 4)
        total = len(items) + (page - 1) * page_size
        return {
            "data": items,
            **Paged(page=page, page_size=page_size, total=total, total_pages=max(1, page)).model_dump(),
            "vectorBackend": store.name,
        }

    since = now - timedelta(hours=hours)
    window = (
        select(SignatureCount.signature_id.label("signature_id"), func.sum(SignatureCount.count).label("n"))
        .where(SignatureCount.bucket >= since)
        .group_by(SignatureCount.signature_id)
        .subquery("w")
    )
    base = select(Signature).where(Signature.merged_into_id.is_(None))
    if q:
        base = base.where(Signature.template.ilike(f"%{q.replace('%', r'\%').replace('_', r'\_')}%"))
    if service:
        base = base.where(Signature.service == service)
    if level:
        base = base.where(Signature.level == level)
    if kind:
        base = base.where(Signature.kind == kind)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    query = base.outerjoin(window, window.c.signature_id == Signature.id)
    order = {
        "volume": [func.coalesce(window.c.n, 0).desc(), Signature.total_count.desc()],
        "recent": [Signature.last_seen.desc()],
        "new": [Signature.first_seen.desc()],
        "total": [Signature.total_count.desc()],
    }[sort]
    sigs = list(db.scalars(query.order_by(*order, Signature.id).offset((page - 1) * page_size).limit(page_size)))
    return {
        "data": _decorate(db, sigs, hours, now),
        **Paged(page=page, page_size=page_size, total=total, total_pages=max(1, math.ceil(total / page_size))).model_dump(),
    }


@router.get("/{signature_id}", response_model=SignatureDetail)
def signature_detail(signature_id: str, _: CurrentUser, db: DbSession, hours: Hours = 24) -> SignatureDetail:
    sig = db.get(Signature, signature_id)
    if sig is None:
        raise not_found("Signature")
    settings = get_settings()
    now = datetime.now(UTC)
    since = now - timedelta(hours=hours)
    step = pick_step(hours, settings.bucket_seconds, 180)
    axis = time_axis(now, hours, step)
    counts = signature_series(db, [sig.id], axis, step)[sig.id]
    facet_rows = db.execute(
        text(
            "SELECT facet, value, sum(count) AS n FROM signature_facets WHERE signature_id = :id AND bucket >= :since "
            "GROUP BY facet, value ORDER BY facet, n DESC"
        ),
        {"id": sig.id, "since": since},
    ).all()
    facets: dict[str, list[FacetValue]] = {}
    for facet, value, n in facet_rows:
        bucket = facets.setdefault(str(facet), [])
        if len(bucket) < 8:
            bucket.append(FacetValue(value=str(value), count=int(n)))
    samples = db.execute(text("SELECT ts, line FROM samples WHERE signature_id = :id ORDER BY ts DESC LIMIT 10"), {"id": sig.id}).all()
    store = make_vector_store(db, settings.vector_backend)
    neighbours = store.nearest(db, list(sig.embedding), k=6, where=VectorFilter(exclude_id=sig.id))
    near_sigs = {s.id: s for s in db.scalars(select(Signature).where(Signature.id.in_([n[0] for n in neighbours])))}
    similar = [
        SimilarOut(
            id=n[0],
            template=near_sigs[n[0]].template,
            service=near_sigs[n[0]].service,
            level=near_sigs[n[0]].level,
            similarity=round(n[1], 4),
        )
        for n in neighbours
        if n[0] in near_sigs
    ][:5]
    aliases = db.scalars(select(Signature).where(Signature.merged_into_id == sig.id).order_by(Signature.merged_at.desc())).all()
    anomalies = db.scalars(select(Anomaly).where(Anomaly.signature_id == sig.id).order_by(Anomaly.start_bucket.desc()).limit(10)).all()
    return SignatureDetail(
        signature=SignatureOut.model_validate(sig),
        window_count=sum(counts),
        step_seconds=step,
        series=[SeriesPoint(t=t, count=c) for t, c in zip(axis, counts, strict=True)],
        facets=facets,
        samples=[SampleOut(ts=r[0], line=r[1]) for r in samples],
        similar=similar,
        aliases=[SignatureOut.model_validate(a) for a in aliases],
        anomalies=[AnomalyBrief.model_validate(a) for a in anomalies],
        vector_backend=store.name,
    )
