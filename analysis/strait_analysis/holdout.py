"""発行時点ごとの日次予測を採点し、選んだ期間を訓練に使った日を示す。"""

from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction
from typing import Literal

from .evaluation_comparison import (
    ComparedEvaluation, DailyScore, EvaluationChoice, ForecastAccuracy,
    _issue_for, _read_selected, _selection_input,
)
from .evaluation_history import HistoryRead
from .forecast import Prediction
from .observations import Scope, Series


@dataclass(frozen=True, repr=False)
class Accuracy:
    planned_days: int
    scored_days: int
    unscored_reasons: tuple[tuple[str, int], ...]
    baseline_mae: Fraction | None
    candidate_mae: Fraction | None
    training_provisional: bool | None
    actuals_provisional: bool | None

    @property
    def unscored_days(self) -> int:
        return self.planned_days - self.scored_days

    @property
    def comparison(self) -> ForecastAccuracy | None:
        if self.scored_days == 0:
            return None
        return ForecastAccuracy(
            self.candidate_mae - self.baseline_mae,
            self.training_provisional or self.actuals_provisional,
        )


@dataclass(frozen=True, repr=False)
class PeriodResult:
    evaluation: ComparedEvaluation
    daily_scores: tuple[DailyScore, ...]
    accuracy: Accuracy
    baseline_reused_days: tuple[date, ...]
    candidate_reused_days: tuple[date, ...]


@dataclass(frozen=True, repr=False)
class HoldoutReport:
    periods: tuple[PeriodResult, ...]
    rolling: Accuracy | None
    hold_reason: Literal["overlapping_periods"] | None

    @property
    def unused_for_training(self) -> bool:
        return not any(p.baseline_reused_days or p.candidate_reused_days for p in self.periods)

    @property
    def holdout(self) -> Accuracy | None:
        return self.rolling if self.unused_for_training else None


def _read_versions(
    scope: Scope, series: Series, choices: Sequence[EvaluationChoice], *, now: datetime, read: HistoryRead,
) -> tuple[ComparedEvaluation, ...]:
    selections = tuple(_selection_input(choice) for choice in choices)
    issues = set()
    for key, digest in selections:
        issue = _issue_for(key)
        if digest is None or issue.scope != scope or issue in issues:
            raise PermissionError("daily history unavailable")
        issues.add(issue)
    if not selections:
        raise ValueError("expected selected evaluations")

    versions = []
    methods = set()
    scoring = set()
    for key, digest in selections:
        result = _read_selected(key, digest, now=now, read=read)
        prediction = result.plan.prediction
        if prediction.baseline is not None and prediction.candidate is not None:
            methods.add((prediction.baseline.method, prediction.candidate.method))
        if result.accuracy is not None:
            scoring.add(result.accuracy.method)
        if result.actuals.series != series or len(methods) > 1 or len(scoring) > 1:
            raise PermissionError("daily history unavailable")
        versions.append(ComparedEvaluation(key, result))
    return tuple(versions)


def _unscored(version: ComparedEvaluation) -> Counter[str]:
    result = version.review
    actuals = result.actuals
    if result.accuracy is None:
        return Counter(at_issue=actuals.period.length)
    if result.accuracy.reason == "forecast_unavailable":
        return Counter(forecast_unavailable=actuals.period.length)
    counts = Counter(row.state for row in actuals.observations if row.state != "measured")
    absent = actuals.period.length - len(actuals.observations)
    if absent:
        counts["no_observation"] = absent
    return counts


def _accuracy(entries: Sequence[tuple[ComparedEvaluation, tuple[DailyScore, ...]]]) -> Accuracy:
    planned = scored = 0
    reasons = Counter()
    baseline = candidate = Fraction(0)
    training_provisional = actuals_provisional = False
    for version, scores in entries:
        planned += version.review.plan.period.length
        reasons.update(_unscored(version))
        if not scores:
            continue
        prediction = version.review.plan.prediction
        training_provisional |= any(
            row.finality == "provisional"
            for method in (prediction.baseline, prediction.candidate)
            for row in method.training_observations
        )
        for score in scores:
            scored += 1
            baseline += score.baseline_error
            candidate += score.candidate_error
            actuals_provisional |= score.actual.finality == "provisional"
    return Accuracy(
        planned, scored, tuple(sorted(reasons.items())),
        baseline / scored if scored else None, candidate / scored if scored else None,
        training_provisional if scored else None, actuals_provisional if scored else None,
    )


def evaluate_holdout(
    scope: Scope, series: Series, choices: Sequence[EvaluationChoice], *, now: datetime, read: HistoryRead,
) -> HoldoutReport:
    """選択順を保ち、重なる評価期間は合算せず、訓練との交差は未採点も含めて調べる。"""
    versions = _read_versions(scope, series, choices, now=now, read=read)
    starts = sorted(version.review.plan.period.start for version in versions)
    ends = sorted(version.review.plan.period.end for version in versions)

    def reused_days(method: Prediction | None) -> tuple[date, ...]:
        if method is None:
            return ()
        # 当日までに始まった期間が、前日までに終わった期間より多ければ期間内。
        return tuple(
            row.day for row in method.training_observations
            if bisect_right(starts, row.day) > bisect_left(ends, row.day)
        )

    entries = tuple((v, tuple(v._scores_by_day().values())) for v in versions)
    periods = []
    for version, scores in entries:
        issued = version.review.plan.prediction
        periods.append(PeriodResult(
            version, scores, _accuracy(((version, scores),)),
            reused_days(issued.baseline), reused_days(issued.candidate),
        ))
    if any(start <= end for start, end in zip(starts[1:], ends)):
        return HoldoutReport(tuple(periods), None, "overlapping_periods")
    return HoldoutReport(tuple(periods), _accuracy(entries), None)
