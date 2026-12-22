"""原本の版を残し、確認済みの同じ条件で期間をまたぐ日別総計を作る。"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time

from .file_metrics import (
    AccessCheck, FileOrigin, FilePermission, FileReport, FileRevision, _FORMATS, _require_access,
    _check_file_count, _check_finality, read_file_report,
)
from .observations import Evidence, Series, Snapshot, fixed_utc


@dataclass(frozen=True)
class EvaluationPermission(FilePermission):
    """呼出側がこの用途の利用と、期間以外の取得条件を確認した結果。"""

    coverage_id: str


@dataclass(frozen=True)
class _TotalSeries(Series):
    # 訂正や指定版の再採点を許しつつ、実績が空でも両原本を区別する。
    training: FileReport
    expected: FileReport


def _series(training: FileReport, expected: FileReport, coverage_id: str) -> _TotalSeries:
    metric, _, _, _ = _FORMATS[training.medium]
    return _TotalSeries(f"target:{training.target_id}", metric, "count", coverage_id, training, expected)


def _check_pair(training: FileReport, expected: FileReport) -> None:
    if (
        training.scope != expected.scope or training.target_id != expected.target_id
        or training.medium != expected.medium or training.source_id == expected.source_id
        or training.period.end >= expected.period.start
    ):
        raise ValueError("expected separate periods and reports for the same target")


@dataclass(frozen=True)
class FileTraining:
    history: Snapshot
    training: FileOrigin
    expected: FileReport

    def __post_init__(self) -> None:
        report = self.training.report
        _check_pair(report, self.expected)
        issued = self.history
        if (
            issued.scope != report.scope or issued.period != report.period
            or issued.series != _series(report, self.expected, issued.series.source)
            or not self.training.acquired_at <= self.training.available_at <= issued.as_of
            or issued.as_of > datetime.combine(self.expected.period.start, time.min, UTC)
        ):
            raise ValueError("training snapshot and file origin differ")
        for row in issued.observations:
            if row.evidence != self.training.evidence or row.available_at != self.training.available_at:
                raise ValueError("training observation and file origin differ")
            _check_file_count(row)
        _check_finality(issued.observations)


def _permission(report: FileReport, now: datetime, allowed: AccessCheck) -> EvaluationPermission:
    permission = allowed(report, "read")
    if not isinstance(permission, EvaluationPermission):
        raise PermissionError("file evaluation not allowed")
    checked = _require_access(report, "read", lambda *_: permission)
    if checked != now or not isinstance(permission.coverage_id, str) or not permission.coverage_id.strip():
        raise PermissionError("current file evaluation conditions required")
    return permission


def _daily(
    permission: EvaluationPermission, series: _TotalSeries, history: Iterable[FileRevision], as_of: datetime,
    *, evidence: Evidence | None = None,
) -> tuple[Snapshot, FileOrigin | None]:
    report = permission.report
    selected = read_file_report(
        report, history, as_of=as_of, allowed=lambda *_: permission, evidence=evidence,
    )
    # 版を選んでから投影する。旧版の行で新版の欠測を補わない。
    totals = () if selected is None else tuple(replace(row, series=series) for row in selected.totals)
    snapshot = Snapshot(report.scope, series, report.period, as_of, totals)
    origin = None if selected is None else FileOrigin(
        report, selected.evidence, selected.acquired_at, selected.available_at,
    )
    return snapshot, origin


def read_file_training(
    training: FileReport, history: Iterable[FileRevision], expected: FileReport, *,
    now: datetime, allowed: AccessCheck,
) -> FileTraining:
    """発行前の1版だけを固定し、将来の原本と対象期間を指定する。"""
    now = fixed_utc(now)
    _check_pair(training, expected)
    grant = _permission(training, now, allowed)
    series = _series(grant.report, expected, grant.coverage_id)
    snapshot, origin = _daily(grant, series, history, now)
    if origin is None:
        raise ValueError("training report unavailable at issue")
    return FileTraining(snapshot, origin, expected)


def read_file_actuals(
    issued: FileTraining, history: Iterable[FileRevision], *,
    as_of: datetime, now: datetime, allowed: AccessCheck, evidence: Evidence | None = None,
) -> tuple[Snapshot, FileOrigin | None]:
    """発行時に確認した集計条件と両方の現行許諾を突き合わせ、実績側の履歴だけを読む。"""
    now = fixed_utc(now)
    as_of = fixed_utc(as_of)
    if not issued.history.as_of < as_of <= now:
        raise ValueError("expected cutoff after issue and no later than review")
    training = _permission(issued.training.report, now, allowed)
    observed = _permission(issued.expected, now, allowed)
    if not training.coverage_id == observed.coverage_id == issued.history.series.source:
        raise PermissionError("file evaluation conditions changed")
    series = _series(training.report, observed.report, observed.coverage_id)
    return _daily(observed, series, history, as_of, evidence=evidence)
