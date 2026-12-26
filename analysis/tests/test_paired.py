from dataclasses import replace
import unittest

from strait_analysis import Evidence
from strait_analysis.paired import (
    Case, Checks, Conditions, Judgment, Limits, MajorErrorReview, MatchedTotals, Run, Usage,
    compare, summarize_comparison,
)


OLD = Evidence("架空の計測", 1)
CURRENT = Evidence("架空の計測", 2)
RECEIPTS = Evidence("架空の受付台帳", 1)
CONDITIONS = Conditions(
    task=Evidence("計測停止後の問い合わせ", 1),
    permissions=Evidence("架空の資料閲覧と集計", 1),
    materials=(OLD, CURRENT, RECEIPTS),
    tools=(Evidence("資料読取", 1),),
    model="fictional-model-1",
    model_settings=(("reasoning", "high"), ("speed", "standard")),
    limits=Limits(attempts=2, input_tokens=2000, output_tokens=1000, elapsed_ms=8000),
)
KEY = Judgment(
    decision="計測欠測",
    facts=(("現行計測差", None), ("旧版計測差", -8), ("実受付差", 0)),
    evidence=(OLD, CURRENT, RECEIPTS),
    hold_reason="現行の計測停止",
    next_checks=frozenset({"計測停止時刻"}),
)
CASE = Case(CONDITIONS, KEY)
EXACT = Checks(True, (), (), (), True, True)
GOOD = Run(CONDITIONS, KEY, major_errors=frozenset())


class PairedTests(unittest.TestCase):
    def test_same_conditions_preserve_both_inputs_and_compare_in_case_order(self):
        first = replace(GOOD, usage=Usage(elapsed_ms=2000, retries=0, input_tokens=400))
        permuted = replace(CONDITIONS, model_settings=tuple(reversed(CONDITIONS.model_settings)))
        answer = replace(KEY, facts=tuple(reversed(KEY.facts)), evidence=(RECEIPTS, CURRENT, OLD))
        second = Run(permuted, answer, Usage(elapsed_ms=3000, edit_count=2, edit_elapsed_ms=700))
        next_conditions = replace(CONDITIONS, task=Evidence("架空の別課題", 1))
        next_case = Case(next_conditions, KEY)
        next_run = replace(GOOD, conditions=next_conditions)

        result, next_result = compare((CASE, next_case), (next_run, first), (second, next_run))
        self.assertEqual((result.case, result.baseline, result.candidate), (CASE, first, second))
        self.assertEqual((result.baseline_blockers, result.candidate_blockers), ((), ()))
        self.assertEqual((result.baseline_checks, result.candidate_checks), (EXACT, EXACT))
        self.assertEqual((next_result.case, next_result.baseline_checks), (next_case, EXACT))

    def test_comparison_requires_a_versioned_permission_scope(self):
        for invalid in (None, "allowed", True):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "permission"):
                replace(CONDITIONS, permissions=invalid)

    def test_registered_task_with_any_different_conditions_has_no_pair_scores(self):
        changes = (
            {"materials": (OLD, Evidence(CURRENT.source_id, 3), RECEIPTS)},
            {"materials": (CURRENT, OLD, RECEIPTS)},
            {"tools": (Evidence("資料読取", 2),)},
            {"permissions": Evidence("架空の資料閲覧と集計", 2)},
            {"permissions": Evidence("架空の資料閲覧のみ", 1)},
            {"model": "fictional-model-2"},
            {"model_settings": (("reasoning", "low"), ("speed", "standard"))},
            {"limits": replace(CONDITIONS.limits, input_tokens=2500)},
        )
        for change in changes:
            with self.subTest(change=change):
                changed = replace(GOOD, conditions=replace(CONDITIONS, **change))
                for left, right, reasons in (
                    (GOOD, changed, ((), ("different_conditions",))),
                    (changed, GOOD, (("different_conditions",), ())),
                    (changed, changed, (("different_conditions",), ("different_conditions",))),
                ):
                    result = summarize_comparison((CASE,), (left,), (right,))
                    pair, = result.pairs
                    self.assertEqual((pair.baseline_blockers, pair.candidate_blockers), reasons)
                    self.assertEqual((pair.baseline_checks, pair.candidate_checks), (None, None))
                    self.assertEqual(result.observed_totals, ())

        normal, = compare((CASE,), (GOOD,), (GOOD,))
        self.assertEqual((normal.baseline_checks, normal.candidate_checks), (EXACT, EXACT))

    def test_missing_run_and_missing_answer_pause_only_their_pair(self):
        next_conditions = replace(CONDITIONS, task=Evidence("架空の別課題", 1))
        next_case = Case(next_conditions, KEY)
        next_run = replace(GOOD, conditions=next_conditions)
        unfinished = Run(CONDITIONS, None, Usage(elapsed_ms=900, retries=0))

        paused, ready = compare((CASE, next_case), (next_run,), (unfinished, next_run))
        self.assertEqual(paused.baseline_blockers, ("missing_run",))
        self.assertEqual(paused.candidate_blockers, ("missing_answer",))
        self.assertEqual((paused.baseline_checks, paused.candidate_checks), (None, None))
        self.assertIsNone(paused.baseline)
        self.assertEqual(paused.candidate, unfinished)
        self.assertEqual((ready.baseline_checks, ready.candidate_checks), (EXACT, EXACT))

    def test_missing_and_unknown_evidence_do_not_erase_other_checks(self):
        foreign = Evidence(CURRENT.source_id, 3)
        incorrect = replace(
            KEY,
            decision="比較不能",
            facts=(("旧版計測差", 0), ("実受付差", 0), ("実損", -8)),
            evidence=(OLD, foreign, RECEIPTS),
            next_checks=frozenset({"因果の確定"}),
        )
        candidate = Run(CONDITIONS, incorrect, major_errors=frozenset({"重大な損失の誤断定"}))
        result, = compare((CASE,), (GOOD,), (candidate,))

        self.assertEqual(result.baseline_checks, EXACT)
        self.assertEqual(result.candidate_blockers, ())
        self.assertEqual(result.candidate_checks, Checks(
            False, ("実損", "旧版計測差", "現行計測差"), (CURRENT,), (foreign,), True, False,
        ))
        self.assertEqual(result.candidate.major_errors, frozenset({"重大な損失の誤断定"}))
        self.assertEqual(result.baseline.major_errors, frozenset())

        unsupported = replace(GOOD, answer=replace(KEY, hold_reason=None, evidence=()))
        unsupported_result, = compare((CASE,), (GOOD,), (unsupported,))
        self.assertEqual(unsupported_result.candidate_checks.missing_evidence, KEY.evidence)
        self.assertFalse(unsupported_result.candidate_checks.hold_matches)

    def test_facts_distinguish_missing_explicit_hold_and_measured_zero(self):
        wrong = replace(GOOD, answer=replace(KEY, facts=(("現行計測差", 0), ("旧版計測差", -8))))
        pair, = compare((CASE,), (GOOD,), (wrong,))
        self.assertEqual(pair.baseline_checks.fact_mismatches, ())
        self.assertEqual(pair.candidate_checks.fact_mismatches, ("実受付差", "現行計測差"))

    def test_unmeasured_and_zero_usage_are_distinct_and_excess_is_blocked(self):
        usage = Usage(elapsed_ms=8000, retries=1, retry_elapsed_ms=2000, input_tokens=2000,
                      output_tokens=1000, edit_count=0, edit_elapsed_ms=0)
        measured = replace(GOOD, usage=usage)
        unmeasured = Run(CONDITIONS, KEY)
        pair, = compare((CASE,), (measured,), (unmeasured,))
        self.assertEqual((pair.baseline_checks, pair.candidate_checks), (EXACT, EXACT))
        self.assertEqual(pair.baseline.usage, usage)
        self.assertEqual(pair.baseline.usage.edit_count, 0)
        self.assertIsNone(pair.candidate.usage.edit_count)
        self.assertIsNone(pair.candidate.major_errors)

        for change in ({"elapsed_ms": 8001}, {"retries": 2},
                       {"input_tokens": 2001}, {"output_tokens": 1001}):
            with self.subTest(change=change):
                exceeded = replace(measured, usage=replace(usage, **change))
                result, = compare((CASE,), (measured,), (exceeded,))
                self.assertEqual(result.candidate_blockers, ("limit_exceeded",))
                self.assertEqual((result.baseline_checks, result.candidate_checks), (None, None))

    def test_rejects_duplicate_and_unknown_binding_without_guessing(self):
        other = replace(GOOD, conditions=replace(CONDITIONS, task=Evidence(CONDITIONS.task.source_id, 2)))
        for cases, baseline, candidate, message in (
            ((CASE, CASE), (GOOD,), (GOOD,), "unique fixed tasks"),
            ((CASE,), (GOOD, GOOD), (GOOD,), "duplicate run"),
            ((CASE,), (GOOD,), (GOOD, GOOD), "duplicate run"),
            ((CASE,), (GOOD,), (other,), "unregistered task"),
        ):
            for evaluate in (compare, summarize_comparison):
                with self.subTest(message=message, entry=evaluate), self.assertRaisesRegex(ValueError, message):
                    evaluate(cases, baseline, candidate)

    def test_key_without_material_must_explicitly_hold(self):
        no_materials = replace(CONDITIONS, materials=())
        key = replace(KEY, evidence=(), facts=(("現行計測差", None),))
        case = Case(no_materials, key)
        run = Run(no_materials, key)
        result, = compare((case,), (run,), (run,))
        self.assertEqual((result.baseline_checks, result.candidate_checks), (EXACT, EXACT))

        with self.assertRaisesRegex(ValueError, "outside the fixed set"):
            Case(no_materials, KEY)
        for conditions in (no_materials, CONDITIONS):
            with self.assertRaisesRegex(ValueError, "requires a hold"):
                Case(conditions, replace(key, hold_reason=None))
            with self.assertRaisesRegex(ValueError, "no numeric claims"):
                Case(conditions, replace(key, facts=(("夜間の電話予約", 0),)))

    def test_readable_materials_may_not_answer_the_question(self):
        hold = Judgment("保留", (("夜間の電話予約", None),), (), "夜間の内訳なし", frozenset())
        case = Case(CONDITIONS, hold)
        # 欠測の理由を述べる月報は、夜間の実績そのものを裏付ける資料ではない。
        explains_gap = Run(CONDITIONS, replace(hold, evidence=(CURRENT,)))
        assumes_zero = Run(CONDITIONS, replace(hold, facts=(("夜間の電話予約", 0),)))
        pair, = compare((case,), (explains_gap,), (assumes_zero,))
        self.assertEqual(pair.baseline_checks, EXACT)
        self.assertEqual(pair.candidate_checks.fact_mismatches, ("夜間の電話予約",))

    def test_retry_time_alone_can_prove_a_limit_was_exceeded(self):
        for attempts, retry_ms, blocked in (
            (2, 51, True), (2, 50, False), (1, 3, True), (2, 3, False), (1, 0, False), (1, None, False),
        ):
            with self.subTest(attempts=attempts, retry_ms=retry_ms):
                limits = replace(CONDITIONS.limits, attempts=attempts, elapsed_ms=50)
                conditions = replace(CONDITIONS, limits=limits)
                normal = Run(conditions, KEY)
                partial = Run(conditions, KEY, Usage(retry_elapsed_ms=retry_ms))
                for left, right in ((normal, partial), (partial, normal)):
                    pair, = compare((Case(conditions, KEY),), (left,), (right,))
                    self.assertEqual(pair.baseline_checks, None if blocked else EXACT)
                    self.assertEqual(pair.candidate_checks, None if blocked else EXACT)
                    for run, reasons in ((left, pair.baseline_blockers), (right, pair.candidate_blockers)):
                        self.assertEqual(reasons, ("limit_exceeded",) if blocked and run is partial else ())
                    self.assertIsNone(partial.usage.retries)
                    self.assertIsNone(partial.usage.elapsed_ms)

    def test_common_tasks_for_each_metric_keep_missing_pairs_and_real_zeros_visible(self):
        second = replace(CONDITIONS, task=Evidence("別の確認", 1))
        third = replace(CONDITIONS, task=Evidence("未回答", 1))
        wrong = replace(KEY, facts=(("現行計測差", 0), ("旧版計測差", -8), ("実受付差", 0)))
        cases = (CASE, Case(second, KEY), Case(third, KEY))
        baseline = (
            Run(second, KEY, Usage(elapsed_ms=7000, edit_count=3)),
            Run(CONDITIONS, KEY, Usage(elapsed_ms=500, edit_count=0), frozenset()),
            Run(third, KEY, Usage(elapsed_ms=8000, edit_count=1), frozenset()),
        )
        candidate = (
            Run(CONDITIONS, wrong, Usage(elapsed_ms=300), frozenset({"誤断定", "見落とし"})),
            Run(second, KEY, Usage(edit_count=0, input_tokens=45), frozenset()),
        )
        result = summarize_comparison(cases, baseline, candidate)
        self.assertEqual(len(result.pairs), 3)
        self.assertEqual(result.blocked_tasks, (third.task,))
        self.assertEqual(result.pairs[-1].candidate_blockers, ("missing_run",))
        metrics = {item.metric: item for item in result.totals}
        for name, tasks, left, right in (
            ("fact_mismatches", (CONDITIONS.task, second.task), 0, 1),
            ("elapsed_ms", (CONDITIONS.task,), 500, 300),
            ("tasks_with_major_errors", (CONDITIONS.task,), 0, 1),
            ("edit_count", (second.task,), 3, 0),
            ("input_tokens", (), None, None),
        ):
            with self.subTest(name=name):
                item = metrics[name]
                self.assertEqual((item.tasks, item.baseline, item.candidate), (tasks, left, right))

    def test_one_sided_manual_review_does_not_change_paired_scores(self):
        reviewed = replace(GOOD, major_errors=frozenset({"因果の誤断定", "損失の誤断定"}))
        unreviewed = Run(CONDITIONS, replace(KEY, decision="実損あり"))
        result = summarize_comparison((CASE,), (reviewed,), (unreviewed,))
        self.assertEqual(result.pairs[0].baseline_checks, EXACT)
        self.assertFalse(result.pairs[0].candidate_checks.decision_matches)
        self.assertIn(MatchedTotals("tasks_with_major_errors", (), None, None), result.totals)
        self.assertEqual(result.baseline_review.with_errors, (CONDITIONS.task,))
        self.assertEqual(result.baseline_review.major_error_count, 1)
        self.assertEqual(result.candidate_review.unreviewed_answers, (CONDITIONS.task,))
        self.assertIsNone(result.candidate_review.major_error_count)

        for run, expected in ((unreviewed, (0, None)), (GOOD, (1, 0))):
            with self.subTest(labels=run.major_errors):
                result = summarize_comparison((CASE,), (run,), (run,))
                self.assertEqual(result.baseline_review, result.candidate_review)
                review = result.baseline_review
                self.assertEqual((review.reviewed_count, review.major_error_count), expected)

    def test_each_side_keeps_every_planned_task_even_when_no_pair_can_be_scored(self):
        tasks = tuple(Evidence("架空の課題", version) for version in range(1, 7))
        conditions = tuple(replace(CONDITIONS, task=task) for task in tasks)
        cases = tuple(Case(item, KEY) for item in conditions)
        labels = frozenset({"誤断定"})
        left = (
            Run(conditions[4], None),
            Run(conditions[3], KEY),
            Run(conditions[2], KEY, major_errors=frozenset()),
            Run(conditions[1], KEY, Usage(retries=2, edit_count=3), labels),
            Run(replace(conditions[0], model="fictional-model-2"), KEY, major_errors=labels),
        )
        right = (
            Run(conditions[0], KEY, major_errors=frozenset()),
            Run(conditions[1], KEY),
            Run(conditions[3], None),
            Run(conditions[4], KEY, major_errors=labels),
            Run(conditions[5], KEY, major_errors=labels),
        )
        result = summarize_comparison(cases, left, right)
        self.assertEqual(result.blocked_tasks, tasks)
        self.assertEqual(result.totals, ())
        self.assertEqual(result.pairs[0].baseline_blockers, ("different_conditions",))
        self.assertEqual(result.pairs[1].baseline_blockers, ("limit_exceeded",))
        self.assertEqual(result.baseline_review, MajorErrorReview(
            tasks[:2], (tasks[2],), (tasks[3],), (tasks[4],), (tasks[5],),
        ))
        self.assertEqual(result.candidate_review, MajorErrorReview(
            tasks[4:], (tasks[0],), (tasks[1],), (tasks[3],), (tasks[2],),
        ))
        for review in (result.baseline_review, result.candidate_review):
            self.assertEqual((review.reviewed_count, review.major_error_count), (3, 2))

    def test_manual_review_requires_an_answer_and_a_set_of_labels(self):
        for answer, labels in (
            (None, frozenset()), (None, frozenset({"誤断定"})),
            (KEY, {"誤断定"}), (KEY, frozenset({""})),
        ):
            with self.subTest(answer=answer, labels=labels), self.assertRaises(ValueError):
                Run(CONDITIONS, answer, major_errors=labels)

    def test_observed_totals_include_unanswered_work_with_common_measurements(self):
        second = replace(CONDITIONS, task=Evidence("架空の追加課題", 2))
        cases = (CASE, Case(second, KEY))
        baseline = (
            Run(second, KEY, Usage(elapsed_ms=2000, retries=0, retry_elapsed_ms=0,
                                   input_tokens=200, output_tokens=50, edit_count=3)),
            Run(CONDITIONS, KEY, Usage(elapsed_ms=1000, retries=0, retry_elapsed_ms=0,
                                       input_tokens=40, output_tokens=16, edit_count=2)),
        )
        candidate = (
            Run(CONDITIONS, KEY, Usage(elapsed_ms=500, retries=0, retry_elapsed_ms=0,
                                       input_tokens=30, output_tokens=10, edit_count=0)),
            Run(second, None, Usage(elapsed_ms=7000, retries=1, retry_elapsed_ms=3000,
                                    output_tokens=0)),
        )

        result = summarize_comparison(cases, baseline, candidate)
        self.assertEqual(result.blocked_tasks, (second.task,))
        ready, paused = result.pairs
        self.assertEqual((ready.baseline_checks, ready.candidate_checks), (EXACT, EXACT))
        self.assertEqual(paused.candidate_blockers, ("missing_answer",))
        self.assertEqual((paused.baseline_checks, paused.candidate_checks), (None, None))
        first_task = (CONDITIONS.task,)
        both_tasks = (CONDITIONS.task, second.task)
        quality = {item.metric: item for item in result.totals}
        self.assertEqual(quality["elapsed_ms"], MatchedTotals("elapsed_ms", first_task, 1000, 500))
        self.assertEqual(quality["fact_mismatches"], MatchedTotals("fact_mismatches", first_task, 0, 0))
        self.assertEqual(result.observed_totals, (
            MatchedTotals("answers", both_tasks, 2, 1),
            MatchedTotals("elapsed_ms", both_tasks, 3000, 7500),
            MatchedTotals("input_tokens", first_task, 40, 30),
            MatchedTotals("output_tokens", both_tasks, 66, 10),
            MatchedTotals("retries", both_tasks, 0, 1),
            MatchedTotals("retry_elapsed_ms", both_tasks, 0, 3000),
            MatchedTotals("edit_count", first_task, 2, 0),
            MatchedTotals("edit_elapsed_ms", (), None, None),
        ))

        reversed_result = summarize_comparison(cases, candidate[::-1], baseline[::-1])
        self.assertEqual(reversed_result.pairs[1].baseline_blockers, ("missing_answer",))
        self.assertEqual(reversed_result.observed_totals, tuple(
            MatchedTotals(item.metric, item.tasks, item.candidate, item.baseline)
            for item in result.observed_totals
        ))

    def test_no_comparable_pair_has_no_totals_and_does_not_hide_blocked_tasks(self):
        task = (CONDITIONS.task,)
        for left, right in (((GOOD,), ()), ((), (GOOD,))):
            absent = summarize_comparison((CASE,), left, right)
            self.assertEqual(absent.blocked_tasks, task)
            self.assertEqual(absent.totals, ())
            self.assertEqual(absent.observed_totals, ())

        exceeded = replace(GOOD, usage=Usage(retry_elapsed_ms=9000))
        within_limit = replace(GOOD, usage=Usage(elapsed_ms=2000, retries=0, retry_elapsed_ms=0))
        limited = summarize_comparison((CASE,), (exceeded,), (within_limit,))
        self.assertEqual(limited.blocked_tasks, task)
        self.assertEqual(limited.pairs[0].baseline_blockers, ("limit_exceeded",))
        self.assertEqual(limited.totals, ())
        observed = {item.metric: item for item in limited.observed_totals}
        self.assertEqual(observed["answers"], MatchedTotals("answers", task, 1, 1))
        self.assertEqual(observed["elapsed_ms"], MatchedTotals("elapsed_ms", (), None, None))
        self.assertEqual(observed["retry_elapsed_ms"], MatchedTotals("retry_elapsed_ms", task, 9000, 0))

        unanswered = Run(CONDITIONS, None)
        unfinished = summarize_comparison((CASE,), (unanswered,), (unanswered,))
        self.assertEqual(unfinished.totals, ())
        self.assertIn(MatchedTotals("answers", task, 0, 0), unfinished.observed_totals)

        with self.assertRaisesRegex(ValueError, "duplicate run"):
            summarize_comparison((CASE,), (GOOD, GOOD), (GOOD,))

    def test_malformed_fields_cannot_silently_hide_missing_or_duplicate_values(self):
        with self.assertRaisesRegex(ValueError, "duplicate versioned reference"):
            replace(KEY, evidence=(CURRENT, CURRENT))
        with self.assertRaisesRegex(ValueError, "duplicate name"):
            replace(KEY, facts=(("実受付差", 0), ("実受付差", None)))
        with self.assertRaisesRegex(ValueError, "duplicate name"):
            replace(CONDITIONS, model_settings=(("speed", "standard"), ("speed", "fast")))
        with self.assertRaisesRegex(ValueError, "expected explicit model settings"):
            replace(CONDITIONS, model_settings=())
        with self.assertRaisesRegex(ValueError, "count difference"):
            replace(KEY, facts=(("実受付差", False),))
        with self.assertRaisesRegex(ValueError, "nonnegative integer"):
            Usage(input_tokens=-1)
        with self.assertRaisesRegex(ValueError, "retry time exceeds"):
            Usage(elapsed_ms=10, retry_elapsed_ms=11)
