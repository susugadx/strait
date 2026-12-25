"""検索語とページの選択範囲で、表示の配分と組内のクリック率の変化を分ける。"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from .file_metrics import FileOrigin, FileReport
from .observations import Evidence, Period
from .search_files import (
    FileSearchComparison, ReadSearchFile, SearchCheck, SearchFileRevision,
    _compare_search_pairs, _reopen_search_pairs,
)
from .search_performance import SearchComparison, SearchWindow


@dataclass(frozen=True)
class SelectedTotals:
    period: Period
    click_count: int | None
    impression_count: int | None
    ctr: Fraction | None


@dataclass(frozen=True)
class CtrContribution:
    allocation: Fraction
    within: Fraction


@dataclass(frozen=True)
class SearchMixItem:
    comparison: SearchComparison
    contribution: CtrContribution | None


@dataclass(frozen=True)
class SearchMix:
    origin: FileOrigin
    items: tuple[SearchMixItem, ...]
    selected_before: SelectedTotals
    selected_after: SelectedTotals
    ctr_delta: Fraction | None
    contribution: CtrContribution | None
    reversal: bool | None


def _sum_counts(counts: Iterable[int | None]) -> int | None:
    total = 0
    for count in counts:
        if count is None:
            return None
        total += count
    return total


def _totals(windows: tuple[SearchWindow, ...]) -> SelectedTotals:
    clicks = _sum_counts(w.click_count for w in windows)
    shown = _sum_counts(w.impression_count for w in windows)
    # 組の期間率が保留でも、確定した 0/0 だけなら他の組の分子・分母を変えない。
    paired = all(
        w.ctr is not None or (w.click_count == 0 and w.impression_count == 0)
        for w in windows
    )
    ctr = Fraction(clicks, shown) if paired and clicks is not None and shown else None
    return SelectedTotals(windows[0].period, clicks, shown, ctr)


def compare_search_mix(
    report: FileReport, history: Iterable[SearchFileRevision], *, pairs: Iterable[tuple[str, str]],
    before: Period, after: Period, as_of: datetime, now: datetime, allowed: SearchCheck,
    evidence: Evidence | None = None,
) -> SearchMix | None:
    """同一版で選択した組の実測と、各組の前期率を固定した場合の寄与を返す。"""
    results = _compare_search_pairs(
        report, history, pairs=pairs, before=before, after=after,
        as_of=as_of, now=now, allowed=allowed, evidence=evidence,
    )
    return _mix(results) if results is not None else None


def reopen_search_mix(
    report: FileReport, saved: SearchMix, *, now: datetime, allowed: SearchCheck, read: ReadSearchFile,
) -> SearchMix:
    """保存時の選択順を維持し、当時の版から各組と選択計を再計算する。"""
    if not isinstance(saved, SearchMix):
        raise ValueError("expected a saved search mix")
    comparisons = tuple(item.comparison for item in saved.items)
    result = _mix(_reopen_search_pairs(report, saved.origin, comparisons, now, allowed, read))
    if result != saved:
        raise ValueError("saved search mix differs from the original")
    return result


def _mix(results: tuple[FileSearchComparison, ...]) -> SearchMix:
    origin = results[0].origin
    comparisons = tuple(result.comparison for result in results)
    first = _totals(tuple(c.before for c in comparisons))
    second = _totals(tuple(c.after for c in comparisons))
    delta = None
    if first.ctr is not None and second.ctr is not None:
        delta = second.ctr - first.ctr

    if delta is None or any(c.ctr_delta is None for c in comparisons):
        items = tuple(SearchMixItem(c, None) for c in comparisons)
        return SearchMix(origin, items, first, second, delta, None, None)

    # 前期率のまま後期の表示配分に替え、次にその配分で各組の率を替える。
    details = []
    allocation = within = Fraction(0)
    for comparison in comparisons:
        old = Fraction(comparison.before.impression_count, first.impression_count)
        new = Fraction(comparison.after.impression_count, second.impression_count)
        part = CtrContribution((new - old) * comparison.before.ctr, new * comparison.ctr_delta)
        details.append(SearchMixItem(comparison, part))
        allocation += part.allocation
        within += part.within
    reversal = all(c.ctr_delta * delta < 0 for c in comparisons)
    return SearchMix(
        origin, tuple(details), first, second, delta, CtrContribution(allocation, within), reversal,
    )
