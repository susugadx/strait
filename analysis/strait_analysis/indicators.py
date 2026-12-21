"""統計と、観測を根拠にした比較・試算を計算する。"""

from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from statistics import mean, median, pstdev, pvariance
from typing import Literal

from .observations import Snapshot, require_number, result_number


@dataclass(frozen=True)
class Summary:
    snapshot: Snapshot
    measured_count: int
    estimated_count: int
    missing_count: int
    minimum: int | float | None
    maximum: int | float | None
    mean: float | None
    median: float | None
    population_stdev: float | None
    kind: str = "observed_summary"
    method: str = "daily_descriptive_v1"


def _spread(values: tuple[Fraction, ...]) -> float:
    spread = pstdev(values)
    if spread == 0 and any(value != values[0] for value in values):
        raise ValueError("result outside numeric range")
    return spread


def summarize(snapshot: Snapshot) -> Summary:
    values = tuple(row.value for row in snapshot.measured)
    exact = tuple(map(Fraction, values))
    estimated = sum(row.state == "estimated" for row in snapshot.observations)
    return Summary(
        snapshot=snapshot,
        measured_count=len(values),
        estimated_count=estimated,
        missing_count=snapshot.period.length - len(values) - estimated,
        minimum=min(values, default=None),
        maximum=max(values, default=None),
        mean=result_number(mean(exact)) if exact else None,
        median=result_number(median(exact)) if exact else None,
        population_stdev=_spread(exact) if exact else None,
    )


@dataclass(frozen=True)
class Anomaly:
    snapshot: Snapshot
    status: Literal["normal", "anomaly", "pending"]
    baseline_mean: float | None = None
    baseline_stdev: float | None = None
    reason: str | None = None
    baseline_days: int = 0
    method: str = "preceding_days_3sigma_v1"


def detect_anomaly(snapshot: Snapshot) -> Anomaly:
    rows = snapshot.measured
    if not rows or rows[-1].day != snapshot.period.end:
        return Anomaly(snapshot, "pending", reason="latest_actual_unavailable")
    # 最終日の直前から、欠測や推計をまたがない範囲を選ぶ。
    start = len(rows) - 1
    while start and rows[start].day - rows[start - 1].day == timedelta(days=1):
        start -= 1
    historical = tuple(Fraction(row.value) for row in rows[start:-1])
    if len(historical) < 3:
        return Anomaly(snapshot, "pending", reason="insufficient_baseline", baseline_days=len(historical))
    center = mean(historical)
    # 表示用の丸めに左右されないよう、平方根を取る前の分散で比較する。
    distance = Fraction(rows[-1].value) - center
    outside = distance**2 > 9 * pvariance(historical, mu=center)
    return Anomaly(
        snapshot, "anomaly" if outside else "normal", result_number(center), _spread(historical),
        baseline_days=len(historical),
    )


@dataclass(frozen=True)
class RelativeDemand:
    target: Snapshot
    reference: Snapshot
    ratio: float | None
    reason: str | None = None
    kind: str = "relative_proxy"
    method: str = "matched_observed_totals_v1"


def compare_demand(target: Snapshot, reference: Snapshot) -> RelativeDemand:
    left, right = target.series, reference.series
    if (
        target.scope != reference.scope or target.period != reference.period
        or target.as_of != reference.as_of
        or (left.metric, left.unit, left.source) != (right.metric, right.unit, right.source)
        or left.term == right.term
    ):
        raise ValueError("comparison requires distinct terms and comparable observations")
    if left.metric not in ("search_volume", "site_impressions") or left.unit != "count":
        return RelativeDemand(target, reference, None, "unsupported_demand_measure")
    observed_target, observed_reference = target.measured, reference.measured
    if len(observed_target) != target.period.length or len(observed_reference) != reference.period.length:
        return RelativeDemand(target, reference, None, "incomplete_observations")
    if any(row.value < 0 for row in (*observed_target, *observed_reference)):
        raise ValueError("demand proxy requires nonnegative observations")
    denominator = sum(Fraction(row.value) for row in observed_reference)
    if not denominator:
        return RelativeDemand(target, reference, None, "zero_reference")
    numerator = sum(Fraction(row.value) for row in observed_target)
    return RelativeDemand(target, reference, result_number(numerator / denominator))


@dataclass(frozen=True)
class TrafficEstimate:
    snapshot: Snapshot
    starts_on: date
    days: int
    visibility_share: float
    click_through_rate: float
    expected_clicks: float | None
    reason: str | None = None
    kind: str = "scenario_estimate"
    method: str = "observed_search_volume_share_ctr_v1"


def estimate_search_traffic(
    snapshot: Snapshot, *, days: int, visibility_share: float, click_through_rate: float
) -> TrafficEstimate:
    if type(days) is not int or days <= 0:
        raise ValueError("expected positive forecast days")
    for rate in (visibility_share, click_through_rate):
        require_number(rate)
        if not 0 <= rate <= 1:
            raise ValueError("expected rate between 0 and 1")

    if days > (date.max - snapshot.as_of.date()).days:
        raise ValueError("forecast exceeds calendar range")
    starts_on = snapshot.as_of.date() + timedelta(days=1)
    parameters = snapshot, starts_on, days, visibility_share, click_through_rate
    if (snapshot.series.metric, snapshot.series.unit) != ("search_volume", "count"):
        return TrafficEstimate(*parameters, None, "search_volume_unavailable")
    observed = snapshot.measured
    if len(observed) != snapshot.period.length:
        return TrafficEstimate(*parameters, None, "incomplete_observations")
    if any(row.value < 0 for row in observed):
        raise ValueError("search volume requires nonnegative observations")
    per_day = mean(Fraction(row.value) for row in observed)
    clicks = per_day * days * Fraction(visibility_share) * Fraction(click_through_rate)
    return TrafficEstimate(*parameters, result_number(clicks))
