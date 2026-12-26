"""案に対する支払いと、作業別の無料代替・維持負担を同じ資料で見直す。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

from .observations import Evidence, Scope, fixed_utc, require_text
from .purchase_evidence import AccessCheck, Extraction, PurchaseReport, purchase_report


Kind = Literal["free_covers", "free_gap", "upkeep_burden", "upkeep_eased"]


@dataclass(frozen=True)
class Finding:
    observation_id: str
    task: str
    kind: Kind
    detail: str
    observed_at: datetime | None

    def __post_init__(self) -> None:
        for text in (self.observation_id, self.task, self.detail):
            require_text(text)
            if text.strip() != text:
                raise ValueError("expected normalized observation")
        if self.kind not in get_args(Kind):
            raise ValueError("invalid observation kind")
        if self.observed_at is not None:
            object.__setattr__(self, "observed_at", fixed_utc(self.observed_at))


@dataclass(frozen=True)
class Material:
    """同じ仕事・案・出典版から抽出した支払いの明細と見直しの材料。"""

    extraction: Extraction
    direct: frozenset[Finding] = frozenset()
    indirect: frozenset[Finding] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.extraction, Extraction):
            raise ValueError("expected purchase extraction")
        for group in (self.direct, self.indirect):
            if not isinstance(group, frozenset) or not all(isinstance(item, Finding) for item in group):
                raise ValueError("invalid findings")
        if self.direct & self.indirect:
            raise ValueError("conflicting attribution")


@dataclass(frozen=True)
class Observation:
    finding: Finding
    sources: frozenset[Evidence]
    direct_sources: frozenset[Evidence]

    @property
    def confirmed(self) -> bool:
        return bool(self.direct_sources) and self.finding.observed_at is not None


@dataclass(frozen=True)
class TaskReview:
    task: str
    observations: tuple[Observation, ...]
    defer_reasons: tuple[Observation, ...]
    reconsider_when: tuple[str, ...]
    next_checks: tuple[str, ...]


@dataclass(frozen=True)
class PurchaseReview:
    report: PurchaseReport
    tasks: tuple[TaskReview, ...]

    @property
    def proposed_tasks(self) -> tuple[str, ...]:
        """次に検証する仮説の対象。未確認事項の調査も含む。"""
        return tuple(item.task for item in self.tasks if not item.defer_reasons)


def _review(task: str, rows: tuple[Observation, ...], report: PurchaseReport) -> TaskReview:
    observed = {row.finding.kind for row in rows if row.confirmed}
    reasons = []
    conditions = []
    checks = []
    if any(not row.confirmed for row in rows):
        checks.append("伝聞や日付不明の記録を原資料と照合し、観測時点を確認する")

    free_conflict = {"free_covers", "free_gap"} <= observed
    upkeep_conflict = {"upkeep_burden", "upkeep_eased"} <= observed
    if free_conflict:
        checks.append("無料で足りた場合と不足した場合の利用条件を分けて同じ作業を試す")
    elif "free_covers" in observed:
        reasons.extend(row for row in rows if row.confirmed and row.finding.kind == "free_covers")
        conditions.append("無料の手段では完了できない利用条件を実際に確認したとき")
        checks.append("無料の手段だけで完了できる利用者と例外を確かめる")
    elif "free_gap" in observed:
        checks.append("無料で完了できなかった部分だけを代行し、完了の可否と時間を比べる")
    else:
        checks.append("同じ作業を無料の手段で試し、不足する手順を記録する")

    if upkeep_conflict:
        checks.append("維持負担が異なる記録の期間と更新範囲をそろえて再測定する")
    elif "upkeep_burden" in observed:
        reasons.extend(row for row in rows if row.confirmed and row.finding.kind == "upkeep_burden")
        conditions.append("負担を減らす方法で更新を試し、維持費と工数の変化を確認したとき")
        checks.append("対象を絞って更新し、継続して必要な費用と工数を記録する")
    elif "upkeep_eased" not in observed:
        checks.append("次の更新に必要な費用と工数を測る")

    if not report.payments:
        checks.append("この案の有償試行に対する実際の決済を確認する")
    elif any(row.fact.observed_at is None for row in report.payments):
        checks.append("支払いの観測日と対象作業の内訳を決済資料で照合する")
    elif not reasons and not free_conflict and not upkeep_conflict:
        checks.append("この作業だけの料金を提示する試験で、選択と実際の決済を分けて記録する")
    return TaskReview(task, rows, tuple(reasons), tuple(conditions), tuple(checks))


def purchase_review(
    scope: Scope, option: Evidence, tasks: tuple[str, ...], materials: tuple[Material, ...], *,
    now: datetime, check: AccessCheck,
) -> PurchaseReview:
    """選んだ案の作業を見直す。対象案の判断や出典の許可は変更しない。"""
    if not isinstance(tasks, tuple) or not tasks:
        raise ValueError("expected proposed tasks")
    for task in tasks:
        require_text(task)
        if task.strip() != task:
            raise ValueError("expected normalized task")
    if len(set(tasks)) != len(tasks):
        raise ValueError("duplicate task")
    if not isinstance(materials, tuple) or not all(isinstance(row, Material) for row in materials):
        raise ValueError("expected materials")

    report = purchase_report(scope, option, tuple(row.extraction for row in materials), now=now, check=check)
    by_source: dict[Evidence, Material] = {}
    findings: dict[str, Finding] = {}
    sources: dict[str, set[Evidence]] = {}
    direct: dict[str, set[Evidence]] = {}
    for row in materials:
        source = row.extraction.source
        if by_source.setdefault(source, row) != row:
            raise ValueError("conflicting material")
        # 訂正前の観測と訂正後の観測を独立した根拠として重ねない。
        if source not in report.reviewed:
            continue
        for item in row.direct | row.indirect:
            if item.task not in tasks or (item.observed_at is not None and item.observed_at > report.checked_at):
                raise ValueError("unexpected task or future observation")
            key = item.observation_id
            if findings.setdefault(key, item) != item:
                raise ValueError("conflicting observation")
            sources.setdefault(key, set()).add(source)
            if item in row.direct:
                direct.setdefault(key, set()).add(source)

    observations = tuple(
        Observation(findings[key], frozenset(sources[key]), frozenset(direct.get(key, ())))
        for key in sorted(findings)
    )
    return PurchaseReview(report, tuple(
        _review(task, tuple(row for row in observations if row.finding.task == task), report)
        for task in tasks
    ))
