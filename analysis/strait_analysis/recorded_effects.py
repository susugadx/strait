"""保存した施策の実施 ID と受付時点を照合してから実績ファイルを再採点する。"""

from collections.abc import Callable, Iterable
from dataclasses import InitVar, dataclass, field
from datetime import datetime

from .effects import Execution
from .file_effects import FilePlan, FileReview, review_file_plan
from .file_metrics import AccessCheck, FileRevision
from .observations import Evidence, Scope, fixed_utc
from .outcome_review import Implementation, _find_implementation, _instant


@dataclass(frozen=True)
class FileImplementation:
    """実施を読み取った時点で発行済みの計画と結び付け、再採点にも同じ組を使う。"""

    issued: FilePlan
    implementation_id: str
    read_work: InitVar[Callable[[Scope], dict | None]]
    clock: InitVar[Callable[[], datetime]]
    performed_at: datetime = field(init=False)
    recorded_at: datetime = field(init=False)
    read_at: datetime = field(init=False)

    def __post_init__(self, read_work: Callable[[Scope], dict | None], clock: Callable[[], datetime]) -> None:
        performed, recorded = self.read_times(read_work)
        # 受付はトランザクションの途中。別の接続で閲覧できた後に時刻を取る。
        observed = fixed_utc(clock())
        if not self.issued.plan.history.as_of <= performed <= recorded <= observed:
            raise ValueError("implementation unavailable at read time")
        object.__setattr__(self, "performed_at", performed)
        object.__setattr__(self, "recorded_at", recorded)
        object.__setattr__(self, "read_at", observed)

    def read_times(self, read_work: Callable[[Scope], dict | None]) -> tuple[datetime, datetime]:
        target = self.target()
        work = read_work(self.issued.plan.history.scope)
        if work is None:
            raise PermissionError("work access denied")
        try:
            row = _find_implementation(target, work)
            return _instant(row["performed_at"]), _instant(row["recorded_at"])
        except (KeyError, TypeError):
            raise ValueError("incomplete implementation history") from None

    def target(self) -> Implementation:
        plan = self.issued.plan
        scope = plan.history.scope
        return Implementation(
            scope.business_id, scope.purpose, scope.work_id, plan.proposal.source_id,
            plan.proposal.revision, self.implementation_id,
        )


@dataclass(frozen=True)
class RecordedReview:
    binding: FileImplementation
    recorded_at: datetime
    result: FileReview


def review_recorded_file(
    binding: FileImplementation, execution: Execution, history: Iterable[FileRevision], *,
    now: datetime, read_work: Callable[[Scope], dict | None], allowed: AccessCheck,
    actual_evidence: Evidence | None = None,
) -> RecordedReview:
    """既存の分析入力を、閲覧の許可がある仕事の実施記録に照らす。"""
    now = fixed_utc(now)
    issued = binding.issued
    plan = issued.plan
    if (
        execution.scope != plan.history.scope or execution.proposal != plan.proposal
        or execution.status != "implemented" or execution.evidence.source_id != binding.implementation_id
        or execution.attempted_at != binding.performed_at
        or not binding.read_at <= execution.as_of <= now
    ):
        raise ValueError("mismatched execution or evaluation time")

    if binding.read_times(read_work) != (binding.performed_at, binding.recorded_at):
        raise ValueError("implementation changed since binding")

    result = review_file_plan(
        issued, execution, history, now=now, allowed=allowed, actual_evidence=actual_evidence,
    )
    return RecordedReview(binding, binding.recorded_at, result)
