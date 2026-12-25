"""実施した版に対する期間目標を、許可済みの read_work の観測と照合する。"""

from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
import json
import re
from typing import Literal
from uuid import UUID


_KINDS = {"acquisition": "other", "client_operations": "supported_business_result"}
_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?"
    r"([Zz]|[+-](?:0\d|1[0-3]):[0-5]\d|[+-]14:00)", re.ASCII,
)

ReviewStatus = Literal["waiting", "missing", "achieved", "below_goal"]
ObservationStatus = Literal["observed", "not_collected", "failed", "missing"]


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
class TargetKey(Implementation):
    """呼び出し元が保存計画とは別に管理する、実施した版と観測の対応。"""

    outcome_id: str

    def __post_init__(self) -> None:
        super().__post_init__()
        _require_id(self.outcome_id)


@dataclass(frozen=True)
class Target(TargetKey):
    """観測を登録する前に決めた原稿・報告版と、期間全体の目標件数。"""

    metric: str
    start_at: str
    end_at: str
    time_zone: str
    goal: int

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.metric not in ("visits", "receptions") or type(self.goal) is not int or self.goal < 0:
            raise ValueError("expected a nonnegative count target")
        _period(self.start_at, self.end_at, self.time_zone)


@dataclass(frozen=True)
class Review:
    target: Target
    status: ReviewStatus
    revision: int | None = None
    value: int | None = None
    finality: Literal["provisional", "final"] | None = None
    source_id: str | None = None
    source_revision: int | None = None
    measurement_run_id: str | None = None
    observed_at: str | None = None


@dataclass(frozen=True)
class HistoryEntry:
    review: Review
    observation_status: ObservationStatus
    previous_status: ReviewStatus


@dataclass(frozen=True)
class ReviewHistory:
    latest: Review
    revisions: tuple[HistoryEntry, ...]


@dataclass(frozen=True)
class TargetReviews:
    visits: ReviewHistory
    receptions: ReviewHistory


@dataclass(frozen=True)
class RevisionComparison:
    selected: HistoryEntry
    latest: HistoryEntry
    same_revision: bool
    selected_goal_difference: int | None
    latest_goal_difference: int | None
    value_difference: int | None


@dataclass(frozen=True)
class TargetRevisionComparisons:
    visits: RevisionComparison
    receptions: RevisionComparison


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


def _require_input(target: Target, work: dict) -> None:
    if not isinstance(target, Target) or not isinstance(work, dict):
        raise ValueError("expected target and read_work result")


def _reviews(target: Target, work: dict) -> Iterator[tuple[Review, ObservationStatus]]:
    period = _period(target.start_at, target.end_at, target.time_zone)
    expected = 1
    try:
        action = _find_implementation(target, work)
        if _instant(action["performed_at"]) > period[0]:
            raise ValueError("period starts before implementation")
        for row in work["outcomes"]:
            _require_id(row["outcome_id"])
            if row["outcome_id"] != target.outcome_id:
                continue
            # 観測日時で並べ替えず、観測 ID 内の受付順と固定項目を照合する。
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
            yield _review(target, row), row["observation_status"]
            expected += 1
    except (KeyError, TypeError):
        raise ValueError("incomplete read_work result") from None


def compare(target: Target, work: dict, *, revision: int | None = None) -> Review:
    """指定した観測版か、指定がなければ同じ観測 ID の最新の版を使う。"""
    _require_input(target, work)
    if revision is not None:
        _require_revision(revision)
    selected = None
    # 過去版を選んだ後も、その後の訂正を含む全版の検査を終える。
    for review, _ in _reviews(target, work):
        if revision is None or revision == review.revision:
            selected = review
    if selected is not None:
        return selected
    if revision is not None:
        raise ValueError("observation revision not found")
    return Review(target, "waiting")


def _encode_target(target: Target) -> bytes:
    record = {"version": 1, "target": asdict(target)}
    return json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")


def issue_target(target: Target, work: dict) -> bytes:
    """現在の read_work で対象の観測が未登録のときだけ保存用の計画を返す。"""
    if compare(target, work).status != "waiting":
        raise ValueError("observation already registered")
    return _encode_target(target)


def _decode_target(saved: bytes, expected: TargetKey) -> Target:
    if type(saved) is not bytes or type(expected) is not TargetKey:
        raise ValueError("expected saved target and independent key")
    try:
        record = json.loads(saved.decode("utf-8"))
        target = Target(**record["target"])
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("invalid saved target") from None
    # 版違い、重複キー、余分な項目も発行形式とのバイト比較で拒否する。
    if saved != _encode_target(target):
        raise ValueError("unexpected saved target format")
    if any(getattr(target, key) != value for key, value in asdict(expected).items()):
        raise ValueError("target key mismatch")
    return target


def restore_target(saved: bytes, expected: TargetKey, work: dict) -> Target:
    """信頼する正本を、別に指定した対象と現在の read_work に照合する。"""
    target = _decode_target(saved, expected)
    compare(target, work)
    return target


def compare_history(target: Target, work: dict) -> ReviewHistory:
    """現在の許可で読んだ一つの result から、観測の全版を受付順で返す。"""
    _require_input(target, work)
    revisions = []
    latest = Review(target, "waiting")
    for review, observation_status in _reviews(target, work):
        revisions.append(HistoryEntry(review, observation_status, latest.status))
        latest = review
    return ReviewHistory(latest, tuple(revisions))


def compare_saved_targets(
    work: dict,
    *,
    saved_visits: bytes,
    expected_visits: TargetKey,
    saved_receptions: bytes,
    expected_receptions: TargetKey,
) -> TargetReviews:
    """事前に保存した二つの目標を一つの許可済みの read_work で照合する。"""
    visits = _decode_target(saved_visits, expected_visits)
    receptions = _decode_target(saved_receptions, expected_receptions)
    if (visits.metric, receptions.metric) != ("visits", "receptions"):
        raise ValueError("expected separate visits and receptions targets")
    if visits.outcome_id == receptions.outcome_id:
        raise ValueError("expected distinct observation IDs")
    if replace(expected_visits, outcome_id=receptions.outcome_id) != expected_receptions:
        raise ValueError("targets must refer to the same implementation")
    if _period(visits.start_at, visits.end_at, visits.time_zone) != _period(
        receptions.start_at, receptions.end_at, receptions.time_zone,
    ):
        raise ValueError("targets must cover the same period and offset")
    return TargetReviews(compare_history(visits, work), compare_history(receptions, work))


def _goal_difference(review: Review) -> int | None:
    if review.finality == "final" and review.value is not None:
        return review.value - review.target.goal
    return None


def compare_revisions(target: Target, work: dict, *, revision: int) -> RevisionComparison:
    """一つの read_work の result から、指定した観測版と最新の観測版を比べる。"""
    _require_revision(revision)
    return _compare_history_revision(compare_history(target, work), revision)


def compare_saved_target_revisions(
    work: dict,
    *,
    saved_visits: bytes,
    expected_visits: TargetKey,
    saved_receptions: bytes,
    expected_receptions: TargetKey,
    visits_revision: int,
    receptions_revision: int,
) -> TargetRevisionComparisons:
    """各目標で指定した観測版と最新の版を、一つの許可済みの読取結果から比べる。"""
    _require_revision(visits_revision)
    _require_revision(receptions_revision)
    histories = compare_saved_targets(
        work,
        saved_visits=saved_visits, expected_visits=expected_visits,
        saved_receptions=saved_receptions, expected_receptions=expected_receptions,
    )
    return TargetRevisionComparisons(
        _compare_history_revision(histories.visits, visits_revision),
        _compare_history_revision(histories.receptions, receptions_revision),
    )


def _compare_history_revision(history: ReviewHistory, revision: int) -> RevisionComparison:
    revisions = history.revisions
    if revision > len(revisions):
        raise ValueError("observation revision not found")
    selected, latest = revisions[revision - 1], revisions[-1]
    same_revision = revision == len(revisions)
    selected_difference = _goal_difference(selected.review)
    latest_difference = _goal_difference(latest.review)
    value_difference = None
    if not same_revision and selected_difference is not None and latest_difference is not None:
        # 目標は両版で共通なので、目標との差を引いても実測の差になる。
        value_difference = latest_difference - selected_difference
    return RevisionComparison(
        selected, latest, same_revision, selected_difference, latest_difference, value_difference,
    )
