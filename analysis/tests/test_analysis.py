from dataclasses import replace
from datetime import date, datetime, timedelta, timezone, tzinfo
import unittest

from strait_analysis import (
    Evidence,
    Observation,
    Period,
    Scope,
    Series,
    Snapshot,
    compare_demand,
    detect_anomaly,
    estimate_search_traffic,
    evaluate,
    forecast,
    summarize,
)


SCOPE = Scope("business-example", "marketing", "work-example", "JP")
SEARCH = Series("架空の練習室", "search_volume", "count", "example-source")


def day(number):
    return date(2026, 5, number)


def at(number, hour=0):
    return datetime(2026, 5, number, hour, tzinfo=timezone.utc)


def observation(number, value=None, *, series=SEARCH, state="measured", revision=1, available_at=None):
    return Observation(
        SCOPE,
        series,
        day(number),
        available_at if available_at is not None else at(number + 1),
        Evidence(f"日次資料-{number}", revision),
        state,
        value,
        "final" if state == "measured" else None,
    )


def series_rows(*values, series=SEARCH):
    return tuple(observation(number, value, series=series) for number, value in enumerate(values, 1))


class RepeatedHour(tzinfo):
    def utcoffset(self, dt):
        return timedelta(hours=0 if dt.fold else 1)


class SnapshotTests(unittest.TestCase):
    def test_repeated_hour_at_zero_offset_is_one_utc_instant(self):
        instant = at(2, 1)
        repeated = instant.replace(tzinfo=RepeatedHour(), fold=1)
        row = observation(1, 10, available_at=instant)
        replay = replace(row, available_at=repeated)
        period = Period(day(1), day(1))
        first = Snapshot(SCOPE, SEARCH, period, repeated, (replay, row))
        self.assertEqual(first.observations, (row,))
        reference = replace(SEARCH, term="対照")
        second = Snapshot(SCOPE, reference, period, instant, (replace(row, series=reference),))
        self.assertEqual(compare_demand(first, second).ratio, 1)
        with self.assertRaisesRegex(ValueError, "UTC"):
            replace(row, available_at=repeated.replace(fold=0))

    def test_observations_require_evidence_and_the_selected_series_scope(self):
        row = observation(1, 10)
        for field in ("scope", "series", "evidence"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                replace(row, **{field: None})
        for scope, series in ((None, SEARCH), (SCOPE, None)):
            with self.assertRaises(ValueError):
                Snapshot(scope, series, Period(day(1), day(1)), at(2), ())

    def test_revisions_use_cutoff_then_revision_order_and_ignore_exact_duplicates(self):
        old = observation(1, 10, available_at=at(3, 4))
        current = observation(1, 15, revision=2)
        corrected = observation(1, 20, revision=3, available_at=at(3, 17))
        rows = (corrected, current, old, current)
        period = Period(day(1), day(1))
        original = Snapshot(SCOPE, SEARCH, period, at(3, 12), rows)
        latest = Snapshot(SCOPE, SEARCH, period, at(3, 17), tuple(reversed(rows)))

        self.assertEqual(original.observations, (current,))
        self.assertEqual(latest.observations, (corrected,))
        self.assertEqual(summarize(original).mean, 15)
        self.assertEqual(summarize(latest).mean, 20)

    def test_forecast_retains_finality_before_correction(self):
        initial = replace(observation(3, 6), finality="provisional")
        corrected = observation(3, 8, revision=2, available_at=at(5))
        period = Period(day(1), day(3))
        rows = (*series_rows(5, 6), initial, corrected)
        prediction = forecast(Snapshot(SCOPE, SEARCH, period, at(4), rows), Period(day(4), day(5)))
        current = Snapshot(SCOPE, SEARCH, period, at(6), rows)
        self.assertEqual(prediction.baseline.training_observations, (initial,))
        self.assertEqual(prediction.candidate.training_observations[-1].finality, "provisional")
        self.assertEqual(summarize(current).snapshot.measured[-1].finality, "final")
        self.assertEqual(current.measured[-1].value, 8)
        for invalid in (None, "estimated"):
            with self.assertRaisesRegex(ValueError, "finality"):
                replace(initial, finality=invalid)
        for state in ("estimated", "missing", "not_acquired", "failed"):
            with self.assertRaisesRegex(ValueError, "finality"):
                replace(initial, state=state, value=6 if state == "estimated" else None)
        with self.assertRaisesRegex(ValueError, "conflicting observation revision"):
            Snapshot(SCOPE, SEARCH, period, at(4), (initial, replace(initial, finality="final")))

    def test_same_revision_with_different_value_or_source_is_rejected(self):
        original = observation(1, 10)
        corrected = observation(1, 15, revision=2)
        cases = (
            (replace(original, value=11), "conflicting observation revision"),
            (replace(corrected, evidence=Evidence("別資料", 3)), "multiple sources"),
        )
        for invalid, reason in cases:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                Snapshot(SCOPE, SEARCH, Period(day(1), day(1)), at(3), (corrected, original, invalid))

    def test_later_conflicting_revision_does_not_rewrite_an_earlier_snapshot(self):
        first = observation(1, 10)
        later = observation(1, 15, revision=2, available_at=at(4))
        rows = (first, later, replace(later, value=16))
        period = Period(day(1), day(1))

        self.assertEqual(Snapshot(SCOPE, SEARCH, period, at(3), rows).observations, (first,))
        with self.assertRaisesRegex(ValueError, "conflicting observation revision"):
            Snapshot(SCOPE, SEARCH, period, at(4), rows)

    def test_scope_and_series_are_checked_even_for_rows_outside_window(self):
        valid = observation(1, 12)
        outside = observation(6, 20)
        period = Period(day(1), day(1))
        self.assertEqual(Snapshot(SCOPE, SEARCH, period, at(2), (valid, outside)).observations, (valid,))

        for mismatch in (
            replace(outside, scope=replace(SCOPE, business_id="別事業")),
            replace(outside, scope=replace(SCOPE, work_id="別の仕事")),
            replace(outside, scope=replace(SCOPE, purpose="別の目的")),
            replace(outside, scope=replace(SCOPE, region="別地域")),
            replace(outside, series=replace(SEARCH, term="別の対象語")),
            replace(outside, series=replace(SEARCH, unit="別単位")),
        ):
            with self.subTest(mismatch=mismatch), self.assertRaisesRegex(ValueError, "scope or series"):
                Snapshot(SCOPE, SEARCH, period, at(2), (valid, mismatch))

    def test_observation_rejects_premature_and_invalid_values(self):
        self.assertEqual(observation(1, 0).value, 0)
        with self.assertRaisesRegex(ValueError, "after its day ends"):
            observation(1, 0, available_at=at(1, 23))
        with self.assertRaisesRegex(ValueError, "UTC"):
            observation(1, 0, available_at=at(2).replace(tzinfo=None))
        for invalid in (None, True, float("inf"), float("nan")):
            with self.subTest(value=invalid), self.assertRaisesRegex(ValueError, "finite number"):
                observation(1, invalid)
        with self.assertRaisesRegex(ValueError, "state or value"):
            observation(1, 0, state="not_acquired")


class IndicatorTests(unittest.TestCase):
    def test_summary_keeps_observed_zero_estimate_and_missing_states_separate(self):
        rows = (
            *series_rows(0, 10),
            observation(3, 500, state="estimated"),
            observation(4, state="not_acquired"),
            observation(5, state="failed"),
            observation(6, state="missing"),
        )
        summary = summarize(Snapshot(SCOPE, SEARCH, Period(day(1), day(7)), at(8), rows))

        self.assertEqual((summary.measured_count, summary.estimated_count, summary.missing_count), (2, 1, 4))
        self.assertEqual((summary.minimum, summary.maximum, summary.mean, summary.median), (0, 10, 5, 5))
        self.assertEqual(summary.population_stdev, 5)
        self.assertEqual([row.state for row in summary.snapshot.observations], [
            "measured", "measured", "estimated", "not_acquired", "failed", "missing",
        ])
        empty = summarize(Snapshot(SCOPE, SEARCH, Period(day(1), day(7)), at(8), ()))
        self.assertIsNone(empty.mean)
        self.assertEqual(empty.missing_count, 7)

    def test_anomaly_uses_only_prior_actuals_and_preserves_zero(self):
        period = Period(day(1), day(4))
        prior = series_rows(10, 10, 10)
        self.assertEqual(detect_anomaly(Snapshot(SCOPE, SEARCH, period, at(5), (*prior, observation(4, 10)))).status, "normal")
        drop = detect_anomaly(Snapshot(SCOPE, SEARCH, period, at(5), (*prior, observation(4, 0))))
        self.assertEqual((drop.status, drop.baseline_mean, drop.baseline_stdev), ("anomaly", 10, 0))
        pending = detect_anomaly(Snapshot(SCOPE, SEARCH, period, at(4), (*prior, observation(4, 0))))
        self.assertEqual((pending.status, pending.reason), ("pending", "latest_actual_unavailable"))
        incomplete = detect_anomaly(Snapshot(SCOPE, SEARCH, period, at(5), (*prior[:2], observation(4, 0))))
        self.assertEqual(incomplete.reason, "insufficient_baseline")

    def test_anomaly_uses_the_contiguous_measured_suffix_only(self):
        period = Period(day(1), day(6))
        rows = series_rows(900, 800, 10, 10, 10, 0)
        for gap in ((), (observation(2, state="failed"),), (observation(2, 800, state="estimated"),)):
            result = detect_anomaly(Snapshot(SCOPE, SEARCH, period, at(7), (rows[0], *gap, *rows[2:])))
            self.assertEqual((result.status, result.baseline_days, result.baseline_mean), ("anomaly", 3, 10))
        recent_gap = detect_anomaly(Snapshot(SCOPE, SEARCH, period, at(7), (*rows[:2], *rows[3:])))
        self.assertEqual((recent_gap.status, recent_gap.baseline_days), ("pending", 2))

    def test_nonzero_statistics_cannot_silently_round_to_zero(self):
        tiny = 5e-324
        for values in ((0, tiny), (0, 0, tiny, 1), (tiny, tiny, tiny, 2 * tiny)):
            snapshot = Snapshot(SCOPE, SEARCH, Period(day(1), day(len(values))), at(5), series_rows(*values))
            with self.assertRaisesRegex(ValueError, "numeric range"):
                summarize(snapshot)
        exact = summarize(Snapshot(SCOPE, SEARCH, Period(day(1), day(2)), at(3), series_rows(tiny, tiny)))
        self.assertEqual((exact.mean, exact.median, exact.population_stdev), (tiny, tiny, 0))

    def test_anomaly_checks_the_exact_threshold_before_rounding(self):
        n = float(2**53)
        for values, expected in (
            ((n, n + 2, n + 2, n - 1), "normal"),
            ((n, n + 2, n + 2, n - 2), "anomaly"),
            ((0, 0, 2, 2, 4), "normal"),
            ((0, 0, 2, 2, 5), "anomaly"),
        ):
            period = Period(day(1), day(len(values)))
            snapshot = Snapshot(SCOPE, SEARCH, period, at(6), series_rows(*values))
            self.assertEqual(detect_anomaly(snapshot).status, expected)

    def test_relative_demand_does_not_claim_absolute_volume_and_requires_compatible_proxy(self):
        impressions = replace(SEARCH, metric="site_impressions")
        other_term = replace(impressions, term="架空の貸し楽器")
        period = Period(day(1), day(2))
        left = Snapshot(SCOPE, impressions, period, at(3), series_rows(0, 20, series=impressions))
        right = Snapshot(SCOPE, other_term, period, at(3), series_rows(5, 5, series=other_term))
        result = compare_demand(left, right)
        self.assertEqual((result.kind, result.ratio), ("relative_proxy", 2))
        self.assertEqual(result.target.observations[0].value, 0)

        absent = replace(left, history=left.observations[1:])
        zeros = replace(right, history=series_rows(0, 0, series=other_term))
        self.assertEqual(compare_demand(absent, right).reason, "incomplete_observations")
        held = compare_demand(left, zeros)
        self.assertIsNone(held.ratio)
        self.assertEqual(held.reason, "zero_reference")
        self.assertEqual(compare_demand(replace(left, history=series_rows(0, 0, series=impressions)), right).ratio, 0)
        with self.assertRaisesRegex(ValueError, "comparable observations"):
            compare_demand(left, Snapshot(SCOPE, other_term, period, at(3, 1), series_rows(5, 5, series=other_term)))
        with self.assertRaisesRegex(ValueError, "comparable observations"):
            compare_demand(left, Snapshot(SCOPE, SEARCH, period, at(3), series_rows(5, 5)))

        traffic = estimate_search_traffic(left, days=2, visibility_share=0.5, click_through_rate=0.2)
        self.assertIsNone(traffic.expected_clicks)
        self.assertEqual(traffic.reason, "search_volume_unavailable")

    def test_ranks_and_rates_are_not_additive_demand_measures(self):
        for metric, unit in (("rank", "position"), ("ctr", "percent"), ("rank", "count"),
                             ("search_volume", "percent"), ("unknown_measure", "count")):
            left = replace(SEARCH, metric=metric, unit=unit)
            right = replace(left, term="架空の対照語")
            def snapshot(series, value):
                return Snapshot(SCOPE, series, Period(day(1), day(1)), at(2), series_rows(value, series=series))
            result = compare_demand(snapshot(left, 2), snapshot(right, 4))
            self.assertIsNone(result.ratio)
            self.assertEqual(result.reason, "unsupported_demand_measure")

    def test_estimates_reject_unrepresentable_results_and_dates(self):
        period = Period(day(1), day(1))
        large = Snapshot(SCOPE, SEARCH, period, at(2), series_rows(1e308))
        other = replace(SEARCH, term="架空の音楽室")
        small = Snapshot(SCOPE, other, period, at(2), series_rows(1e-200, series=other))
        for left, right in ((large, small), (small, large)):
            with self.assertRaisesRegex(ValueError, "numeric range"):
                compare_demand(left, right)
        with self.assertRaisesRegex(ValueError, "numeric range"):
            estimate_search_traffic(large, days=2, visibility_share=1, click_through_rate=1)
        with self.assertRaisesRegex(ValueError, "calendar range"):
            estimate_search_traffic(large, days=10**8, visibility_share=0, click_through_rate=1)

    def test_search_traffic_uses_explicit_rates_and_holds_when_search_volume_is_estimated_or_missing(self):
        rows = series_rows(40, 60)
        volume = Snapshot(SCOPE, SEARCH, Period(day(1), day(2)), at(3), rows)
        assumptions = {"days": 4, "visibility_share": 0.5, "click_through_rate": 0.2}
        result = estimate_search_traffic(volume, **assumptions)
        self.assertEqual(result.expected_clicks, 20)
        self.assertEqual((result.starts_on, result.days), (day(4), 4))
        self.assertEqual((result.visibility_share, result.click_through_rate), (0.5, 0.2))

        zero = estimate_search_traffic(volume, **(assumptions | {"click_through_rate": 0}))
        self.assertEqual(zero.expected_clicks, 0)
        incomplete = replace(volume, history=(rows[0], replace(rows[1], state="estimated", finality=None)))
        self.assertEqual(estimate_search_traffic(incomplete, **assumptions).reason, "incomplete_observations")
        with self.assertRaisesRegex(ValueError, "rate"):
            estimate_search_traffic(volume, **(assumptions | {"visibility_share": 1.1}))


class ForecastTests(unittest.TestCase):
    def setUp(self):
        self.training_period = Period(day(1), day(3))
        self.eval_period = Period(day(4), day(5))
        self.training = series_rows(10, 20, 30)
        self.test = (observation(4, 18), observation(5, 22))

    def test_evaluation_uses_pinned_training_and_same_later_actuals_for_both_methods(self):
        late_training = observation(3, 150, revision=2, available_at=at(5))
        history = Snapshot(SCOPE, SEARCH, self.training_period, at(4), (*self.test, *self.training, late_training))
        prediction = forecast(history, self.eval_period)
        actual = Snapshot(SCOPE, SEARCH, self.eval_period, at(6), (*self.training, *self.test))
        result = evaluate(prediction, actual)

        self.assertEqual(prediction.history.observations, self.training)
        self.assertEqual((prediction.baseline.daily_value, prediction.candidate.daily_value), (30, 20))
        self.assertEqual((result.baseline.mean_absolute_error, result.candidate.mean_absolute_error), (10, 2))
        self.assertEqual((result.baseline.scored_days, result.candidate.scored_days, result.unscored_days), (2, 2, 0))
        self.assertEqual((len(prediction.baseline.training_observations), len(prediction.candidate.training_observations)), (1, 3))
        for run in (prediction.baseline, prediction.candidate, result.baseline, result.candidate):
            self.assertGreaterEqual(run.elapsed_ns, 0)

        late_actual = observation(4, 28, revision=2, available_at=at(7))
        revised = evaluate(prediction, Snapshot(SCOPE, SEARCH, self.eval_period, at(7), (*self.test, late_actual)))
        self.assertEqual((revised.baseline.mean_absolute_error, revised.candidate.mean_absolute_error), (5, 5))
        self.assertEqual(result.actuals.observations[0].evidence.revision, 1)
        self.assertEqual(revised.actuals.observations[0].evidence.revision, 2)
        self.assertIs(revised.forecast, prediction)

    def test_changing_cutoff_requires_original_history_including_superseded_measurement(self):
        rows = (*self.test, observation(4, 28, revision=2, available_at=at(7)))
        latest = Snapshot(SCOPE, SEARCH, self.eval_period, at(7), rows)
        with self.assertRaisesRegex(ValueError, "history"):
            replace(latest, as_of=at(6))

        actuals = Snapshot(SCOPE, SEARCH, self.eval_period, at(6), rows)
        self.assertEqual(actuals.measured, self.test)
        self.assertEqual(latest.measured[0].evidence.revision, 2)
        training = Snapshot(SCOPE, SEARCH, self.training_period, at(4), self.training)
        score = evaluate(forecast(training, self.eval_period), actuals)
        self.assertEqual((score.baseline.scored_days, score.candidate.scored_days), (2, 2))
        self.assertEqual((score.baseline.mean_absolute_error, score.candidate.mean_absolute_error), (10, 2))

    def test_missing_or_estimated_labels_are_skipped_with_the_same_coverage(self):
        history = Snapshot(SCOPE, SEARCH, self.training_period, at(4), self.training)
        prediction = forecast(history, self.eval_period)
        real_zero = observation(4, 0)
        estimate = observation(5, 22, state="estimated")
        actual = Snapshot(SCOPE, SEARCH, self.eval_period, at(6), (real_zero, estimate))
        result = evaluate(prediction, actual)

        self.assertEqual((result.baseline.mean_absolute_error, result.candidate.mean_absolute_error), (30, 20))
        self.assertEqual((result.baseline.scored_days, result.candidate.scored_days, result.unscored_days), (1, 1, 1))
        missing = evaluate(prediction, Snapshot(SCOPE, SEARCH, self.eval_period, at(4, 1), (real_zero, estimate)))
        self.assertIsNone(missing.baseline)
        self.assertEqual((missing.reason, missing.unscored_days), ("actuals_unavailable", 2))

    def test_forecast_preserves_large_integer_counts_and_fractional_means_before_scoring(self):
        n = 2**53 + 1
        actuals = Snapshot(SCOPE, SEARCH, self.eval_period, at(6), (observation(4, n),))
        for values, error in (((n, n, n), 0), ((n, n + 1, n), 1 / 3)):
            history = Snapshot(SCOPE, SEARCH, self.training_period, at(4), series_rows(*values))
            prediction = forecast(history, self.eval_period)
            result = evaluate(prediction, actuals)
            self.assertEqual(prediction.baseline.daily_value, n)
            self.assertEqual(result.baseline.mean_absolute_error, 0)
            self.assertEqual(result.candidate.mean_absolute_error, error)

    def test_history_with_gaps_or_late_measurements_cannot_aid_forecast(self):
        for rows in (
            (self.training[0], self.training[-1], observation(2, state="missing")),
            (*self.training[:2], replace(self.training[-1], available_at=at(4, 1))),
            (*self.training[:2], replace(self.training[-1], state="estimated", finality=None)),
        ):
            with self.subTest(rows=rows):
                history = Snapshot(SCOPE, SEARCH, self.training_period, at(4), rows)
                result = forecast(history, self.eval_period)
                self.assertIsNone(result.baseline)
                self.assertIsNone(result.candidate)
                self.assertEqual(result.reason, "three_latest_actuals_required")

    def test_delayed_daily_series_predicts_first_full_day_after_issue(self):
        rows = tuple(replace(row, available_at=at(row.day.day + 1, 1)) for row in self.training)
        correction = observation(3, 100, revision=2, available_at=at(4, 2))
        test = Period(day(5), day(6))
        before = Snapshot(SCOPE, SEARCH, self.training_period, at(4), rows)
        self.assertIsNone(forecast(before, test).candidate)
        history = Snapshot(SCOPE, SEARCH, self.training_period, at(4, 1), (*rows, correction))
        prediction = forecast(history, test)
        self.assertEqual(prediction.candidate.training_observations, rows)
        self.assertEqual(prediction.baseline.daily_value, 30)
        actual = (observation(4, 999), observation(5, 20), observation(6, 24))
        score = evaluate(prediction, Snapshot(SCOPE, SEARCH, test, at(7), actual))
        self.assertEqual((score.baseline.scored_days, score.candidate.scored_days), (2, 2))
        self.assertEqual((score.baseline.mean_absolute_error, score.candidate.mean_absolute_error), (8, 2))
        self.assertIsNone(forecast(history, Period(day(6), day(7))).candidate)
        stale = Snapshot(SCOPE, SEARCH, self.training_period, at(5), rows)
        self.assertIsNone(forecast(stale, test).candidate)

    def test_stale_training_window_cannot_replace_the_three_preceding_days(self):
        future = Period(day(10), day(15))
        for cutoff in (at(4), at(10)):
            history = Snapshot(SCOPE, SEARCH, self.training_period, cutoff, self.training)
            result = forecast(history, future)
            self.assertEqual(result.reason, "three_latest_actuals_required")
            self.assertIsNone(result.baseline)
            self.assertIsNone(result.candidate)

    def test_forecast_rejects_overlap_and_as_of_after_holdout_starts(self):
        history = Snapshot(SCOPE, SEARCH, self.training_period, at(4), self.training)
        with self.assertRaisesRegex(ValueError, "precede"):
            forecast(history, Period(day(3), day(5)))
        with self.assertRaisesRegex(ValueError, "precede"):
            forecast(Snapshot(SCOPE, SEARCH, self.training_period, at(4, 1), self.training), self.eval_period)

        prediction = forecast(history, self.eval_period)
        with self.assertRaisesRegex(ValueError, "same forecast"):
            evaluate(prediction, Snapshot(SCOPE, SEARCH, self.eval_period, at(4), self.test))
        with self.assertRaisesRegex(ValueError, "same forecast"):
            evaluate(prediction, Snapshot(SCOPE, SEARCH, Period(day(4), day(4)), at(6), self.test))
        with self.assertRaisesRegex(ValueError, "same forecast"):
            evaluate(prediction, Snapshot(replace(SCOPE, business_id="別事業"), SEARCH, self.eval_period, at(6), ()))
