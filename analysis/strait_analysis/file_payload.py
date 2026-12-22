"""検証済みの日次ファイル版を、隔離した集客画面向けの形式に変換する。"""

import json
from unicodedata import category
from uuid import UUID

from .file_days import FileDay, _group_file_days
from .file_metrics import FileRevision
from .observations import Observation


_MAX_PAYLOAD_BYTES = 4 * 1024 * 1024
_MAX_PERIOD_DAYS = 3660
_MAX_DETAILS = 10_000
_MAX_LABEL_LENGTH = 256
_MAX_REVISION = (1 << 31) - 1


def _display_label(value: str) -> str:
    if (
        not 1 <= len(value) <= _MAX_LABEL_LENGTH
        or value != value.strip()
        or any(category(character) in ("Cc", "Cs") for character in value)
    ):
        raise ValueError("invalid file report display label")
    return value


def _cell(row: Observation | None) -> dict[str, str | None] | None:
    if row is None:
        return None
    return {
        "value": None if row.value is None else str(row.value),
        "finality": row.finality,
    }


def _day(row: FileDay) -> dict[str, object]:
    return {
        "day": row.day.isoformat(),
        "total": _cell(row.total),
        "impressions": _cell(row.site_impressions),
        "details": [
            {"label": _display_label(detail.series.term.partition(":")[2]), "cell": _cell(detail)}
            for detail in row.details
        ],
    }


def encode_file_report(revision: FileRevision) -> bytes:
    """検証済みの単一版から表示用のUTF-8 JSONを作る。"""
    if not isinstance(revision, FileRevision):
        raise ValueError("expected file revision")

    report = revision.report
    evidence = revision.evidence
    if report.scope.purpose != "acquisition" or report.scope.region != "JP":
        raise ValueError("unsupported file report display scope")
    source = UUID(evidence.source_id)
    if source.int == 0 or str(source) != evidence.source_id:
        raise ValueError("expected canonical file report source")
    if evidence.revision > _MAX_REVISION or report.period.length > _MAX_PERIOD_DAYS:
        raise ValueError("file report revision or period outside display range")
    if len(revision.details) > _MAX_DETAILS:
        raise ValueError("too many file report details")
    if revision.site_impressions and revision.details:
        raise ValueError("file report impressions cannot be displayed with details")

    property_id = _display_label(report.target_id)
    payload = {
        "format": 1,
        "source_id": evidence.source_id,
        "revision": evidence.revision,
        "medium": report.medium,
        "property_id": property_id,
        "region": report.scope.region,
        "period_start": report.period.start.isoformat(),
        "period_end": report.period.end.isoformat(),
        "days": [_day(day) for day in _group_file_days(revision).days],
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > _MAX_PAYLOAD_BYTES:
        raise ValueError("file report payload exceeds display size")
    return encoded
