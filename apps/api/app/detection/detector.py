"""Evaluates closed time buckets for spikes and never-seen-before signatures, and groups the resulting
anomalies into incidents.

Each bucket is evaluated exactly once: a cursor in `kv` records the last evaluated bucket, and a bucket
is only evaluated once it closed `DETECTOR_GRACE_SECONDS` ago (late lines). After downtime, or after
the seed loads history, the detector catches up bucket by bucket, so historical incidents are found by
the same code path as live ones.
"""

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.detection.config import DetectorConfig
from app.detection.stats import SpikeVerdict, seasonal_baseline, spike_verdict
from app.models import Anomaly, AnomalyKind, Incident, IncidentStatus, KeyValue, Severity, Signature, utcnow
from app.pipeline.parsers import LEVEL_RANK

logger = logging.getLogger("lad.detector")
CURSOR_KEY = "detector.cursor"
CHUNK_BUCKETS = 360
SEVERITY_RANK = {Severity.LOW: 0, Severity.MEDIUM: 1, Severity.HIGH: 2, Severity.CRITICAL: 3}


def severity_for(kind: AnomalyKind, level: str, score: float) -> Severity:
    error = LEVEL_RANK.get(level, 1) >= LEVEL_RANK["ERROR"]
    if kind is AnomalyKind.NEW_SIGNATURE:
        return Severity.HIGH if error else Severity.MEDIUM if level == "WARN" else Severity.LOW
    if error:
        return Severity.CRITICAL if score >= 25 else Severity.HIGH if score >= 10 else Severity.MEDIUM
    if level == "WARN":
        return Severity.HIGH if score >= 25 else Severity.MEDIUM
    return Severity.MEDIUM if score >= 25 else Severity.LOW


def short_template(template: str, n: int = 80) -> str:
    return template if len(template) <= n else template[: n - 1] + "…"


@dataclass
class SigMeta:
    id: str
    service: str
    level: str
    kind: str
    template: str
    first_idx: int


@dataclass
class EvalResult:
    buckets: int = 0
    anomalies: int = 0
    incidents: set[str] = field(default_factory=set)
    new_incidents: set[str] = field(default_factory=set)
    last_bucket: datetime | None = None


class Detector:
    def __init__(self, bucket_seconds: int) -> None:
        self.b = bucket_seconds

    def idx(self, dt: datetime) -> int:
        return int(dt.timestamp()) // self.b

    def at(self, i: int) -> datetime:
        return datetime.fromtimestamp(i * self.b, UTC)

    # ---- cursor ----

    def last_closed_bucket(self, now: datetime, grace_seconds: int) -> int:
        return (int(now.timestamp()) - grace_seconds) // self.b - 1

    def cursor(self, db: Session) -> int | None:
        row = db.get(KeyValue, CURSOR_KEY)
        return self.idx(datetime.fromisoformat(row.value["bucket"])) if row else None

    def _set_cursor(self, db: Session, i: int) -> None:
        row = db.get(KeyValue, CURSOR_KEY)
        value = {"bucket": self.at(i).isoformat(), "evaluatedAt": utcnow().isoformat()}
        if row is None:
            db.add(KeyValue(key=CURSOR_KEY, value=value))
        else:
            row.value = value

    # ---- main entry ----

    def evaluate_until(self, db: Session, cfg: DetectorConfig, now: datetime, grace_seconds: int, max_buckets: int = 10_000) -> EvalResult:
        result = EvalResult()
        end = self.last_closed_bucket(now, grace_seconds)
        cur = self.cursor(db)
        if cur is None:
            first = db.scalar(text("SELECT min(bucket) FROM signature_counts"))
            if first is None:
                return result
            start = self.idx(first)
        else:
            start = cur + 1
        end = min(end, start + max_buckets - 1)
        while start <= end:
            chunk_end = min(end, start + CHUNK_BUCKETS - 1)
            self._evaluate_range(db, cfg, start, chunk_end, result)
            self._set_cursor(db, chunk_end)
            db.commit()
            result.buckets += chunk_end - start + 1
            result.last_bucket = self.at(chunk_end)
            start = chunk_end + 1
        return result

    # ---- evaluation ----

    def _load_counts(self, db: Session, sig_ids: list[str], lo: int, hi: int, into: dict[str, dict[int, int]]) -> None:
        rows = db.execute(
            text("SELECT signature_id, bucket, count FROM signature_counts WHERE signature_id = ANY(:ids) AND bucket BETWEEN :lo AND :hi"),
            {"ids": sig_ids, "lo": self.at(lo), "hi": self.at(hi)},
        ).all()
        for sid, bucket, count in rows:
            into[str(sid)][self.idx(bucket)] = int(count)

    def _evaluate_range(self, db: Session, cfg: DetectorConfig, start: int, end: int, result: EvalResult) -> None:
        active = [
            str(r[0])
            for r in db.execute(
                text(
                    "SELECT DISTINCT c.signature_id FROM signature_counts c JOIN signatures s ON s.id = c.signature_id "
                    "WHERE c.bucket BETWEEN :lo AND :hi AND s.merged_into_id IS NULL"
                ),
                {"lo": self.at(start), "hi": self.at(end)},
            )
        ]
        if not active:
            return
        sigs = {
            s.id: SigMeta(s.id, s.service, s.level, s.kind, s.template, self.idx(s.first_seen))
            for s in db.scalars(select(Signature).where(Signature.id.in_(active)))
        }
        counts: dict[str, dict[int, int]] = defaultdict(dict)
        self._load_counts(db, active, start - cfg.baseline_buckets, end, counts)
        season = 86_400 // self.b
        if cfg.seasonality == "daily":
            hw = cfg.seasonal_half_window
            for k in range(1, cfg.seasonal_periods + 1):
                self._load_counts(db, active, start - k * season - hw, end - k * season + hw, counts)
        system_first = db.scalar(text("SELECT min(first_seen) FROM signatures"))
        system_first_idx = self.idx(system_first) if system_first else start
        flagged_new = {
            str(r[0])
            for r in db.execute(
                text("SELECT signature_id FROM anomalies WHERE kind = 'NEW_SIGNATURE' AND signature_id = ANY(:ids)"), {"ids": active}
            )
        }
        # Spike episodes still open from earlier cycles (so continuation buckets skip the EWMA guard).
        last_spike: dict[str, int] = {
            str(r[0]): self.idx(r[1])
            for r in db.execute(
                text(
                    "SELECT a.signature_id, max(a.end_bucket) FROM anomalies a JOIN incidents i ON i.id = a.incident_id "
                    "WHERE a.kind = 'SPIKE' AND i.status <> 'RESOLVED' AND a.signature_id = ANY(:ids) GROUP BY a.signature_id"
                ),
                {"ids": active},
            )
        }
        params = cfg.spike_params()
        min_level = LEVEL_RANK[cfg.new_signature_min_level]

        for t in range(start, end + 1):
            for sid, meta in sigs.items():
                series = counts[sid]
                c = series.get(t, 0)
                if c <= 0:
                    continue
                age = t - meta.first_idx
                # -- never seen before --
                if (
                    cfg.new_signature_enabled
                    and sid not in flagged_new
                    and 0 <= age < cfg.new_signature_window_buckets
                    and LEVEL_RANK.get(meta.level, 1) >= min_level
                    and meta.first_idx - system_first_idx >= cfg.warmup_buckets
                ):
                    cum = sum(series.get(i, 0) for i in range(meta.first_idx, t + 1))
                    if cum >= cfg.new_signature_min_count:
                        flagged_new.add(sid)
                        peak = max(series.get(i, 0) for i in range(meta.first_idx, t + 1))
                        self._record_new(db, cfg, meta, t, cum, peak, result)
                elif sid in flagged_new and 0 <= age < cfg.new_signature_track_buckets:
                    # A new signature that keeps occurring keeps its incident active (e.g. a regression
                    # after a deploy), for up to new_signature_track_buckets after first sight.
                    self._extend_new(db, meta, t, c, result)
                # -- spike --
                if age < cfg.min_baseline_buckets:
                    continue
                lo = max(meta.first_idx, t - cfg.baseline_buckets)
                recent = [float(series.get(i, 0)) for i in range(lo, t)]
                baseline = recent
                mode = "sliding"
                if cfg.seasonality == "daily":

                    def get(i: int, series: dict[int, int] = series, first: int = meta.first_idx) -> float | None:
                        return float(series.get(i, 0)) if i >= first else None

                    seasonal = seasonal_baseline(get, t, season, cfg.seasonal_periods, cfg.seasonal_half_window)
                    if len(seasonal) >= 2 * cfg.seasonal_half_window + 1:
                        baseline, mode = seasonal, "daily"
                continuing = sid in last_spike and t - last_spike[sid] <= cfg.episode_gap_buckets + 1
                verdict = spike_verdict(float(c), baseline, recent, params, continuing=continuing)
                if verdict is not None and verdict.is_spike:
                    self._record_spike(db, cfg, meta, t, verdict, mode, result)
                    last_spike[sid] = t

    # ---- recording ----

    def _incident_for(self, db: Session, cfg: DetectorConfig, t: int, title: str) -> tuple[Incident, bool]:
        when = self.at(t)
        incident = db.scalar(
            select(Incident)
            .where(
                Incident.status != IncidentStatus.RESOLVED,
                Incident.last_activity_at >= when - timedelta(minutes=cfg.incident_gap_minutes),
                Incident.started_at <= when + timedelta(seconds=self.b),
            )
            .order_by(Incident.last_activity_at.desc())
            .limit(1)
        )
        if incident is not None:
            return incident, False
        incident = Incident(
            title=title,
            status=IncidentStatus.OPEN,
            severity=Severity.LOW,
            started_at=when,
            last_activity_at=when + timedelta(seconds=self.b),
            services=[],
            peak_score=0.0,
            summary_stale=True,
        )
        db.add(incident)
        db.flush()
        return incident, True

    def _touch(self, incident: Incident, meta: SigMeta, t: int, score: float, sev: Severity, result: EvalResult, created: bool) -> None:
        end = self.at(t) + timedelta(seconds=self.b)
        incident.last_activity_at = max(incident.last_activity_at, end)
        incident.peak_score = max(incident.peak_score, round(score, 2))
        if SEVERITY_RANK[sev] > SEVERITY_RANK[incident.severity]:
            incident.severity = sev
        if meta.service not in incident.services:
            incident.services = sorted([*incident.services, meta.service])
        incident.summary_stale = True
        incident.updated_at = utcnow()
        result.incidents.add(incident.id)
        if created:
            result.new_incidents.add(incident.id)

    def _extend_new(self, db: Session, meta: SigMeta, t: int, count: int, result: EvalResult) -> None:
        anomaly = db.scalar(
            select(Anomaly)
            .where(Anomaly.signature_id == meta.id, Anomaly.kind == AnomalyKind.NEW_SIGNATURE)
            .order_by(Anomaly.created_at.desc())
            .limit(1)
        )
        when = self.at(t)
        if anomaly is None or anomaly.end_bucket >= when or anomaly.incident.status == IncidentStatus.RESOLVED:
            return
        anomaly.end_bucket = when
        anomaly.total_count += count
        anomaly.score = float(anomaly.total_count)
        if count > anomaly.peak_count:
            anomaly.peak_count = count
            anomaly.peak_bucket = when
        sev = Severity(anomaly.details.get("severity", Severity.MEDIUM.value))
        self._touch(anomaly.incident, meta, t, 0.0, sev, result, False)

    def _record_new(self, db: Session, cfg: DetectorConfig, meta: SigMeta, t: int, cum: int, peak: int, result: EvalResult) -> None:
        incident, created = self._incident_for(
            db, cfg, t, f"New {meta.level.lower()} signature in {meta.service}: {short_template(meta.template)}"
        )
        sev = severity_for(AnomalyKind.NEW_SIGNATURE, meta.level, float(cum))
        db.add(
            Anomaly(
                incident_id=incident.id,
                signature_id=meta.id,
                kind=AnomalyKind.NEW_SIGNATURE,
                start_bucket=self.at(meta.first_idx),
                end_bucket=self.at(t),
                peak_bucket=self.at(t),
                peak_count=peak,
                total_count=cum,
                expected=0.0,
                score=float(cum),
                details={"firstSeenBucket": self.at(meta.first_idx).isoformat(), "severity": sev.value},
            )
        )
        self._touch(incident, meta, t, 0.0, sev, result, created)
        result.anomalies += 1

    def _record_spike(
        self, db: Session, cfg: DetectorConfig, meta: SigMeta, t: int, v: SpikeVerdict, mode: str, result: EvalResult
    ) -> None:
        when = self.at(t)
        sev = severity_for(AnomalyKind.SPIKE, meta.level, v.z)
        prev = db.scalar(
            select(Anomaly)
            .join(Incident)
            .where(Anomaly.signature_id == meta.id, Anomaly.kind == AnomalyKind.SPIKE, Incident.status != IncidentStatus.RESOLVED)
            .order_by(Anomaly.end_bucket.desc())
            .limit(1)
        )
        details = {
            "z": round(v.z, 2),
            "ewmaZ": round(v.ewma_z, 2),
            "ewmaMean": round(v.ewma_mean, 2),
            "mad": round(v.mad, 2),
            "baseline": mode,
        }
        if prev is not None and prev.end_bucket >= when - timedelta(seconds=self.b * (cfg.episode_gap_buckets + 1)):
            prev.end_bucket = max(prev.end_bucket, when)
            prev.total_count += int(v.observed)
            if v.z > prev.score:
                prev.score = round(v.z, 2)
                prev.peak_bucket = when
                prev.peak_count = int(v.observed)
                prev.expected = round(v.expected, 2)
                prev.details = {**details, "severity": sev.value}
            incident = prev.incident
            self._touch(incident, meta, t, v.z, sev, result, False)
            return
        title = f"Spike in {meta.service}: {short_template(meta.template)}"
        incident, created = self._incident_for(db, cfg, t, title)
        db.add(
            Anomaly(
                incident_id=incident.id,
                signature_id=meta.id,
                kind=AnomalyKind.SPIKE,
                start_bucket=when,
                end_bucket=when,
                peak_bucket=when,
                peak_count=int(v.observed),
                total_count=int(v.observed),
                expected=round(v.expected, 2),
                score=round(v.z, 2),
                details={**details, "severity": sev.value},
            )
        )
        self._touch(incident, meta, t, v.z, sev, result, created)
        result.anomalies += 1

    # ---- lifecycle ----

    @staticmethod
    def auto_resolve(db: Session, cfg: DetectorConfig, now: datetime) -> list[str]:
        cutoff = now - timedelta(minutes=cfg.incident_quiet_minutes)
        ids = db.scalars(
            update(Incident)
            .where(Incident.status != IncidentStatus.RESOLVED, Incident.last_activity_at < cutoff)
            .values(status=IncidentStatus.RESOLVED, resolved_at=Incident.last_activity_at, updated_at=now)
            .returning(Incident.id)
        ).all()
        db.commit()
        return list(ids)
