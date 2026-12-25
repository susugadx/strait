"""同じ発行の評価を選んで比較し、選択した1版から次の実験を考える。"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from fractions import Fraction
from hashlib import sha256
from typing import Literal

from .effects import Effort, Review
from .evaluation_history import HistoryKey, HistoryRead, _evaluation, encode_plan, read_evaluation
from .next_study import (
    EvaluationFacts, EvaluationInputs, EvaluationVersion, ForecastScore, KnowledgeVersion,
    SelectedKnowledge, StudyDraft, StudyPermission, draft_next_study,
)
from .observations import Observation, Period, Snapshot


@dataclass(frozen=True)
class DailyScore:
    actual: Observation = field(repr=False)
    baseline_prediction: Fraction = field(repr=False)
    candidate_prediction: Fraction = field(repr=False)

    @property
    def baseline_error(self) -> Fraction:
        return abs(Fraction(self.actual.value) - self.baseline_prediction)

    @property
    def candidate_error(self) -> Fraction:
        return abs(Fraction(self.actual.value) - self.candidate_prediction)

    @property
    def error_gap(self) -> Fraction:
        return self.candidate_error - self.baseline_error


@dataclass(frozen=True)
class ErrorDay:
    day: date
    left: DailyScore | None = field(repr=False)
    right: DailyScore | None = field(repr=False)


@dataclass(frozen=True)
class DailyGapChange:
    scores: ErrorDay
    gap_change: Fraction = field(repr=False)


@dataclass(frozen=True)
class ForecastAccuracy:
    mae_gap: Fraction = field(repr=False)
    provisional: bool

    @property
    def candidate_error_order(self) -> Literal["smaller", "equal", "larger"]:
        if self.mae_gap == 0:
            return "equal"
        return "smaller" if self.mae_gap < 0 else "larger"


def _mean_gap(scores: Collection[DailyScore]) -> Fraction:
    # 日ごとの絶対誤差の差の平均は、両手法の MAE の差になる。
    return sum((score.error_gap for score in scores), Fraction(0)) / len(scores)


@dataclass(frozen=True)
class AccuracyComparison:
    left: ForecastAccuracy
    right: ForecastAccuracy
    changed_days: tuple[DailyGapChange, ...] = field(repr=False)

    @property
    def mae_gap_change(self) -> Fraction:
        return self.right.mae_gap - self.left.mae_gap

    @property
    def decision_changed(self) -> bool:
        return self.left.candidate_error_order != self.right.candidate_error_order


@dataclass(frozen=True)
class ComparedEvaluation:
    key: HistoryKey
    review: Review = field(repr=False)

    @property
    def facts(self) -> EvaluationFacts:
        return EvaluationFacts.from_review(self.review)

    @property
    def _scored_rows(self) -> tuple[Observation, ...]:
        # 実測があっても、発行時に予測を保留した場合は採点していない。
        score = self.review.accuracy
        if score is None or score.baseline is None or score.candidate is None:
            return ()
        return score.actuals.measured

    def _scores_by_day(self) -> dict[date, DailyScore]:
        issued = self.review.plan.prediction
        return {
            row.day: DailyScore(row, issued.baseline.daily_value, issued.candidate.daily_value)
            for row in self._scored_rows
        }


@dataclass(frozen=True)
class MethodChange:
    processing_yen: int | None
    minutes: int | None
    reworks: int | None
    displayed_mae: float | None


@dataclass(frozen=True)
class DayChange:
    day: date
    left: Observation | None = field(repr=False)
    right: Observation | None = field(repr=False)

    @property
    def measured_change(self) -> int | None:
        if self.left is None or self.right is None:
            return None
        if self.left.state != "measured" or self.right.state != "measured":
            return None
        return self.right.value - self.left.value


def _day_changes(left: Snapshot | None, right: Snapshot | None) -> tuple[DayChange, ...]:
    a = {} if left is None else {row.day: row for row in left.observations}
    b = {} if right is None else {row.day: row for row in right.observations}
    return tuple(
        DayChange(day, a.get(day), b.get(day))
        for day in sorted(a.keys() | b.keys())
        if a.get(day) != b.get(day)
    )


@dataclass(frozen=True)
class EvaluationComparison:
    left: ComparedEvaluation
    right: ComparedEvaluation
    outcome_change: int | None
    reference_change: int | None
    baseline_change: MethodChange
    candidate_change: MethodChange
    score_hold: Literal["unscored", "different_days"] | None

    @property
    def actual_changes(self) -> tuple[DayChange, ...]:
        return _day_changes(self.left.review.actuals, self.right.review.actuals)

    @property
    def reference_changes(self) -> tuple[DayChange, ...]:
        return _day_changes(self.left.review.reference, self.right.review.reference)

    @property
    def error_days(self) -> tuple[ErrorDay, ...]:
        left, right = self.left._scores_by_day(), self.right._scores_by_day()
        return tuple(
            ErrorDay(day, left.get(day), right.get(day))
            for day in sorted(left.keys() | right.keys())
        )

    @property
    def accuracy_comparison(self) -> AccuracyComparison | None:
        if self.score_hold is not None:
            return None
        left, right = self.left._scores_by_day(), self.right._scores_by_day()
        changes = []
        for day, left_score in left.items():
            right_score = right[day]
            change = right_score.error_gap - left_score.error_gap
            if change != 0:
                changes.append(DailyGapChange(ErrorDay(day, left_score, right_score), change))
        return AccuracyComparison(
            ForecastAccuracy(_mean_gap(left.values()), self.left.facts.forecast_score_provisional),
            ForecastAccuracy(_mean_gap(right.values()), self.right.facts.forecast_score_provisional),
            tuple(changes),
        )


def _change(left: int | None, right: int | None) -> int | None:
    return None if left is None or right is None else right - left


def _method_change(
    left: Effort, right: Effort, left_score: ForecastScore | None, right_score: ForecastScore | None,
    comparable: bool,
) -> MethodChange:
    # 表示値の差から優劣を決めない。各版の丸め前の判定は facts に残る。
    mae = None
    if comparable and left_score is not None and right_score is not None:
        mae = right_score.mean_absolute_error - left_score.mean_absolute_error
    return MethodChange(
        _change(left.processing_yen, right.processing_yen), _change(left.minutes, right.minutes),
        _change(left.reworks, right.reworks), mae,
    )


def _issue_for(key: HistoryKey) -> HistoryKey:
    if type(key) is not HistoryKey or key.evaluation is None:
        raise PermissionError("daily history unavailable")
    return replace(key, evaluation=None)


def _check_selection(issue: HistoryKey, keys: tuple[HistoryKey, ...]) -> None:
    if type(issue) is not HistoryKey or issue.evaluation is not None:
        raise PermissionError("daily history unavailable")
    if any(_issue_for(key) != issue for key in keys) or len(set(keys)) != len(keys):
        raise PermissionError("daily history unavailable")


def _read_same_issue(
    issue: HistoryKey, keys: tuple[HistoryKey, ...], *, now: datetime, read: HistoryRead,
) -> tuple[ComparedEvaluation, ...]:
    _check_selection(issue, keys)
    issued_content = None
    versions = []
    for key in keys:
        review = read_evaluation(key, now=now, read=read)
        content = encode_plan(issue, review.plan)
        if issued_content is not None and content != issued_content:
            raise PermissionError("daily history unavailable")
        issued_content = content
        versions.append(ComparedEvaluation(key, review))
    return tuple(versions)


@dataclass(frozen=True)
class EvaluationChoice:
    key: HistoryKey
    as_of: datetime
    execution_status: Literal["not_started", "failed", "implemented"]
    status: str | None
    goal: int
    outcome: int | None
    outcome_provisional: bool | None
    forecast_score_provisional: bool | None
    scored_days: int


def _evaluation_digest(key: HistoryKey, result: Review) -> bytes:
    return sha256(_evaluation(key, result)).digest()


def _selection_input(selection: HistoryKey | EvaluationChoice) -> tuple[HistoryKey, bytes | None]:
    if not isinstance(selection, EvaluationChoice):
        return selection, None
    digest = getattr(selection, "_input_digest", None)
    if digest is None:
        raise PermissionError("daily history unavailable")
    return selection.key, digest


def _check_listed_input(key: HistoryKey, result: Review, listed_digest: bytes | None) -> None:
    if listed_digest is not None and listed_digest != _evaluation_digest(key, result):
        raise PermissionError("daily history unavailable")


def _read_selected(
    key: HistoryKey, listed_digest: bytes | None, *, now: datetime, read: HistoryRead,
) -> Review:
    result = read_evaluation(key, now=now, read=read)
    _check_listed_input(key, result, listed_digest)
    return result


def list_evaluation_choices(
    issue: HistoryKey, candidates: Sequence[HistoryKey], *, now: datetime, read: HistoryRead,
) -> tuple[EvaluationChoice, ...]:
    """指定された全版を再照会し、比較や次の実験に使う版の要点を指定順に返す。"""
    versions = _read_same_issue(issue, tuple(candidates), now=now, read=read)
    choices = []
    for version in versions:
        facts = version.facts
        execution = version.review.execution
        choice = EvaluationChoice(
            version.key, execution.as_of, execution.status, facts.status, facts.goal, facts.outcome,
            facts.outcome_provisional, facts.forecast_score_provisional, facts.scored_days,
        )
        # 一覧の公開項目に加えず、選択時に同じ入力を得たかを確かめる。
        object.__setattr__(choice, "_input_digest", _evaluation_digest(version.key, version.review))
        choices.append(choice)
    return tuple(choices)


def compare_evaluations(
    left: HistoryKey | EvaluationChoice, right: HistoryKey | EvaluationChoice,
    *, now: datetime, read: HistoryRead,
) -> EvaluationComparison:
    """各版を再照会し、一覧から選んだ場合は両方の内容を照合する。"""
    left_key, left_digest = _selection_input(left)
    right_key, right_digest = _selection_input(right)
    if (left_digest is None) != (right_digest is None):
        raise PermissionError("daily history unavailable")

    first, second = _read_same_issue(_issue_for(left_key), (left_key, right_key), now=now, read=read)
    _check_listed_input(left_key, first.review, left_digest)
    _check_listed_input(right_key, second.review, right_digest)

    a, b = first.facts, second.facts
    hold = None
    if not a.scored_days or not b.scored_days:
        hold = "unscored"
    elif tuple(row.day for row in first._scored_rows) != tuple(row.day for row in second._scored_rows):
        hold = "different_days"
    return EvaluationComparison(
        first, second, _change(a.outcome, b.outcome), _change(a.reference_outcome, b.reference_outcome),
        _method_change(a.baseline_effort, b.baseline_effort, a.baseline_score, b.baseline_score, hold is None),
        _method_change(a.candidate_effort, b.candidate_effort, a.candidate_score, b.candidate_score, hold is None),
        hold,
    )


SelectedStudyAccess = Callable[
    [HistoryKey, EvaluationVersion, KnowledgeVersion, datetime],
    tuple[HistoryKey, StudyPermission, StudyPermission] | None,
]


@dataclass(frozen=True, repr=False)
class StudyBasis:
    goal_difference: int | None
    reference_difference: int | None
    processing_yen_difference: int | None
    minutes_difference: int | None
    reworks_difference: int | None
    forecast_accuracy: ForecastAccuracy | None
    daily_scores: tuple[DailyScore, ...]


@dataclass(frozen=True)
class SelectedStudy:
    key: HistoryKey
    draft: StudyDraft
    basis: StudyBasis = field(repr=False)


def draft_from_evaluation(
    issue: HistoryKey, chosen: HistoryKey | EvaluationChoice, knowledge: SelectedKnowledge, period: Period,
    *, now: datetime, read: HistoryRead, allowed: SelectedStudyAccess,
) -> SelectedStudy:
    """選んだ版を再照会し、一覧から選んだ場合は一覧取得時の内容と照合する。"""
    key, listed_digest = _selection_input(chosen)
    _check_selection(issue, (key,))
    result = _read_selected(key, listed_digest, now=now, read=read)
    return _draft_for_selection(key, result, knowledge, period, now=now, allowed=allowed)


def draft_from_comparison(
    comparison: EvaluationComparison, chosen: HistoryKey, knowledge: SelectedKnowledge, period: Period,
    *, now: datetime, read: HistoryRead, allowed: SelectedStudyAccess,
) -> SelectedStudy:
    """比較時の許可や差分を引き継がず、明示された版だけを再照会する。"""
    _check_selection(_issue_for(comparison.left.key), (comparison.left.key, comparison.right.key))
    selected = next((side for side in (comparison.left, comparison.right) if side.key == chosen), None)
    if selected is None:
        raise PermissionError("daily history unavailable")
    result = read_evaluation(chosen, now=now, read=read)
    if EvaluationInputs.from_review(result) != EvaluationInputs.from_review(selected.review):
        raise PermissionError("daily history unavailable")

    return _draft_for_selection(chosen, result, knowledge, period, now=now, allowed=allowed)


def _draft_for_selection(
    chosen: HistoryKey, result: Review, knowledge: SelectedKnowledge, period: Period,
    *, now: datetime, allowed: SelectedStudyAccess,
) -> SelectedStudy:
    def for_selection(evaluation, source, checked_at):
        grants = allowed(chosen, evaluation, source, checked_at)
        if grants is None:
            return None
        key, evaluation_grant, knowledge_grant = grants
        if key != chosen:
            return None
        return evaluation_grant, knowledge_grant

    draft = draft_next_study(chosen.scope, result, knowledge, period, now=now, allowed=for_selection)
    daily_scores = tuple(ComparedEvaluation(chosen, result)._scores_by_day().values())
    provisional = draft.facts.forecast_score_provisional
    accuracy = None if provisional is None else ForecastAccuracy(_mean_gap(daily_scores), provisional)
    effort = result.effort_differences
    basis = StudyBasis(
        goal_difference=_change(draft.facts.goal, draft.facts.outcome),
        reference_difference=result.outcome_difference,
        processing_yen_difference=effort["processing_yen"],
        minutes_difference=effort["minutes"],
        reworks_difference=effort["reworks"],
        forecast_accuracy=accuracy,
        daily_scores=daily_scores,
    )
    return SelectedStudy(chosen, draft, basis)
