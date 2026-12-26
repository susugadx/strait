"""許可と観測範囲を照合し、媒体ごとの日次件数を集計する。"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction
from typing import Literal

from .file_metrics import AccessCheck, FilePermission, FileReport, FileRevision, read_file_report
from .observations import Evidence, Period, Scope, fixed_utc, require_text


# Strait 内の架空例の定義。提供会社の指標一覧や取得可否を表さない。
_METRICS = {
    "search_console": {"search_clicks"},
    "ga4": {"page_views", "measurement_events"},
    "posthog": {"measurement_events"},
    "cloudflare": {"http_requests"},
    "instagram": {"post_reactions"},
    "youtube": {"video_views"},
    "line_official": {"message_reactions"},
    "x": {"post_reactions"},
}
_PUBLIC_MEDIA = {"instagram", "youtube", "x"}


@dataclass(frozen=True)
class ChannelSeries:
    scope: Scope
    target_id: str
    medium: str
    period: Period
    metric: str
    definition: str
    unit: str
    visibility: Literal["public", "authorized"]
    route: Literal["automatic", "official_file", "draft", "disconnected"]

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope) or not isinstance(self.period, Period):
            raise ValueError("expected channel scope and period")
        for value in (self.target_id, self.medium, self.metric, self.definition, self.unit):
            require_text(value)
        if self.visibility not in ("public", "authorized"):
            raise ValueError("invalid measurement visibility")
        if self.route not in ("automatic", "official_file", "draft", "disconnected"):
            raise ValueError("invalid measurement route")


@dataclass(frozen=True)
class ChannelAccess:
    """呼び出し元が現在確認した、対象と用途ごとの集計・利用許可。"""

    series: ChannelSeries
    status: Literal["allowed", "unknown", "revoked", "paid"]
    retain_until: datetime | None

    def __post_init__(self) -> None:
        if not isinstance(self.series, ChannelSeries):
            raise ValueError("expected channel permission scope")
        if self.status not in ("allowed", "unknown", "revoked", "paid"):
            raise ValueError("invalid measurement access")
        if self.retain_until is not None:
            object.__setattr__(self, "retain_until", fixed_utc(self.retain_until))


@dataclass(frozen=True)
class ChannelObservation:
    series: ChannelSeries
    day: date
    acquired_at: datetime
    evidence: Evidence
    state: Literal["measured", "missing", "not_acquired", "failed", "forbidden", "rate_limited"]
    count: int | None = None
    impressions: int | None = None
    finality: Literal["provisional", "final"] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.series, ChannelSeries) or not isinstance(self.evidence, Evidence):
            raise ValueError("expected channel series and evidence")
        object.__setattr__(self, "acquired_at", fixed_utc(self.acquired_at))
        if type(self.day) is not date or self.acquired_at.date() <= self.day:
            raise ValueError("channel observation must be acquired after its UTC day ends")
        if self.state == "measured":
            if type(self.count) is not int or self.count < 0:
                raise ValueError("expected nonnegative event count")
            if self.series.medium == "search_console" and self.series.metric == "search_clicks":
                if type(self.impressions) is not int or self.impressions < 0:
                    raise ValueError("expected matching site impressions")
            elif self.impressions is not None:
                raise ValueError("only search clicks have matching site impressions")
            if self.finality not in ("provisional", "final"):
                raise ValueError("expected channel measurement finality")
        elif (
            self.state not in ("missing", "not_acquired", "failed", "forbidden", "rate_limited")
            or any(value is not None for value in (self.count, self.impressions, self.finality))
        ):
            raise ValueError("invalid channel observation state or value")


@dataclass(frozen=True)
class ChannelTotals:
    series: ChannelSeries
    count: int | None = None
    impressions: int | None = None
    click_through_rate: Fraction | None = None
    observations: tuple[ChannelObservation, ...] = ()
    reason: str | None = None

    @property
    def finality(self) -> Literal["provisional", "final"] | None:
        """採用した日別件数の確度。率が保留でも件数の確度は変わらない。"""
        if self.count is None or not self.observations:
            return None
        return "final" if all(row.finality == "final" for row in self.observations) else "provisional"


def _access_reason(series: ChannelSeries, access: ChannelAccess, now: datetime) -> str | None:
    if access.series != series:
        return "access_scope_mismatch"
    if access.status != "allowed":
        return f"access_{access.status}"
    if access.retain_until is None or now >= access.retain_until:
        return "retention_unavailable"
    return None


def file_channel(report: FileReport) -> ChannelSeries:
    """同じ出典 ID の訂正だけを扱う。対象や集計条件が異なる原本は別の系列にする。"""
    return ChannelSeries(
        report.scope, report.target_id, report.medium, report.period,
        "search_clicks" if report.medium == "search_console" else "page_views",
        report.source_id, "count", "authorized", "official_file",
    )


def aggregate_file_report(
    report: FileReport,
    history: Iterable[FileRevision],
    access: ChannelAccess,
    *,
    as_of: datetime,
    now: datetime,
    allowed: AccessCheck,
    evidence: Evidence | None = None,
) -> ChannelTotals:
    """読取と集計の両方を現時点で確認し、採用版の日別総計だけを使う。"""
    series = file_channel(report)
    now = fixed_utc(now)
    reason = _access_reason(series, access, now)
    if reason:
        return ChannelTotals(series, reason=reason)

    def current_permission(candidate, operation):
        permission = allowed(candidate, operation)
        if not isinstance(permission, FilePermission) or fixed_utc(permission.checked_at) != now:
            return None
        return permission

    try:
        selected = read_file_report(
            report, history, as_of=as_of, allowed=current_permission, evidence=evidence,
        )
    except PermissionError:
        return ChannelTotals(series, reason="file_access_denied")
    if selected is None:
        return ChannelTotals(series, reason="observation_unavailable")
    search = report.medium == "search_console"
    if search and not selected.site_impressions:
        return ChannelTotals(series, reason="missing")
    daily = []
    for index, total in enumerate(selected.totals):
        shown = selected.site_impressions[index] if search else None
        if total.value is None or (shown is not None and shown.value is None):
            return ChannelTotals(series, reason="missing")
        daily.append(ChannelObservation(
            series, total.day, selected.acquired_at, total.evidence, "measured",
            total.value, shown.value if shown else None, total.finality,
        ))
    return aggregate_channel(series, access, tuple(daily), now=now)


def aggregate_channel(
    series: ChannelSeries,
    access: ChannelAccess,
    observations: tuple[ChannelObservation, ...],
    *,
    now: datetime,
) -> ChannelTotals:
    """同じ範囲の日次合計を、重複や欠測のある部分集計に置き換えない。"""
    now = fixed_utc(now)
    reason = _access_reason(series, access, now)
    if reason:
        return ChannelTotals(series, reason=reason)
    if series.route in ("draft", "disconnected"):
        return ChannelTotals(series, reason=series.route)
    if (
        series.unit != "count"
        or series.metric not in _METRICS.get(series.medium, ())
        or (series.visibility == "public" and series.medium not in _PUBLIC_MEDIA)
    ):
        return ChannelTotals(series, reason="unsupported_series")

    daily: dict[date, ChannelObservation] = {}
    for row in observations:
        if row.series != series or not series.period.start <= row.day <= series.period.end:
            return ChannelTotals(series, reason="observation_scope_mismatch")
        if row.acquired_at > now:
            return ChannelTotals(series, reason="observation_unavailable")
        # 日付ごとに1件の合計値。採用版の絞り込みは呼び出し元で済ませる。
        if daily.setdefault(row.day, row) != row:
            return ChannelTotals(series, reason="conflicting_observations")

    ordered = tuple(daily[day] for day in sorted(daily))
    for row in ordered:
        if row.state != "measured":
            return ChannelTotals(series, reason=row.state)
    if len(ordered) != series.period.length:
        return ChannelTotals(series, reason="missing")

    return _totals(series, ordered)


def _totals(series: ChannelSeries, ordered: tuple[ChannelObservation, ...]) -> ChannelTotals:
    """全期間の照合を通った日別行を集計する。"""
    count = sum(row.count for row in ordered)
    if series.medium != "search_console":
        return ChannelTotals(series, count=count, observations=ordered)
    impressions = sum(row.impressions for row in ordered)
    # 表示のない日に記録されたクリックを、別の日の表示で割らない。
    if any(row.count and row.impressions == 0 for row in ordered):
        return ChannelTotals(series, count, impressions, observations=ordered, reason="unpaired_clicks")
    return ChannelTotals(
        series, count=count, impressions=impressions, observations=ordered,
        click_through_rate=Fraction(count, impressions) if impressions else None,
        reason=None if impressions else "zero_impressions",
    )


@dataclass(frozen=True)
class ChannelWindow:
    period: Period
    totals: ChannelTotals


@dataclass(frozen=True)
class ChannelComparison:
    before: ChannelWindow
    after: ChannelWindow
    count_delta: int | None = None
    impression_delta: int | None = None
    ctr_delta: Fraction | None = None
    reason: str | None = None


def _compare_periods(full: ChannelTotals, before: Period, after: Period) -> ChannelComparison:
    period = full.series.period
    if (
        not isinstance(before, Period) or not isinstance(after, Period)
        or before.length != after.length or before.end >= after.start
        or before.start < period.start or after.end > period.end
    ):
        raise ValueError("expected ordered equal-length windows within the channel period")

    def window(span: Period) -> ChannelWindow:
        # 許可と原本の期間は固定し、欠測のない日付順の行から対象日だけを選ぶ。
        start = (span.start - period.start).days
        rows = full.observations[start:start + span.length]
        return ChannelWindow(span, _totals(full.series, rows))

    if full.count is None:
        return ChannelComparison(ChannelWindow(before, full), ChannelWindow(after, full), reason=full.reason)
    first, second = window(before), window(after)
    left, right = first.totals, second.totals
    if left.finality != "final" or right.finality != "final":
        return ChannelComparison(first, second, reason="provisional")
    impression_delta = ctr_delta = None
    if left.impressions is not None and right.impressions is not None:
        impression_delta = right.impressions - left.impressions
    if left.click_through_rate is not None and right.click_through_rate is not None:
        ctr_delta = right.click_through_rate - left.click_through_rate
    return ChannelComparison(first, second, right.count - left.count, impression_delta, ctr_delta)


def compare_channel_periods(
    series: ChannelSeries,
    access: ChannelAccess,
    observations: tuple[ChannelObservation, ...],
    *,
    before: Period,
    after: Period,
    now: datetime,
) -> ChannelComparison:
    """系列の全日を照合する分析用。暫定の件数は残し、差は両期の確定後に出す。"""
    full = aggregate_channel(series, access, observations, now=now)
    return _compare_periods(full, before, after)


def compare_file_report_periods(
    report: FileReport,
    history: Iterable[FileRevision],
    access: ChannelAccess,
    *,
    before: Period,
    after: Period,
    as_of: datetime,
    now: datetime,
    allowed: AccessCheck,
    evidence: Evidence | None = None,
) -> ChannelComparison:
    """現在の許可で読める1版の全日を照合する分析用。Web の選択日集計とは区別する。"""
    full = aggregate_file_report(
        report, history, access, as_of=as_of, now=now, allowed=allowed, evidence=evidence,
    )
    return _compare_periods(full, before, after)
