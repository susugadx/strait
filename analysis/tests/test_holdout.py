from dataclasses import replace
from fractions import Fraction
from unittest import TestCase
from unittest.mock import Mock

from strait_analysis.effects import Effort, Execution, Plan
from strait_analysis.evaluation_comparison import list_evaluation_choices
from strait_analysis.evaluation_history import HistoryKey, HistoryRecord, encode_evaluation, encode_plan
from strait_analysis.holdout import evaluate_holdout
from strait_analysis.observations import Evidence, Period, Snapshot

from test_next_study import PROPOSAL, SCOPE, SERIES, at, observation


NOW = at(25)


def rows(start, *values, series=SERIES):
    return tuple(observation(day, value, series) for day, value in enumerate(values, start))


class Archive:
    def __init__(self):
        self.records = {}

    def read(self, key, now):
        use = "read_plan" if key.evaluation is None else "read_evaluation"
        return HistoryRecord(key, use, now, at(27), self.records[key])

    def issue(self, start, end, training):
        key = HistoryKey(SCOPE, PROPOSAL, Evidence("発行", start))
        period = Period(at(start).date(), at(end).date())
        history = Snapshot(
            SCOPE, training[0].series, Period(training[0].day, at(start - 1).date()), at(start), training,
        )
        plan = Plan(PROPOSAL, history, period, 20)
        self.records[key] = encode_plan(key, plan)
        return key, plan

    def select(self, issued, actuals, *, revision=1, cutoff=at(20)):
        issue, plan = issued
        key = replace(issue, evaluation=Evidence("評価", revision))
        execution = Execution(
            SCOPE, PROPOSAL, Evidence("実施", issue.issue.revision), cutoff, "implemented",
            plan.history.as_of, "不明", "なし", Effort(30, 10, 0), Effort(0, 12, None),
        )
        observed = Snapshot(SCOPE, plan.history.series, plan.period, cutoff, actuals)
        self.records[key] = encode_evaluation(key, execution, observed, now=NOW, read=self.read)
        choice, = list_evaluation_choices(issue, (key,), now=NOW, read=self.read)
        return choice

    def evaluate(self, *choices):
        return evaluate_holdout(SCOPE, SERIES, choices, now=NOW, read=self.read)


class HoldoutTests(TestCase):
    def setUp(self):
        self.archive = Archive()
        self.first = self.archive.issue(4, 4, rows(1, 10, 20, 30))
        self.short = self.archive.select(self.first, rows(4, 20))
        self.long = self.archive.select(self.archive.issue(9, 11, rows(6, 20, 21, 30)), rows(9, 30, 30, 30))

    def test_weighting_daily_errors_reverses_the_order_from_equal_period_weights(self):
        report = self.archive.evaluate(self.long, self.short)
        long, short = report.periods
        self.assertEqual((long.evaluation.key, short.evaluation.key), (self.long.key, self.short.key))
        self.assertEqual((long.accuracy.baseline_mae, long.accuracy.candidate_mae), (0, Fraction(19, 3)))
        self.assertEqual((short.accuracy.baseline_mae, short.accuracy.candidate_mae), (10, 0))
        self.assertLess((long.accuracy.comparison.mae_gap + short.accuracy.comparison.mae_gap) / 2, 0)
        self.assertTrue(report.unused_for_training)
        self.assertIsNone(report.hold_reason)
        total = report.holdout
        self.assertEqual(total, self.archive.evaluate(self.short, self.long).rolling)
        self.assertEqual((total.planned_days, total.scored_days, total.unscored_days), (4, 4, 0))
        self.assertEqual((total.baseline_mae, total.candidate_mae), (Fraction(5, 2), Fraction(19, 4)))
        self.assertEqual(total.comparison.candidate_error_order, "larger")
        self.assertFalse(total.comparison.provisional)
        self.assertEqual(long.daily_scores[0].candidate_prediction, Fraction(71, 3))
        self.assertEqual(short.evaluation.facts.outcome, 20)
        self.assertEqual(short.evaluation.facts.candidate_effort, Effort(0, 12, None))
        self.assertEqual(short.evaluation.review.execution.evidence, Evidence("実施", 4))

    def test_same_cutoff_correction_changes_only_the_selected_actuals(self):
        corrected_row = replace(observation(4, 30), evidence=Evidence("土曜の教室-4", 2))
        corrected = self.archive.select(self.first, (corrected_row,), revision=2)
        self.assertEqual(corrected.as_of, self.short.as_of)
        for choice, revision, mae in ((corrected, 2, 0), (self.short, 1, Fraction(5, 2))):
            report = self.archive.evaluate(choice, self.long)
            day, = report.periods[0].daily_scores
            self.assertEqual(day.actual.evidence.revision, revision)
            self.assertEqual((day.baseline_prediction, day.candidate_prediction), (30, 20))
            self.assertEqual(report.holdout.baseline_mae, mae)
        self.assert_denied_before_read(self.short, corrected)
        self.assert_denied_before_read(self.short, self.short)

    def test_training_intersection_uses_dates_including_missing_days_and_unscored_issues(self):
        earlier = self.archive.issue(5, 6, rows(2, 20, 30, 20))
        missing = self.archive.select(earlier, rows(5, 0))
        training = tuple(replace(row, evidence=replace(row.evidence, revision=2)) for row in rows(4, 21, 1, 3))
        later = self.archive.select(self.archive.issue(7, 7, training), ())
        report = self.archive.evaluate(later, self.short, missing)
        self.assertIsNone(report.hold_reason)
        self.assertFalse(report.unused_for_training)
        self.assertIsNone(report.holdout)
        self.assertEqual((report.rolling.scored_days, report.rolling.unscored_days), (2, 2))
        last, first, middle = report.periods
        self.assertEqual(last.baseline_reused_days, (at(6).date(),))
        self.assertEqual(last.candidate_reused_days, tuple(at(d).date() for d in (4, 5, 6)))
        self.assertEqual(first.candidate_reused_days, ())
        self.assertEqual(middle.baseline_reused_days, (at(4).date(),))
        self.assertEqual(first.daily_scores[0].actual.evidence.revision, 1)
        self.assertEqual(last.evaluation.review.plan.prediction.candidate.training_observations, training)

    def test_only_days_actually_used_by_each_method_count_even_if_history_is_longer(self):
        for start, expected in ((7, (at(4).date(),)), (8, ())):
            with self.subTest(start=start):
                training = rows(4, 20, 21, 22, 23)[:start - 4]
                later = self.archive.select(self.archive.issue(start, start, training), rows(start, 23))
                report = self.archive.evaluate(self.short, later)
                self.assertEqual(report.periods[1].baseline_reused_days, ())
                self.assertEqual(report.periods[1].candidate_reused_days, expected)
                self.assertEqual(report.unused_for_training, start == 8)
                self.assertEqual(report.holdout is None, start == 7)

    def test_overlap_on_an_unscored_endpoint_preserves_both_individual_results(self):
        left = self.archive.select(self.archive.issue(5, 7, rows(2, 20, 30, 20)), rows(5, 0))
        right = self.archive.select(self.archive.issue(7, 8, rows(4, 20, 0, 10)), rows(7, 1, 2))
        for pair in ((left, right), (right, left)):
            report = self.archive.evaluate(*pair)
            self.assertEqual(report.hold_reason, "overlapping_periods")
            self.assertIsNone(report.rolling)
            self.assertIsNone(report.holdout)
            self.assertEqual([p.accuracy.scored_days for p in report.periods], [c.scored_days for c in pair])

    def test_provisional_training_and_actuals_and_missing_reasons_are_separate(self):
        training = (replace(observation(6, 11), finality="provisional"), *rows(7, 10, 10))
        actuals = (
            observation(9, 0),
            replace(observation(10, 0), value=None, state="not_acquired", finality=None),
            replace(observation(11, 0), value=None, state="failed", finality=None),
            replace(observation(12, 2), state="estimated", finality=None),
            replace(observation(13, 0), value=None, state="missing", finality=None),
        )
        partial = self.archive.select(self.archive.issue(9, 14, training), actuals)
        provisional = self.archive.select(
            self.first, (replace(observation(4, 0), finality="provisional"),), revision=2,
        )
        report = self.archive.evaluate(partial, provisional)
        a, b = (p.accuracy for p in report.periods)
        self.assertEqual((a.training_provisional, a.actuals_provisional), (True, False))
        self.assertEqual((b.training_provisional, b.actuals_provisional), (False, True))
        self.assertEqual((a.planned_days, a.scored_days, a.unscored_days), (6, 1, 5))
        self.assertEqual((a.baseline_mae, a.candidate_mae), (10, Fraction(31, 3)))
        self.assertEqual(dict(report.rolling.unscored_reasons), {
            "not_acquired": 1, "failed": 1, "estimated": 1, "missing": 1, "no_observation": 1,
        })
        self.assertTrue(report.rolling.comparison.provisional)
        self.assertEqual(report.periods[0].daily_scores[0].actual.value, 0)

    def test_no_score_at_issue_or_without_forecast_or_actuals(self):
        immediate = self.archive.select(self.first, (), cutoff=at(4), revision=2)
        held = self.archive.select(self.archive.issue(9, 10, rows(7, 1, 2)), rows(9, 0, 0))
        absent = self.archive.select(self.archive.issue(15, 15, rows(12, 1, 1, 1)), ())
        report = self.archive.evaluate(immediate, held, absent)
        total = report.rolling
        self.assertEqual((total.planned_days, total.scored_days, total.unscored_days), (4, 0, 4))
        self.assertEqual(dict(total.unscored_reasons), {"at_issue": 1, "forecast_unavailable": 2, "no_observation": 1})
        self.assertEqual(report.periods[1].evaluation.facts.outcome, 0)
        for score in (total, *(p.accuracy for p in report.periods)):
            self.assertIsNone(score.baseline_mae)
            self.assertIsNone(score.candidate_mae)
            self.assertIsNone(score.comparison)
            self.assertIsNone(score.training_provisional)
            self.assertIsNone(score.actuals_provisional)

    def assert_denied_before_read(self, *choices, scope=SCOPE):
        read = Mock(side_effect=self.archive.read)
        with self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
            evaluate_holdout(scope, SERIES, choices, now=NOW, read=read)
        read.assert_not_called()

    def test_only_listed_choices_for_the_requested_scope_and_series(self):
        for field in ("business_id", "purpose", "work_id", "region"):
            self.assert_denied_before_read(self.short, self.long, scope=replace(SCOPE, **{field: "別"}))
        self.assert_denied_before_read(self.short, self.long.key)
        self.assert_denied_before_read(self.short, replace(self.long))
        other = replace(SERIES, source="別の台帳")
        selected = self.archive.select(self.archive.issue(13, 13, rows(10, 1, 2, 3, series=other)),
                                       rows(13, 2, series=other))
        with self.assertRaises(PermissionError):
            self.archive.evaluate(self.short, selected)

    def test_revoked_expired_or_changed_method_fails_the_entire_selection(self):
        issue = replace(self.long.key, evaluation=None)
        for target in (issue, self.long.key):
            for reason in ("revoked", "expired", "method"):
                def read(key, now):
                    record = self.archive.read(key, now)
                    if key != target:
                        return record
                    if reason == "revoked":
                        return None
                    if reason == "expired":
                        return replace(record, valid_until=now)
                    return replace(record, content=record.content.replace(b"last_observed_value_v1", b"unknown"))

                with self.subTest(key=target, reason=reason), self.assertRaisesRegex(
                    PermissionError, "^daily history unavailable$",
                ):
                    evaluate_holdout(SCOPE, SERIES, (self.short, self.long), now=at(26), read=read)
        self.assertEqual(self.archive.evaluate(self.short, self.long).rolling.scored_days, 4)

    def test_same_summary_does_not_allow_replacing_a_listed_plan_or_actuals(self):
        for training, actual in (
            (rows(1, 20, 10, 30), observation(4, 20)),
            (rows(1, 10, 20, 30), replace(observation(4, 20), evidence=Evidence("土曜の教室-4", 2))),
        ):
            with self.subTest(training=training):
                refreshed = self.archive.select(self.archive.issue(4, 4, training), (actual,))
                self.assertEqual(refreshed, self.short)
                with self.assertRaises(PermissionError):
                    self.archive.evaluate(self.long, self.short)
                self.assertEqual(self.archive.evaluate(self.long, refreshed).rolling.scored_days, 4)
