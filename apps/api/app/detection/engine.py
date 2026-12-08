"""One detection cycle: merge near-duplicate signatures, evaluate closed buckets, auto-resolve quiet
incidents, refresh stale summaries, prune old data, publish live events."""

import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from redis import Redis
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.detection.config import load_config
from app.detection.context import build_context
from app.detection.detector import Detector
from app.detection.merger import merge_pass
from app.detection.summarizer import Summarizer, make_summarizer
from app.models import Incident, IncidentStatus, utcnow
from app.pipeline import metrics
from app.pipeline.vectorstore import make_vector_store

logger = logging.getLogger("lad.engine")
SUMMARY_DEBOUNCE = timedelta(seconds=60)


@dataclass
class CycleReport:
    merged: int = 0
    buckets: int = 0
    anomalies: int = 0
    new_incidents: list[str] = field(default_factory=list)
    updated_incidents: list[str] = field(default_factory=list)
    resolved: list[str] = field(default_factory=list)
    summarized: list[str] = field(default_factory=list)


def summarize_incident(db: Session, incident: Incident, summarizer: Summarizer, bucket_seconds: int, now: datetime | None = None) -> None:
    ctx = build_context(db, incident, bucket_seconds, now)
    summary = summarizer.summarize(ctx)
    incident.summary = summary.markdown
    incident.summary_data = summary.data
    incident.summary_source = summary.source
    incident.summary_model = summary.model
    incident.summary_error = summary.error
    incident.summary_generated_at = utcnow()
    incident.summary_stale = False
    if ctx.lead is not None:
        incident.title = summary.headline[:300]
    db.commit()


class DetectionEngine:
    def __init__(
        self, settings: Settings, sessions: sessionmaker[Session], redis: Redis | None, summarizer: Summarizer | None = None
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.redis = redis
        self.summarizer = summarizer or make_summarizer(
            settings.llm_api_key, settings.llm_base_url, settings.llm_model, settings.llm_timeout_seconds
        )
        self.detector = Detector(settings.bucket_seconds)
        self._last_prune = 0.0

    def run_cycle(self, now: datetime | None = None, max_buckets: int = 10_000) -> CycleReport:
        now = now or datetime.now(UTC)
        report = CycleReport()
        with self.sessions() as db:
            cfg = load_config(db)
            if cfg.merge_enabled:
                store = make_vector_store(db, self.settings.vector_backend)
                report.merged = len(merge_pass(db, store, cfg.merge_threshold))
            result = self.detector.evaluate_until(db, cfg, now, self.settings.detector_grace_seconds, max_buckets)
            report.buckets, report.anomalies = result.buckets, result.anomalies
            report.new_incidents = sorted(result.new_incidents)
            report.updated_incidents = sorted(result.incidents - result.new_incidents)
            report.resolved = Detector.auto_resolve(db, cfg, now)
            report.summarized = self.refresh_summaries(db, now)
            if time.monotonic() - self._last_prune > 3600:
                self.prune(db, now)
                self._last_prune = time.monotonic()
        self._publish(report)
        return report

    def refresh_summaries(self, db: Session, now: datetime, force: bool = False) -> list[str]:
        q = select(Incident).where(Incident.summary_stale.is_(True))
        done: list[str] = []
        for incident in db.scalars(q.order_by(Incident.started_at)).all():
            fresh_enough = incident.summary_generated_at is not None and now - incident.summary_generated_at < SUMMARY_DEBOUNCE
            if fresh_enough and not force and incident.status != IncidentStatus.RESOLVED:
                continue
            try:
                summarize_incident(db, incident, self.summarizer, self.settings.bucket_seconds, now)
                done.append(incident.id)
            except Exception:
                db.rollback()
                logger.exception("summary failed", extra={"incident": incident.id})
        return done

    def prune(self, db: Session, now: datetime) -> None:
        cutoff = now - timedelta(days=self.settings.retention_days)
        for table in ("signature_counts", "signature_facets", "samples"):
            db.execute(text(f"DELETE FROM {table} WHERE bucket < :cutoff"), {"cutoff": cutoff})  # noqa: S608 (fixed table names)
        db.execute(text("DELETE FROM processed_entries WHERE processed_at < :c"), {"c": now - timedelta(days=2)})
        db.commit()

    def _publish(self, report: CycleReport) -> None:
        if self.redis is None:
            return
        for iid in report.new_incidents:
            metrics.publish(self.redis, "incident.created", {"id": iid})
        for iid in sorted(set(report.updated_incidents) | set(report.summarized) | set(report.resolved)):
            metrics.publish(self.redis, "incident.updated", {"id": iid})
        if report.merged:
            metrics.publish(self.redis, "signatures.merged", {"count": report.merged})
