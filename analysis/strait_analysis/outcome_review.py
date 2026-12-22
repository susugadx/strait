"""実施した版に対する期間目標を、許可済みの read_work の観測と照合する。"""

from dataclasses import dataclass
from datetime import UTC, datetime
import re
from typing import Literal
from uuid import UUID


_KINDS = {"acquisition": "other", "client_operations": "supported_business_result"}
_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?"
    r"([Zz]|[+-](?:0\d|1[0-3]):[0-5]\d|[+-]14:00)", re.ASCII,
)


def _require_id(value: str) -> None:
    if not isinstance(value, str):
        raise ValueError("expected UUID")
    parsed = UUID(value)
    if not parsed.int or str(parsed) != value:
        raise ValueError("expected canonical nonzero UUID")


def _require_revision(value: int) -> None:
    if type(value) is not int or not 1 <= value <= 2_147_483_647:
        raise ValueError("invalid revision")


def _instant(value: str, zone: str | None = None) -> datetime:
    match = isinstance(value, str) and _TIMESTAMP.fullmatch(value)
    if not match or match[1] == "-00:00":
        raise ValueError("expected timestamp with known offset")
    if zone is not None and zone != ("+00:00" if match[1].upper() == "Z" else match[1]):
        raise ValueError("period offset mismatch")
    try:
        return datetime.fromisoformat(value.upper()).astimezone(UTC)
    except (ValueError, OverflowError):
        raise ValueError("invalid calendar instant") from None


def _period(start: str, end: str, zone: str) -> tuple[datetime, datetime, str]:
    if not isinstance(zone, str):
        raise ValueError("expected fixed offset")
    first, last = _instant(start, zone), _instant(end, zone)
    if first >= last:
        raise ValueError("expected ordered period")
    return first, last, zone


@dataclass(frozen=True)
class Implementation:
    """同じ版から実施した複数の施策を実施 ID で区別する。"""

    business_id: str
    purpose: str
    work_id: str
    artifact_id: str
    revision: int
    implementation_id: str

    def __post_init__(self) -> None:
        for key in (self.business_id, self.work_id, self.artifact_id, self.implementation_id):
            _require_id(key)
        _require_revision(self.revision)
        if not isinstance(self.purpose, str) or self.purpose not in _KINDS:
            raise ValueError("unsupported purpose")


@dataclass(frozen=True)
class Target(Implementation):
    """観測を登録する前に決めた原稿・報告版と、期間全体の目標件数。"""

    outcome_id: str
    metric: str
    start_at: str
    end_at: str
    time_zone: str
    goal: int

    def __post_init__(self) -> None:
        super().__post_init__()
        _require_id(self.outcome_id)
        if self.metric not in ("visits", "receptions") or type(self.goal) is not int or self.goal < 0:
            raise ValueError("expected a nonnegative count target")
        _period(self.start_at, self.end_at, self.time_zone)


@dataclass(frozen=True)
class Review:
    target: Target
    status: Literal["waiting", "missing", "achieved", "below_goal"]
    revision: int | None = None
    value: int | None = None
    finality: Literal["provisional", "final"] | None = None
    source_id: str | None = None
    source_revision: int | None = None
    measurement_run_id: str | None = None
    observed_at: str | None = None


def _find_implementation(target: Implementation, work: dict) -> dict:
    scope = {"business_id": target.business_id, "purpose": target.purpose, "work_id": target.work_id}
    if work["operation"] != "read_work" or work["scope"] != scope:
        raise ValueError("work mismatch")
    if not all(isinstance(work[key], list) for key in ("drafts", "actions", "outcomes")):
        raise ValueError("expected work histories")

    def same_version(row: dict) -> bool:
        _require_revision(row["revision"])
        return row["artifact_id"] == target.artifact_id and row["revision"] == target.revision

    if sum(same_version(row) for row in work["drafts"]) != 1:
        raise ValueError("expected one saved draft version")
    actions = [row for row in work["actions"] if row["implementation_id"] == target.implementation_id]
    if len(actions) != 1 or actions[0]["disposition"] != "accepted" or not same_version(actions[0]):
        raise ValueError("implementation mismatch")
    return actions[0]


def _review(target: Target, row: dict) -> Review:
    _require_id(row["source_id"])
    _require_revision(row["source_revision"])
    _require_id(row["measurement_run_id"])
    state, finality, value = row["observation_status"], row["finality"], row["value"]
    if state == "observed":
        if finality not in ("provisional", "final") or type(value) is not int or not 0 <= value <= 2_147_483_647:
            raise ValueError("invalid measured count")
        status = "achieved" if value >= target.goal else "below_goal"
    elif state in ("not_collected", "failed", "missing") and value is None and finality is None:
        status = "missing"
    else:
        raise ValueError("invalid observation state")
    return Review(
        target, status, row["revision"], value, finality, row["source_id"],
        row["source_revision"], row["measurement_run_id"], row["observed_at"],
    )


def compare(target: Target, work: dict, *, revision: int | None = None) -> Review:
    """指定した観測版か、指定がなければ同じ観測 ID の最新の版を使う。"""
    if not isinstance(target, Target) or not isinstance(work, dict):
        raise ValueError("expected target and read_work result")
    if revision is not None:
        _require_revision(revision)
    period = _period(target.start_at, target.end_at, target.time_zone)
    selected = None
    expected = 1
    try:
        action = _find_implementation(target, work)
        if _instant(action["performed_at"]) > period[0]:
            raise ValueError("period starts before implementation")
        for row in work["outcomes"]:
            _require_id(row["outcome_id"])
            if row["outcome_id"] != target.outcome_id:
                continue
            # 過去版の指定でも、その後の訂正を含めて受付順と固定項目を照合する。
            _require_revision(row["revision"])
            if row["revision"] != expected:
                raise ValueError("nonconsecutive observation revisions")
            bounds = row["period"]
            if (row["implementation_id"] != target.implementation_id
                    or row["metric"] != target.metric or row["unit"] != "count"
                    or row["kind"] != _KINDS[target.purpose]
                    or _period(bounds["start_at"], bounds["end_at"], bounds["time_zone"]) != period
                    or _instant(row["observed_at"]) < period[1]):
                raise ValueError("observation mismatch")
            result = _review(target, row)
            if revision is None or revision == expected:
                selected = result
            expected += 1
    except (KeyError, TypeError):
        raise ValueError("incomplete read_work result") from None

    if selected is not None:
        return selected
    if revision is not None:
        raise ValueError("observation revision not found")
    return Review(target, "waiting")
