"""許可済みの検索語とページの組について日次の検索実績を読む。"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import Literal

from .observations import Observation, Period, Scope, Series, Snapshot, require_text


@dataclass(frozen=True)
class SearchSeries(Series):
    page: str
    coverage_id: str

    def __post_init__(self) -> None:
        super().__post_init__()
        require_text(self.page)
        require_text(self.coverage_id)
        if self.metric not in ("search_clicks", "search_impressions") or self.unit != "count":
            raise ValueError("search series requires click or impression counts")


CtrPendingReason = Literal[
    "outside_coverage", "unconfirmed_observations", "mismatched_evidence", "zero_impressions"
]


@dataclass(frozen=True)
class SearchDay:
    day: date
    clicks: Observation | None
    impressions: Observation | None
    click_count: int | None
    impression_count: int | None
    ctr: Fraction | None
    ctr_pending_reason: CtrPendingReason | None


@dataclass(frozen=True)
class SearchPerformance:
    clicks: Snapshot
    impressions: Snapshot
    covered_period: Period | None
    days: tuple[SearchDay, ...]


def _measured_count(row: Observation | None) -> int | None:
    if row is None or row.state != "measured":
        return None
    count = int(row.value)
    if row.value != count or count < 0:
        raise ValueError("search observations require nonnegative integer counts")
    return count


def _search_day(
    day: date, clicks: Observation | None, impressions: Observation | None, covered: bool
) -> SearchDay:
    if not covered:
        return SearchDay(day, None, None, None, None, None, "outside_coverage")

    click_count, impression_count = _measured_count(clicks), _measured_count(impressions)
    reason: CtrPendingReason | None = None
    ctr = None
    if (
        click_count is None or impression_count is None
        or clicks.finality != "final" or impressions.finality != "final"
    ):
        reason = "unconfirmed_observations"
    elif clicks.evidence != impressions.evidence:
        reason = "mismatched_evidence"
    elif impression_count == 0:
        reason = "zero_impressions"
    else:
        ctr = Fraction(click_count, impression_count)
    return SearchDay(day, clicks, impressions, click_count, impression_count, ctr, reason)


def _index_search(
    clicks: Snapshot, impressions: Snapshot, covered_period: Period | None,
) -> Callable[[Period], tuple[SearchDay, ...]]:
    left, right = clicks.series, impressions.series
    if (
        not isinstance(left, SearchSeries) or not isinstance(right, SearchSeries)
        or left.metric != "search_clicks"
        or replace(left, metric="search_impressions") != right
        or (clicks.scope, clicks.period, clicks.as_of)
        != (impressions.scope, impressions.period, impressions.as_of)
    ):
        raise ValueError("search performance requires matching click and impression snapshots")
    if covered_period is not None and not isinstance(covered_period, Period):
        raise ValueError("expected a coverage period")

    def covered(day: date) -> bool:
        return covered_period is not None and covered_period.start <= day <= covered_period.end

    def index(snapshot: Snapshot) -> dict[date, Observation]:
        rows = {}
        for row in snapshot.observations:
            if not covered(row.day):
                raise ValueError("search observation outside declared coverage")
            _measured_count(row)
            rows[row.day] = row
        return rows

    # 原本の観測行をすべて検査し、日別の出力は要求された区間だけに絞る。
    click_rows, impression_rows = index(clicks), index(impressions)

    def days(period: Period) -> tuple[SearchDay, ...]:
        dates = (period.start + timedelta(days=offset) for offset in range(period.length))
        return tuple(
            _search_day(day, click_rows.get(day), impression_rows.get(day), covered(day))
            for day in dates
        )

    return days


def search_performance(
    clicks: Snapshot, impressions: Snapshot, *, covered_period: Period | None
) -> SearchPerformance:
    """同じ取得範囲の二系列を日付でそろえ、各日の採用版を残す。"""
    days = _index_search(clicks, impressions, covered_period)
    return SearchPerformance(clicks, impressions, covered_period, days(clicks.period))


@dataclass(frozen=True)
class SearchWindow:
    period: Period
    days: tuple[SearchDay, ...]
    click_count: int | None
    impression_count: int | None
    ctr: Fraction | None


@dataclass(frozen=True)
class FixedCtrScenario:
    assumed_clicks: Fraction
    change_from_before: Fraction
    difference_from_assumed: Fraction


@dataclass(frozen=True)
class SearchComparison:
    scope: Scope
    series: SearchSeries
    as_of: datetime
    period: Period
    covered_period: Period | None
    before: SearchWindow
    after: SearchWindow
    click_delta: int | None
    impression_delta: int | None
    relative_click_change: Fraction | None
    ctr_delta: Fraction | None
    fixed_ctr_scenario: FixedCtrScenario | None = None


def _confirmed_total(rows: Iterable[Observation | None]) -> int | None:
    total = 0
    for row in rows:
        if row is None or row.state != "measured" or row.finality != "final":
            return None
        total += int(row.value)
    return total


def _window(period: Period, days: tuple[SearchDay, ...]) -> SearchWindow:
    clicks = _confirmed_total(day.clicks for day in days)
    shown = _confirmed_total(day.impressions for day in days)
    # 実測の0件・0表示は合計を変えない。版がずれた日は分子と分母を組にしない。
    paired = all(
        day.ctr is not None
        or (day.ctr_pending_reason == "zero_impressions" and day.click_count == 0)
        for day in days
    )
    ctr = Fraction(clicks, shown) if paired and clicks is not None and shown else None
    return SearchWindow(period, days, clicks, shown, ctr)


def compare_search(
    clicks: Snapshot,
    impressions: Snapshot,
    *,
    before: Period,
    after: Period,
    covered_period: Period | None,
) -> SearchComparison:
    """同じ判定時点で2期間の総計を照合し、選択した日の根拠を残す。"""
    if (
        not isinstance(before, Period) or not isinstance(after, Period)
        or before.length != after.length or before.end >= after.start
        or before.start < clicks.period.start or after.end > clicks.period.end
    ):
        raise ValueError("expected ordered equal-length windows within the search period")
    days = _index_search(clicks, impressions, covered_period)
    first = _window(before, days(before))
    second = _window(after, days(after))
    click_delta = impression_delta = ctr_delta = None
    if first.click_count is not None and second.click_count is not None:
        click_delta = second.click_count - first.click_count
    if first.impression_count is not None and second.impression_count is not None:
        impression_delta = second.impression_count - first.impression_count
    scenario = None
    if first.ctr is not None and second.ctr is not None:
        ctr_delta = second.ctr - first.ctr
        assumed = first.ctr * second.impression_count
        scenario = FixedCtrScenario(
            assumed, assumed - first.click_count, second.click_count - assumed,
        )
    change = Fraction(click_delta, first.click_count) if click_delta is not None and first.click_count else None
    return SearchComparison(
        clicks.scope, clicks.series, clicks.as_of, clicks.period, covered_period, first, second,
        click_delta, impression_delta, change, ctr_delta, scenario,
    )
