from dataclasses import replace
from datetime import UTC, datetime
import unittest

from strait_analysis import Evidence, Period, Scope, Snapshot
from strait_analysis.effects import Execution, review, suggest_next
from strait_analysis.file_effects import issue_file_plan, review_file_plan
from strait_analysis.file_forecast import EvaluationPermission
from strait_analysis.file_metrics import FilePermission, FileReport, parse_file_report


def at(day, hour=0):
    return datetime(2026, 5, day, hour, tzinfo=UTC)


SCOPE = Scope("架空事業", "自社集客", "予約案内の変更", "JP")
BEFORE = FileReport(SCOPE, "架空の教室", "search_console", Period(at(1).date(), at(3).date()), "発行前")
AFTER = replace(BEFORE, period=Period(at(5).date(), at(6).date()), source_id="実施後")
PROPOSAL = Evidence("案内変更", 2)
EXECUTION = Execution(
    SCOPE, PROPOSAL, Evidence("実施記録", 1), at(7), "implemented", at(4, 12), "連休", "広告あり",
)


def access(now):
    def allowed(report, operation):
        return EvaluationPermission(report, operation, now, at(20), "予約案内・全流入・UTC日次")
    return allowed


def parse(report, body, version, received, available=None):
    return parse_file_report(
        report, body, revision=version, acquired_at=received, available_at=available or received,
        finality="final", allowed=access(received),
    )


def issue(before=BEFORE, after=AFTER, *, heading="Date,Clicks"):
    inputs = (
        parse(before, f"{heading}\n2026-05-01,10\n2026-05-02,20\n2026-05-03,30", 1, at(4), at(4, 1)),
        parse(before, f"{heading}\n2026-05-03,300", 2, at(5)),
    )
    return issue_file_plan(
        before, inputs, after, proposal=PROPOSAL, goal=20,
        now=at(4, 1), allowed=access(at(4, 1)),
    )


class FileEffectTests(unittest.TestCase):
    def test_rescore_observed_zero_absent_row_missing_and_correction_without_refitting(self):
        issued = issue()
        self.assertIsNone(issued.plan.reference_term)
        with self.assertRaisesRegex(ValueError, "single target"):
            replace(issued, plan=replace(issued.plan, reference_term="別の教室"))
        self.assertEqual(issued.training.evidence, Evidence("発行前", 1))
        self.assertEqual(issued.training.acquired_at, at(4))
        self.assertEqual(issued.training.available_at, at(4, 1))
        prediction = issued.plan.prediction
        self.assertEqual((prediction.baseline.daily_value, prediction.candidate.daily_value), (30, 20))
        body = "Date,Clicks\n2026-05-05,20\n"
        versions = tuple(
            parse(AFTER, body + suffix, revision, at(6 + revision))
            for revision, suffix in enumerate(("2026-05-06,0", "", "2026-05-06,", "2026-05-06,0"), 1)
        )
        # 予測の入力と個々のファイルの原本 ID は別。照合前の入力は直結できない。
        raw = versions[0].totals
        with self.assertRaises(ValueError):
            review(issued.plan, EXECUTION, Snapshot(SCOPE, raw[0].series, AFTER.period, at(7), raw))
        for day, scored, count in ((7, 2, 20), (8, 1, None), (9, 1, None), (10, 2, 20), (7, 2, 20)):
            with self.subTest(day=day):
                scored_file = review_file_plan(
                    issued, replace(EXECUTION, as_of=at(day)), (*reversed(versions), versions[0]),
                    now=at(12), allowed=access(at(12)),
                )
                result = scored_file.review
                self.assertIs(result.accuracy.forecast, prediction)
                self.assertEqual(result.accuracy.candidate.scored_days, scored)
                self.assertEqual(result.accuracy.baseline.scored_days, scored)
                self.assertEqual(result.outcome, count)
                self.assertEqual(result.status, "achieved" if count is not None else "missing")
                self.assertEqual(scored_file.training, issued.training)
                self.assertEqual(scored_file.actuals.acquired_at, at(day))
                self.assertEqual(scored_file.actuals.evidence, Evidence("実施後", day - 6))
                self.assertTrue(all(row.evidence == scored_file.actuals.evidence
                                    for row in result.actuals.observations))
                if day == 8:
                    self.assertEqual(len(result.actuals.observations), 1)
                if day == 9:
                    self.assertEqual(result.actuals.observations[-1].state, "missing")
                    self.assertIn("再採点", suggest_next(result)[0])

    def test_late_final_totals_change_the_score_without_revising_the_first_review(self):
        plan = issue()
        csv = "Date,Clicks\n2026-05-05,10\n2026-05-06,"
        first = parse_file_report(
            AFTER, csv + "1", revision=1, acquired_at=at(7), available_at=at(7),
            finality="provisional", allowed=access(at(7)),
        )
        final = parse(AFTER, csv + "30", 2, at(7, 2), at(8))
        scores = [
            review_file_plan(
                plan, replace(EXECUTION, as_of=cutoff), (final, first, final),
                now=at(9), allowed=access(at(9)),
            ).review
            for cutoff in (at(7, 2), at(8))
        ]
        self.assertEqual([x.status for x in scores], ["below_goal", "achieved"])
        self.assertEqual([x.outcome for x in scores], [11, 40])
        for result in scores:
            self.assertNotIn("比較対象", "".join(suggest_next(result)))
        self.assertIn("目標", "".join(suggest_next(scores[0])))
        self.assertEqual([x.accuracy.candidate.mean_absolute_error for x in scores], [14.5, 10])
        self.assertEqual([x.accuracy.baseline.mean_absolute_error for x in scores], [24.5, 10])
        self.assertEqual([x.actuals.observations[-1].finality for x in scores], ["provisional", "final"])
        self.assertIs(scores[0].accuracy.forecast, scores[1].accuracy.forecast)

    def test_ga4_uses_only_totals_and_retains_origin_with_no_daily_total(self):
        before, after = (replace(report, medium="ga4") for report in (BEFORE, AFTER))
        plan = issue(before, after, heading="Date,Views")
        body = "day,kind,detail,page_views\n2026-05-05,detail,/reserve,99\n"
        first = parse(after, body + "2026-05-05,total,,100\n2026-05-06,total,,0", 1, at(7))
        newer = parse(after, body, 2, at(8))
        for day, total, origin in ((6, None, None), (7, 100, first), (8, None, newer)):
            result = review_file_plan(
                plan, replace(EXECUTION, as_of=at(day)), (first, newer), now=at(10), allowed=access(at(10)),
            )
            self.assertEqual(result.review.outcome, total)
            self.assertEqual(result.review.actuals.series.metric, "page_views")
            if origin is None:
                self.assertIsNone(result.actuals)
                self.assertEqual(result.review.status, "waiting")
            else:
                self.assertEqual(result.actuals.evidence, origin.evidence)
                self.assertEqual(len(result.review.actuals.observations), len(origin.totals))

    def test_both_current_permissions_and_matching_filters_are_required_before_history(self):
        def unopened():
            self.fail("失効した許可で実績履歴を読み始めた")
            yield

        issued = issue()
        for rejected in (BEFORE, AFTER):
            valid = access(at(12))(rejected, "read")
            for grant in (
                None, replace(valid, retain_until=at(12)), replace(valid, checked_at=at(7)),
                replace(valid, operation="import"), replace(valid, coverage_id="別のフィルター"),
                replace(valid, coverage_id=""), FilePermission(rejected, "read", at(12), at(20)),
                replace(valid, report=replace(rejected, target_id="別の対象")),
            ):
                def allowed(report, operation):
                    return grant if report == rejected else access(at(12))(report, operation)
                with self.subTest(report=rejected.source_id, grant=grant), self.assertRaises(PermissionError):
                    review_file_plan(issued, EXECUTION, unopened(), now=at(12), allowed=allowed)

    def test_another_issued_plan_cannot_supply_actuals_for_the_same_period(self):
        issued = issue()
        other = issue(after=replace(AFTER, source_id="別の実績"))
        with self.assertRaises(ValueError):
            replace(issued, expected=other.expected)
        actual = parse(other.expected, "Date,Clicks\n2026-05-05,10", 1, at(7))
        scored = review_file_plan(other, EXECUTION, (actual,), now=at(7), allowed=access(at(7)))
        self.assertEqual(scored.review.accuracy.candidate.scored_days, 1)
        with self.assertRaises(ValueError):
            review(issued.plan, EXECUTION, scored.review.actuals)
        pending = replace(EXECUTION, status="not_started", attempted_at=None, as_of=issued.plan.history.as_of)
        with self.assertRaises(ValueError):
            review_file_plan(issued, pending, (), now=at(7), allowed=access(at(7)))

    def test_mismatched_scope_period_or_source_cannot_be_used_for_rescoring(self):
        issued = issue()
        for expected in (
            replace(AFTER, scope=replace(SCOPE, business_id="別事業")), replace(AFTER, medium="ga4"),
            replace(AFTER, target_id="別の教室"), replace(AFTER, source_id=BEFORE.source_id),
            replace(AFTER, period=BEFORE.period),
        ):
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                issue(after=expected)
        with self.assertRaises(ValueError):
            replace(issued, training=replace(issued.training, evidence=Evidence("発行前", 9)))
        with self.assertRaises(ValueError):
            review_file_plan(issued, EXECUTION, (), now=at(6), allowed=access(at(6)))
        with self.assertRaises(ValueError):
            other = parse(replace(AFTER, source_id="別の期間集計"), "Date,Clicks\n2026-05-05,10", 1, at(7))
            review_file_plan(issued, EXECUTION, (other,), now=at(7), allowed=access(at(7)))
