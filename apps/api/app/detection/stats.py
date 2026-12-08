"""Pure detector math: robust z-score (median/MAD), EWMA, seasonal baselines, the spike decision rule.

All functions are deterministic, allocation-light and free of I/O so they are unit-testable in isolation.
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

MAD_TO_SIGMA = 1.4826  # MAD * 1.4826 estimates sigma for normally distributed data


def median(xs: Sequence[float]) -> float:
    if not xs:
        raise ValueError("median of empty sequence")
    s = sorted(xs)
    n = len(s)
    mid = n // 2
    return float(s[mid]) if n % 2 else (s[mid - 1] + s[mid]) / 2.0


def mad(xs: Sequence[float], center: float | None = None) -> float:
    """Median absolute deviation around `center` (default: the median)."""
    c = median(xs) if center is None else center
    return median([abs(x - c) for x in xs])


def noise_floor(level: float) -> float:
    """Minimum plausible standard deviation for a count with expected value `level`.

    Event counts are roughly Poisson, so sigma >= sqrt(lambda); the floor of 1 keeps a perfectly
    flat (all-zero or constant) baseline from producing infinite or absurd z-scores (MAD = 0)."""
    return math.sqrt(max(level, 0.0) + 1.0)


@dataclass(frozen=True)
class RobustScore:
    median: float
    mad: float
    scale: float
    z: float


def robust_z(value: float, baseline: Sequence[float]) -> RobustScore | None:
    """z = (x - median) / max(1.4826 * MAD, sqrt(median + 1)). None when there is no baseline."""
    if not baseline:
        return None
    med = median(baseline)
    m = mad(baseline, med)
    scale = max(MAD_TO_SIGMA * m, noise_floor(med))
    return RobustScore(median=med, mad=m, scale=scale, z=(value - med) / scale)


@dataclass(frozen=True)
class Ewma:
    mean: float
    std: float


def ewma(series: Sequence[float], alpha: float) -> Ewma | None:
    """Exponentially weighted mean and standard deviation (West's incremental update)."""
    if not series:
        return None
    if not 0 < alpha <= 1:
        raise ValueError("alpha must be in (0, 1]")
    mean = float(series[0])
    var = 0.0
    for x in series[1:]:
        diff = x - mean
        incr = alpha * diff
        mean += incr
        var = (1 - alpha) * (var + diff * incr)
    return Ewma(mean=mean, std=math.sqrt(max(var, 0.0)))


def ewma_z(value: float, e: Ewma) -> float:
    return (value - e.mean) / max(e.std, noise_floor(e.mean))


def seasonal_baseline(get: Callable[[int], float | None], t: int, season: int, periods: int, half_window: int) -> list[float]:
    """Values at the same phase of previous seasons: t - k*season + j for k in 1..periods, |j| <= half_window.

    `get(i)` returns the count in bucket index i, or None when no data can exist there (before the
    signature was first seen / outside retention); those points are skipped rather than read as zero."""
    out: list[float] = []
    for k in range(1, periods + 1):
        for j in range(-half_window, half_window + 1):
            v = get(t - k * season + j)
            if v is not None:
                out.append(v)
    return out


@dataclass(frozen=True)
class SpikeParams:
    z_threshold: float = 6.0
    ewma_threshold: float = 4.0
    min_volume: int = 20
    min_ratio: float = 3.0
    ewma_alpha: float = 0.3


@dataclass(frozen=True)
class SpikeVerdict:
    is_spike: bool
    observed: float
    expected: float
    z: float
    ewma_z: float
    ewma_mean: float
    mad: float
    reason: str


def spike_verdict(
    observed: float, baseline: Sequence[float], recent: Sequence[float], p: SpikeParams, continuing: bool = False
) -> SpikeVerdict | None:
    """The spike rule. A bucket is a spike only if *all* of the following hold:

    1. volume guard:   observed >= min_volume (a 0 -> 3 jump is noise, not an incident)
    2. ratio guard:    observed >= min_ratio * max(expected, 1)
    3. robust z:       (observed - median) / scale >= z_threshold over the baseline
    4. EWMA z:         observed is also far above the exponentially weighted recent level, so a
                       slowly rising trend the median hasn't caught up with doesn't fire. Skipped when
                       `continuing` (the previous buckets were already a spike): the EWMA has absorbed
                       the spike itself, and the robust median has not, so it is the right judge there.

    `baseline` is the comparison set (sliding window or seasonal); `recent` is the sliding window in
    time order used for the EWMA. Returns None when there is not enough history to judge.
    """
    rz = robust_z(observed, baseline)
    e = ewma(recent, p.ewma_alpha) if recent else None
    if rz is None or e is None:
        return None
    ez = ewma_z(observed, e)
    expected = rz.median
    checks = [
        (observed >= p.min_volume, f"volume {observed:g} < {p.min_volume}"),
        (observed >= p.min_ratio * max(expected, 1.0), f"ratio {observed / max(expected, 1.0):.1f}x < {p.min_ratio:g}x"),
        (rz.z >= p.z_threshold, f"robust z {rz.z:.1f} < {p.z_threshold:g}"),
        (continuing or ez >= p.ewma_threshold, f"EWMA z {ez:.1f} < {p.ewma_threshold:g}"),
    ]
    failed = [msg for ok, msg in checks if not ok]
    return SpikeVerdict(
        is_spike=not failed,
        observed=observed,
        expected=expected,
        z=rz.z,
        ewma_z=ez,
        ewma_mean=e.mean,
        mad=rz.mad,
        reason="spike" if not failed else failed[0],
    )


def pearson(a: Sequence[float], b: Sequence[float]) -> float | None:
    """Correlation of two equally long series; None when either is constant."""
    n = min(len(a), len(b))
    if n < 3:
        return None
    a, b = a[:n], b[:n]
    ma, mb = sum(a) / n, sum(b) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True))
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va == 0 or vb == 0:
        return None
    return cov / math.sqrt(va * vb)
