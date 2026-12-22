"""許可された本人の実績ファイルを、版付きの日次観測に変換する。"""

import csv
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from io import StringIO
from itertools import chain
import re
from typing import BinaryIO, Literal

from .observations import Evidence, Observation, Period, Scope, Series, fixed_utc, require_text


_FORMATS = {
    "search_console": ("search_clicks", "query", ("Date", "Clicks"), ("日付", "クリック数")),
    "ga4": ("page_views", "page", ("Date", "Views"), ("日付", "表示回数")),
}
_COUNT = re.compile(r"[0-9]+")
_MAX_COUNT = (1 << 63) - 1
_MAX_FIELD_CHARACTERS = 131_072
_MAX_FILE_CHARACTERS = 1_048_576
_MAX_FILE_BYTES = 4 * _MAX_FILE_CHARACTERS


@dataclass(frozen=True)
class FileReport:
    scope: Scope
    target_id: str
    medium: Literal["search_console", "ga4"]
    period: Period
    source_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope) or not isinstance(self.period, Period):
            raise ValueError("expected file report scope and period")
        require_text(self.target_id)
        require_text(self.source_id)
        if not isinstance(self.medium, str) or self.medium not in _FORMATS:
            raise ValueError("unsupported file report format")


@dataclass(frozen=True)
class _ReportSeries(Series):
    # 明細名だけでは、どのプロパティのどの期間から来た行かを復元できない。
    report: FileReport


@dataclass(frozen=True)
class FileOrigin:
    report: FileReport
    evidence: Evidence
    acquired_at: datetime
    available_at: datetime

    def __post_init__(self) -> None:
        # 保存済みの行から再構成するときも、外側の出典だけで許可を判定しない。
        if not isinstance(self.report, FileReport) or not isinstance(self.evidence, Evidence):
            raise ValueError("invalid file revision")
        if self.evidence.source_id != self.report.source_id:
            raise ValueError("file report source mismatch")
        acquired_at = fixed_utc(self.acquired_at)
        available_at = fixed_utc(self.available_at)
        if acquired_at.date() <= self.report.period.end or available_at < acquired_at:
            raise ValueError("file must be acquired after its report period and before use")
        object.__setattr__(self, "acquired_at", acquired_at)
        object.__setattr__(self, "available_at", available_at)

    def _check_row(
        self, row: Observation, metric: str, series_type: type[Series] = _ReportSeries,
    ) -> None:
        if (
            not isinstance(row, Observation)
            or row.scope != self.report.scope
            or row.evidence != self.evidence
            or row.available_at != self.available_at
            or not self.report.period.start <= row.day <= self.report.period.end
            # ページなどの追加の絞り込みがある系列は、名称が一致しても別の集計軸。
            or type(row.series) is not series_type
            or getattr(row.series, "report", None) != self.report
            or row.series.source != self.report.source_id
            or row.series.metric != metric
            or row.series.unit != "count"
        ):
            raise ValueError("file observation scope mismatch")
        _check_file_count(row)


def _check_file_count(row: Observation) -> None:
    if row.state != "missing" and (
        row.state != "measured" or type(row.value) is not int or not 0 <= row.value <= _MAX_COUNT
    ):
        raise ValueError("invalid daily file count")


def _check_finality(rows: Iterable[Observation]) -> None:
    # 確度は取込時のファイル単位で指定する。欠測には確度がない。
    if len({row.finality for row in rows if row.finality is not None}) > 1:
        raise ValueError("inconsistent measurement finality")


@dataclass(frozen=True)
class FileRevision(FileOrigin):
    totals: tuple[Observation, ...]
    details: tuple[Observation, ...]
    site_impressions: tuple[Observation, ...] = ()

    def __post_init__(self) -> None:
        super().__post_init__()
        metric, axis, _, _ = _FORMATS[self.report.medium]
        if not self.totals and not self.details:
            raise ValueError("file report contains no observations")
        totals: dict[date, int | None] = {}
        sums: dict[date, int] = {}
        seen: set[tuple[date, str]] = set()
        for rows, is_total in ((self.totals, True), (self.details, False)):
            if not isinstance(rows, tuple):
                raise ValueError("expected immutable file observations")
            for row in rows:
                self._check_row(row, metric)
                if is_total:
                    if row.series.term != f"target:{self.report.target_id}" or row.day in totals:
                        raise ValueError("invalid daily file total")
                    totals[row.day] = row.value
                    continue
                key, _, detail = row.series.term.partition(":")
                if key != axis or not detail or detail != detail.strip() or (row.day, detail) in seen:
                    raise ValueError("invalid daily file detail")
                seen.add((row.day, detail))
                if row.value is not None:
                    sums[row.day] = sums.get(row.day, 0) + row.value
        if not isinstance(self.site_impressions, tuple):
            raise ValueError("expected immutable site impressions")
        if self.site_impressions:
            if self.report.medium != "search_console":
                raise ValueError("site impressions require a search report")
            for clicks, shown in zip(self.totals, self.site_impressions, strict=True):
                self._check_row(shown, "site_impressions")
                if shown.day != clicks.day or shown.series.term != clicks.series.term:
                    raise ValueError("unmatched daily site impressions")
        _check_finality(chain(self.totals, self.details, self.site_impressions))
        # 欠測や不完全な明細から総計を復元しない。
        for day, total in totals.items():
            if total is not None and sums.get(day, 0) > total:
                raise ValueError("details exceed daily total")

        # 行の重複とクリック・表示の日付対応を確かめた後に、復元版も同じ順に固定する。
        object.__setattr__(self, "totals", tuple(sorted(self.totals, key=lambda row: row.day)))
        object.__setattr__(self, "details", tuple(sorted(self.details, key=lambda row: (row.day, row.series.term))))
        object.__setattr__(self, "site_impressions", tuple(sorted(self.site_impressions, key=lambda row: row.day)))


@dataclass(frozen=True)
class FilePermission:
    """認可元がこの操作のために現在の利用条件を確認した結果。"""

    report: FileReport
    operation: Literal["import", "read"]
    checked_at: datetime
    retain_until: datetime | None


AccessCheck = Callable[[FileReport, Literal["import", "read"]], FilePermission | None]


def _require_access(
    report: FileReport, operation: Literal["import", "read"], allowed: AccessCheck
) -> datetime:
    if not isinstance(report, FileReport):
        raise ValueError("expected file report")
    permission = allowed(report, operation)
    if (
        not isinstance(permission, FilePermission)
        or permission.report != report
        or permission.operation != operation
        or permission.retain_until is None
        or fixed_utc(permission.checked_at) >= fixed_utc(permission.retain_until)
    ):
        raise PermissionError("file report access denied")
    return fixed_utc(permission.checked_at)


def _day(cell: str, period: Period) -> date:
    try:
        day = date.fromisoformat(cell)
    except ValueError:
        raise ValueError("expected ISO calendar date") from None
    if cell != day.isoformat():
        raise ValueError("expected ISO calendar date")
    if not period.start <= day <= period.end:
        raise ValueError("observation outside report period")
    return day


def _count(cell: str) -> int | None:
    if cell == "":
        return None
    if not _COUNT.fullmatch(cell):
        raise ValueError("expected nonnegative integer count")
    # 大きなゼロ埋めを整数に変換せず、有効桁だけで上限を判定する。
    digits = cell.lstrip("0") or "0"
    if len(digits) > len(str(_MAX_COUNT)):
        raise ValueError("count outside supported range")
    count = int(digits)
    if count > _MAX_COUNT:
        raise ValueError("count outside supported range")
    return count


def _read_rows(
    text: str, report: FileReport
) -> tuple[dict[date, int | None], dict[tuple[date, str], int | None], dict[date, int | None]]:
    metric, _, short_en, short_ja = _FORMATS[report.medium]
    reader = csv.reader(StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
    totals: dict[date, int | None] = {}
    details: dict[tuple[date, str], int | None] = {}
    impressions: dict[date, int | None] = {}
    try:
        header = tuple(next(reader, ()))
        paired = report.medium == "search_console" and header in (
            (*short_en, "Impressions"), (*short_ja, "表示回数"),
        )
        short = paired or header in (short_en, short_ja)
        if not short and header != ("day", "kind", "detail", metric):
            raise ValueError("unsupported file report columns")
        for row in reader:
            if not row:
                continue
            if len(row) != len(header):
                raise ValueError("unexpected file report columns")
            day = _day(row[0], report.period)
            kind, detail = ("total", "") if short else (row[1], row[2])
            count = _count(row[1] if short else row[3])
            if kind == "total" and detail == "":
                if day in totals:
                    raise ValueError("duplicate daily total")
                totals[day] = count
                if paired:
                    impressions[day] = _count(row[2])
            elif kind == "detail" and detail and detail == detail.strip():
                key = day, detail
                if key in details:
                    raise ValueError("duplicate daily detail")
                details[key] = count
            else:
                raise ValueError("invalid file report row kind or detail")
    except csv.Error:
        raise ValueError("invalid file report CSV") from None
    if not totals and not details:
        raise ValueError("file report contains no observations")
    return totals, details, impressions


def _read_utf8(stream: BinaryIO) -> str:
    if not hasattr(stream, "seekable") or not stream.seekable() or stream.tell() != 0:
        raise ValueError("expected complete file at offset zero")
    data = bytearray()
    while len(data) <= _MAX_FILE_BYTES:
        block = stream.read(min(65536, _MAX_FILE_BYTES + 1 - len(data)))
        if not isinstance(block, bytes):
            raise ValueError("expected binary file")
        if not block:
            try:
                return data.decode("utf-8")
            except UnicodeDecodeError:
                raise ValueError("expected UTF-8 file") from None
        data.extend(block)
    raise ValueError("expected bounded binary file")


def _file_text(text: str | BinaryIO) -> str:
    # 呼出側が選択したローカルファイルを先頭から読む。パスや URL は開かない。
    if not isinstance(text, str):
        text = _read_utf8(text)
    if len(text) > _MAX_FILE_CHARACTERS or "\0" in text:
        raise ValueError("expected bounded file report text")
    _check_csv_fields(text.removeprefix("\ufeff"))
    return text


def _check_csv_fields(text: str) -> None:
    # strict=True でも非引用セル途中の " は通る。引用位置と復号後の長さを同時に確かめる。
    # 共有の CSV パーサーの設定は変更しない。
    limit = min(_MAX_FIELD_CHARACTERS, csv.field_size_limit())
    quoted = False
    width = 0
    i = 0
    while i < len(text):
        char = text[i]
        i += 1
        if char == '"':
            if quoted and text.startswith('"', i):
                i += 1  # 二重の引用符は値の1文字
            else:
                if not quoted and width:
                    raise ValueError("invalid file report CSV")
                quoted = not quoted
                continue
        elif not quoted and char in ",\r\n":
            width = 0
            continue
        width += 1
        if width > limit:
            raise ValueError("file report field too long")


def parse_file_report(
    report: FileReport,
    text: str | BinaryIO,
    *,
    revision: int,
    acquired_at: datetime,
    available_at: datetime,
    finality: Literal["provisional", "final"],
    allowed: AccessCheck,
) -> FileRevision:
    """限定 CSV の1版を検証して日別総計と明細の系列へ分ける。"""
    checked_at = _require_access(report, "import", allowed)
    text = _file_text(text)
    acquired_at = fixed_utc(acquired_at)
    available_at = fixed_utc(available_at)
    if acquired_at > checked_at:
        raise ValueError("acquisition in the future")
    # 期間と利用可能日時の整合は FileRevision が再構成時にも確認する。
    if finality not in ("final", "provisional"):
        raise ValueError("expected file measurement finality")
    evidence = Evidence(report.source_id, revision)
    totals, details, impressions = _read_rows(text, report)

    metric, axis, _, _ = _FORMATS[report.medium]

    def observation(day: date, term: str, count: int | None, measure: str = metric) -> Observation:
        return Observation(
            report.scope, _ReportSeries(term, measure, "count", report.source_id, report),
            day, available_at, evidence,
            "missing" if count is None else "measured", count,
            None if count is None else finality,
        )

    target = f"target:{report.target_id}"
    return FileRevision(
        report, evidence, acquired_at, available_at,
        tuple(observation(day, target, count) for day, count in totals.items()),
        tuple(observation(day, f"{axis}:{detail}", count) for (day, detail), count in details.items()),
        tuple(observation(day, target, count, "site_impressions") for day, count in impressions.items()),
    )


def read_file_report(
    report: FileReport,
    history: Iterable[FileRevision],
    *,
    as_of: datetime,
    allowed: AccessCheck,
    evidence: Evidence | None = None,
) -> FileRevision | None:
    """その時点までに利用できた版を一つ選び、明細を別の版から補わない。"""
    checked_at = _require_access(report, "read", allowed)
    return _select_file_revision(report, history, as_of, checked_at, FileRevision, evidence=evidence)


def _select_file_revision[R: FileOrigin](
    report: FileReport, history: Iterable[R], as_of: datetime, checked_at: datetime, kind: type[R],
    *, evidence: Evidence | None = None,
) -> R | None:
    """認可後、集計軸を混ぜずにファイル全体で一つの版を選ぶ。"""
    as_of = fixed_utc(as_of)
    if as_of > checked_at:
        raise ValueError("report cutoff in the future")
    if evidence is not None and (not isinstance(evidence, Evidence) or evidence.source_id != report.source_id):
        raise ValueError("expected evidence for this report")
    versions: dict[int, R] = {}
    for entry in history:
        if type(entry) is not kind or entry.report != report:
            raise ValueError("file report scope mismatch")
        if entry.available_at > as_of:
            continue
        key = entry.evidence.revision
        if versions.setdefault(key, entry) != entry:
            raise ValueError("conflicting file report revision")
    if evidence is None:
        return versions[max(versions)] if versions else None
    # 指定版が見つかっても、履歴全体の矛盾を見逃さないよう走査後に取り出す。
    if evidence.revision not in versions:
        raise ValueError("requested file revision unavailable at cutoff")
    return versions[evidence.revision]
