"""日付・検索語・ページがそろった本人の検索実績を同じ版で比較する。"""

import csv
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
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


def _ordered_pairs(
    pairs: Iterable[tuple[Observation, Observation]],
) -> tuple[tuple[Observation, Observation], ...]:
    return tuple(sorted(pairs, key=lambda pair: (pair[0].day, pair[0].series.term, pair[0].series.page)))


@dataclass(frozen=True)
class _SearchImport:
    origin: FileOrigin
    coverage_id: str
    # 取込版と同じ不変の組を参照し、検索語やページを取込記録の表示に含めない。
    pairs: tuple[tuple[Observation, Observation], ...] = field(repr=False)

    def __post_init__(self) -> None:
        # 取込記録を組み直した場合も、版の照合に使う順序をここでそろえる。
        object.__setattr__(self, "pairs", _ordered_pairs(self.pairs))

    @property
    def row_count(self) -> int:
        return len(self.pairs)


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
        if (
            not isinstance(self.imported, _SearchImport)
            or self.imported.origin != origin
            or self.imported.coverage_id != self.coverage_id
            or self.imported.row_count != len(self.pairs)
        ):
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
        # 復元時は抽出対象外の行も含め、取込時と同じ順序で全組を照合する。
        if self.pairs is not self.imported.pairs:
            if _ordered_pairs(self.pairs) != self.imported.pairs:
                raise ValueError("search rows differ from the original import")
            object.__setattr__(self, "pairs", self.imported.pairs)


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
    imported = _SearchImport(origin, coverage, tuple(pairs))
    return SearchFileRevision(
        report, evidence, acquired_at, available_at, coverage, imported.pairs, imported,
    )


@dataclass(frozen=True)
class FileSearchComparison:
    origin: FileOrigin
    comparison: SearchComparison


@dataclass(frozen=True)
class RetainedSearchFile:
    """保存側が返す受領時の原本・版と保有期限、その版の明細。"""

    origin: FileOrigin
    retain_until: datetime | None
    revision: SearchFileRevision = field(repr=False)


ReadSearchFile = Callable[[FileOrigin], RetainedSearchFile | None]


def compare_search_file(
    report: FileReport, history: Iterable[SearchFileRevision], *, query: str, page: str,
    before: Period, after: Period, as_of: datetime, now: datetime, allowed: SearchCheck,
    evidence: Evidence | None = None,
) -> FileSearchComparison | None:
    """ファイル全体の版を先に決め、訂正で消えた検索語やページを旧版から補わない。"""
    results = _compare_search_pairs(
        report, history, pairs=((query, page),), before=before, after=after,
        as_of=as_of, now=now, allowed=allowed, evidence=evidence,
    )
    return results[0] if results is not None else None


def reopen_search_file(
    report: FileReport, saved: FileSearchComparison, *, now: datetime, allowed: SearchCheck,
    read: ReadSearchFile,
) -> FileSearchComparison:
    """保存した検索語・ページと期間で当時の比較を再計算する。"""
    if not isinstance(saved, FileSearchComparison):
        raise ValueError("expected a saved search comparison")
    result, = _reopen_search_pairs(report, saved.origin, (saved.comparison,), now, allowed, read)
    if result != saved:
        raise ValueError("saved search comparison differs from the original")
    return result


def _reopen_search_pairs(
    report: FileReport, origin: FileOrigin, comparisons: tuple[SearchComparison, ...],
    now: datetime, allowed: SearchCheck, read: ReadSearchFile,
) -> tuple[FileSearchComparison, ...]:
    now = fixed_utc(now)
    if type(origin) is not FileOrigin or origin.report != report or not comparisons:
        raise ValueError("expected a saved comparison for this report")
    first = comparisons[0]
    for item in comparisons:
        if (
            not isinstance(item, SearchComparison) or not isinstance(item.series, _FileSeries)
            or item.series.report != report or item.scope != report.scope
            or item.series.coverage_id != first.series.coverage_id
            or item.as_of != first.as_of or item.as_of < origin.available_at
            or item.before.period != first.before.period or item.after.period != first.after.period
        ):
            raise ValueError("inconsistent saved search conditions")

    def retained():
        # 共通の読取許可・取得条件・判定時刻の検査後に、指定した1版だけを求める。
        stored = read(origin)
        if (
            not isinstance(stored, RetainedSearchFile) or stored.origin != origin
            or not isinstance(stored.revision, SearchFileRevision) or stored.revision.imported.origin != origin
        ):
            raise ValueError("requested search file unavailable or mismatched")
        if stored.retain_until is None or now >= fixed_utc(stored.retain_until):
            raise PermissionError("search file revision no longer retained")
        yield stored.revision

    results = _compare_search_pairs(
        report, retained(), pairs=((c.series.term, c.series.page) for c in comparisons),
        before=first.before.period, after=first.after.period, as_of=first.as_of, now=now,
        allowed=allowed, evidence=origin.evidence, expected_coverage=first.series.coverage_id,
    )
    if results is None:
        raise ValueError("requested search file unavailable")
    return results


def _compare_search_pairs(
    report: FileReport, history: Iterable[SearchFileRevision], *, pairs: Iterable[tuple[str, str]],
    before: Period, after: Period, as_of: datetime, now: datetime, allowed: SearchCheck,
    evidence: Evidence | None, expected_coverage: str | None = None,
) -> tuple[FileSearchComparison, ...] | None:
    """現在の許可と採用版を一度だけ決め、指定した組を入力順に比較する。"""
    now = fixed_utc(now)
    coverage = _access(report, "read", now, allowed)
    if expected_coverage is not None and coverage != expected_coverage:
        raise PermissionError("search file conditions changed")
    groups: dict[tuple[str, str], list[tuple[Observation, Observation]]] = {}
    for key in pairs:
        if not isinstance(key, tuple) or len(key) != 2:
            raise ValueError("expected a query and page pair")
        _label(key[0])
        _label(key[1])
        if key in groups:
            raise ValueError("duplicate query and page pair")
        groups[key] = []
    if not groups:
        raise ValueError("expected at least one query and page pair")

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

    for row in selected.pairs:
        series = row[0].series
        matched = groups.get((series.term, series.page))
        if matched is not None:
            matched.append(row)

    results = []
    for (query, page), matched in groups.items():
        clicks = _FileSeries(query, "search_clicks", "count", report.source_id, page, coverage, report)
        impressions = replace(clicks, metric="search_impressions")
        result = compare_search(
            Snapshot(report.scope, clicks, report.period, as_of, tuple(pair[0] for pair in matched)),
            Snapshot(report.scope, impressions, report.period, as_of, tuple(pair[1] for pair in matched)),
            before=before, after=after, covered_period=report.period,
        )
        results.append(FileSearchComparison(selected.imported.origin, result))
    return tuple(results)
