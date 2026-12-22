"""日付・検索語・ページがそろった本人の検索実績を同じ版で比較する。"""

import csv
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime
from io import StringIO
from typing import BinaryIO, Literal

from .file_metrics import (
    FileOrigin, FilePermission, FileReport, _check_finality, _count, _day, _file_text, _require_access,
    _select_file_revision,
)
from .observations import Evidence, Observation, Period, Snapshot, fixed_utc, require_text
from .search_performance import SearchComparison, SearchSeries, compare_search


@dataclass(frozen=True)
class SearchFileAccess:
    """認可元が検索語・ページ別の用途と取得条件まで確認した結果。"""

    permission: FilePermission
    coverage_id: str


SearchCheck = Callable[[FileReport, Literal["import", "read"]], SearchFileAccess | None]


def _access(
    report: FileReport, operation: Literal["import", "read"], now: datetime, allowed: SearchCheck,
) -> str:
    if not isinstance(report, FileReport) or report.medium != "search_console":
        raise ValueError("expected a search file")
    grant = allowed(report, operation)
    if not isinstance(grant, SearchFileAccess):
        raise PermissionError("search file access denied")
    checked = _require_access(report, operation, lambda *_: grant.permission)
    if checked != now or not isinstance(grant.coverage_id, str) or not grant.coverage_id.strip():
        raise PermissionError("expected current search file conditions")
    return grant.coverage_id


def _label(value: str) -> None:
    require_text(value)
    if value != value.strip() or "\0" in value:
        raise ValueError("invalid search field")


@dataclass(frozen=True)
class _FileSeries(SearchSeries):
    # 再構成時、外側の対象サイトや期間だけが差し替わった行を取り込まない。
    report: FileReport


@dataclass(frozen=True)
class _SearchImport:
    # 0行は取得元で確認した場合だけ記録する。復元時に行数が変わったら別の版が必要。
    origin: FileOrigin
    coverage_id: str
    row_count: int


@dataclass(frozen=True)
class SearchFileRevision(FileOrigin):
    coverage_id: str
    pairs: tuple[tuple[Observation, Observation], ...]
    imported: _SearchImport

    def __post_init__(self) -> None:
        super().__post_init__()
        require_text(self.coverage_id)
        if self.report.medium != "search_console" or not isinstance(self.pairs, tuple):
            raise ValueError("expected daily search pairs")
        origin = FileOrigin(self.report, self.evidence, self.acquired_at, self.available_at)
        if self.imported != _SearchImport(origin, self.coverage_id, len(self.pairs)):
            raise ValueError("search file differs from the original import")
        seen: set[tuple[date, str, str]] = set()
        for pair in self.pairs:
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise ValueError("expected paired search observations")
            clicks, impressions = pair
            self._check_row(clicks, "search_clicks", _FileSeries)
            self._check_row(impressions, "search_impressions", _FileSeries)
            series = clicks.series
            _label(series.term)
            _label(series.page)
            if (
                series.coverage_id != self.coverage_id
                or clicks.day != impressions.day
                or replace(series, metric="search_impressions") != impressions.series
            ):
                raise ValueError("search pair mismatch")
            key = clicks.day, series.term, series.page
            if key in seen:
                raise ValueError("duplicate daily search pair")
            seen.add(key)
        _check_finality(row for pair in self.pairs for row in pair)
        # 原本と復元版を同じ順で比較する。クリックと表示回数の組は崩さない。
        ordered = sorted(self.pairs, key=lambda pair: (pair[0].day, pair[0].series.term, pair[0].series.page))
        object.__setattr__(self, "pairs", tuple(ordered))


def parse_search_file(
    report: FileReport, text: str | BinaryIO, *, revision: int, acquired_at: datetime,
    available_at: datetime, finality: Literal["provisional", "final"],
    now: datetime, allowed: SearchCheck, confirmed_empty: bool = False,
) -> SearchFileRevision:
    """取込用に開いた原本から、同じ行にある二つの指標を組にして保持する。"""
    now = fixed_utc(now)
    coverage = _access(report, "import", now, allowed)
    if fixed_utc(acquired_at) > now or finality not in ("provisional", "final"):
        raise ValueError("invalid acquisition time or finality")
    evidence = Evidence(report.source_id, revision)
    reader = csv.reader(StringIO(_file_text(text).removeprefix("\ufeff"), newline=""), strict=True)
    pairs = []
    try:
        if next(reader, None) != ["day", "query", "page", "search_clicks", "search_impressions"]:
            raise ValueError("expected daily query and page counts")
        for row in reader:
            if not row:
                continue
            if len(row) != 5:
                raise ValueError("unexpected search columns")
            day = _day(row[0], report.period)
            query, page = row[1:3]

            def measured(metric: str, cell: str) -> Observation:
                count = _count(cell)
                series = _FileSeries(query, metric, "count", report.source_id, page, coverage, report)
                return Observation(
                    report.scope, series, day, available_at, evidence,
                    "missing" if count is None else "measured", count, None if count is None else finality,
                )

            pairs.append((measured("search_clicks", row[3]), measured("search_impressions", row[4])))
    except csv.Error:
        raise ValueError("invalid search file CSV") from None
    empty = len(pairs) == 0
    if confirmed_empty is not empty:
        raise ValueError("empty search file confirmation does not match rows")
    origin = FileOrigin(report, evidence, acquired_at, available_at)
    imported = _SearchImport(origin, coverage, len(pairs))
    return SearchFileRevision(
        report, evidence, acquired_at, available_at, coverage, tuple(pairs), imported,
    )


@dataclass(frozen=True)
class FileSearchComparison:
    origin: FileOrigin
    comparison: SearchComparison


def compare_search_file(
    report: FileReport, history: Iterable[SearchFileRevision], *, query: str, page: str,
    before: Period, after: Period, as_of: datetime, now: datetime, allowed: SearchCheck,
    evidence: Evidence | None = None,
) -> FileSearchComparison | None:
    """ファイル全体の版を先に決め、訂正で消えた検索語やページを旧版から補わない。"""
    now = fixed_utc(now)
    coverage = _access(report, "read", now, allowed)
    _label(query)
    _label(page)

    def permitted():
        for item in history:
            if not isinstance(item, SearchFileRevision) or item.coverage_id != coverage:
                raise ValueError("search file coverage mismatch")
            yield item

    selected = _select_file_revision(
        report, permitted(), as_of, now, SearchFileRevision, evidence=evidence,
    )
    if selected is None:
        return None
    clicks = _FileSeries(query, "search_clicks", "count", report.source_id, page, coverage, report)
    impressions = replace(clicks, metric="search_impressions")
    matched = tuple(pair for pair in selected.pairs if pair[0].series == clicks)
    result = compare_search(
        Snapshot(report.scope, clicks, report.period, as_of, tuple(pair[0] for pair in matched)),
        Snapshot(report.scope, impressions, report.period, as_of, tuple(pair[1] for pair in matched)),
        before=before, after=after, covered_period=report.period,
    )
    return FileSearchComparison(selected.imported.origin, result)
