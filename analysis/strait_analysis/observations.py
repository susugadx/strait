"""仕事の範囲と分析時点で利用できた日次観測を固定する。"""

from dataclasses import InitVar, dataclass, field
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from math import isfinite
from typing import Literal


def require_text(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected nonempty text")


def fixed_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ValueError("expected UTC timestamp")
    # 地域時刻の巻き戻しで同じ瞬間が別の版として扱われるのを避ける。
    return value.replace(tzinfo=timezone.utc, fold=0)


def require_number(value: int | float) -> None:
    if type(value) not in (int, float):
        raise ValueError("expected finite number")
    try:
        finite = isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError("expected finite number")


def result_number(value: Fraction) -> float:
    """範囲外の計算結果を、実測ゼロや無限大に置き換えない。"""
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError("result outside numeric range") from exc
    if result == 0 and value:
        raise ValueError("result outside numeric range")
    return result


@dataclass(frozen=True)
class Scope:
    business_id: str
    purpose: str
    work_id: str
    region: str

    def __post_init__(self) -> None:
        for value in (self.business_id, self.purpose, self.work_id, self.region):
            require_text(value)


@dataclass(frozen=True)
class Series:
    term: str
    metric: str
    unit: str
    source: str

    def __post_init__(self) -> None:
        for value in (self.term, self.metric, self.unit, self.source):
            require_text(value)


@dataclass(frozen=True)
class Period:
    start: date
    end: date

    def __post_init__(self) -> None:
        if type(self.start) is not date or type(self.end) is not date or self.start > self.end:
            raise ValueError("expected ordered dates")

    @property
    def length(self) -> int:
        return (self.end - self.start).days + 1


@dataclass(frozen=True)
class Evidence:
    source_id: str
    revision: int

    def __post_init__(self) -> None:
        require_text(self.source_id)
        if type(self.revision) is not int or self.revision < 1:
            raise ValueError("expected positive revision")


@dataclass(frozen=True)
class Observation:
    scope: Scope
    series: Series
    day: date
    available_at: datetime
    evidence: Evidence
    state: Literal["measured", "estimated", "missing", "not_acquired", "failed"]
    value: int | float | None = None
    finality: Literal["provisional", "final"] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope) or not isinstance(self.series, Series):
            raise ValueError("expected observation scope and series")
        if not isinstance(self.evidence, Evidence):
            raise ValueError("expected observation evidence")
        object.__setattr__(self, "available_at", fixed_utc(self.available_at))
        if type(self.day) is not date or self.available_at.date() <= self.day:
            raise ValueError("daily observation must be available after its day ends")
        if self.state in ("measured", "estimated"):
            require_number(self.value)
        elif self.state not in ("missing", "not_acquired", "failed") or self.value is not None:
            raise ValueError("invalid observation state or value")
        if self.state == "measured":
            if self.finality not in ("provisional", "final"):
                raise ValueError("expected measurement finality")
        elif self.finality is not None:
            raise ValueError("only measurements have finality")


@dataclass(frozen=True)
class Snapshot:
    scope: Scope
    series: Series
    period: Period
    as_of: datetime
    # 採用値には未採用の版がない。時点を変える場合も必ず元の履歴を渡す。
    history: InitVar[tuple[Observation, ...]]
    observations: tuple[Observation, ...] = field(init=False)

    def __post_init__(self, history: tuple[Observation, ...]) -> None:
        if not isinstance(self.scope, Scope) or not isinstance(self.series, Series):
            raise ValueError("expected snapshot scope and series")
        if not isinstance(self.period, Period):
            raise ValueError("expected snapshot period")
        object.__setattr__(self, "as_of", fixed_utc(self.as_of))
        revisions: dict[tuple[date, int], Observation] = {}
        selected: dict[date, Observation] = {}
        for row in history:
            if not isinstance(row, Observation):
                raise ValueError("expected observation")
            if row.scope != self.scope or row.series != self.series:
                raise ValueError("observation scope or series mismatch")
            if not self.period.start <= row.day <= self.period.end or row.available_at > self.as_of:
                continue
            key = row.day, row.evidence.revision
            if revisions.setdefault(key, row) != row:
                raise ValueError("conflicting observation revision")
            current = selected.setdefault(row.day, row)
            # 版番号が比較可能なのは同じ原本を訂正した場合だけ。
            if row.evidence.source_id != current.evidence.source_id:
                raise ValueError("multiple sources for the same observation day")
            if row.evidence.revision > current.evidence.revision:
                selected[row.day] = row
        object.__setattr__(self, "observations", tuple(selected[day] for day in sorted(selected)))

    @property
    def measured(self) -> tuple[Observation, ...]:
        return tuple(row for row in self.observations if row.state == "measured")
