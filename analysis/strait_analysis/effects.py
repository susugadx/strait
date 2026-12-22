"""発行時に決めた件数目標と予測を、同じ時点の実施記録・観測で振り返る。"""

from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from .forecast import Evaluation, Forecast, evaluate, forecast
from .observations import Evidence, Period, Scope, Snapshot, fixed_utc, require_text


def _require_count(value: int) -> None:
    if type(value) is not int or value < 0:
        raise ValueError("expected nonnegative integer")


def _check_counts(snapshot: Snapshot) -> None:
    if snapshot.series.unit != "count":
        raise ValueError("expected additive counts")
    for row in snapshot.measured:
        _require_count(row.value)


@dataclass(frozen=True)
class Plan:
    proposal: Evidence
    history: Snapshot
    period: Period
    goal: int
    reference_term: str | None = None
    prediction: Forecast = field(init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.proposal, Evidence) or not isinstance(self.history, Snapshot):
            raise ValueError("expected proposal revision and history")
        if not isinstance(self.period, Period) or self.period.end == date.max:
            raise ValueError("expected period with a representable deadline")
        _require_count(self.goal)
        _check_counts(self.history)
        if self.reference_term is not None:
            require_text(self.reference_term)
            if self.reference_term == self.history.series.term:
                raise ValueError("expected a distinct reference term")
        object.__setattr__(self, "prediction", forecast(self.history, self.period))

    @property
    def due_at(self) -> datetime:
        return datetime.combine(self.period.end + timedelta(days=1), time.min, timezone.utc)


@dataclass(frozen=True)
class Effort:
    processing_yen: int | None = None
    minutes: int | None = None
    reworks: int | None = None

    def __post_init__(self) -> None:
        for value in (self.processing_yen, self.minutes, self.reworks):
            if value is not None:
                _require_count(value)


@dataclass(frozen=True)
class Execution:
    """指定時点の記録。未実施も明示し、記録がないことから推定しない。"""

    scope: Scope
    proposal: Evidence
    evidence: Evidence
    as_of: datetime
    status: Literal["not_started", "failed", "implemented"]
    attempted_at: datetime | None
    seasonality: str
    parallel_actions: str
    baseline: Effort = Effort()
    candidate: Effort = Effort()

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope) or not isinstance(self.proposal, Evidence):
            raise ValueError("expected execution scope and proposal revision")
        if not isinstance(self.evidence, Evidence):
            raise ValueError("expected execution evidence")
        if not isinstance(self.baseline, Effort) or not isinstance(self.candidate, Effort):
            raise ValueError("expected recorded effort")
        require_text(self.seasonality)
        require_text(self.parallel_actions)
        object.__setattr__(self, "as_of", fixed_utc(self.as_of))
        if self.status == "not_started":
            if self.attempted_at is not None:
                raise ValueError("unexpected attempt")
        elif self.status in ("failed", "implemented"):
            object.__setattr__(self, "attempted_at", fixed_utc(self.attempted_at))
            if self.attempted_at > self.as_of:
                raise ValueError("future attempt")
        else:
            raise ValueError("unknown execution status")


def _difference(value: int | None, baseline: int | None) -> int | None:
    if value is None or baseline is None:
        return None
    return value - baseline


@dataclass(frozen=True)
class Review:
    plan: Plan
    execution: Execution
    actuals: Snapshot
    reference: Snapshot | None
    accuracy: Evaluation | None
    status: Literal["not_started", "failed", "waiting", "missing", "below_goal", "achieved"] | None
    outcome: int | None = None
    reference_outcome: int | None = None
    reason: str | None = None
    method: str = "matched_daily_counts_v1"

    @property
    def outcome_difference(self) -> int | None:
        return _difference(self.outcome, self.reference_outcome)

    @property
    def effort_differences(self) -> dict[str, int | None]:
        baseline, candidate = self.execution.baseline, self.execution.candidate
        return {
            "processing_yen": _difference(candidate.processing_yen, baseline.processing_yen),
            "minutes": _difference(candidate.minutes, baseline.minutes),
            "reworks": _difference(candidate.reworks, baseline.reworks),
        }


def _check_inputs(plan: Plan, execution: Execution, actuals: Snapshot, reference: Snapshot | None) -> None:
    if not isinstance(plan, Plan) or not isinstance(execution, Execution) or not isinstance(actuals, Snapshot):
        raise ValueError("expected plan, execution and actuals")
    if (
        execution.scope != plan.history.scope or execution.proposal != plan.proposal
        or actuals.scope != plan.history.scope or actuals.series != plan.history.series
        or actuals.period != plan.period or actuals.as_of != execution.as_of
        or actuals.as_of < plan.history.as_of
    ):
        raise ValueError("mismatched review scope, revision, series, period or cutoff")
    _check_counts(actuals)
    if reference is None:
        return
    if (
        plan.reference_term is None or not isinstance(reference, Snapshot) or reference.scope != actuals.scope
        or reference.series != replace(actuals.series, term=plan.reference_term)
        or reference.period != actuals.period or reference.as_of != actuals.as_of
    ):
        raise ValueError("mismatched reference")
    sources = {row.evidence.source_id for row in (*plan.history.observations, *actuals.observations)}
    if any(row.evidence.source_id in sources for row in reference.observations):
        raise ValueError("reference reuses target evidence")
    _check_counts(reference)


def review(
    plan: Plan, execution: Execution, actuals: Snapshot, reference: Snapshot | None = None
) -> Review:
    _check_inputs(plan, execution, actuals, reference)
    accuracy = evaluate(plan.prediction, actuals) if actuals.as_of > plan.history.as_of else None
    inputs = plan, execution, actuals, reference, accuracy
    if execution.attempted_at is not None and execution.attempted_at < plan.history.as_of:
        return Review(*inputs, None, reason="attempt_before_issue")
    if execution.status != "implemented":
        return Review(*inputs, execution.status)

    # 途中で始めた日を全日分としない。期間がずれたら実施の事実だけを残す。
    start = datetime.combine(plan.period.start, time.min, timezone.utc)
    if not timedelta(0) <= start - execution.attempted_at < timedelta(days=1):
        return Review(*inputs, None, reason="execution_period_mismatch")
    if actuals.as_of < plan.due_at:
        return Review(*inputs, "waiting")
    if len(actuals.measured) != plan.period.length:
        return Review(*inputs, "missing")
    outcome = sum(row.value for row in actuals.measured)
    comparison = None
    if reference is not None and len(reference.measured) == plan.period.length:
        comparison = sum(row.value for row in reference.measured)
    status = "achieved" if outcome >= plan.goal else "below_goal"
    return Review(*inputs, status, outcome, comparison)


def _outcome_checks(result: Review) -> tuple[str, ...]:
    if result.reason == "attempt_before_issue":
        return ("提案の発行時刻と実施記録の対応を確認する。",)
    if result.status is None:
        return ("施策の達否は保留し、実施時刻に合わせて観測期間を見直す。",)
    if result.status == "not_started":
        return ("効果は不明。実施の可否と予定を確認する。",)
    if result.status == "failed":
        return ("効果は不明。実施が失敗した工程を確認する。",)
    if result.status == "waiting":
        return ("確認期日まで観測を続ける。",)
    if result.status == "missing":
        return ("実測が欠けた日の取得状況を調べ、再採点する。",)

    checks = ["季節性と並行施策を照合し、別の期間で再検証する。"]
    if result.status == "below_goal":
        checks.append("期間合計と目標の差を調べる。")
    if result.plan.reference_term is not None:
        if result.outcome_difference is None:
            checks.append("同じ期間の比較対象の実測をそろえる。")
        elif result.outcome_difference < 0:
            checks.append("比較対象より件数が少ない理由を、対象ごとの条件から調べる。")
    return tuple(checks)


def _prediction_checks(result: Review) -> tuple[str, ...]:
    prediction = result.plan.prediction
    checks = []
    if prediction.missing_recent_actuals:
        checks.append("発行前の連続した3日分の実測を確認する。")
    if prediction.start_too_late:
        checks.append("次回は発行から評価開始までが24時間未満になるよう日程を見直す。")
    if result.accuracy is not None and result.accuracy.candidate_worse:
        checks.append("実測のある日で予測誤差が基準より大きいため、別の期間で基準手法と再比較する。")
    return tuple(checks)


def _effort_checks(result: Review) -> tuple[str, ...]:
    checks = []
    labels = {"processing_yen": "処理費", "minutes": "作業時間", "reworks": "手直し回数"}
    for key, difference in result.effort_differences.items():
        if difference is None:
            checks.append(f"{labels[key]}の記録をそろえる。")
        elif difference > 0:
            checks.append(f"基準より{labels[key]}が増えた工程を調べる。")
    return tuple(checks)


def suggest_next(result: Review) -> tuple[str, ...]:
    """施策の達否、予定した期間の予測、作業の負担をそれぞれの記録から確認する。"""
    return _outcome_checks(result) + _prediction_checks(result) + _effort_checks(result)
