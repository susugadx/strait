import unittest
from unittest.mock import patch
from dataclasses import replace
from datetime import UTC, date, datetime
from fractions import Fraction

from strait_analysis import Evidence, Observation, Period, Scope, Series, Snapshot, compare_demand
from strait_analysis.search_performance import SearchDay, SearchSeries, compare_search, search_performance


SCOPE = Scope("架空事業", "自社集客", "架空の予約案内", "JP")
CLICKS = SearchSeries(
    "架空の練習室", "search_clicks", "count", "架空の検索実績", "/practice", "架空の検索対象"
)
IMPRESSIONS = replace(CLICKS, metric="search_impressions")
PERIOD = Period(date(2026, 5, 1), date(2026, 5, 12))
COVERED = Period(PERIOD.start, date(2026, 5, 11))


def cutoff(day):
    return datetime(2026, 5, day, tzinfo=UTC)


def row(series, day, value=None, *, available_day=None, revision=1, source_id=None,
        state="measured", finality="final"):
    return Observation(
        SCOPE, series, date(2026, 5, day), cutoff(available_day or day + 1),
        Evidence(source_id or f"架空日次-{day}", revision), state, value,
        finality if state == "measured" else None,
    )


def read(clicks, impressions, *, as_of=13, covered_period=COVERED):
    return search_performance(
        Snapshot(SCOPE, CLICKS, PERIOD, cutoff(as_of), clicks),
        Snapshot(SCOPE, IMPRESSIONS, PERIOD, cutoff(as_of), impressions),
        covered_period=covered_period,
    )


class SearchPerformanceTests(unittest.TestCase):
    def test_twelve_days_keep_partial_coverage_and_reflect_only_late_day(self):
        clicks = tuple(row(CLICKS, day, 3) for day in range(1, 10)) + (
            row(CLICKS, 10, 2, finality="provisional"),
            row(CLICKS, 10, 4, revision=2, available_day=14),
            row(CLICKS, 11, state="not_acquired"),
        )
        impressions = tuple(row(IMPRESSIONS, day, 50) for day in range(1, 10)) + (
            row(IMPRESSIONS, 10, 50, finality="provisional"),
            row(IMPRESSIONS, 10, 60, revision=2, available_day=14),
        )
        before = read(clicks, impressions)
        after = read(tuple(reversed(clicks)) + (clicks[0],), impressions, as_of=14)

        self.assertEqual(len(before.days), 12)
        self.assertEqual([point.ctr for point in before.days], [Fraction(3, 50)] * 9 + [None] * 3)
        provisional, unacquired, outside = before.days[9:]
        self.assertEqual((provisional.click_count, provisional.clicks.finality), (2, "provisional"))
        self.assertEqual(provisional.ctr_pending_reason, "unconfirmed_observations")
        self.assertEqual(unacquired.clicks.state, "not_acquired")
        self.assertIsNone(unacquired.impressions)
        self.assertIsNone(unacquired.click_count)
        self.assertEqual(outside.ctr_pending_reason, "outside_coverage")
        self.assertIsNone(outside.clicks)
        self.assertEqual(
            [new.day for old, new in zip(before.days, after.days) if old != new], [date(2026, 5, 10)]
        )
        self.assertEqual(after.days[9].ctr, Fraction(1, 15))
        self.assertEqual(after.days[9].clicks.evidence, Evidence("架空日次-10", 2))
        self.assertEqual(after.days[9].impressions.available_at, cutoff(14))

    def test_correction_is_read_at_each_cutoff_and_ctr_waits_for_same_version(self):
        clicks = (
            row(CLICKS, 1, 5, revision=2, available_day=14),
            row(CLICKS, 1, 2),
        )
        impressions = (row(IMPRESSIONS, 1, 10), row(IMPRESSIONS, 1, 20, revision=2, available_day=15))
        initial, one_corrected, both_corrected = (
            read(clicks, impressions, as_of=day).days[0] for day in (13, 14, 15)
        )
        self.assertEqual(initial.ctr, Fraction(1, 5))
        self.assertEqual(initial.clicks.evidence.revision, 1)
        self.assertEqual((one_corrected.click_count, one_corrected.impression_count), (5, 10))
        self.assertEqual(one_corrected.clicks.evidence.revision, 2)
        self.assertEqual(one_corrected.impressions.evidence.revision, 1)
        self.assertIsNone(one_corrected.ctr)
        self.assertEqual(one_corrected.ctr_pending_reason, "mismatched_evidence")
        self.assertEqual(both_corrected.ctr, Fraction(1, 4))

        different_original = read(
            (row(CLICKS, 1, 2),), (row(IMPRESSIONS, 1, 10, source_id="別の架空原本"),)
        ).days[0]
        self.assertEqual(different_original.ctr_pending_reason, "mismatched_evidence")
        self.assertIsNone(different_original.ctr)

    def test_rejects_same_source_revision_with_different_values(self):
        clicks = row(CLICKS, 1, 3)
        with self.assertRaisesRegex(ValueError, "conflicting observation revision"):
            read((clicks, replace(clicks, value=4)), (row(IMPRESSIONS, 1, 50),))

    def test_zero_and_unavailable_measurements_remain_distinct(self):
        clicks = (
            row(CLICKS, 1, 0), row(CLICKS, 2, 0), row(CLICKS, 3, 10, state="estimated"),
            row(CLICKS, 4, state="failed"), row(CLICKS, 5, state="missing"),
        )
        impressions = tuple(row(IMPRESSIONS, day, value) for day, value in enumerate((20, 0, 20, 20, 20), 1))
        measured_zero, zero_denominator, estimated, failed, missing, no_row = read(clicks, impressions).days[:6]
        self.assertEqual((measured_zero.click_count, measured_zero.ctr), (0, Fraction(0)))
        self.assertEqual((zero_denominator.click_count, zero_denominator.impression_count), (0, 0))
        self.assertEqual(zero_denominator.ctr_pending_reason, "zero_impressions")
        self.assertIsNone(zero_denominator.ctr)
        self.assertEqual((estimated.clicks.state, estimated.clicks.value), ("estimated", 10))
        self.assertEqual((failed.clicks.state, missing.clicks.state), ("failed", "missing"))
        self.assertIsNone(no_row.clicks)
        for point in (estimated, failed, missing, no_row):
            self.assertIsNone(point.click_count)
            self.assertIsNone(point.ctr)
            self.assertEqual(point.ctr_pending_reason, "unconfirmed_observations")

    def test_rejects_outside_coverage_and_invalid_measured_counts(self):
        for value in (-1, 1.5):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "nonnegative integer"):
                read((row(CLICKS, 1, value),), ())
        with self.assertRaisesRegex(ValueError, "outside declared coverage"):
            read((), (row(IMPRESSIONS, 12, 10),))
        no_coverage = read((), (), covered_period=None)
        self.assertTrue(all(point.ctr_pending_reason == "outside_coverage" for point in no_coverage.days))

    def test_rejects_incompatible_snapshots_even_when_empty(self):
        clicks = Snapshot(SCOPE, CLICKS, PERIOD, cutoff(13), ())
        impression_series = tuple(
            replace(IMPRESSIONS, **change)
            for change in (
                {"term": "別の架空検索語"}, {"page": "/other"}, {"source": "別の架空取得元"},
                {"coverage_id": "別の架空観測範囲"}, {"metric": "search_clicks"},
            )
        ) + (Series(IMPRESSIONS.term, IMPRESSIONS.metric, IMPRESSIONS.unit, IMPRESSIONS.source),)
        mismatches = [
            Snapshot(SCOPE, series, PERIOD, cutoff(13), ()) for series in impression_series
        ] + [
            Snapshot(replace(SCOPE, **change), IMPRESSIONS, PERIOD, cutoff(13), ())
            for change in (
                {"business_id": "別の架空事業"}, {"purpose": "顧客運用"},
                {"work_id": "別の架空仕事"}, {"region": "別の架空地域"},
            )
        ] + [
            Snapshot(SCOPE, IMPRESSIONS, COVERED, cutoff(13), ()),
            Snapshot(SCOPE, IMPRESSIONS, PERIOD, cutoff(14), ()),
        ]
        for other in mismatches:
            with self.subTest(other=other), self.assertRaisesRegex(ValueError, "matching.*snapshots"):
                search_performance(clicks, other, covered_period=COVERED)

    def test_search_series_cannot_be_used_as_site_demand_proxy(self):
        for change in ({"unit": "percent"}, {"metric": "site_impressions"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "click or impression counts"):
                replace(IMPRESSIONS, **change)
        anchor = replace(IMPRESSIONS, term="別の架空検索語", page="/other", coverage_id="別の架空範囲")
        period = Period(PERIOD.start, PERIOD.start)
        for metric, expected_ratio in (("search_impressions", None), ("site_impressions", 2.0)):
            with self.subTest(metric=metric):
                left, right = IMPRESSIONS, anchor
                if metric == "site_impressions":
                    left = Series(left.term, metric, left.unit, left.source)
                    right = Series(right.term, metric, right.unit, right.source)
                target = Snapshot(SCOPE, left, period, cutoff(13), (row(left, 1, 20),))
                reference = Snapshot(SCOPE, right, period, cutoff(13), (row(right, 1, 10),))
                result = compare_demand(target, reference)
                self.assertEqual(result.ratio, expected_ratio)
                self.assertEqual(result.reason, "unsupported_demand_measure" if expected_ratio is None else None)


class SearchComparisonTests(unittest.TestCase):
    before = Period(date(2026, 5, 1), date(2026, 5, 2))
    after = Period(date(2026, 5, 4), date(2026, 5, 5))

    def compare(self, clicks, impressions, as_of=13, **options):
        return compare_search(
            Snapshot(SCOPE, CLICKS, PERIOD, cutoff(as_of), clicks),
            Snapshot(SCOPE, IMPRESSIONS, PERIOD, cutoff(as_of), impressions),
            before=options.get("before", self.before), after=options.get("after", self.after),
            covered_period=options.get("covered", COVERED),
        )

    def test_only_requested_days_are_built_but_both_series_are_validated_across_the_gap(self):
        scope = Period(date(1990, 1, 1), date(2026, 5, 12))
        before = Period(scope.start, date(1990, 1, 2))
        with patch("strait_analysis.search_performance.SearchDay", wraps=SearchDay) as built:
            result = compare_search(
                Snapshot(SCOPE, CLICKS, scope, cutoff(13), (row(CLICKS, 4, 0),)),
                Snapshot(SCOPE, IMPRESSIONS, scope, cutoff(13), (row(IMPRESSIONS, 4, 7),)),
                before=before, after=self.after, covered_period=COVERED,
            )
        self.assertEqual(built.call_count, 4)
        self.assertEqual([day.day for day in result.before.days], [before.start, before.end])
        self.assertEqual(result.before.days[0].ctr_pending_reason, "outside_coverage")
        self.assertEqual(result.after.days[0].ctr, 0)
        self.assertIsNone(result.after.ctr)

        for series in (CLICKS, IMPRESSIONS):
            for day, value, reason in ((3, -1, "nonnegative integer"), (12, 1, "outside declared coverage")):
                rows = (row(series, day, value),)
                with self.subTest(series=series, day=day), self.assertRaisesRegex(ValueError, reason):
                    self.compare(rows if series == CLICKS else (), rows if series == IMPRESSIONS else ())

    def test_equal_windows_keep_different_source_coverage(self):
        short = Period(PERIOD.start, self.after.end)
        clicks = (row(CLICKS, 1, 8),)
        first = self.compare(clicks, (), covered=short)
        second = self.compare(clicks, (), covered=COVERED)
        self.assertEqual((first.before, first.after), (second.before, second.after))
        self.assertEqual((first.period, first.covered_period), (PERIOD, short))
        self.assertEqual((second.period, second.covered_period), (PERIOD, COVERED))
        absent = self.compare((), (), covered=None)
        self.assertEqual(absent.period, PERIOD)
        self.assertIsNone(absent.covered_period)

    def test_period_totals_ignore_the_gap_and_keep_the_exact_basis(self):
        clicks = tuple(row(CLICKS, day, n) for day, n in enumerate((1, 9, 99, 0, 8), 1))
        shown = tuple(row(IMPRESSIONS, day, n) for day, n in enumerate((2, 98, 100, 0, 40), 1))
        diff = self.compare(clicks + (clicks[0],), shown)
        self.assertEqual((diff.scope, diff.series, diff.as_of), (SCOPE, CLICKS, cutoff(13)))
        self.assertEqual((diff.before.period, diff.after.period), (self.before, self.after))
        self.assertEqual((diff.before.click_count, diff.after.click_count), (10, 8))
        self.assertEqual((diff.before.ctr, diff.after.ctr), (Fraction(1, 10), Fraction(1, 5)))
        self.assertEqual(diff.click_delta, -2)
        self.assertEqual(diff.impression_delta, -60)
        self.assertEqual(diff.relative_click_change, Fraction(-1, 5))
        self.assertEqual(diff.ctr_delta, Fraction(1, 10))
        scenario = diff.fixed_ctr_scenario
        self.assertEqual((scenario.assumed_clicks, scenario.change_from_before,
                          scenario.difference_from_assumed), (Fraction(4), Fraction(-6), Fraction(4)))
        self.assertEqual(scenario.change_from_before + scenario.difference_from_assumed, diff.click_delta)
        self.assertEqual([p.clicks.evidence.source_id for p in diff.after.days], ["架空日次-4", "架空日次-5"])

    def test_confirmed_click_counts_remain_visible_while_ctr_waits_for_a_correction(self):
        days = (1, 2, 4, 5)
        clicks = tuple(row(CLICKS, day, 1) for day in days) + (
            row(CLICKS, 5, 2, revision=2, available_day=13),
        )
        shown = tuple(row(IMPRESSIONS, day, 5) for day in days) + (
            row(IMPRESSIONS, 5, 10, revision=2, available_day=14),
        )
        first = self.compare(clicks, shown, 12)
        held = self.compare(clicks, shown, 13)
        latest = self.compare(clicks, shown, 14)
        self.assertEqual((first.click_delta, held.click_delta, latest.click_delta), (0, 1, 1))
        self.assertEqual((first.ctr_delta, held.ctr_delta, latest.ctr_delta), (0, None, 0))
        self.assertEqual(held.after.days[-1].ctr_pending_reason, "mismatched_evidence")
        self.assertIsNone(held.fixed_ctr_scenario)
        self.assertIsNotNone(latest.fixed_ctr_scenario)
        self.assertEqual(latest.after.days[-1].clicks.evidence.revision, 2)
        self.assertEqual(first.after.days[-1].clicks.evidence.revision, 1)

    def test_partial_days_do_not_become_totals_or_relative_changes_from_zero(self):
        days = (1, 2, 4, 5)
        clicks = tuple(row(CLICKS, day, 0) for day in days)
        shown = tuple(row(IMPRESSIONS, day, 0) for day in days)
        full = self.compare(clicks, shown)
        self.assertEqual((full.click_delta, full.impression_delta), (0, 0))
        self.assertIsNone(full.relative_click_change)
        self.assertIsNone(full.ctr_delta)
        self.assertIsNone(full.fixed_ctr_scenario)
        for suffix in ((), (row(CLICKS, 5, 0, finality="provisional"),),
                       (row(CLICKS, 5, state="missing"),), (row(CLICKS, 5, 5, state="estimated"),)):
            with self.subTest(suffix=suffix):
                diff = self.compare(clicks[:-1] + suffix, shown)
                self.assertIsNone(diff.after.click_count)
                self.assertIsNone(diff.click_delta)
                self.assertIsNone(diff.fixed_ctr_scenario)
                self.assertEqual(diff.impression_delta, 0)
        last_uncovered = self.compare(clicks[:-1], shown[:-1], covered=Period(PERIOD.start, date(2026, 5, 4)))
        self.assertIsNone(last_uncovered.impression_delta)
        self.assertEqual(last_uncovered.after.days[-1].ctr_pending_reason, "outside_coverage")
        self.assertIsNone(last_uncovered.fixed_ctr_scenario)

    def test_fixed_ctr_scenario_keeps_zero_and_fractional_results(self):
        days = (1, 2, 4, 5)
        shown = tuple(row(IMPRESSIONS, day, n) for day, n in zip(days, (1, 2, 2, 3)))
        for before, expected in ((0, Fraction(0)), (1, Fraction(5, 3))):
            with self.subTest(before=before):
                clicks = tuple(row(CLICKS, day, n) for day, n in zip(days, (before, 0, 1, 1)))
                diff = self.compare(clicks, shown)
                scenario = diff.fixed_ctr_scenario
                self.assertEqual(scenario.assumed_clicks, expected)
                self.assertEqual(scenario.change_from_before + scenario.difference_from_assumed, diff.click_delta)

    def test_fixed_ctr_scenario_requires_both_confirmed_windows(self):
        days = (1, 2, 4, 5)
        clicks = tuple(row(CLICKS, day, 1) for day in days)
        shown = tuple(row(IMPRESSIONS, day, 5) for day in days)
        self.assertIsNotNone(self.compare(clicks, shown).fixed_ctr_scenario)
        for index, day in ((0, 1), (3, 5)):
            for replacement in (None, row(CLICKS, day, 1, finality="provisional"),
                                row(CLICKS, day, state="missing")):
                with self.subTest(day=day, replacement=replacement):
                    changed = clicks[:index] + (() if replacement is None else (replacement,)) + clicks[index + 1:]
                    self.assertIsNone(self.compare(changed, shown).fixed_ctr_scenario)

    def test_rejects_overlapping_unequal_reversed_or_outside_windows(self):
        for after in (
            self.before, Period(self.before.end, date(2026, 5, 3)),
            Period(self.after.start, self.after.start), Period(PERIOD.end, date(2026, 5, 13)),
        ):
            with self.subTest(after=after), self.assertRaises(ValueError):
                self.compare((), (), after=after)
        with self.assertRaises(ValueError):
            self.compare((), (), before=self.after, after=self.before)
