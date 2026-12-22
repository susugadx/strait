"""許可されたファイル版を表示用の日別行にまとめる。"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime

from .file_metrics import AccessCheck, FileOrigin, FileReport, FileRevision, read_file_report
from .observations import Evidence, Observation


@dataclass(frozen=True)
class FileDay:
    day: date
    total: Observation | None
    details: tuple[Observation, ...]
    site_impressions: Observation | None


@dataclass(frozen=True)
class FileDays:
    origin: FileOrigin
    days: tuple[FileDay, ...]


def read_file_days(
    report: FileReport,
    history: Iterable[FileRevision],
    *,
    as_of: datetime,
    allowed: AccessCheck,
    evidence: Evidence | None = None,
) -> FileDays | None:
    """現在の許可で選んだ単一のファイル版だけを日別に並べる。"""
    selected = read_file_report(report, history, as_of=as_of, allowed=allowed, evidence=evidence)
    if selected is None:
        return None
    return _group_file_days(selected)


def _group_file_days(selected: FileRevision) -> FileDays:
    """一つの検証済み版を日付と内訳名で並べる。許可と版の選択は呼び出し側で行う。"""
    totals = {row.day: row for row in selected.totals}
    impressions = {row.day: row for row in selected.site_impressions}
    details: dict[date, list[Observation]] = {}
    for row in selected.details:
        details.setdefault(row.day, []).append(row)
    days = totals.keys() | details.keys() | impressions.keys()
    return FileDays(
        FileOrigin(selected.report, selected.evidence, selected.acquired_at, selected.available_at),
        tuple(
            FileDay(day, totals.get(day), tuple(sorted(details.get(day, ()), key=lambda row: row.series.term)),
                    impressions.get(day))
            for day in sorted(days)
        ),
    )
