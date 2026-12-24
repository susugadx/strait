"""標準の日次計画と、発行版に結び付いた評価を信頼する保存元から再現する。"""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from hashlib import sha256
import json
from typing import Literal

from .effects import Effort, Execution, Plan, Review, review
from .forecast import Error, Prediction
from .observations import Evidence, Observation, Period, Scope, Series, Snapshot, fixed_utc


@dataclass(frozen=True)
class HistoryKey:
    scope: Scope
    proposal: Evidence
    issue: Evidence
    evaluation: Evidence | None = None

    def __post_init__(self) -> None:
        if (
            type(self.scope) is not Scope or type(self.proposal) is not Evidence
            or type(self.issue) is not Evidence
            or (self.evaluation is not None and type(self.evaluation) is not Evidence)
        ):
            raise ValueError("expected daily history versions")


@dataclass(frozen=True)
class HistoryRecord:
    """接続側が指定版の現在の許可を確認し、正本から直接取得した内容。"""

    key: HistoryKey
    use: Literal["read_plan", "read_evaluation"]
    checked_at: datetime
    valid_until: datetime
    content: bytes = field(repr=False)


HistoryRead = Callable[[HistoryKey, datetime], HistoryRecord | None]


def _load(key: HistoryKey, now: datetime, read: HistoryRead) -> bytes:
    record = read(key, now)
    if (
        type(record) is HistoryRecord and record.key == key
        and record.use == ("read_plan" if key.evaluation is None else "read_evaluation")
        and fixed_utc(record.checked_at) == now < fixed_utc(record.valid_until)
        and type(record.content) is bytes
    ):
        return record.content
    raise PermissionError("daily history unavailable")


def _encode(key: HistoryKey, **fields) -> bytes:
    def iso(value):
        if isinstance(value, date):
            return value.isoformat()
        raise TypeError("unsupported history value")

    return json.dumps(
        {"format": 1, "key": asdict(key), **fields}, default=iso, ensure_ascii=False,
        sort_keys=True, allow_nan=False, separators=(",", ":"),
    ).encode("utf-8")


def _snapshot(snapshot: Snapshot) -> dict:
    # ファイルの系列には独自の原本と許諾があり、空の観測でも標準系列に変換しない。
    if type(snapshot) is not Snapshot or type(snapshot.series) is not Series:
        raise ValueError("expected standard daily observations")
    return {
        "series": asdict(snapshot.series), "period": asdict(snapshot.period), "as_of": snapshot.as_of,
        "rows": [
            {
                "day": row.day, "available_at": row.available_at, "evidence": asdict(row.evidence),
                "state": row.state, "value": row.value, "finality": row.finality,
            }
            for row in snapshot.observations
        ],
    }


def _period(data: dict) -> Period:
    return Period(date.fromisoformat(data["start"]), date.fromisoformat(data["end"]))


def _restore_snapshot(scope: Scope, data: dict) -> Snapshot:
    series = Series(**data["series"])
    rows = tuple(
        Observation(
            scope, series, date.fromisoformat(row["day"]), datetime.fromisoformat(row["available_at"]),
            Evidence(**row["evidence"]), row["state"], row["value"], row["finality"],
        )
        for row in data["rows"]
    )
    return Snapshot(scope, series, _period(data["period"]), datetime.fromisoformat(data["as_of"]), rows)


def _prediction(prediction: Prediction | None) -> dict | None:
    if prediction is None:
        return None
    value = prediction.daily_value
    return {
        "method": prediction.method, "daily_value": [value.numerator, value.denominator],
        "training_days": [row.day for row in prediction.training_observations],
    }


def encode_plan(key: HistoryKey, plan: Plan) -> bytes:
    """発行時に、実施・実績がまだない状態で保存する。"""
    if (
        type(key) is not HistoryKey or key.evaluation is not None or type(plan) is not Plan
        or plan.proposal != key.proposal or plan.history.scope != key.scope
    ):
        raise ValueError("expected matching daily plan")
    forecast = plan.prediction
    return _encode(
        key, history=_snapshot(plan.history), period=asdict(plan.period), goal=plan.goal,
        reference_term=plan.reference_term, kind=forecast.kind, reason=forecast.reason,
        missing_recent_actuals=forecast.missing_recent_actuals, start_too_late=forecast.start_too_late,
        baseline=_prediction(forecast.baseline), candidate=_prediction(forecast.candidate),
    )


def read_plan(key: HistoryKey, *, now: datetime, read: HistoryRead) -> Plan:
    """正本の採用行から発行時の予測を再計算し、版と内容をまとめて照合する。"""
    try:
        now = fixed_utc(now)
        if type(key) is HistoryKey and key.evaluation is None:
            content = _load(key, now, read)
            data = json.loads(content)
            plan = Plan(
                key.proposal, _restore_snapshot(key.scope, data["history"]), _period(data["period"]),
                data["goal"], data["reference_term"],
            )
            if plan.history.as_of <= now and encode_plan(key, plan) == content:
                return plan
    except Exception:
        # 照合不能な版、照会先の失敗ともに資料や例外の本文を返さない。
        pass
    raise PermissionError("daily history unavailable")


def _error(error: Error | None) -> dict | None:
    if error is None:
        return None
    return {"method": error.method, "mae": error.mean_absolute_error, "scored_days": error.scored_days}


def _evaluation(key: HistoryKey, result: Review) -> bytes:
    score = result.accuracy
    issued = encode_plan(replace(key, evaluation=None), result.plan)
    return _encode(
        key, plan_sha256=sha256(issued).hexdigest(), execution=asdict(result.execution),
        actuals=_snapshot(result.actuals),
        reference=None if result.reference is None else _snapshot(result.reference),
        method=result.method, status=result.status, outcome=result.outcome,
        reference_outcome=result.reference_outcome, reason=result.reason,
        accuracy=None if score is None else {
            "method": score.method, "reason": score.reason, "unscored_days": score.unscored_days,
            "baseline": _error(score.baseline), "candidate": _error(score.candidate),
            "candidate_worse": score.candidate_worse,
        },
    )


def encode_evaluation(
    key: HistoryKey, execution: Execution, actuals: Snapshot, reference: Snapshot | None = None,
    *, now: datetime, read: HistoryRead,
) -> bytes:
    """保存済みの発行版を使い、新しい評価版の保存内容を作る。"""
    now = fixed_utc(now)
    if (
        type(key) is not HistoryKey or key.evaluation is None
        or type(execution) is not Execution or execution.as_of > now
    ):
        raise ValueError("expected daily evaluation version and cutoff")
    plan = read_plan(replace(key, evaluation=None), now=now, read=read)
    return _evaluation(key, review(plan, execution, actuals, reference))


def _restore_execution(key: HistoryKey, data: dict) -> Execution:
    attempted = data["attempted_at"]
    return Execution(
        key.scope, key.proposal, Evidence(**data["evidence"]), datetime.fromisoformat(data["as_of"]),
        data["status"], None if attempted is None else datetime.fromisoformat(attempted),
        data["seasonality"], data["parallel_actions"], Effort(**data["baseline"]), Effort(**data["candidate"]),
    )


def read_evaluation(key: HistoryKey, *, now: datetime, read: HistoryRead) -> Review:
    """評価と発行の両正本を取り直し、同じ予測・実績・判定を再現できた場合だけ返す。"""
    try:
        now = fixed_utc(now)
        if type(key) is HistoryKey and key.evaluation is not None:
            content = _load(key, now, read)
            plan = read_plan(replace(key, evaluation=None), now=now, read=read)
            data = json.loads(content)
            execution = _restore_execution(key, data["execution"])
            actuals = _restore_snapshot(key.scope, data["actuals"])
            reference = None if data["reference"] is None else _restore_snapshot(key.scope, data["reference"])
            result = review(plan, execution, actuals, reference)
            if execution.as_of <= now and _evaluation(key, result) == content:
                return result
    except Exception:
        pass
    raise PermissionError("daily history unavailable")
