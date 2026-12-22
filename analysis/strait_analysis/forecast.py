"""予測を固定し、後から届いた実測で同じ評価期間を採点する。"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from fractions import Fraction
from statistics import mean
from time import perf_counter_ns

from .observations import Observation, Period, Snapshot, result_number


@dataclass(frozen=True)
class Prediction:
    method: str
    training_observations: tuple[Observation, ...]
    daily_value: Fraction
    elapsed_ns: int


@dataclass(frozen=True)
class Forecast:
    history: Snapshot
    period: Period
    baseline: Prediction | None = None
    candidate: Prediction | None = None
    reason: str | None = None
    kind: str = "forecast"
    missing_recent_actuals: bool = False
    start_too_late: bool = False


def _fit(method: str, training: tuple[Observation, ...]) -> Prediction:
    started = perf_counter_ns()
    # 採点前に大きな整数や平均の端数を丸めると、同じ実測でも誤差が生じる。
    value = mean(Fraction(row.value) for row in training)
    return Prediction(method, training, value, perf_counter_ns() - started)


def forecast(history: Snapshot, period: Period) -> Forecast:
    forecast_start = datetime.combine(period.start, time.min, timezone.utc)
    if history.period.end >= period.start or history.as_of > forecast_start:
        raise ValueError("forecast history and availability must precede the evaluation period")

    last_three = history.measured[-3:]
    missing_recent_actuals = (
        history.as_of.date() - history.period.end != timedelta(days=1)
        or len(last_three) != 3
        or last_three[-1].day != history.period.end
        or last_three[-1].day - last_three[0].day != timedelta(days=2)
    )
    start_too_late = forecast_start - history.as_of >= timedelta(days=1)
    if missing_recent_actuals or start_too_late:
        # 既存の保留理由を保ち、同時に起き得る二つの不足を発行時点で区別する。
        return Forecast(
            history, period, reason="three_latest_actuals_required",
            missing_recent_actuals=missing_recent_actuals, start_too_late=start_too_late,
        )
    return Forecast(
        history,
        period,
        baseline=_fit("last_observed_value_v1", last_three[-1:]),
        candidate=_fit("three_day_observed_mean_v1", last_three),
    )


@dataclass(frozen=True)
class Error:
    method: str
    mean_absolute_error: float
    scored_days: int
    elapsed_ns: int


@dataclass(frozen=True)
class Evaluation:
    forecast: Forecast
    actuals: Snapshot
    unscored_days: int
    baseline: Error | None = None
    candidate: Error | None = None
    reason: str | None = None
    method: str = "matched_daily_mae_v1"
    candidate_worse: bool | None = None


def _score(prediction: Prediction, observed: tuple[Observation, ...]) -> tuple[Error, Fraction]:
    started = perf_counter_ns()
    error = mean(abs(Fraction(row.value) - prediction.daily_value) for row in observed)
    return Error(prediction.method, result_number(error), len(observed), perf_counter_ns() - started), error


def evaluate(prediction: Forecast, actuals: Snapshot) -> Evaluation:
    if (
        actuals.scope != prediction.history.scope or actuals.series != prediction.history.series
        or actuals.period != prediction.period or actuals.as_of <= prediction.history.as_of
    ):
        raise ValueError("evaluation requires the same forecast scope, series and period at a later cutoff")
    if prediction.baseline is None or prediction.candidate is None:
        return Evaluation(prediction, actuals, actuals.period.length, reason="forecast_unavailable")
    observed = actuals.measured
    if not observed:
        return Evaluation(prediction, actuals, actuals.period.length, reason="actuals_unavailable")
    baseline, baseline_error = _score(prediction.baseline, observed)
    candidate, candidate_error = _score(prediction.candidate, observed)
    # 表示用の浮動小数点では区別できない差も、同じ実測日の採点値で判定する。
    return Evaluation(
        prediction,
        actuals,
        actuals.period.length - len(observed),
        baseline=baseline,
        candidate=candidate,
        candidate_worse=candidate_error > baseline_error,
    )
