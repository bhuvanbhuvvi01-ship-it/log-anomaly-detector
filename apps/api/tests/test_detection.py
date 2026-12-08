"""Detector math (pure functions) and bucket evaluation / incident grouping against the database."""

import math
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.db import get_sessionmaker
from app.detection.config import DetectorConfig, DetectorConfigPatch, load_config, update_config
from app.detection.detector import Detector, severity_for
from app.detection.stats import (
    SpikeParams,
    ewma,
    ewma_z,
    mad,
    median,
    noise_floor,
    pearson,
    robust_z,
    seasonal_baseline,
    spike_verdict,
)
from app.models import Anomaly, AnomalyKind, Incident, IncidentStatus, Severity, Signature, new_id
from app.pipeline.embedding import embed
from app.pipeline.registry import template_hash

# ---------------------------------------------------------------- pure math


class TestRobustStatistics:
    def test_median_and_mad(self) -> None:
        assert median([3, 1, 2]) == 2 and median([4, 1, 3, 2]) == 2.5
        assert mad([1, 2, 3, 4, 100]) == 1  # |x - 3| = 2,1,0,1,97 -> median 1
        with pytest.raises(ValueError):
            median([])

    def test_robust_z_ignores_outliers_in_the_baseline(self) -> None:
        baseline = [10, 11, 9, 10, 12, 10, 300, 9, 11, 10]  # one past spike must not inflate the scale
        s = robust_z(60, baseline)
        assert s is not None and s.median == 10 and s.mad == 1
        assert s.scale == pytest.approx(math.sqrt(11))  # Poisson floor beats 1.4826 * MAD here
        assert s.z == pytest.approx(50 / math.sqrt(11))

    def test_mad_scale_wins_for_noisy_baselines(self) -> None:
        s = robust_z(100, [10, 30, 50, 70, 90])
        assert s is not None and s.mad == 20 and s.scale == pytest.approx(1.4826 * 20)

    def test_flat_and_zero_baselines_do_not_divide_by_zero(self) -> None:
        zero = robust_z(5, [0] * 30)
        assert zero is not None and zero.mad == 0 and zero.scale == 1 and zero.z == 5
        flat = robust_z(7, [7] * 30)
        assert flat is not None and flat.z == 0
        assert robust_z(5, []) is None
        assert noise_floor(-3) == 1

    def test_ewma(self) -> None:
        e = ewma([10.0] * 20, 0.3)
        assert e is not None and e.mean == pytest.approx(10) and e.std == pytest.approx(0)
        rising = ewma([0, 0, 0, 10], 0.5)
        assert rising is not None and rising.mean == pytest.approx(5) and rising.std > 0
        assert ewma([], 0.3) is None
        assert ewma_z(20, e) == pytest.approx(10 / math.sqrt(11))
        with pytest.raises(ValueError):
            ewma([1.0], 0)

    def test_seasonal_baseline_skips_missing_history(self) -> None:
        data = {i: float(i) for i in range(0, 100)}
        got = seasonal_baseline(lambda i: data.get(i), t=95, season=30, periods=4, half_window=1)
        # t-30 ± 1, t-60 ± 1, t-90 ± 1 (t-120 is before the data starts)
        assert sorted(got) == [4, 5, 6, 34, 35, 36, 64, 65, 66]

    def test_pearson(self) -> None:
        assert pearson([1, 2, 3, 4], [2, 4, 6, 8]) == pytest.approx(1)
        assert pearson([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1)
        assert pearson([1, 1, 1], [1, 2, 3]) is None and pearson([1, 2], [1, 2]) is None


class TestSpikeRule:
    P = SpikeParams(z_threshold=6, ewma_threshold=4, min_volume=20, min_ratio=3)

    def test_clear_spike(self) -> None:
        base = [10, 12, 9, 11, 10, 8, 13, 10, 11, 9] * 3
        v = spike_verdict(120, base, base, self.P)
        assert v is not None and v.is_spike and v.expected == 10 and v.z > 30 and v.reason == "spike"

    @pytest.mark.parametrize(
        ("observed", "baseline", "reason"),
        [
            (15, [0] * 30, "volume 15 < 20"),  # big z from nothing, but too few events
            (90, [40, 42, 38, 41, 39] * 6, "ratio 2.2x < 3x"),  # significant but not a multiple
            (60, [10, 30, 5, 25, 12, 28, 8, 22] * 4, "robust z"),  # within a noisy baseline's spread
        ],
    )
    def test_guards(self, observed: float, baseline: list[float], reason: str) -> None:
        v = spike_verdict(observed, baseline, baseline, self.P)
        assert v is not None and not v.is_spike and v.reason.startswith(reason)

    def test_ewma_guard_blocks_ramps_but_not_continuations(self) -> None:
        median_base = [5.0] * 30
        ramp = [5.0] * 20 + [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
        v = spike_verdict(110, median_base, ramp, self.P)
        assert v is not None and not v.is_spike and v.reason.startswith("EWMA")
        cont = spike_verdict(110, median_base, ramp, self.P, continuing=True)
        assert cont is not None and cont.is_spike

    def test_needs_history(self) -> None:
        assert spike_verdict(100, [], [], self.P) is None


def test_severity() -> None:
    assert severity_for(AnomalyKind.SPIKE, "ERROR", 30) is Severity.CRITICAL
    assert severity_for(AnomalyKind.SPIKE, "ERROR", 8) is Severity.MEDIUM
    assert severity_for(AnomalyKind.SPIKE, "INFO", 8) is Severity.LOW
    assert severity_for(AnomalyKind.NEW_SIGNATURE, "ERROR", 3) is Severity.HIGH
    assert severity_for(AnomalyKind.NEW_SIGNATURE, "WARN", 3) is Severity.MEDIUM


# ---------------------------------------------------------------- detector against the database

B = 60
T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def at(i: int) -> datetime:
    return T0 + timedelta(seconds=B * i)


def make_sig(db: Session, template: str, level: str = "ERROR", service: str = "svc", first: int = 0, kind: str = "app") -> str:
    sid = new_id("sig")
    db.add(
        Signature(
            id=sid,
            service=service,
            level=level,
            kind=kind,
            template=template,
            template_hash=template_hash(template),
            token_count=len(template.split()),
            embedding=embed(template),
            first_seen=at(first),
            last_seen=at(first),
            total_count=0,
        )
    )
    db.commit()
    return sid


def put_counts(db: Session, sid: str, counts: dict[int, int]) -> None:
    for i, c in counts.items():
        db.execute(
            text(
                "INSERT INTO signature_counts (signature_id, bucket, count) VALUES (:s, :b, :c) ON CONFLICT (signature_id, bucket) DO UPDATE SET count = EXCLUDED.count"
            ),
            {"s": sid, "b": at(i), "c": c},
        )
    db.commit()


def run(db: Session, until: int, cfg: DetectorConfig | None = None) -> None:
    Detector(B).evaluate_until(db, cfg or DetectorConfig(), now=at(until + 1), grace_seconds=0)


def anomalies(db: Session) -> list[Anomaly]:
    return list(db.scalars(select(Anomaly).order_by(Anomaly.start_bucket, Anomaly.kind)))


@pytest.fixture
def db() -> Iterator[Session]:
    session = get_sessionmaker()()
    yield session
    session.rollback()
    session.close()


class TestDetector:
    def test_spike_episode_is_detected_once_and_extended(self, db: Session) -> None:
        sid = make_sig(db, "Could not acquire connection")
        noise = {i: 5 + (i % 3) for i in range(0, 120)}
        noise.update({100: 80, 101: 95, 102: 110, 103: 60})
        put_counts(db, sid, noise)
        run(db, 119)
        (a,) = anomalies(db)
        assert a.kind is AnomalyKind.SPIKE and a.signature_id == sid
        assert (a.start_bucket, a.end_bucket, a.peak_bucket) == (at(100), at(103), at(102))
        assert a.peak_count == 110 and a.total_count == 80 + 95 + 110 + 60 and a.expected == 6
        incident = db.get(Incident, a.incident_id)
        assert incident is not None and incident.status is IncidentStatus.OPEN and incident.services == ["svc"]
        assert incident.severity is Severity.CRITICAL

    def test_cursor_makes_evaluation_incremental_and_idempotent(self, db: Session) -> None:
        sid = make_sig(db, "boom")
        put_counts(db, sid, {i: 3 for i in range(60)} | {55: 90})
        run(db, 50)
        assert anomalies(db) == []
        run(db, 59)
        run(db, 59)  # re-running over evaluated buckets does nothing
        assert len(anomalies(db)) == 1

    def test_min_volume_guard_and_young_signatures(self, db: Session) -> None:
        quiet = make_sig(db, "rare thing")
        put_counts(db, quiet, {i: 0 for i in range(1, 60)} | {0: 1, 59: 15})
        young = make_sig(db, "young thing", level="INFO", first=50)
        put_counts(db, young, {50: 2, 51: 2, 52: 200})
        run(db, 59)
        assert anomalies(db) == []  # 15 < minVolume; INFO signature too young for a baseline and below WARN

    def test_new_signature_detection_respects_warmup_and_level(self, db: Session) -> None:
        old = make_sig(db, "steady", level="INFO", first=0)
        put_counts(db, old, {i: 10 for i in range(90)})
        early = make_sig(db, "appears during warm-up", first=10)  # system had only 10 buckets of history
        put_counts(db, early, {10: 5})
        debug = make_sig(db, "new but debug", level="DEBUG", first=70)
        put_counts(db, debug, {70: 50})
        npe = make_sig(db, "NullPointerException in checkout", first=70)
        put_counts(db, npe, {70: 1, 71: 1, 72: 4, 73: 6, 75: 3, 88: 2})
        run(db, 89)
        (a,) = anomalies(db)
        assert a.kind is AnomalyKind.NEW_SIGNATURE and a.signature_id == npe
        assert a.start_bucket == at(70) and a.peak_bucket == at(73)
        # Flagged at 72 (cumulative 6 >= 3), then tracked while it keeps occurring.
        assert a.end_bucket == at(88) and a.total_count == 17
        incident = db.get(Incident, a.incident_id)
        assert incident is not None and incident.last_activity_at == at(89) and incident.severity is Severity.HIGH

    def test_co_occurring_anomalies_share_an_incident_and_distant_ones_do_not(self, db: Session) -> None:
        sigs = [make_sig(db, f"error kind {n}", service=f"svc-{n}") for n in range(3)]
        for sid in sigs:
            put_counts(db, sid, {i: 4 for i in range(200)})
        put_counts(db, sigs[0], {100: 90})
        put_counts(db, sigs[1], {104: 70})  # 4 minutes later: same incident
        put_counts(db, sigs[2], {170: 80})  # an hour later: new incident
        run(db, 199)
        incidents = db.scalars(select(Incident).order_by(Incident.started_at)).all()
        assert len(incidents) == 2
        assert incidents[0].services == ["svc-0", "svc-1"] and incidents[1].services == ["svc-2"]

    def test_quiet_incidents_auto_resolve(self, db: Session) -> None:
        sid = make_sig(db, "boom")
        put_counts(db, sid, {i: 3 for i in range(100)} | {40: 90})
        run(db, 99)
        cfg = DetectorConfig()
        assert Detector.auto_resolve(db, cfg, at(60)) == []
        (resolved,) = Detector.auto_resolve(db, cfg, at(100))
        incident = db.get(Incident, resolved)
        assert incident is not None and incident.status is IncidentStatus.RESOLVED and incident.resolved_at == at(41)

    def test_seasonality_prevents_daily_peak_false_positive(self, db: Session) -> None:
        day = 86_400 // B
        sid = make_sig(db, "batch job report generated", level="WARN")
        counts = {i: 2 for i in range(3 * day + 120)}
        for d in range(4):  # every day at 01:00 a five-minute burst (a nightly batch job)
            for m in range(5):
                counts[d * day + 60 + m] = 60
        put_counts(db, sid, counts)
        cfg_sliding = DetectorConfig(baseline_buckets=60)
        run(db, 3 * day + 100, cfg_sliding)
        sliding_hits = {a.start_bucket for a in anomalies(db)}
        assert at(3 * day + 60) in sliding_hits  # the plain sliding window flags the nightly burst

        db.execute(text("TRUNCATE anomalies, incidents, kv CASCADE"))
        db.commit()
        cfg_daily = DetectorConfig(baseline_buckets=60, seasonality="daily", seasonal_periods=3, seasonal_half_window=1)
        run(db, 3 * day + 100, cfg_daily)
        daily_hits = {a.start_bucket for a in anomalies(db)}
        # Same burst at the same time on previous days: expected, so day 3 raises nothing.
        assert not any(at(3 * day + 60) <= h <= at(3 * day + 64) for h in daily_hits)


class TestConfig:
    def test_partial_update_keeps_omitted_fields(self, db: Session) -> None:
        update_config(db, DetectorConfigPatch(z_threshold=8), None)
        cfg = update_config(db, DetectorConfigPatch(min_volume=50), None)
        assert cfg.z_threshold == 8 and cfg.min_volume == 50 and cfg.ewma_alpha == 0.3
        assert load_config(db).z_threshold == 8

    def test_cross_field_validation(self, db: Session) -> None:
        with pytest.raises(ValueError):
            update_config(db, DetectorConfigPatch(min_baseline_buckets=100, baseline_buckets=50), None)
