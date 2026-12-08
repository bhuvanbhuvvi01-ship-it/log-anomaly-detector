"""Collects the facts a root-cause summary is built from: the spiking signatures with their series,
first-seen times, facets (HTTP status codes, endpoints, hosts, versions), sample lines, correlated
signatures that rose at the same time, and deployment markers shortly before the incident."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.detection.stats import pearson
from app.models import Anomaly, AnomalyKind, Incident, Signature

DEPLOY_RE = re.compile(
    r"(?i)\bdeploy(?:ment|ing|ed)?\b|\brolling (?:out|update)\b|\bstarted .*\bversion\b|\brelease[d]?\b.*\bv?\d|\bstarting .*\bv\d"
)
PRE_WINDOW_BUCKETS = 30
POST_WINDOW_BUCKETS = 5
DEPLOY_LOOKBACK = timedelta(minutes=45)


@dataclass
class SignatureFacts:
    id: str
    template: str
    service: str
    level: str
    kind: str
    first_seen: datetime
    total_count: int
    series: list[int]
    anomaly_kind: AnomalyKind | None = None
    start: datetime | None = None
    end: datetime | None = None
    peak_count: int = 0
    expected: float = 0.0
    score: float = 0.0
    window_count: int = 0
    correlation: float | None = None
    facets: dict[str, list[tuple[str, int]]] = field(default_factory=dict)
    samples: list[str] = field(default_factory=list)

    @property
    def is_new(self) -> bool:
        return self.anomaly_kind is AnomalyKind.NEW_SIGNATURE


@dataclass
class DeployMarker:
    service: str
    at: datetime
    text: str
    version: str | None


@dataclass
class IncidentContext:
    incident_id: str
    started_at: datetime
    ended_at: datetime
    bucket_seconds: int
    window_start: datetime
    buckets: list[datetime]
    anomalous: list[SignatureFacts]
    correlated: list[SignatureFacts]
    deploys: list[DeployMarker]
    status_codes: list[tuple[str, int]]
    endpoints: list[tuple[str, int]]
    hosts: list[tuple[str, int]]
    versions: list[tuple[str, int]]

    @property
    def services(self) -> list[str]:
        return sorted({s.service for s in self.anomalous})

    @property
    def lead(self) -> SignatureFacts | None:
        return self.anomalous[0] if self.anomalous else None


def _floor(dt: datetime, b: int) -> datetime:
    e = int(dt.timestamp())
    return datetime.fromtimestamp(e - e % b, UTC)


def build_context(db: Session, incident: Incident, bucket_seconds: int, now: datetime | None = None) -> IncidentContext:
    b = bucket_seconds
    now = now or datetime.now(UTC)
    anomalies = list(db.scalars(select(Anomaly).where(Anomaly.incident_id == incident.id)))
    start = _floor(incident.started_at, b)
    end = _floor(min(max(incident.last_activity_at, start + timedelta(seconds=b)), now), b)
    window_start = start - timedelta(seconds=b * PRE_WINDOW_BUCKETS)
    # The bucket containing `now` is still filling up; showing it would look like a sudden drop.
    window_end = max(end, min(end + timedelta(seconds=b * POST_WINDOW_BUCKETS), _floor(now, b) - timedelta(seconds=b)))
    n = int((window_end - window_start).total_seconds()) // b + 1
    buckets = [window_start + timedelta(seconds=b * i) for i in range(n)]
    index = {bk: i for i, bk in enumerate(buckets)}

    def series_for(ids: list[str]) -> dict[str, list[int]]:
        out: dict[str, list[int]] = {i: [0] * n for i in ids}
        if not ids:
            return out
        rows = db.execute(
            text("SELECT signature_id, bucket, count FROM signature_counts WHERE signature_id = ANY(:ids) AND bucket BETWEEN :lo AND :hi"),
            {"ids": ids, "lo": window_start, "hi": window_end},
        ).all()
        for sid, bk, c in rows:
            if bk in index:
                out[str(sid)][index[bk]] = int(c)
        return out

    # Merge several anomalies of one signature (e.g. new-signature + spike) into one fact row.
    by_sig: dict[str, list[Anomaly]] = defaultdict(list)
    for a in anomalies:
        by_sig[a.signature_id].append(a)
    sig_rows = {s.id: s for s in db.scalars(select(Signature).where(Signature.id.in_(list(by_sig))))}
    series = series_for(list(by_sig))
    facts: list[SignatureFacts] = []
    for sid, items in by_sig.items():
        sig = sig_rows.get(sid)
        if sig is None:
            continue
        top = max(items, key=lambda a: (a.kind is AnomalyKind.NEW_SIGNATURE, a.score))
        spike = max((a for a in items if a.kind is AnomalyKind.SPIKE), key=lambda a: a.score, default=None)
        facts.append(
            SignatureFacts(
                id=sid,
                template=sig.template,
                service=sig.service,
                level=sig.level,
                kind=sig.kind,
                first_seen=sig.first_seen,
                total_count=int(sig.total_count),
                series=series[sid],
                anomaly_kind=top.kind,
                start=min(a.start_bucket for a in items),
                end=max(a.end_bucket for a in items),
                peak_count=max(a.peak_count for a in items),
                expected=spike.expected if spike else 0.0,
                score=spike.score if spike else 0.0,
            )
        )
    level_rank = {"FATAL": 4, "ERROR": 3, "WARN": 2, "INFO": 1, "DEBUG": 0}
    # Lead = most telling signal: errors first, then application messages before HTTP access-log
    # symptoms (a 500 says *that* it failed, the app log says *why*), then the strongest anomaly.
    facts.sort(
        key=lambda f: (
            -(level_rank.get(f.level, 1) >= 3),
            f.kind != "app",
            -max(f.score, 50.0 if f.is_new else 0.0),
            -f.peak_count,
            f.id,
        )
    )

    # Window-scoped facets and samples for the anomalous signatures.
    a_ids = [f.id for f in facts]
    facet_totals: dict[str, Counter[str]] = defaultdict(Counter)
    per_sig_facets: dict[str, dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    if a_ids:
        for sid, facet, value, c in db.execute(
            text(
                "SELECT signature_id, facet, value, sum(count) FROM signature_facets WHERE signature_id = ANY(:ids) "
                "AND bucket BETWEEN :lo AND :hi GROUP BY signature_id, facet, value"
            ),
            {"ids": a_ids, "lo": start, "hi": end},
        ):
            per_sig_facets[str(sid)][str(facet)][str(value)] += int(c)
        samples: dict[str, list[str]] = defaultdict(list)
        for sid, line in db.execute(
            text(
                "SELECT signature_id, line FROM (SELECT signature_id, line, ts, row_number() OVER (PARTITION BY signature_id ORDER BY bucket DESC, ts DESC) rn "
                "FROM samples WHERE signature_id = ANY(:ids) AND bucket BETWEEN :lo AND :hi) x WHERE rn <= 3 ORDER BY ts"
            ),
            {"ids": a_ids, "lo": start, "hi": end},
        ):
            samples[str(sid)].append(str(line))
    # Incident-wide facets. A request usually logs twice (access log + app log); when access-log
    # signatures are involved, status codes and endpoints are counted from them only.
    http_ids = {f.id for f in facts if f.kind == "http"}
    for f in facts:
        for facet, values in per_sig_facets[f.id].items():
            if facet in ("status", "endpoint") and http_ids and f.id not in http_ids:
                continue
            facet_totals[facet].update(values)
    lo_i, hi_i = index.get(start, 0), index.get(end, n - 1)
    for f in facts:
        f.facets = {k: v.most_common(5) for k, v in per_sig_facets[f.id].items()}
        f.samples = samples[f.id] if a_ids else []
        f.window_count = sum(f.series[lo_i : hi_i + 1])

    lead = facts[0] if facts else None
    for f in facts[1:]:
        if lead is not None:
            f.correlation = _round(pearson(lead.series, f.series))

    # Other signatures that rose with the lead (not anomalous on their own, but moving together).
    correlated: list[SignatureFacts] = []
    if lead is not None:
        cand_rows = db.execute(
            text(
                "SELECT c.signature_id, sum(c.count) FROM signature_counts c JOIN signatures s ON s.id = c.signature_id "
                "WHERE c.bucket BETWEEN :lo AND :hi AND s.merged_into_id IS NULL AND s.level IN ('WARN', 'ERROR', 'FATAL') "
                "AND NOT (c.signature_id = ANY(:ids)) GROUP BY c.signature_id HAVING sum(c.count) >= 5 ORDER BY sum(c.count) DESC LIMIT 40"
            ),
            {"lo": start, "hi": end, "ids": a_ids},
        ).all()
        cand_ids = [str(r[0]) for r in cand_rows]
        cand_series = series_for(cand_ids)
        cand_sigs = {s.id: s for s in db.scalars(select(Signature).where(Signature.id.in_(cand_ids)))}
        for sid in cand_ids:
            r = pearson(lead.series, cand_series[sid])
            sig = cand_sigs[sid]
            if r is not None and r >= 0.7:
                correlated.append(
                    SignatureFacts(
                        id=sid,
                        template=sig.template,
                        service=sig.service,
                        level=sig.level,
                        kind=sig.kind,
                        first_seen=sig.first_seen,
                        total_count=int(sig.total_count),
                        series=cand_series[sid],
                        window_count=sum(cand_series[sid][lo_i : hi_i + 1]),
                        correlation=_round(r),
                    )
                )
        correlated.sort(key=lambda f: -(f.correlation or 0))
        correlated = correlated[:5]

    # Deploy markers in the lead-up to the incident.
    deploys: list[DeployMarker] = []
    for sig_id, template, service in db.execute(
        text(
            "SELECT DISTINCT s.id, s.template, s.service FROM signatures s JOIN signature_counts c ON c.signature_id = s.id "
            "WHERE c.bucket BETWEEN :lo AND :hi"
        ),
        {"lo": start - DEPLOY_LOOKBACK, "hi": end},
    ):
        if not DEPLOY_RE.search(str(template)):
            continue
        first = db.execute(
            text("SELECT ts, line FROM samples WHERE signature_id = :sid AND bucket BETWEEN :lo AND :hi ORDER BY ts LIMIT 1"),
            {"sid": sig_id, "lo": start - DEPLOY_LOOKBACK, "hi": end},
        ).first()
        version = db.scalar(
            text(
                "SELECT value FROM signature_facets WHERE signature_id = :sid AND facet = 'version' AND bucket BETWEEN :lo AND :hi "
                "GROUP BY value ORDER BY sum(count) DESC LIMIT 1"
            ),
            {"sid": sig_id, "lo": start - DEPLOY_LOOKBACK, "hi": end},
        )
        if first is None:
            continue
        line = str(first[1])
        if version is None:
            m = re.search(r"\bv?\d+\.\d+(?:\.\d+)?\b", line)
            version = m.group(0) if m else None
        deploys.append(DeployMarker(service=str(service), at=first[0], text=str(template), version=str(version) if version else None))
    deploys.sort(key=lambda d: d.at)
    # One marker per (service, version): "Deployment started" and "Application started" are the same rollout.
    unique: dict[tuple[str, str | None], DeployMarker] = {}
    for d in deploys:
        unique.setdefault((d.service, d.version), d)
    deploys = list(unique.values())

    return IncidentContext(
        incident_id=incident.id,
        started_at=start,
        ended_at=end,
        bucket_seconds=b,
        window_start=window_start,
        buckets=buckets,
        anomalous=facts,
        correlated=correlated,
        deploys=deploys,
        status_codes=facet_totals["status"].most_common(6),
        endpoints=facet_totals["endpoint"].most_common(5),
        hosts=facet_totals["host"].most_common(5),
        versions=facet_totals["version"].most_common(5),
    )


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 3)
