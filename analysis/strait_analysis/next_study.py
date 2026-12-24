"""許可された振り返りと選んだ根拠から、次の実験の下書きを作る。"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Literal

from .effects import Effort, Execution, Plan, Review, review, suggest_next
from .forecast import Error, Evaluation, Forecast
from .observations import Evidence, Period, Scope, Series, Snapshot, fixed_utc, require_text


@dataclass(frozen=True)
class SnapshotVersion:
    series: Series
    period: Period
    as_of: datetime
    observations: tuple[tuple[date, Evidence, datetime], ...]

    @classmethod
    def from_snapshot(cls, snapshot: Snapshot) -> "SnapshotVersion":
        versions = tuple((row.day, row.evidence, row.available_at) for row in snapshot.observations)
        return cls(snapshot.series, snapshot.period, snapshot.as_of, versions)


@dataclass(frozen=True)
class EvaluationVersion:
    scope: Scope
    proposal: Evidence
    execution: Evidence
    history: SnapshotVersion
    actuals: SnapshotVersion
    reference: SnapshotVersion | None
    method: str


@dataclass(frozen=True)
class KnowledgeVersion:
    scope: Scope
    evidence: Evidence
    available_at: datetime
    kind: Literal["public_research", "same_work_case"]

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope) or not isinstance(self.evidence, Evidence):
            raise ValueError("expected knowledge scope and revision")
        if self.kind not in ("public_research", "same_work_case"):
            raise ValueError("unsupported knowledge kind")
        object.__setattr__(self, "available_at", fixed_utc(self.available_at))


@dataclass(frozen=True)
class SelectedKnowledge:
    """本人が選んだ1版の要点、試す変更1項目、確かめる仮説。"""

    version: KnowledgeVersion
    finding: str
    trial_change: str
    hypothesis: str

    def __post_init__(self) -> None:
        if not isinstance(self.version, KnowledgeVersion):
            raise ValueError("expected selected knowledge revision")
        require_text(self.finding)
        require_text(self.trial_change)
        require_text(self.hypothesis)


def _without_timings[T: (Forecast, Evaluation)](pair: T) -> T:
    # 発行済みの予測も採点結果も、計測所要時間だけが異なる場合は同じものとして扱う。
    baseline = None if pair.baseline is None else replace(pair.baseline, elapsed_ns=0)
    candidate = None if pair.candidate is None else replace(pair.candidate, elapsed_ns=0)
    return replace(pair, baseline=baseline, candidate=candidate)


@dataclass(frozen=True)
class EvaluationInputs:
    """許可を返す側が正本から取得する発行条件・発行済み予測と採点入力。"""

    proposal: Evidence
    history: Snapshot
    period: Period
    goal: int
    reference_term: str | None
    prediction: Forecast
    execution: Execution
    actuals: Snapshot
    reference: Snapshot | None

    @classmethod
    def from_review(cls, original: Review) -> "EvaluationInputs":
        plan = original.plan
        return cls(
            plan.proposal, plan.history, plan.period, plan.goal, plan.reference_term,
            _without_timings(plan.prediction), original.execution, original.actuals, original.reference,
        )


@dataclass(frozen=True)
class StudyPermission:
    source: EvaluationVersion | KnowledgeVersion
    use: Literal["next_study"]
    checked_at: datetime
    valid_until: datetime | None
    evaluation_inputs: EvaluationInputs | None = field(default=None, repr=False)


StudyAccess = Callable[
    [EvaluationVersion, KnowledgeVersion, datetime],
    tuple[StudyPermission, StudyPermission] | None,
]


@dataclass(frozen=True)
class ForecastScore:
    method: str
    mean_absolute_error: float

    @classmethod
    def from_error(cls, error: Error | None) -> "ForecastScore | None":
        return None if error is None else cls(error.method, error.mean_absolute_error)


@dataclass(frozen=True)
class EvaluationFacts:
    status: str | None
    goal: int
    outcome: int | None
    reference_outcome: int | None
    outcome_provisional: bool | None
    reference_provisional: bool | None
    forecast_score_provisional: bool | None
    scored_days: int
    baseline_score: ForecastScore | None
    candidate_score: ForecastScore | None
    baseline_effort: Effort
    candidate_effort: Effort
    candidate_forecast_worse: bool | None
    seasonality: str
    parallel_actions: str

    @property
    def includes_provisional(self) -> bool:
        return any((self.outcome_provisional, self.reference_provisional, self.forecast_score_provisional))

    @classmethod
    def from_review(cls, result: Review) -> "EvaluationFacts":
        def total_provisional(snapshot: Snapshot | None, total: int | None) -> bool | None:
            if total is None or snapshot is None:
                return None
            return any(row.finality == "provisional" for row in snapshot.measured)

        # 期間合計を保留しても、予測の採点には実測済みの日を使う。
        score = result.accuracy
        provisional = None
        scored_days = 0
        if score is not None and score.candidate is not None:
            scored_days = score.candidate.scored_days
            provisional = any(row.finality == "provisional" for row in score.actuals.measured) or any(
                row.finality == "provisional"
                for prediction in (score.forecast.baseline, score.forecast.candidate)
                if prediction is not None
                for row in prediction.training_observations
            )
        return cls(
            status=result.status, goal=result.plan.goal, outcome=result.outcome,
            reference_outcome=result.reference_outcome,
            outcome_provisional=total_provisional(result.actuals, result.outcome),
            reference_provisional=total_provisional(result.reference, result.reference_outcome),
            forecast_score_provisional=provisional, scored_days=scored_days,
            baseline_score=None if score is None else ForecastScore.from_error(score.baseline),
            candidate_score=None if score is None else ForecastScore.from_error(score.candidate),
            baseline_effort=result.execution.baseline, candidate_effort=result.execution.candidate,
            candidate_forecast_worse=None if score is None else score.candidate_worse,
            seasonality=result.execution.seasonality, parallel_actions=result.execution.parallel_actions,
        )


@dataclass(frozen=True)
class StudyDraft:
    evaluation: EvaluationVersion
    knowledge: KnowledgeVersion
    facts: EvaluationFacts
    finding: str
    trial_change: str
    hypothesis: str
    period: Period
    comparison_conditions: tuple[str, ...]
    hold_reason: str | None
    next_checks: tuple[str, ...]


def _matches(
    grant: StudyPermission, source: EvaluationVersion | KnowledgeVersion, now: datetime,
) -> bool:
    return (
        isinstance(grant, StudyPermission)
        and grant.source == source
        and grant.use == "next_study"
        and grant.valid_until is not None
        and fixed_utc(grant.checked_at) == now < fixed_utc(grant.valid_until)
    )


def _require_use(
    allowed: StudyAccess, evaluation: EvaluationVersion, knowledge: KnowledgeVersion, now: datetime,
    result: Review,
) -> None:
    try:
        grants = allowed(evaluation, knowledge, now)
        if grants is not None:
            evaluation_grant, knowledge_grant = grants
            if (
                _matches(evaluation_grant, evaluation, now)
                and _matches(knowledge_grant, knowledge, now)
                and isinstance(evaluation_grant.evaluation_inputs, EvaluationInputs)
                and evaluation_grant.evaluation_inputs == EvaluationInputs.from_review(result)
            ):
                return
    except Exception:
        # 照合先の失敗も、資料の識別子や本文を含む例外を返さず拒否する。
        pass
    raise PermissionError("study sources unavailable")


def _without_elapsed_time(result: Review) -> Review:
    accuracy = result.accuracy
    if accuracy is None:
        return result
    return replace(result, accuracy=replace(
        _without_timings(accuracy), forecast=_without_timings(accuracy.forecast),
    ))


def _daily_review_inputs(result: Review) -> bool:
    # Review は復元時に各項目の型を検査しない。照会用の版を取り出す前に確認する。
    if not (
        isinstance(result, Review)
        and isinstance(result.plan, Plan)
        and isinstance(result.execution, Execution)
        and isinstance(result.actuals, Snapshot)
        and (result.reference is None or isinstance(result.reference, Snapshot))
        and (result.accuracy is None or isinstance(result.accuracy, Evaluation))
        and result.method == Review.method
    ):
        return False
    # ファイル由来の系列には別途 FileOrigin の照合が必要。
    return all(
        type(snapshot.series) is Series
        for snapshot in (result.plan.history, result.actuals, result.reference)
        if snapshot is not None
    )


def _require_consistent_review(result: Review) -> Review:
    try:
        checked = review(result.plan, result.execution, result.actuals, result.reference)
        if _without_elapsed_time(checked) == _without_elapsed_time(result):
            return checked
    except Exception:
        # 振り返りの結合を確認できない場合も、内部エラーや資料の内容を返さない。
        pass
    raise PermissionError("study sources unavailable")


def draft_next_study(
    scope: Scope, result: Review, selected: SelectedKnowledge, period: Period, *,
    now: datetime, allowed: StudyAccess,
) -> StudyDraft:
    """現在の改善用途の許可を両方確認し、この呼び出し限りの下書きを返す。"""
    now = fixed_utc(now)
    if (
        not isinstance(scope, Scope) or not isinstance(selected, SelectedKnowledge)
        or not _daily_review_inputs(result)
        or scope != result.plan.history.scope or scope != result.execution.scope
        or scope != result.actuals.scope or scope != selected.version.scope
        or (result.reference is not None and (
            scope != result.reference.scope or result.reference.as_of != result.actuals.as_of
        ))
        or not result.plan.history.as_of <= result.execution.as_of == result.actuals.as_of <= now
        or selected.version.available_at > now
    ):
        raise PermissionError("study sources unavailable")

    evaluation = EvaluationVersion(
        scope, result.plan.proposal, result.execution.evidence,
        SnapshotVersion.from_snapshot(result.plan.history), SnapshotVersion.from_snapshot(result.actuals),
        None if result.reference is None else SnapshotVersion.from_snapshot(result.reference), result.method,
    )
    _require_use(allowed, evaluation, selected.version, now, result)
    result = _require_consistent_review(result)
    # 日次計画の締切は最終日の翌日。
    if (
        not isinstance(period, Period) or period.end == date.max
        or period.start <= max(now.date(), result.plan.period.end)
    ):
        raise ValueError("expected a new future observation period")

    completed = result.status in ("achieved", "below_goal")
    facts = EvaluationFacts.from_review(result)
    return StudyDraft(
        evaluation, selected.version, facts, selected.finding, selected.trial_change, selected.hypothesis, period,
        (
            "候補では選んだ1項目を変え、対照では現行手順を続ける。",
            "同じ期間、指標定義、対象条件、取得方法、UTC の日付区切りで日別件数を記録する。",
            "曜日、季節性、並行施策と、両方の処理費・作業時間・手直し回数を記録する。",
        ),
        None if completed else result.reason or result.status or "evaluation_unavailable",
        suggest_next(result),
    )
