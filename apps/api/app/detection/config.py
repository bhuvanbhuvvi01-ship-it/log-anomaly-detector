"""Detector tuning. Defaults live here; admins override individual fields at runtime (stored in `kv`)."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel
from sqlalchemy.orm import Session

from app.detection.stats import SpikeParams
from app.models import KeyValue, utcnow

CONFIG_KEY = "detector.config"


class _Camel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class DetectorConfig(_Camel):
    # spike rule
    z_threshold: float = Field(default=6.0, ge=1, le=100, description="Robust z-score (median/MAD) a bucket must reach")
    ewma_threshold: float = Field(default=4.0, ge=0, le=100, description="z-score against the EWMA of the recent window")
    ewma_alpha: float = Field(default=0.3, gt=0, le=1)
    min_volume: int = Field(default=20, ge=1, le=1_000_000, description="Minimum events in the bucket")
    min_ratio: float = Field(default=3.0, ge=1, le=1000, description="Minimum observed / expected ratio")
    baseline_buckets: int = Field(default=60, ge=5, le=10_080, description="Sliding baseline window (buckets)")
    min_baseline_buckets: int = Field(default=10, ge=3, le=10_080, description="History needed before spikes are judged")
    # seasonality
    seasonality: Literal["none", "daily"] = "none"
    seasonal_periods: int = Field(default=3, ge=1, le=28, description="Previous days compared at the same time of day")
    seasonal_half_window: int = Field(default=2, ge=0, le=60, description="± buckets around the same time of day")
    # new signatures
    new_signature_enabled: bool = True
    new_signature_min_count: int = Field(default=3, ge=1, le=1_000_000)
    new_signature_min_level: Literal["DEBUG", "INFO", "WARN", "ERROR", "FATAL"] = "WARN"
    new_signature_window_buckets: int = Field(default=5, ge=1, le=1440, description="How long after first sight it can still qualify")
    new_signature_track_buckets: int = Field(default=60, ge=1, le=10_080, description="How long a new signature keeps its incident active")
    warmup_buckets: int = Field(default=30, ge=0, le=10_080, description="System history needed before anything counts as new")
    # merging
    merge_enabled: bool = True
    merge_threshold: float = Field(default=0.8, ge=0.5, le=1.0, description="Cosine similarity to fold near-duplicate signatures")
    # grouping
    episode_gap_buckets: int = Field(default=3, ge=0, le=1440, description="Quiet buckets that still continue a spike episode")
    incident_gap_minutes: int = Field(default=10, ge=1, le=1440, description="Anomalies this close in time join one incident")
    incident_quiet_minutes: int = Field(default=30, ge=1, le=10_080, description="Auto-resolve after this long without anomalies")

    def spike_params(self) -> SpikeParams:
        return SpikeParams(
            z_threshold=self.z_threshold,
            ewma_threshold=self.ewma_threshold,
            min_volume=self.min_volume,
            min_ratio=self.min_ratio,
            ewma_alpha=self.ewma_alpha,
        )


class DetectorConfigPatch(_Camel):
    """Partial update: only fields present in the request change (omitted fields keep their value)."""

    z_threshold: float | None = Field(default=None, ge=1, le=100)
    ewma_threshold: float | None = Field(default=None, ge=0, le=100)
    ewma_alpha: float | None = Field(default=None, gt=0, le=1)
    min_volume: int | None = Field(default=None, ge=1, le=1_000_000)
    min_ratio: float | None = Field(default=None, ge=1, le=1000)
    baseline_buckets: int | None = Field(default=None, ge=5, le=10_080)
    min_baseline_buckets: int | None = Field(default=None, ge=3, le=10_080)
    seasonality: Literal["none", "daily"] | None = None
    seasonal_periods: int | None = Field(default=None, ge=1, le=28)
    seasonal_half_window: int | None = Field(default=None, ge=0, le=60)
    new_signature_enabled: bool | None = None
    new_signature_min_count: int | None = Field(default=None, ge=1, le=1_000_000)
    new_signature_min_level: Literal["DEBUG", "INFO", "WARN", "ERROR", "FATAL"] | None = None
    new_signature_window_buckets: int | None = Field(default=None, ge=1, le=1440)
    new_signature_track_buckets: int | None = Field(default=None, ge=1, le=10_080)
    warmup_buckets: int | None = Field(default=None, ge=0, le=10_080)
    merge_enabled: bool | None = None
    merge_threshold: float | None = Field(default=None, ge=0.5, le=1.0)
    episode_gap_buckets: int | None = Field(default=None, ge=0, le=1440)
    incident_gap_minutes: int | None = Field(default=None, ge=1, le=1440)
    incident_quiet_minutes: int | None = Field(default=None, ge=1, le=10_080)


def load_config(db: Session) -> DetectorConfig:
    row = db.get(KeyValue, CONFIG_KEY)
    overrides: dict[str, Any] = row.value if row else {}
    known = {k: v for k, v in overrides.items() if k in DetectorConfig.model_fields}
    return DetectorConfig.model_validate(known)


def update_config(db: Session, patch: DetectorConfigPatch, user_id: str | None) -> DetectorConfig:
    changes = {k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None}
    current = load_config(db)
    merged = DetectorConfig.model_validate({**current.model_dump(), **changes})
    if merged.min_baseline_buckets > merged.baseline_buckets:
        raise ValueError("minBaselineBuckets cannot exceed baselineBuckets")
    row = db.get(KeyValue, CONFIG_KEY)
    stored = {**(row.value if row else {}), **changes}
    if row is None:
        db.add(KeyValue(key=CONFIG_KEY, value=stored, updated_by=user_id))
    else:
        row.value = stored
        row.updated_by = user_id
        row.updated_at = utcnow()
    db.commit()
    return merged
