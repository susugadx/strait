"""期間が異なる本人の実績ファイルで、発行時の予測を変えずに再採点する。"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from .effects import Execution, Plan, Review, review
from .file_forecast import FileTraining, read_file_actuals, read_file_training
from .file_metrics import AccessCheck, FileOrigin, FileReport, FileRevision
from .observations import Evidence


@dataclass(frozen=True)
class FilePlan:
    plan: Plan
    training: FileOrigin
    expected: FileReport

    def __post_init__(self) -> None:
        if self.plan.reference_term is not None:
            raise ValueError("file plans cover a single target")
        if self.plan.period != self.expected.period:
            raise ValueError("issued plan and expected period differ")
        FileTraining(self.plan.history, self.training, self.expected)


@dataclass(frozen=True)
class FileReview:
    review: Review
    training: FileOrigin
    actuals: FileOrigin | None


def issue_file_plan(
    training: FileReport, history: Iterable[FileRevision], expected: FileReport, *,
    proposal: Evidence, goal: int, now: datetime, allowed: AccessCheck,
) -> FilePlan:
    """実績側の原本と期間を先に指定し、発行時点の入力と予測を固定する。"""
    issued = read_file_training(training, history, expected, now=now, allowed=allowed)
    return FilePlan(
        Plan(proposal, issued.history, expected.period, goal), issued.training, expected,
    )


def review_file_plan(
    issued: FilePlan, execution: Execution, history: Iterable[FileRevision], *,
    now: datetime, allowed: AccessCheck, actual_evidence: Evidence | None = None,
) -> FileReview:
    """現在の両方の許可を照合してから、実績側だけを指定時点で読み直す。"""
    plan = issued.plan
    if execution.scope != plan.history.scope or execution.proposal != plan.proposal:
        raise ValueError("execution outside the issued plan")
    actuals, origin = read_file_actuals(
        FileTraining(plan.history, issued.training, issued.expected), history,
        as_of=execution.as_of, now=now, allowed=allowed, evidence=actual_evidence,
    )
    return FileReview(review(plan, execution, actuals), issued.training, origin)
