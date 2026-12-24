from dataclasses import asdict, replace
from fractions import Fraction
from unittest import TestCase
from unittest.mock import Mock

from strait_analysis.effects import Effort
from strait_analysis.evaluation_comparison import (
    EvaluationChoice, MethodChange, compare_evaluations, draft_from_comparison, draft_from_evaluation,
    list_evaluation_choices,
)
from strait_analysis.observations import Evidence

from test_evaluation_history import Archive, FIRST, ISSUE, SECOND
from test_next_study import KNOWLEDGE, NEXT_PERIOD, NOW, SCOPE, at, evaluation, permit


THIRD = replace(ISSUE, evaluation=Evidence("評価", 3))


def stored(first, second):
    archive = Archive(first.plan)
    archive.save(FIRST, first)
    archive.save(SECOND, second)
    return archive


def compare(archive):
    return compare_evaluations(FIRST, SECOND, now=NOW, read=archive.read)


class EvaluationChoiceTests(TestCase):
    def setUp(self):
        zero = evaluation((0, 0))
        first, second = zero.actuals.observations
        provisional = replace(zero, actuals=replace(
            zero.actuals, history=(replace(first, finality="provisional"), second),
        ))
        self.archive = stored(evaluation(()), provisional)
        self.archive.save(THIRD, evaluation(corrected=25))

    def test_same_cutoff_versions_keep_requested_order_zero_missing_and_provisional(self):
        calls = []

        def read(key, now):
            calls.append((key, now))
            return self.archive.read(key, now)

        choices = list_evaluation_choices(ISSUE, [THIRD, FIRST, SECOND], now=NOW, read=read)
        self.assertEqual(choices, (
            EvaluationChoice(THIRD, at(7), "implemented", "achieved", 42, 45, False, False, 2),
            EvaluationChoice(FIRST, at(7), "implemented", "missing", 42, None, None, None, 0),
            EvaluationChoice(SECOND, at(7), "implemented", "below_goal", 42, 0, True, True, 2),
        ))
        self.assertEqual(calls, [
            (key, NOW) for key in (THIRD, ISSUE, FIRST, ISSUE, SECOND, ISSUE)
        ])

    def test_only_requested_versions_are_read_and_empty_input_returns_no_choices(self):
        self.archive.revoked = {FIRST, THIRD}
        calls = []

        def read(key, now):
            calls.append(key)
            return self.archive.read(key, now)

        self.assertEqual(list_evaluation_choices(ISSUE, (), now=NOW, read=read), ())
        self.assertEqual(calls, [])
        choice, = list_evaluation_choices(ISSUE, (SECOND,), now=NOW, read=read)
        self.assertEqual(choice.key, SECOND)
        self.assertEqual(calls, [SECOND, ISSUE])

    def test_mixed_keys_duplicates_and_an_evaluation_used_as_issue_are_rejected_before_read(self):
        calls = []
        for issue, keys in (
            (FIRST, (FIRST, SECOND)),
            (ISSUE, (FIRST, SECOND, FIRST)),
            (ISSUE, (FIRST, ISSUE)),
            (ISSUE, (FIRST, replace(SECOND, issue=Evidence("発行", 2)))),
            (ISSUE, (FIRST, replace(SECOND, proposal=Evidence("別案", 2)))),
            (ISSUE, (FIRST, replace(SECOND, scope=replace(SCOPE, work_id="別件")))),
            (ISSUE, (FIRST, replace(SECOND, scope=replace(SCOPE, business_id="別事業")))),
            (ISSUE, (FIRST, replace(SECOND, scope=replace(SCOPE, purpose="営業")))),
            (ISSUE, (FIRST, replace(SECOND, scope=replace(SCOPE, region="別地域")))),
        ):
            with self.subTest(issue=issue, keys=keys):
                with self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
                    list_evaluation_choices(issue, keys, now=NOW, read=lambda *args: calls.append(args))
        self.assertEqual(calls, [])

    def test_unavailable_version_during_read_discards_the_whole_list(self):
        for invalid in ("revoked", "expired", "corrupt"):
            self.archive.revoked.clear()
            calls = []

            def read(key, now):
                calls.append(key)
                record = self.archive.read(key, now)
                if invalid == "revoked" and key == ISSUE:
                    self.archive.revoked.add(SECOND)
                if key == SECOND:
                    if invalid == "expired":
                        return replace(record, valid_until=now)
                    if invalid == "corrupt":
                        return replace(record, content=b"broken")
                return record

            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
                    list_evaluation_choices(ISSUE, (FIRST, SECOND, THIRD), now=NOW, read=read)
                self.assertEqual(calls[:3], [FIRST, ISSUE, SECOND])
                self.assertNotIn(THIRD, calls)

    def test_same_issue_key_with_different_issued_content_fails(self):
        corrected = evaluation(corrected=25)
        changed = Archive(replace(corrected.plan, goal=43))
        changed.save(THIRD, corrected)
        archives = iter((self.archive, self.archive, self.archive, self.archive, changed, changed))
        with self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
            list_evaluation_choices(
                ISSUE, (FIRST, SECOND, THIRD), now=NOW, read=lambda key, now: next(archives).read(key, now),
            )

    def test_comparison_rereads_both_selected_versions_in_requested_order(self):
        _, left, right = list_evaluation_choices(
            ISSUE, (FIRST, THIRD, SECOND), now=NOW, read=self.archive.read,
        )
        self.assertEqual(left.as_of, right.as_of)
        self.archive.revoked = {FIRST}
        read = Mock(side_effect=self.archive.read)
        pair = compare_evaluations(left, right, now=at(9), read=read)
        self.assertEqual((pair.left.key, pair.right.key, pair.outcome_change), (THIRD, SECOND, -45))
        self.assertEqual([call.args for call in read.call_args_list],
                         [(key, at(9)) for key in (THIRD, ISSUE, SECOND, ISSUE)])
        reverse = compare_evaluations(right, left, now=at(9), read=self.archive.read)
        self.assertEqual((reverse.left.key, reverse.right.key, reverse.outcome_change), (SECOND, THIRD, 45))
        for key in (THIRD, SECOND, ISSUE):
            self.archive.revoked = {key}
            with self.subTest(key=key), self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
                compare_evaluations(left, right, now=at(9), read=self.archive.read)

    def test_same_summary_does_not_allow_replacing_either_selected_version(self):
        original = evaluation()
        corrected = evaluation(corrected=25)
        first, second = original.actuals.observations
        changed_source = replace(original, actuals=replace(original.actuals, history=(
            replace(first, evidence=replace(first.evidence, revision=2)), second,
        )))
        changed_cost = replace(corrected, execution=replace(corrected.execution, candidate=replace(
            corrected.execution.candidate, processing_yen=300,
        )))
        archive = stored(original, corrected)
        choices = list_evaluation_choices(ISSUE, (FIRST, SECOND), now=NOW, read=archive.read)
        for left, right, changed_key in ((changed_source, corrected, FIRST), (original, changed_cost, SECOND)):
            with self.subTest(changed_key=changed_key):
                current = stored(left, right)
                refreshed = list_evaluation_choices(ISSUE, (FIRST, SECOND), now=at(9), read=current.read)
                self.assertEqual(refreshed, choices)
                with self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
                    compare_evaluations(*choices, now=at(9), read=current.read)
                pair = compare_evaluations(*refreshed, now=at(9), read=current.read)
                self.assertEqual((pair.left.key, pair.right.key, pair.outcome_change), (FIRST, SECOND, 5))
                self.assertEqual(pair.left.review.actuals.observations[0].evidence.revision,
                                 2 if changed_key == FIRST else 1)
                self.assertEqual(pair.right.facts.candidate_effort.processing_yen,
                                 right.execution.candidate.processing_yen)
                key_pair = compare_evaluations(FIRST, SECOND, now=at(9), read=current.read)
                self.assertEqual(key_pair.left.review.actuals, pair.left.review.actuals)
                self.assertEqual(key_pair.right.facts.candidate_effort, pair.right.facts.candidate_effort)

    def test_mixing_keys_with_choices_or_rebuilding_a_choice_is_rejected_before_read(self):
        left, right = list_evaluation_choices(ISSUE, (THIRD, SECOND), now=NOW, read=self.archive.read)
        read = Mock(side_effect=self.archive.read)
        for first, second in ((left, right.key), (left.key, right), (left, replace(right)), (left, left)):
            with self.subTest(first=first, second=second):
                with self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
                    compare_evaluations(first, second, now=at(9), read=read)
        read.assert_not_called()


class ComparisonTests(TestCase):
    def test_same_cutoff_correction_follows_requested_order_and_keeps_both_sources(self):
        archive = stored(evaluation(), evaluation(corrected=25))
        pair = compare(archive)
        self.assertEqual((pair.left.key, pair.right.key), (FIRST, SECOND))
        self.assertEqual(pair.left.facts.goal, 42)
        self.assertEqual((pair.left.facts.outcome, pair.right.facts.outcome), (40, 45))
        self.assertEqual((pair.left.facts.status, pair.right.facts.status), ("below_goal", "achieved"))
        self.assertEqual((pair.outcome_change, pair.reference_change), (5, 0))
        self.assertEqual(pair.right.facts.reference_outcome, 41)
        self.assertEqual(pair.right.review.outcome_difference, 4)
        for side, version in ((pair.left, 1), (pair.right, 2)):
            self.assertEqual(side.review.actuals.as_of, at(7))
            self.assertEqual(side.review.actuals.measured[-1].evidence, Evidence("土曜の教室-6", version))
        self.assertIsNone(pair.score_hold)
        self.assertEqual(pair.baseline_change.displayed_mae, -2.5)
        self.assertEqual(pair.candidate_change.displayed_mae, 2.5)
        reverse = compare_evaluations(SECOND, FIRST, now=NOW, read=archive.read)
        self.assertEqual((reverse.left.key, reverse.right.key), (SECOND, FIRST))
        self.assertEqual(reverse.outcome_change, -5)
        self.assertEqual(reverse.candidate_change.displayed_mae, -2.5)

    def test_cost_effort_rework_and_rounded_forecast_errors_are_independent(self):
        original = evaluation()
        later = evaluation((10**20, 10**20))
        action = replace(
            later.execution, evidence=Evidence("案内差し替えの記録", 4),
            baseline=Effort(None, 8, 1), candidate=Effort(45, 19, 0),
        )
        pair = compare(stored(original, replace(later, execution=action)))
        self.assertEqual(pair.baseline_change, MethodChange(None, -2, 1, 1e20))
        self.assertEqual(pair.candidate_change, MethodChange(45, 7, None, 1e20))
        facts = pair.right.facts
        self.assertEqual(facts.baseline_score.mean_absolute_error, facts.candidate_score.mean_absolute_error)
        self.assertTrue(facts.candidate_forecast_worse)
        self.assertFalse(pair.left.facts.candidate_forecast_worse)
        accuracy = pair.accuracy_comparison
        self.assertEqual((accuracy.right.mae_gap, accuracy.right.candidate_error_order), (10, "larger"))
        self.assertTrue(accuracy.decision_changed)

    def test_missing_measurements_failed_execution_and_measured_zero_do_not_merge(self):
        zero = evaluation((0, 0))
        first, second = zero.actuals.observations
        provisional = replace(zero, actuals=replace(
            zero.actuals, history=(replace(first, finality="provisional"), second),
        ))
        for other, expected in (
            (evaluation(()), "missing"), (evaluation(status="failed"), "failed"),
            (evaluation(status="not_started"), "not_started"), (evaluation(cutoff=at(6)), "waiting"),
        ):
            pair = compare(stored(provisional, replace(other, reference=None)))
            self.assertTrue(pair.left.facts.outcome_provisional)
            self.assertEqual(pair.left.facts.outcome, 0)
            self.assertEqual(pair.right.facts.status, expected)
            self.assertIsNone(pair.right.facts.outcome)
            self.assertIsNone(pair.outcome_change)
            self.assertIsNone(pair.reference_change)
            self.assertIsNone(pair.right.review.reference)
            if expected == "missing":
                self.assertEqual(pair.score_hold, "unscored")
                self.assertIsNone(pair.right.facts.candidate_forecast_worse)
                self.assertIsNone(pair.baseline_change.displayed_mae)
                self.assertIsNone(pair.candidate_change.displayed_mae)

    def test_equal_number_of_different_scored_days_does_not_allow_error_comparison(self):
        original = evaluation()
        first, second = original.actuals.observations
        gap = replace(first, state="failed", finality=None, value=None)
        other = replace(original, actuals=replace(original.actuals, history=(gap, second)))
        pair = compare(stored(evaluation((20,)), other))
        self.assertEqual((pair.left.facts.scored_days, pair.right.facts.scored_days), (1, 1))
        self.assertEqual(pair.right.review.actuals.observations[0].state, "failed")
        earlier, later = pair.error_days
        self.assertEqual((earlier.left.actual, earlier.right), (first, None))
        self.assertEqual((later.left, later.right.actual), (None, second))
        self.assertEqual(pair.score_hold, "different_days")
        self.assertIsNone(pair.accuracy_comparison)
        self.assertIsNone(pair.baseline_change.displayed_mae)
        self.assertIsNone(pair.candidate_change.displayed_mae)
        self.assertEqual(pair.candidate_change.minutes, 0)

    def test_two_distinct_evaluations_of_one_issue_only(self):
        for other in (
            FIRST, ISSUE, replace(SECOND, proposal=Evidence("別案", 2)),
            replace(SECOND, issue=Evidence("発行", 2)),
            replace(SECOND, scope=replace(SCOPE, business_id="別事業")),
            replace(SECOND, scope=replace(SCOPE, work_id="別件")),
            replace(SECOND, scope=replace(SCOPE, purpose="営業")),
            replace(SECOND, scope=replace(SCOPE, region="別地域")),
        ):
            calls = []
            with self.subTest(other=other), self.assertRaises(PermissionError):
                compare_evaluations(FIRST, other, now=NOW, read=lambda *args: calls.append(args))
            self.assertEqual(calls, [])

    def test_both_sides_need_current_access_and_the_same_issued_content(self):
        original = evaluation()
        archive = stored(original, evaluation(corrected=25))
        self.assertEqual(compare(archive).outcome_change, 5)
        for key in (FIRST, SECOND, ISSUE):
            archive.revoked = {key}
            with self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
                compare(archive)
        archive.revoked.clear()
        changed = stored(replace(original, plan=replace(original.plan, goal=43)), evaluation(corrected=25))
        reads = iter((archive, archive, changed, changed))
        with self.assertRaises(PermissionError):
            compare_evaluations(FIRST, SECOND, now=NOW, read=lambda key, now: next(reads).read(key, now))


class DayChangeTests(TestCase):
    def test_offsetting_corrections_keep_both_dates_and_follow_the_selected_order(self):
        original = evaluation()
        first, second = original.actuals.observations
        revised = (
            replace(first, value=15, evidence=Evidence("土曜の教室-5", 2)),
            replace(second, value=25, evidence=Evidence("土曜の教室-6", 3)),
        )
        corrected = replace(original, actuals=replace(original.actuals, history=revised))
        archive = stored(original, corrected)
        pair = compare(archive)
        self.assertEqual(pair.outcome_change, 0)
        self.assertEqual(pair.reference_changes, ())
        changes = pair.actual_changes
        self.assertEqual([(c.day, c.measured_change) for c in changes], [(at(5).date(), -5), (at(6).date(), 5)])
        self.assertEqual(tuple(c.left for c in changes), (first, second))
        self.assertEqual(tuple(c.right for c in changes), revised)
        reverse = compare_evaluations(SECOND, FIRST, now=NOW, read=archive.read)
        self.assertEqual([c.measured_change for c in reverse.actual_changes], [5, -5])
        self.assertEqual(tuple(c.right for c in reverse.actual_changes), (first, second))

    def test_only_the_reference_revision_changes(self):
        original = evaluation()
        first, second = original.reference.observations
        revised = replace(second, evidence=Evidence("日曜の教室-6", 2))
        other = replace(original, reference=replace(original.reference, history=(first, revised)))
        pair = compare(stored(original, other))
        self.assertEqual(pair.actual_changes, ())
        change, = pair.reference_changes
        self.assertEqual((change.day, change.left, change.right), (at(6).date(), second, revised))
        self.assertEqual(change.measured_change, 0)
        self.assertNotIn(second.evidence.source_id, repr(change))

    def test_first_measurement_and_absent_rows_are_not_zero_differences(self):
        complete = evaluation((0, 0))
        first, second = complete.actuals.observations
        for state, value in (("failed", None), ("estimated", 0), ("not_acquired", None), ("missing", None)):
            with self.subTest(state=state):
                gap = replace(first, state=state, value=value, finality=None, evidence=Evidence("確認中", 1))
                partial = replace(complete, actuals=replace(complete.actuals, history=(gap,)), reference=None)
                archive = stored(partial, complete)
                pair = compare(archive)
                self.assertIsNone(pair.outcome_change)
                self.assertEqual(pair.right.facts.outcome, 0)
                changed, added = pair.actual_changes
                self.assertEqual((changed.left, changed.right, changed.measured_change), (gap, first, None))
                self.assertEqual((added.left, added.right, added.measured_change), (None, second, None))
                reverse = compare_evaluations(SECOND, FIRST, now=NOW, read=archive.read)
                removed = reverse.actual_changes[1]
                self.assertEqual((removed.left, removed.right, removed.measured_change), (second, None, None))
                self.assertEqual(tuple(c.left for c in reverse.reference_changes), complete.reference.observations)
                self.assertTrue(all(c.right is None and c.measured_change is None for c in reverse.reference_changes))


class ErrorDayTests(TestCase):
    def test_correction_keeps_unchanged_days_and_the_issued_predictions(self):
        archive = stored(evaluation(), evaluation(corrected=25))
        pair = compare(archive)
        first, second = pair.error_days
        self.assertEqual((first.day, second.day), (at(5).date(), at(6).date()))
        self.assertEqual(first.left, first.right)
        self.assertEqual((first.left.baseline_error, first.left.candidate_error), (10, 0))
        self.assertEqual((second.left.baseline_error, second.left.candidate_error), (10, 0))
        self.assertEqual((second.right.baseline_error, second.right.candidate_error), (5, 5))
        for side, score in ((pair.left, second.left), (pair.right, second.right)):
            self.assertEqual(score.actual, side.review.actuals.measured[1])
            self.assertEqual((score.baseline_prediction, score.candidate_prediction), (30, 20))
            self.assertNotIn(score.actual.evidence.source_id, repr(score))
        reverse = compare_evaluations(SECOND, FIRST, now=NOW, read=archive.read)
        self.assertEqual(reverse.error_days, (first, replace(second, left=second.right, right=second.left)))

    def test_fractional_errors_reproduce_each_mae_and_keep_same_value_revisions(self):
        n = 2**53 + 1
        original = evaluation((n, n + 1))
        history = original.plan.history
        rows = tuple(replace(row, value=value) for row, value in zip(history.measured, (n, n + 1, n)))
        plan = replace(original.plan, history=replace(history, history=rows))
        first, second = original.actuals.measured
        provisional = replace(original.actuals, history=(first, replace(second, finality="provisional")))
        pair = compare(stored(replace(original, plan=plan, actuals=provisional),
                              evaluation((n, n + 1), corrected=n + 1)))
        a, b = pair.error_days
        self.assertEqual((b.left.actual.finality, b.right.actual.finality), ("provisional", "final"))
        self.assertEqual((b.left.actual.evidence.revision, b.right.actual.evidence.revision), (1, 2))
        accuracy = pair.accuracy_comparison
        self.assertEqual((accuracy.left.provisional, accuracy.right.provisional), (True, False))
        self.assertEqual(accuracy.changed_days, ())
        self.assertFalse(accuracy.decision_changed)
        for side, x, y in ((pair.left, a.left, b.left), (pair.right, a.right, b.right)):
            self.assertEqual(x.candidate_prediction, n + Fraction(1, 3))
            self.assertEqual((x.baseline_error, y.baseline_error), (0, 1))
            self.assertEqual((x.candidate_error, y.candidate_error), (Fraction(1, 3), Fraction(2, 3)))
            self.assertEqual(float((x.baseline_error + y.baseline_error) / 2),
                             side.facts.baseline_score.mean_absolute_error)
            self.assertEqual(float((x.candidate_error + y.candidate_error) / 2),
                             side.facts.candidate_score.mean_absolute_error)

    def test_newly_available_zero_changes_coverage_without_making_a_paired_mae(self):
        pair = compare(stored(evaluation((20, 0), cutoff=at(6)), evaluation((20, 0))))
        first, added = pair.error_days
        self.assertEqual(first.left, first.right)
        self.assertEqual((added.day, added.left), (at(6).date(), None))
        self.assertEqual((added.right.actual.value, added.right.actual.available_at), (0, at(7)))
        self.assertEqual((added.right.baseline_error, added.right.candidate_error), (30, 20))
        self.assertEqual(pair.score_hold, "different_days")
        self.assertIsNone(pair.accuracy_comparison)
        self.assertIsNone(pair.candidate_change.displayed_mae)

    def test_held_forecast_and_unscored_days_have_no_errors(self):
        complete = evaluation()
        history = complete.plan.history
        held = replace(complete.plan, history=replace(history, as_of=at(4), history=history.measured))
        pair = compare(stored(replace(complete, plan=held), evaluation(corrected=25)))
        self.assertEqual(pair.score_hold, "unscored")
        self.assertEqual(pair.error_days, ())
        self.assertIsNone(pair.accuracy_comparison)
        for empty in (evaluation(()), evaluation(status="not_started", cutoff=history.as_of)):
            pair = compare(stored(empty, complete))
            self.assertEqual(pair.score_hold, "unscored")
            self.assertIsNone(pair.accuracy_comparison)
            self.assertEqual(tuple(day.left for day in pair.error_days), (None, None))
            self.assertEqual(tuple(day.right.actual for day in pair.error_days), complete.actuals.measured)


class AccuracyComparisonTests(TestCase):
    def test_one_correction_can_narrow_erase_or_reverse_the_gap(self):
        original = evaluation((25, 20))
        for value, gap, order in ((23, -2, "smaller"), (25, 0, "equal"), (30, 5, "larger")):
            with self.subTest(value=value):
                archive = stored(original, evaluation((25, 20), corrected=value))
                pair = compare(archive)
                result = pair.accuracy_comparison
                self.assertEqual((result.left.mae_gap, result.left.candidate_error_order), (-5, "smaller"))
                self.assertEqual((result.right.mae_gap, result.right.candidate_error_order), (gap, order))
                self.assertEqual(result.right.mae_gap > 0, pair.right.facts.candidate_forecast_worse)
                self.assertEqual(result.decision_changed, order != "smaller")
                self.assertEqual(result.mae_gap_change, gap + 5)
                change, = result.changed_days
                self.assertEqual(change.scores, pair.error_days[1])
                self.assertEqual(change.gap_change, 2 * (gap + 5))
                reverse = compare_evaluations(SECOND, FIRST, now=NOW, read=archive.read).accuracy_comparison
                self.assertEqual((reverse.left, reverse.right), (result.right, result.left))
                self.assertEqual(reverse.decision_changed, result.decision_changed)
                self.assertEqual(reverse.mae_gap_change, -result.mae_gap_change)
                self.assertEqual(reverse.changed_days[0].gap_change, -change.gap_change)

    def test_opposite_daily_changes_cancel_and_keep_measured_zero(self):
        original = evaluation((0, 30))
        first, second = original.actuals.measured
        revised = (
            replace(first, value=30, evidence=replace(first.evidence, revision=2)),
            replace(second, value=0, evidence=replace(second.evidence, revision=2)),
        )
        pair = compare(stored(original, replace(original, actuals=replace(original.actuals, history=revised))))
        result = pair.accuracy_comparison
        self.assertEqual((result.left.mae_gap, result.right.mae_gap, result.mae_gap_change), (0, 0, 0))
        self.assertFalse(result.decision_changed)
        self.assertEqual([(c.scores.day, c.gap_change) for c in result.changed_days],
                         [(at(5).date(), 20), (at(6).date(), -20)])

    def test_same_partial_coverage_uses_fractional_gap_and_provisional_training(self):
        original = evaluation((20,))
        history = original.plan.history
        first, *rest = history.measured
        rows = (replace(first, value=11, finality="provisional"), *rest)
        plan = replace(original.plan, history=replace(history, history=rows))
        pair = compare(stored(replace(original, plan=plan), evaluation((20,))))
        result = pair.accuracy_comparison
        self.assertIsNone(pair.left.facts.outcome)
        self.assertEqual(result.left.mae_gap, Fraction(-29, 3))
        self.assertEqual(result.left, result.right)
        self.assertTrue(result.left.provisional)
        self.assertEqual(result.changed_days, ())

    def test_source_revision_alone_does_not_change_accuracy(self):
        pair = compare(stored(evaluation(), evaluation(corrected=20)))
        self.assertEqual(len(pair.actual_changes), 1)
        result = pair.accuracy_comparison
        self.assertEqual(result.changed_days, ())
        self.assertEqual(result.mae_gap_change, 0)
        self.assertFalse(result.decision_changed)


class SingleSelectionTests(TestCase):
    def setUp(self):
        result = evaluation()
        self.archive = Archive(result.plan)
        self.archive.save(FIRST, result)
        self.choice, = list_evaluation_choices(ISSUE, (FIRST,), now=NOW, read=self.archive.read)

    def allowed(self, key, evaluation_version, knowledge_version, now):
        return key, *permit(evaluation_version, knowledge_version, now, original=self.archive.reopen(key))

    def draft(self, chosen, *, read=None, allowed=None):
        return draft_from_evaluation(
            ISSUE, chosen, KNOWLEDGE, NEXT_PERIOD, now=at(9),
            read=self.archive.read if read is None else read,
            allowed=self.allowed if allowed is None else allowed,
        )

    def test_one_listed_version_reopens_evaluation_and_issue_at_the_time_of_selection(self):
        reads = []
        checks = []

        def read(key, now):
            reads.append((key, now))
            return self.archive.read(key, now)

        def allowed(key, evaluation_version, knowledge_version, now):
            checks.append((key, evaluation_version, knowledge_version, now))
            return self.allowed(key, evaluation_version, knowledge_version, now)

        self.archive.save(SECOND, evaluation(corrected=25))
        choice, _ = list_evaluation_choices(ISSUE, (FIRST, SECOND), now=NOW, read=self.archive.read)
        self.archive.revoked = {SECOND}
        selected = self.draft(choice, read=read, allowed=allowed)
        draft = selected.draft
        self.assertEqual(reads, [(FIRST, at(9)), (ISSUE, at(9))])
        self.assertEqual(checks, [(FIRST, draft.evaluation, KNOWLEDGE.version, at(9))])
        self.assertEqual(selected.key, FIRST)
        self.assertEqual((draft.facts.outcome, draft.facts.baseline_effort.minutes), (40, 10))
        self.assertEqual(draft.trial_change, KNOWLEDGE.trial_change)
        self.assertEqual(draft.period, NEXT_PERIOD)
        basis = selected.basis
        self.assertEqual((basis.goal_difference, basis.reference_difference), (-2, -1))
        self.assertEqual((basis.processing_yen_difference, basis.minutes_difference, basis.reworks_difference),
                         (-30, 2, None))
        self.assertEqual((basis.forecast_accuracy.mae_gap, basis.forecast_accuracy.candidate_error_order),
                         (-10, "smaller"))
        self.assertEqual([score.actual.day for score in basis.daily_scores], [at(5).date(), at(6).date()])
        self.assertNotIn("basis=", repr(selected))
        self.assertNotIn("daily_scores=", repr(basis))

    def test_same_key_and_summary_cannot_replace_the_listed_inputs(self):
        original = evaluation()
        first, second = original.actuals.observations
        training_day, *training_rest = original.plan.history.observations
        updated_training = replace(training_day, evidence=replace(training_day.evidence, revision=2))
        for change, result in (
            ("source revision", replace(original, actuals=replace(original.actuals, history=(
                replace(first, evidence=replace(first.evidence, revision=2)), second,
            )))),
            ("evaluation cost", replace(original, execution=replace(
                original.execution, candidate=replace(original.execution.candidate, processing_yen=300),
            ))),
            ("issued training source", replace(original, plan=replace(original.plan, history=replace(
                original.plan.history, history=(updated_training, *training_rest),
            )))),
        ):
            with self.subTest(change=change):
                self.archive = Archive(result.plan)
                self.archive.save(FIRST, result)
                current, = list_evaluation_choices(ISSUE, (FIRST,), now=NOW, read=self.archive.read)
                self.assertEqual(asdict(current), asdict(self.choice))
                self.assertEqual(repr(current), repr(self.choice))
                allowed = Mock(side_effect=self.allowed)
                with self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
                    self.draft(self.choice, allowed=allowed)
                allowed.assert_not_called()
                self.assertEqual(self.draft(current), self.draft(FIRST))

    def test_same_summary_does_not_hide_unacquired_reference_becoming_measured_zero(self):
        original = evaluation()
        first, second = original.reference.observations
        missing = replace(second, state="not_acquired", value=None, finality=None)
        zero = replace(second, value=0)

        def choice_with_reference(last):
            self.archive = Archive(original.plan)
            self.archive.save(FIRST, replace(original, reference=replace(
                original.reference, history=(first, last),
            )))
            choice, = list_evaluation_choices(ISSUE, (FIRST,), now=NOW, read=self.archive.read)
            return choice

        before = choice_with_reference(missing)
        self.assertIsNone(self.draft(before).draft.facts.reference_outcome)
        current = choice_with_reference(zero)
        self.assertEqual(current, before)
        allowed = Mock(side_effect=self.allowed)
        with self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
            self.draft(before, allowed=allowed)
        allowed.assert_not_called()
        self.assertEqual(self.draft(current).draft.facts.reference_outcome, first.value)

    def test_rebuilt_choice_has_no_listed_input_and_fails_before_read(self):
        read = Mock(side_effect=self.archive.read)
        allowed = Mock(side_effect=self.allowed)
        for rebuilt in (EvaluationChoice(**vars(replace(self.choice))), replace(self.choice)):
            with self.subTest(rebuilt=rebuilt):
                with self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
                    self.draft(rebuilt, read=read, allowed=allowed)
        read.assert_not_called()
        allowed.assert_not_called()

    def test_single_selection_keeps_missing_unstarted_and_measured_zero_distinct(self):
        for result, outcome, hold in (
            (evaluation((20,)), None, "missing"),
            (evaluation(status="not_started"), None, "not_started"),
            (evaluation((0, 0)), 0, None),
        ):
            with self.subTest(hold=hold, outcome=outcome):
                self.archive = Archive(result.plan)
                self.archive.save(FIRST, result)
                choice, = list_evaluation_choices(ISSUE, (FIRST,), now=NOW, read=self.archive.read)
                selected = self.draft(choice)
                self.assertEqual((selected.draft.facts.outcome, selected.draft.hold_reason), (outcome, hold))
                expected_goal = None if outcome is None else -42
                expected_reference = None if outcome is None else -41
                self.assertEqual((selected.basis.goal_difference, selected.basis.reference_difference),
                                 (expected_goal, expected_reference))

    def test_held_forecast_leaves_errors_unknown_while_measured_differences_can_be_zero(self):
        result = evaluation((20, 21))
        history = result.plan.history
        plan = replace(result.plan, goal=41, history=replace(history, as_of=at(4), history=history.measured))
        execution = replace(result.execution, baseline=Effort(0, None, 0), candidate=Effort(0, 0, 0))
        self.archive = Archive(plan)
        self.archive.save(FIRST, replace(result, plan=plan, execution=execution))
        choice, = list_evaluation_choices(ISSUE, (FIRST,), now=NOW, read=self.archive.read)

        selected = self.draft(choice)

        self.assertEqual(selected.draft.facts.outcome, 41)
        basis = selected.basis
        self.assertEqual((basis.goal_difference, basis.reference_difference), (0, 0))
        self.assertEqual((basis.processing_yen_difference, basis.minutes_difference, basis.reworks_difference),
                         (0, None, 0))
        self.assertIsNone(basis.forecast_accuracy)
        self.assertEqual(basis.daily_scores, ())

    def test_cancelled_selection_or_key_outside_the_issue_fails_without_reading(self):
        read = Mock(return_value=None)
        allowed = Mock(return_value=None)
        for key in (
            None, ISSUE, replace(FIRST, issue=Evidence("発行", 2)),
            replace(FIRST, scope=replace(SCOPE, work_id="別件")),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
                self.draft(key, read=read, allowed=allowed)
        read.assert_not_called()
        allowed.assert_not_called()

    def test_read_revocation_after_listing_blocks_either_record(self):
        allowed = Mock(return_value=None)
        for revoked in (FIRST, ISSUE):
            self.archive.revoked = {revoked}
            with self.subTest(revoked=revoked), self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
                self.draft(self.choice, allowed=allowed)
        allowed.assert_not_called()

    def test_expired_read_or_another_versions_record_cannot_replace_the_selected_record(self):
        self.archive.save(SECOND, evaluation())

        allowed = Mock(return_value=None)

        def expired(key, now):
            record = self.archive.read(key, now)
            return replace(record, valid_until=now) if key == FIRST else record

        def another_version(key, now):
            return self.archive.read(SECOND if key == FIRST else key, now)

        def another_versions_content(key, now):
            record = self.archive.read(key, now)
            return replace(record, content=self.archive.contents[SECOND]) if key == FIRST else record

        for read in (expired, another_version, another_versions_content):
            with self.subTest(read=read.__name__):
                with self.assertRaisesRegex(PermissionError, "^daily history unavailable$"):
                    self.draft(self.choice, read=read, allowed=allowed)
        allowed.assert_not_called()

    def test_read_access_without_both_current_exact_study_permissions_cannot_draft(self):
        selected = self.draft(self.choice)
        now = at(9)
        _, evaluation_grant, knowledge_grant = self.allowed(FIRST, selected.draft.evaluation, KNOWLEDGE.version, now)
        for reason, grants in (
            ("another evaluation key", (SECOND, evaluation_grant, knowledge_grant)),
            ("revoked evaluation", (FIRST, None, knowledge_grant)),
            ("revoked knowledge", (FIRST, evaluation_grant, None)),
            ("expired evaluation", (FIRST, replace(evaluation_grant, valid_until=now), knowledge_grant)),
            ("expired knowledge", (FIRST, evaluation_grant, replace(knowledge_grant, valid_until=now))),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(PermissionError, "^study sources unavailable$"):
                self.draft(self.choice, allowed=lambda *args: grants)


class SelectionTests(TestCase):
    def setUp(self):
        self.archive = stored(evaluation(), evaluation(corrected=25))
        self.pair = compare(self.archive)

    def allowed(self, key, *args):
        return key, *permit(*args, original=self.archive.reopen(key))

    def draft(self, chosen, allowed=None):
        return draft_from_comparison(
            self.pair, chosen, KNOWLEDGE, NEXT_PERIOD, now=at(9), read=self.archive.read,
            allowed=self.allowed if allowed is None else allowed,
        )

    def test_only_the_chosen_version_is_used_and_named_in_the_draft(self):
        choices = list_evaluation_choices(ISSUE, (FIRST, SECOND), now=NOW, read=self.archive.read)
        self.pair = compare_evaluations(*choices, now=at(8), read=self.archive.read)
        for chosen, other, count, gap in ((SECOND, FIRST, 45, -5), (FIRST, SECOND, 40, -10)):
            self.archive.revoked = {other}
            selected = self.draft(chosen)
            self.assertEqual(selected.key, chosen)
            self.assertEqual(selected.draft.facts.outcome, count)
            self.assertEqual(selected.draft.knowledge, KNOWLEDGE.version)
            self.assertEqual(selected.draft.evaluation.actuals.observations[-1][1].revision,
                             chosen.evaluation.revision)
            basis = selected.basis
            self.assertEqual((basis.goal_difference, basis.reference_difference), (count - 42, count - 41))
            self.assertEqual(basis.forecast_accuracy.mae_gap, gap)
            first, second = basis.daily_scores
            expected_rows = [(at(5).date(), 20, 1), (at(6).date(), count - 20, chosen.evaluation.revision)]
            self.assertEqual([(row.day, row.value, row.evidence.revision) for row in (first.actual, second.actual)],
                             expected_rows)

    def test_selected_accuracy_uses_its_own_days_when_the_versions_cannot_be_compared(self):
        partial = evaluation((20,))
        history = partial.plan.history
        first, *rest = history.measured
        days = (replace(first, value=11, finality="provisional"), *rest)
        self.archive = stored(replace(partial, plan=replace(
            partial.plan, history=replace(history, history=days),
        )), evaluation((20, 0)))
        self.pair = compare(self.archive)
        self.assertEqual(self.pair.score_hold, "different_days")
        self.assertIsNone(self.pair.accuracy_comparison)
        self.archive.revoked = {SECOND}

        basis = self.draft(FIRST).basis

        self.assertIsNone(basis.goal_difference)
        self.assertIsNone(basis.reference_difference)
        self.assertEqual(basis.forecast_accuracy.mae_gap, Fraction(-29, 3))
        self.assertTrue(basis.forecast_accuracy.provisional)
        score, = basis.daily_scores
        self.assertEqual((score.actual.day, score.actual.value, score.actual.finality), (at(5).date(), 20, "final"))
        self.assertEqual((score.baseline_error, score.candidate_error), (10, Fraction(1, 3)))

    def test_selection_outside_pair_revocation_or_replaced_contents_fail_before_study_access(self):
        calls = []
        for selected in (ISSUE, replace(FIRST, evaluation=Evidence("評価", 3))):
            with self.assertRaises(PermissionError):
                self.draft(selected, lambda *args: calls.append(args))
        for key in (SECOND, ISSUE):
            self.archive.revoked = {key}
            with self.assertRaises(PermissionError):
                self.draft(SECOND, lambda *args: calls.append(args))
        self.archive = stored(evaluation(), evaluation(corrected=26))
        with self.assertRaises(PermissionError):
            self.draft(SECOND, lambda *args: calls.append(args))
        self.assertEqual(calls, [])

    def test_same_inputs_do_not_make_study_permissions_interchangeable(self):
        self.archive = stored(evaluation(), evaluation())
        self.pair = compare(self.archive)
        self.assertEqual(self.draft(SECOND).key, SECOND)
        for index in (0, 1, 2):
            def incomplete(*args):
                grants = list(self.allowed(*args))
                grants[index] = FIRST if index == 0 else None
                return grants

            with self.subTest(index=index), self.assertRaises(PermissionError):
                self.draft(SECOND, incomplete)
