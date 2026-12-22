from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import unittest

from strait_analysis import Evidence, Observation, Period, Scope, Series, Snapshot
from strait_analysis.effects import Effort, Execution, Plan, review, suggest_next


SCOPE = Scope("架空事業", "顧客運用", "受付の検証", "JP")
TARGET = Series("教室A", "registrations", "count", "架空受付簿")
REFERENCE = replace(TARGET, term="教室B")
PROPOSAL = Evidence("案内の変更", 2)


def at(day, hour=0):
    return datetime(2026, 5, day, hour, tzinfo=timezone.utc)


def daily(day, value, series=TARGET):
    return Observation(
        SCOPE, series, at(day).date(), at(day + 1),
        Evidence(f"{series.term}-{day}", 1), "measured", value, "final",
    )


TRAINING = (daily(1, 10), daily(2, 20), daily(3, 30))
HISTORY = Snapshot(SCOPE, TARGET, Period(at(1).date(), at(3).date()), at(4, 1), TRAINING)
PERIOD = Period(at(5).date(), at(11).date())
PLAN = Plan(PROPOSAL, HISTORY, PERIOD, 140, REFERENCE.term)
EXECUTION = Execution(
    SCOPE, PROPOSAL, Evidence("実施記録", 1), at(12), "implemented", at(4, 17),
    "連休あり", "チラシ配布", Effort(30, 10, 0), Effort(0, 12, None),
)
ROWS = tuple(daily(day, 20) for day in range(5, 12))
ACTUALS = Snapshot(SCOPE, TARGET, PERIOD, at(12), ROWS)
CONTROL = tuple(daily(day, 21, REFERENCE) for day in range(5, 12))


class ExecutionTests(unittest.TestCase):
    def test_not_started_and_attempt_failed_do_not_claim_observed_success(self):
        for status, attempted_at in (("not_started", None), ("failed", at(12))):
            with self.subTest(status=status):
                action = replace(EXECUTION, status=status, attempted_at=attempted_at)
                result = review(PLAN, action, ACTUALS)
                self.assertEqual(result.status, status)
                self.assertIsNone(result.outcome)
                self.assertIn("効果は不明", suggest_next(result)[0])
                self.assertEqual(result.accuracy.candidate.scored_days, 7)

    def test_waiting_at_issue_and_until_first_instant_after_last_full_day(self):
        self.assertEqual(PLAN.due_at, at(12))
        for cutoff in (HISTORY.as_of, at(12) - timedelta(microseconds=1)):
            action = replace(EXECUTION, attempted_at=HISTORY.as_of, as_of=cutoff)
            result = review(PLAN, action, replace(ACTUALS, history=ROWS, as_of=cutoff))
            self.assertEqual(result.status, "waiting")
            self.assertIsNone(result.outcome)
            if cutoff == HISTORY.as_of:
                self.assertIsNone(result.accuracy)
            else:
                self.assertEqual(result.accuracy.unscored_days, 1)
        self.assertEqual(review(PLAN, EXECUTION, ACTUALS).status, "achieved")
        for days in (7, 14, 30, 60, 90):
            stop = at(5) + timedelta(days=days)
            plan = replace(PLAN, period=Period(PERIOD.start, (stop - timedelta(days=1)).date()))
            self.assertEqual(plan.due_at, stop)

    def test_implementation_at_midnight_counts_that_day_but_later_start_cannot_use_it(self):
        midnight = replace(EXECUTION, attempted_at=at(5))
        self.assertEqual(review(PLAN, midnight, ACTUALS).outcome, 140)
        for action, reason in (
            (replace(midnight, attempted_at=at(5, 1)), "execution_period_mismatch"),
            (replace(midnight, attempted_at=at(4)), "attempt_before_issue"),
            (replace(midnight, attempted_at=at(4), status="failed"), "attempt_before_issue"),
        ):
            with self.subTest(action=action):
                result = review(PLAN, action, ACTUALS)
                self.assertIs(result.execution, action)
                self.assertEqual((result.status, result.outcome, result.reason), (None, None, reason))
                self.assertIsNone(result.outcome_difference)

    def test_late_start_holds_the_goal_but_preserves_the_planned_forecast_score(self):
        on_time = replace(EXECUTION, attempted_at=at(5))
        late = replace(EXECUTION, attempted_at=at(5) + timedelta(microseconds=1))
        planned = review(PLAN, on_time, ACTUALS)
        shifted = review(PLAN, late, ACTUALS)
        self.assertEqual(planned.status, "achieved")
        self.assertEqual(shifted.reason, "execution_period_mismatch")
        self.assertIsNone(shifted.status)
        self.assertIsNone(shifted.outcome)
        self.assertEqual(shifted.accuracy.forecast, PLAN.prediction)
        self.assertEqual(shifted.accuracy.actuals, ACTUALS)
        for method in ("baseline", "candidate"):
            expected = getattr(planned.accuracy, method)
            actual = getattr(shifted.accuracy, method)
            self.assertEqual(actual.method, expected.method)
            self.assertEqual(actual.scored_days, 7)
            self.assertEqual(actual.mean_absolute_error, expected.mean_absolute_error)
        self.assertIn("施策の達否は保留", suggest_next(shifted)[0])

    def test_missing_even_if_one_day_meets_goal_and_other_days_have_estimates(self):
        high = daily(5, 140)
        for state, value in (("estimated", 0), ("missing", None), ("failed", None), ("not_acquired", None)):
            with self.subTest(state=state):
                gap = replace(ROWS[-1], state=state, value=value, finality=None)
                rows = (high, *ROWS[1:-1], gap)
                result = review(PLAN, EXECUTION, replace(ACTUALS, history=rows))
                self.assertEqual((result.status, result.outcome), ("missing", None))
                self.assertEqual(result.accuracy.candidate.scored_days, 6)
                self.assertIn("再採点", suggest_next(result)[0])
        zeros = replace(ACTUALS, history=tuple(replace(row, value=0) for row in ROWS))
        result = review(PLAN, EXECUTION, zeros)
        self.assertEqual((result.status, result.outcome), ("below_goal", 0))
        self.assertIn("目標", "".join(suggest_next(result)))
        self.assertEqual(review(replace(PLAN, goal=0), EXECUTION, zeros).status, "achieved")

    def test_late_arrival_and_correction_rescore_without_refitting_or_overwriting(self):
        late_training = replace(TRAINING[-1], value=200, evidence=Evidence("教室A-3", 2), available_at=at(5))
        first = replace(ROWS[-1], value=10, available_at=at(12, 1), finality="provisional")
        revised = replace(ROWS[-1], evidence=Evidence("教室A-11", 2), available_at=at(12, 2))
        rows = (revised, first, revised, *ROWS[:-1], late_training, *TRAINING)
        plan = replace(PLAN, history=replace(HISTORY, history=rows))

        def assess(cutoff):
            return review(
                plan, replace(EXECUTION, as_of=cutoff), replace(ACTUALS, history=rows, as_of=cutoff)
            )

        latest, missing, original = (assess(at(12, hour)) for hour in (2, 0, 1))
        self.assertEqual(missing.status, "missing")
        self.assertEqual((original.status, original.outcome), ("below_goal", 130))
        self.assertEqual((latest.status, latest.outcome), ("achieved", 140))
        self.assertEqual(original.actuals.measured[-1], first)
        self.assertEqual(latest.actuals.measured[-1], revised)
        self.assertEqual(original.accuracy.forecast.history.measured, TRAINING)
        self.assertIs(latest.accuracy.forecast, original.accuracy.forecast)
        self.assertEqual(original.accuracy.candidate.mean_absolute_error, 10 / 7)
        self.assertEqual(latest.accuracy.candidate.mean_absolute_error, 0)
        self.assertEqual(latest.accuracy.baseline.mean_absolute_error, 10)
        self.assertEqual(assess(at(12, 1)).actuals, original.actuals)


class ComparisonTests(unittest.TestCase):
    def test_cost_and_outcomes_include_measured_zero_and_explain_checks(self):
        control = Snapshot(SCOPE, REFERENCE, PERIOD, at(12), CONTROL)
        result = review(PLAN, EXECUTION, ACTUALS, control)
        self.assertEqual((result.outcome, result.reference_outcome, result.outcome_difference), (140, 147, -7))
        self.assertEqual(result.effort_differences, {"processing_yen": -30, "minutes": 2, "reworks": None})
        self.assertEqual(result.execution.seasonality, "連休あり")
        self.assertEqual(result.execution.parallel_actions, "チラシ配布")
        advice = "".join(suggest_next(result))
        for text in ("季節性", "並行施策", "比較対象より件数が少ない", "作業時間が増えた", "手直し回数の記録"):
            self.assertIn(text, advice)
        self.assertNotIn("処理費", advice)
        zeros = replace(control, history=tuple(replace(row, value=0) for row in CONTROL))
        self.assertEqual(review(PLAN, EXECUTION, ACTUALS, zeros).outcome_difference, 140)

    def test_partial_scores_and_recorded_effort_do_not_require_a_goal_verdict(self):
        rows = tuple(replace(row, value=30) for row in ROWS[:-1])
        for execution, status in (
            (replace(EXECUTION, as_of=at(11)), "waiting"),
            (EXECUTION, "missing"),
            (replace(EXECUTION, status="not_started", attempted_at=None), "not_started"),
            (replace(EXECUTION, status="failed"), "failed"),
            (replace(EXECUTION, attempted_at=at(4)), None),
            (replace(EXECUTION, attempted_at=at(5, 1)), None),
        ):
            with self.subTest(status=status, at=execution.attempted_at):
                observed = Snapshot(SCOPE, TARGET, PERIOD, execution.as_of, rows)
                result = review(PLAN, execution, observed)
                self.assertEqual(result.status, status)
                self.assertIsNone(result.outcome)
                self.assertEqual(result.accuracy.candidate.scored_days, 6)
                self.assertEqual(result.accuracy.baseline.mean_absolute_error, 0)
                self.assertEqual(result.accuracy.candidate.mean_absolute_error, 10)
                advice = "".join(suggest_next(result))
                self.assertIn("実測のある日で予測誤差が基準より大きい", advice)
                self.assertIn("作業時間が増えた", advice)
                self.assertNotIn("期間合計と目標", advice)
                self.assertNotIn("比較対象", advice)
                for history in ((), ROWS[:-1]):
                    other = review(PLAN, execution, replace(observed, history=history))
                    self.assertNotIn("予測誤差が基準より大きい", "".join(suggest_next(other)))

    def test_suggests_rechecking_only_when_the_unrounded_error_is_larger(self):
        base = 2**60
        actuals = replace(ACTUALS, history=tuple(replace(row, value=0) for row in ROWS))
        for delta in (1, 0, -1):
            with self.subTest(delta=delta):
                values = base + delta, base + delta, base
                training = tuple(replace(row, value=v) for row, v in zip(TRAINING, values, strict=True))
                plan = replace(PLAN, history=replace(HISTORY, history=training))
                result = review(plan, EXECUTION, actuals)
                score = result.accuracy
                self.assertEqual(score.candidate.mean_absolute_error, score.baseline.mean_absolute_error)
                self.assertIs(score.candidate_worse, delta > 0)
                self.assertEqual("予測誤差が基準より大きい" in "".join(suggest_next(result)), delta > 0)

    def test_forecast_hold_explains_each_unmet_condition_without_changing_the_goal(self):
        for rows, missing in ((TRAINING, False), (TRAINING[1:], True)):
            for delay, late in ((timedelta(0), True), (timedelta(microseconds=1), False)):
                with self.subTest(missing=missing, late=late):
                    history = replace(HISTORY, as_of=at(4) + delay, history=rows)
                    plan = replace(PLAN, history=history)
                    result = review(plan, EXECUTION, ACTUALS)
                    self.assertEqual(result.status, "achieved")
                    self.assertEqual(result.accuracy.candidate is None, missing or late)
                    advice = "".join(suggest_next(result))
                    self.assertEqual("発行前の連続" in advice, missing)
                    self.assertEqual("発行から評価開始まで" in advice, late)

    def test_only_a_planned_comparison_needs_reference_actuals(self):
        single = replace(PLAN, reference_term=None)
        self.assertNotIn("比較対象", "".join(suggest_next(review(single, EXECUTION, ACTUALS))))
        zeros = tuple(replace(row, value=0) for row in CONTROL)
        complete = Snapshot(SCOPE, REFERENCE, PERIOD, at(12), zeros)
        with self.assertRaisesRegex(ValueError, "mismatched reference"):
            review(single, EXECUTION, ACTUALS, complete)
        for control in (None, replace(complete, history=zeros[:-1])):
            result = review(PLAN, EXECUTION, ACTUALS, control)
            self.assertIn("比較対象の実測", "".join(suggest_next(result)))
        result = review(PLAN, EXECUTION, ACTUALS, complete)
        self.assertEqual(result.outcome_difference, 140)
        self.assertNotIn("比較対象", "".join(suggest_next(result)))

    def test_incomplete_reference_or_missing_forecast_does_not_block_outcome(self):
        plan = replace(PLAN, history=replace(HISTORY, history=TRAINING[1:]))
        for control in (None, Snapshot(SCOPE, REFERENCE, PERIOD, at(12), CONTROL[:-1])):
            result = review(plan, EXECUTION, ACTUALS, control)
            self.assertEqual(result.status, "achieved")
            self.assertIsNone(result.outcome_difference)
            self.assertEqual(result.accuracy.reason, "forecast_unavailable")
            self.assertIsNone(result.accuracy.candidate_worse)
            self.assertIn("発行前", "".join(suggest_next(result)))
        worse = replace(ACTUALS, history=tuple(replace(row, value=30) for row in ROWS))
        self.assertIn("予測誤差が基準より大きい", "".join(suggest_next(review(PLAN, EXECUTION, worse))))

    def test_no_cross_scope_or_reuse_of_target_revisions_in_comparison(self):
        other = replace(SCOPE, work_id="別件")
        for scope in (other, replace(SCOPE, business_id="別事業"), replace(SCOPE, purpose="営業"),
                      replace(SCOPE, region="別地域")):
            with self.subTest(scope=scope), self.assertRaisesRegex(ValueError, "mismatched"):
                review(PLAN, replace(EXECUTION, scope=scope), ACTUALS)
        for changes in ({"proposal": replace(PROPOSAL, revision=1)}, {"as_of": at(12, 1)}):
            with self.assertRaisesRegex(ValueError, "mismatched"):
                review(PLAN, replace(EXECUTION, **changes), ACTUALS)
        for changes in ({"period": Period(PERIOD.start, PERIOD.start)}, {"scope": other},
                        {"as_of": at(12, 1)}, {"series": replace(TARGET, metric="visits")}):
            with self.assertRaisesRegex(ValueError, "mismatched"):
                review(PLAN, EXECUTION, replace(ACTUALS, history=(), **changes))
        empty = Snapshot(SCOPE, REFERENCE, PERIOD, at(12), ())
        for changes in ({"scope": other}, {"as_of": at(12, 1)}, {"period": HISTORY.period},
                        {"series": TARGET}, {"series": replace(REFERENCE, source="別の原本群")}):
            with self.assertRaisesRegex(ValueError, "reference"):
                review(PLAN, EXECUTION, ACTUALS, replace(empty, history=(), **changes))
        for row in (TRAINING[-1], ROWS[0]):
            reused = replace(CONTROL[0], evidence=replace(row.evidence, revision=3))
            with self.assertRaisesRegex(ValueError, "reuses"):
                review(PLAN, EXECUTION, ACTUALS, replace(empty, history=(reused,)))

    def test_invalid_inputs_are_not_silently_scored(self):
        for value in (True, -1, 0.5):
            with self.assertRaises(ValueError):
                Effort(minutes=value)
            with self.assertRaises(ValueError):
                replace(PLAN, goal=value)
            with self.assertRaises(ValueError):
                review(PLAN, EXECUTION, replace(ACTUALS, history=(replace(ROWS[0], value=value),)))
        for changes in ({"attempted_at": at(12, 1)}, {"attempted_at": None}, {"status": "not_started"},
                        {"status": "unknown"}, {"as_of": at(12).replace(tzinfo=None)}, {"seasonality": ""}):
            with self.assertRaises(ValueError):
                replace(EXECUTION, **changes)
        with self.assertRaises(ValueError):
            replace(PLAN, reference_term=TARGET.term)
        with self.assertRaises(ValueError):
            replace(PLAN, period=Period(PERIOD.start, date.max))
        with self.assertRaises(ValueError):
            replace(PLAN, history=replace(HISTORY, history=(), series=replace(TARGET, unit="percent")))
