"""固定した課題で、基準と候補の回答・実績を組にして評価する。"""

from collections.abc import Iterable
from dataclasses import dataclass

from .observations import Evidence, require_text


def _nonnegative(value: int) -> None:
    if type(value) is not int or value < 0:
        raise ValueError("expected nonnegative integer")


def _unique_versions(versions: tuple[Evidence, ...]) -> None:
    if not isinstance(versions, tuple) or not all(isinstance(v, Evidence) for v in versions):
        raise ValueError("expected a tuple of versioned references")
    if len(versions) != len(set(versions)):
        raise ValueError("duplicate versioned reference")


def _unique_names(entries: tuple[tuple[str, object], ...]) -> None:
    if not isinstance(entries, tuple):
        raise ValueError("expected a tuple of named values")
    names = set()
    for item in entries:
        if not isinstance(item, tuple) or len(item) != 2:
            raise ValueError("expected a name and value")
        name, _ = item
        require_text(name)
        if name in names:
            raise ValueError("duplicate name")
        names.add(name)


@dataclass(frozen=True)
class Limits:
    attempts: int
    input_tokens: int
    output_tokens: int
    elapsed_ms: int

    def __post_init__(self) -> None:
        for value in (self.attempts, self.input_tokens, self.output_tokens, self.elapsed_ms):
            _nonnegative(value)
        if self.attempts == 0:
            raise ValueError("expected at least one allowed attempt")


@dataclass(frozen=True)
class Conditions:
    task: Evidence
    permissions: Evidence
    materials: tuple[Evidence, ...]
    tools: tuple[Evidence, ...]
    model: str
    model_settings: tuple[tuple[str, str], ...]
    limits: Limits

    def __post_init__(self) -> None:
        if not isinstance(self.task, Evidence) or not isinstance(self.limits, Limits):
            raise ValueError("expected versioned task and limits")
        if not isinstance(self.permissions, Evidence):
            raise ValueError("expected versioned permission scope")
        _unique_versions(self.materials)
        _unique_versions(self.tools)
        require_text(self.model)
        if not self.model_settings:
            raise ValueError("expected explicit model settings")
        _unique_names(self.model_settings)
        for _, value in self.model_settings:
            require_text(value)
        object.__setattr__(self, "model_settings", tuple(sorted(self.model_settings)))


@dataclass(frozen=True)
class Judgment:
    decision: str
    facts: tuple[tuple[str, int | None], ...]
    evidence: tuple[Evidence, ...]
    hold_reason: str | None
    next_checks: frozenset[str]

    def __post_init__(self) -> None:
        require_text(self.decision)
        _unique_versions(self.evidence)
        if self.hold_reason is not None:
            require_text(self.hold_reason)
        if not isinstance(self.next_checks, frozenset):
            raise ValueError("expected a frozen set of next checks")
        for check in self.next_checks:
            require_text(check)
        _unique_names(self.facts)
        for _, value in self.facts:
            if value is not None and type(value) is not int:
                raise ValueError("expected a count, a count difference, or an explicit hold")


@dataclass(frozen=True)
class Case:
    conditions: Conditions
    key: Judgment

    def __post_init__(self) -> None:
        if not isinstance(self.conditions, Conditions) or not isinstance(self.key, Judgment):
            raise ValueError("expected fixed conditions and answer key")
        if set(self.key.evidence) - set(self.conditions.materials):
            raise ValueError("answer key references material outside the fixed set")
        if not self.key.evidence and (
            self.key.hold_reason is None or any(value is not None for _, value in self.key.facts)
        ):
            raise ValueError("answer key without evidence requires a hold and no numeric claims")


@dataclass(frozen=True)
class Usage:
    elapsed_ms: int | None = None
    retries: int | None = None
    retry_elapsed_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    edit_count: int | None = None
    edit_elapsed_ms: int | None = None

    def __post_init__(self) -> None:
        for value in (self.elapsed_ms, self.retries, self.retry_elapsed_ms, self.input_tokens,
                      self.output_tokens, self.edit_count, self.edit_elapsed_ms):
            if value is not None:
                _nonnegative(value)
        if (self.elapsed_ms is not None and self.retry_elapsed_ms is not None
                and self.retry_elapsed_ms > self.elapsed_ms):
            raise ValueError("retry time exceeds total execution time")
        if self.retries == 0 and self.retry_elapsed_ms:
            raise ValueError("recorded retry time without retries")


@dataclass(frozen=True)
class Run:
    conditions: Conditions
    answer: Judgment | None
    usage: Usage = Usage()
    major_errors: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.conditions, Conditions) or not isinstance(self.usage, Usage):
            raise ValueError("expected run conditions and usage")
        if self.answer is not None and not isinstance(self.answer, Judgment):
            raise ValueError("expected a structured answer")
        if self.major_errors is not None:
            if self.answer is None or not isinstance(self.major_errors, frozenset):
                raise ValueError("expected a frozen set of reviewer labels for an answer")
            for error in self.major_errors:
                require_text(error)


@dataclass(frozen=True)
class Checks:
    decision_matches: bool
    fact_mismatches: tuple[str, ...]
    missing_evidence: tuple[Evidence, ...]
    unknown_evidence: tuple[Evidence, ...]
    hold_matches: bool
    next_checks_match: bool


@dataclass(frozen=True)
class Pair:
    case: Case
    baseline: Run | None
    candidate: Run | None
    baseline_blockers: tuple[str, ...]
    candidate_blockers: tuple[str, ...]
    baseline_checks: Checks | None
    candidate_checks: Checks | None


def _blockers(conditions: Conditions, run: Run | None) -> tuple[str, ...]:
    if run is None:
        return ("missing_run",)
    blockers = []
    if run.conditions != conditions:
        blockers.append("different_conditions")
    if run.answer is None:
        blockers.append("missing_answer")
    limits, usage = run.conditions.limits, run.usage
    # 総数が未計測でも、再試行に正の時間を費やせば少なくとも2回実行している。
    attempts = None if usage.retries is None else usage.retries + 1
    if attempts is None and usage.retry_elapsed_ms:
        attempts = 2
    for observed, limit in (
        (attempts, limits.attempts),
        (usage.retry_elapsed_ms, limits.elapsed_ms),
        (usage.input_tokens, limits.input_tokens),
        (usage.output_tokens, limits.output_tokens),
        (usage.elapsed_ms, limits.elapsed_ms),
    ):
        if observed is not None and observed > limit:
            blockers.append("limit_exceeded")
            break
    return tuple(blockers)


def _check(case: Case, answer: Judgment) -> Checks:
    key = case.key
    materials, cited = set(case.conditions.materials), set(answer.evidence)
    differing = {name for name, _ in set(key.facts) ^ set(answer.facts)}
    return Checks(
        answer.decision == key.decision,
        tuple(sorted(differing)),
        tuple(ref for ref in key.evidence if ref not in cited),
        tuple(ref for ref in answer.evidence if ref not in materials),
        answer.hold_reason == key.hold_reason,
        answer.next_checks == key.next_checks,
    )


def compare(
    cases: tuple[Case, ...], baseline: tuple[Run, ...], candidate: tuple[Run, ...],
) -> tuple[Pair, ...]:
    """課題順で返し、対照が成立する組だけを同じキーで照合する。"""
    tasks = {case.conditions.task for case in cases}
    if not tasks or len(tasks) != len(cases):
        raise ValueError("expected unique fixed tasks")

    def index(runs: tuple[Run, ...]) -> dict[Evidence, Run]:
        indexed = {}
        for run in runs:
            task = run.conditions.task
            if task not in tasks:
                raise ValueError("run references an unregistered task")
            if task in indexed:
                raise ValueError("duplicate run for a task on one side")
            indexed[task] = run
        return indexed

    baseline_by_task, candidate_by_task = index(baseline), index(candidate)
    pairs = []
    for case in cases:
        task = case.conditions.task
        left, right = baseline_by_task.get(task), candidate_by_task.get(task)
        left_blockers = _blockers(case.conditions, left)
        right_blockers = _blockers(case.conditions, right)
        left_checks = right_checks = None
        if not left_blockers and not right_blockers:
            left_checks, right_checks = _check(case, left.answer), _check(case, right.answer)
        pairs.append(Pair(case, left, right, left_blockers, right_blockers, left_checks, right_checks))
    return tuple(pairs)


@dataclass(frozen=True)
class MatchedTotals:
    """数値を比較できた課題だけの両側の合計。観測した組がなければ両方とも未計測。"""

    metric: str
    tasks: tuple[Evidence, ...]
    baseline: int | None
    candidate: int | None


@dataclass(frozen=True)
class MajorErrorReview:
    """一方の全予定課題を、手動判定と記録の有無で課題順に分ける。"""

    with_errors: tuple[Evidence, ...]
    without_errors: tuple[Evidence, ...]
    unreviewed_answers: tuple[Evidence, ...]
    missing_answers: tuple[Evidence, ...]
    missing_runs: tuple[Evidence, ...]

    @property
    def reviewed_count(self) -> int:
        return len(self.with_errors) + len(self.without_errors)

    @property
    def major_error_count(self) -> int | None:
        return len(self.with_errors) if self.reviewed_count else None


def _major_error(run: Run) -> int | None:
    return None if run.major_errors is None else int(bool(run.major_errors))


def _review(rows: Iterable[tuple[Evidence, Run | None]]) -> MajorErrorReview:
    with_errors, without_errors, unreviewed, missing_answers, missing_runs = [], [], [], [], []
    for task, run in rows:
        if run is None:
            missing_runs.append(task)
        elif run.answer is None:
            missing_answers.append(task)
        elif (error := _major_error(run)) is None:
            unreviewed.append(task)
        elif error:
            with_errors.append(task)
        else:
            without_errors.append(task)
    return MajorErrorReview(
        tuple(with_errors), tuple(without_errors), tuple(unreviewed),
        tuple(missing_answers), tuple(missing_runs),
    )


@dataclass(frozen=True)
class Comparison:
    pairs: tuple[Pair, ...]
    blocked_tasks: tuple[Evidence, ...]
    totals: tuple[MatchedTotals, ...]
    observed_totals: tuple[MatchedTotals, ...] = ()

    @property
    def baseline_review(self) -> MajorErrorReview:
        return _review((pair.case.conditions.task, pair.baseline) for pair in self.pairs)

    @property
    def candidate_review(self) -> MajorErrorReview:
        return _review((pair.case.conditions.task, pair.candidate) for pair in self.pairs)


def _usage_measures(usage: Usage) -> dict[str, int | None]:
    return {
        "elapsed_ms": usage.elapsed_ms,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "retries": usage.retries,
        "retry_elapsed_ms": usage.retry_elapsed_ms,
        "edit_count": usage.edit_count,
        "edit_elapsed_ms": usage.edit_elapsed_ms,
    }


def _measures(run: Run, checks: Checks) -> dict[str, int | None]:
    return {
        "wrong_decisions": int(not checks.decision_matches),
        "fact_mismatches": len(checks.fact_mismatches),
        "missing_evidence": len(checks.missing_evidence),
        "unknown_evidence": len(checks.unknown_evidence),
        "wrong_hold_reasons": int(not checks.hold_matches),
        "wrong_next_checks": int(not checks.next_checks_match),
        "tasks_with_major_errors": _major_error(run),
        **_usage_measures(run.usage),
    }


def _matched_totals(
    measurements: Iterable[tuple[Evidence, dict[str, int | None], dict[str, int | None]]],
) -> tuple[MatchedTotals, ...]:
    samples: dict[str, list[tuple[Evidence, int, int]]] = {}
    for task, left, right in measurements:
        for metric, left_value in left.items():
            rows = samples.setdefault(metric, [])
            right_value = right[metric]
            if left_value is not None and right_value is not None:
                rows.append((task, left_value, right_value))

    return tuple(
        MatchedTotals(
            metric, tuple(task for task, _, _ in rows),
            sum(a for _, a, _ in rows) if rows else None,
            sum(b for _, _, b in rows) if rows else None,
        )
        for metric, rows in samples.items()
    )


def summarize_comparison(
    cases: tuple[Case, ...], baseline: tuple[Run, ...], candidate: tuple[Run, ...],
) -> Comparison:
    """全課題の判定を保持し、採点可能な組の指標と同条件の実行実績を集計する。"""
    pairs = compare(cases, baseline, candidate)
    blocked = tuple(
        pair.case.conditions.task for pair in pairs
        if pair.baseline_checks is None or pair.candidate_checks is None
    )
    totals = _matched_totals(
        (
            pair.case.conditions.task,
            _measures(pair.baseline, pair.baseline_checks),
            _measures(pair.candidate, pair.candidate_checks),
        )
        for pair in pairs
        if pair.baseline_checks is not None and pair.candidate_checks is not None
    )
    observed_totals = _matched_totals(
        (
            pair.case.conditions.task,
            {"answers": int(pair.baseline.answer is not None), **_usage_measures(pair.baseline.usage)},
            {"answers": int(pair.candidate.answer is not None), **_usage_measures(pair.candidate.usage)},
        )
        for pair in pairs
        if pair.baseline is not None and pair.candidate is not None
        and "different_conditions" not in pair.baseline_blockers
        and "different_conditions" not in pair.candidate_blockers
    )
    return Comparison(pairs, blocked, totals, observed_totals)
