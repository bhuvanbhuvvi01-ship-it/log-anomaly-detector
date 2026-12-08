from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query
from redis.exceptions import RedisError
from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.core.errors import bad_request
from app.core.redis import get_redis
from app.deps import Admin, CurrentUser, DbSession
from app.detection.config import DetectorConfig, DetectorConfigPatch, load_config, update_config
from app.detection.detector import CURSOR_KEY
from app.models import Incident, IncidentStatus, KeyValue, Signature, SignatureCount
from app.pipeline import metrics
from app.pipeline.vectorstore import make_vector_store
from app.queries import pick_step, signature_series, time_axis, volume_series
from app.routers.incidents import anomaly_stats, list_item
from app.routers.ingest import get_stream
from app.schemas import SignatureListItem, SignatureOut

router = APIRouter(tags=["overview"])


def pipeline_status(db: DbSession) -> dict[str, Any]:
    settings = get_settings()
    try:
        stream = get_stream().info()
        throughput = metrics.totals(get_redis())
        redis_ok = True
    except RedisError:
        stream, throughput, redis_ok = {}, {}, False
    cursor = db.get(KeyValue, CURSOR_KEY)
    return {
        "redis": redis_ok,
        "stream": stream,
        "totals": throughput,
        "detector": {
            "lastBucket": cursor.value.get("bucket") if cursor else None,
            "evaluatedAt": cursor.value.get("evaluatedAt") if cursor else None,
            "bucketSeconds": settings.bucket_seconds,
        },
        "vectorBackend": make_vector_store(db, settings.vector_backend).name,
        "summarizer": {"mode": "llm" if settings.llm_enabled else "local", "model": settings.llm_model if settings.llm_enabled else None},
        "inProcess": settings.pipeline_in_process,
    }


@router.get("/overview")
def overview(_: CurrentUser, db: DbSession, hours: Annotated[int, Query(ge=1, le=24 * 14)] = 24) -> dict[str, Any]:
    settings = get_settings()
    now = datetime.now(UTC)
    since = now - timedelta(hours=hours)
    step = pick_step(hours, settings.bucket_seconds, 144)
    axis = time_axis(now, hours, step)
    volume = volume_series(db, axis, step)

    events = db.scalar(select(func.coalesce(func.sum(SignatureCount.count), 0)).where(SignatureCount.bucket >= since)) or 0
    canonical = Signature.merged_into_id.is_(None)
    totals = {
        "signatures": db.scalar(select(func.count()).where(canonical)) or 0,
        "newSignatures": db.scalar(select(func.count()).where(canonical, Signature.first_seen >= since)) or 0,
        "mergedSignatures": db.scalar(select(func.count()).where(Signature.merged_into_id.is_not(None))) or 0,
        "events": int(events),
        "errorEvents": sum(int(p["errors"]) for p in volume),  # type: ignore[call-overload]
        "openIncidents": db.scalar(select(func.count()).select_from(Incident).where(Incident.status != IncidentStatus.RESOLVED)) or 0,
        "incidents": db.scalar(select(func.count()).select_from(Incident).where(Incident.last_activity_at >= since)) or 0,
    }

    incidents = db.scalars(select(Incident).where(Incident.last_activity_at >= since).order_by(Incident.started_at.desc()).limit(50)).all()
    stats = anomaly_stats(db, [i.id for i in incidents])

    top_rows = db.execute(
        text(
            "SELECT c.signature_id, sum(c.count) AS n FROM signature_counts c JOIN signatures s ON s.id = c.signature_id "
            "WHERE c.bucket >= :since AND s.merged_into_id IS NULL AND s.level IN ('WARN', 'ERROR', 'FATAL') "
            "GROUP BY c.signature_id ORDER BY n DESC LIMIT 8"
        ),
        {"since": since},
    ).all()
    top_ids = [str(r[0]) for r in top_rows]
    spark_step = pick_step(hours, settings.bucket_seconds, 48)
    spark_axis = time_axis(now, hours, spark_step)
    spark = signature_series(db, top_ids, spark_axis, spark_step)
    sigs = {s.id: s for s in db.scalars(select(Signature).where(Signature.id.in_(top_ids)))}
    top = [
        SignatureListItem.model_validate(
            {**SignatureOut.model_validate(sigs[sid]).model_dump(), "window_count": int(n), "series": spark[sid]}
        )
        for sid, n in top_rows
        if sid in sigs
    ]
    return {
        "hours": hours,
        "stepSeconds": step,
        "totals": totals,
        "volume": volume,
        "incidents": [list_item(i, *stats.get(i.id, (0, False))) for i in incidents],
        "topSignatures": top,
        "pipeline": pipeline_status(db),
    }


@router.get("/pipeline")
def pipeline(_: CurrentUser, db: DbSession) -> dict[str, Any]:
    status = pipeline_status(db)
    try:
        status["consumers"] = [
            {"name": str(c.get("name")), "pending": int(c.get("pending") or 0), "idleMs": int(c.get("idle") or 0)}
            for c in get_stream().consumers()
        ]
        status["rate"] = metrics.series(get_redis(), 60)
    except RedisError:
        status["consumers"], status["rate"] = [], []
    return status


@router.get("/detector/config")
def get_detector_config(_: CurrentUser, db: DbSession) -> dict[str, Any]:
    return {"config": load_config(db).model_dump(by_alias=True), "defaults": DetectorConfig().model_dump(by_alias=True)}


@router.patch("/detector/config")
def patch_detector_config(body: DetectorConfigPatch, admin: Admin, db: DbSession) -> dict[str, Any]:
    try:
        cfg = update_config(db, body, admin.id)
    except ValueError as exc:
        raise bad_request(str(exc)) from exc
    return {"config": cfg.model_dump(by_alias=True), "defaults": DetectorConfig().model_dump(by_alias=True)}
