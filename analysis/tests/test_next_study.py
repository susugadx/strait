from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from strait_analysis.effects import Effort, Execution, Plan, review
from strait_analysis.file_effects import issue_file_plan, review_file_plan
from strait_analysis.file_forecast import EvaluationPermission
from strait_analysis.file_metrics import FileReport, parse_file_report
from strait_analysis.next_study import (
    EvaluationInputs, KnowledgeVersion, SelectedKnowledge, StudyPermission, draft_next_study,
)
from strait_analysis.observations import Evidence, Observation, Period, Scope, Series, Snapshot


def at(day, hour=0):
    return datetime(2026, 5, day, hour, tzinfo=UTC)


SCOPE = Scope("架空の体験教室", "顧客運用", "受付案内の見直し", "JP")
SERIES = Series("土曜の教室", "registrations", "count", "架空の受付簿")
REFERENCE = replace(SERIES, term="日曜の教室")
PROPOSAL = Evidence("受付案内の提案", 2)
EXECUTION = Evidence("案内差し替えの記録", 3)
NOW = at(8, 12)
NEXT_PERIOD = Period(date(2026, 5, 12), date(2026, 5, 13))
KNOWLEDGE = SelectedKnowledge(
    KnowledgeVersion(SCOPE, Evidence("架空の小規模教室の案内研究", 4), at(7), "public_research"),
    "資料では対象クラスを冒頭に明記した例で、条件の確認にかかる時間が短かった。",
    "対象クラスを受付案内の冒頭に移す",
    "同じ期間で受付件数を維持しながら、条件の案内に要する作業時間が減る可能性がある。",
)


def observation(day, value, series=SERIES):
    return Observation(
        SCOPE, series, at(day).date(), at(day + 1), Evidence(f"{series.term}-{day}", 1),
        "measured", value, "final",
    )


def evaluation(values=(20, 20), *, status="implemented", cutoff=at(7), corrected=None):
    history = Snapshot(
        SCOPE, SERIES, Period(at(1).date(), at(3).date()), at(4, 12),
        tuple(observation(day, value) for day, value in enumerate((10, 20, 30), 1)),
    )
    period = Period(at(5).date(), at(6).date())
    plan = Plan(PROPOSAL, history, period, 42, REFERENCE.term)
    execution = Execution(
        SCOPE, PROPOSAL, EXECUTION, cutoff, status, None if status == "not_started" else at(4, 18),
        "教室の連休企画あり", "会場案内を並行配布", Effort(30, 10, 0), Effort(0, 12),
    )
    rows = tuple(observation(day, value) for day, value in enumerate(values, 5))
    if corrected is not None:
        rows += (replace(rows[-1], value=corrected, evidence=Evidence("土曜の教室-6", 2)),)
    actuals = Snapshot(SCOPE, SERIES, period, cutoff, rows)
    control = Snapshot(
        SCOPE, REFERENCE, period, cutoff, (observation(5, 21, REFERENCE), observation(6, 20, REFERENCE)),
    )
    return review(plan, execution, actuals, control)


def permit(evaluation_version, knowledge_version, now, *, original=None):
    inputs = EvaluationInputs.from_review(evaluation() if original is None else original)
    until = now + timedelta(hours=1)
    return (
        StudyPermission(evaluation_version, "next_study", now, until, inputs),
        StudyPermission(knowledge_version, "next_study", now, until),
    )


class NextStudyTests(TestCase):
    def draft(self, result=None, selected=KNOWLEDGE, *, scope=SCOPE, now=NOW, allowed=None, period=NEXT_PERIOD):
        result = evaluation() if result is None else result

        def fixture_access(*args):
            return permit(*args, original=result)

        return draft_next_study(
            scope, result, selected, period, now=now, allowed=fixture_access if allowed is None else allowed,
        )

    def assert_denied(self, **kwargs):
        with self.assertRaises(PermissionError) as failure:
            self.draft(**kwargs)
        self.assertEqual(str(failure.exception), "study sources unavailable")
        self.assertIsNone(failure.exception.__cause__)
        self.assertIsNone(failure.exception.__context__)

    def test_complete_review_proposes_one_change_with_comparable_measurement_and_prior_facts(self):
        result = evaluation()
        draft = self.draft(result)
        self.assertEqual((draft.facts.status, draft.facts.outcome, draft.facts.reference_outcome),
                         ("below_goal", 40, 41))
        self.assertEqual(draft.facts.goal, 42)
        self.assertEqual((draft.facts.baseline_effort.minutes, draft.facts.candidate_effort.minutes), (10, 12))
        self.assertIsNone(draft.facts.candidate_effort.reworks)
        self.assertFalse(draft.facts.includes_provisional)
        self.assertEqual(draft.facts.seasonality, result.execution.seasonality)
        self.assertEqual(draft.facts.parallel_actions, result.execution.parallel_actions)
        self.assertEqual(draft.period, NEXT_PERIOD)
        self.assertIsNone(draft.hold_reason)
        self.assertEqual((draft.finding, draft.trial_change, draft.hypothesis),
                         (KNOWLEDGE.finding, KNOWLEDGE.trial_change, KNOWLEDGE.hypothesis))
        self.assertEqual(draft.knowledge.evidence, KNOWLEDGE.version.evidence)
        self.assertEqual((draft.evaluation.proposal, draft.evaluation.execution), (PROPOSAL, EXECUTION))
        self.assertEqual(draft.evaluation.actuals.series, SERIES)
        self.assertEqual(draft.evaluation.actuals.as_of, at(7))
        for snapshot, origin in (
            (draft.evaluation.history, result.plan.history),
            (draft.evaluation.actuals, result.actuals),
            (draft.evaluation.reference, result.reference),
        ):
            self.assertEqual(snapshot.observations,
                             tuple((row.day, row.evidence, row.available_at) for row in origin.observations))
        self.assertIn("現行手順", draft.comparison_conditions[0])
        self.assertIn("同じ期間", draft.comparison_conditions[1])
        self.assertIn("基準より作業時間が増えた工程を調べる。", draft.next_checks)
        self.assertIn("期間合計と目標の差を調べる。", draft.next_checks)

    def test_same_work_case_can_supply_the_manual_hypothesis_with_measured_zero(self):
        case = replace(
            KNOWLEDGE, version=KnowledgeVersion(SCOPE, Evidence("同じ教室の試行記録", 1), at(6), "same_work_case"),
        )
        draft = self.draft(evaluation((0, 0)), case)
        self.assertEqual(draft.knowledge.kind, "same_work_case")
        self.assertEqual(draft.facts.outcome, 0)
        self.assertIsNone(draft.hold_reason)

    def test_authorized_incomplete_review_preserves_hold_reason_and_next_checks(self):
        for result, hold, check in (
            (evaluation((20,)), "missing", "取得状況"),
            (evaluation(cutoff=at(6)), "waiting", "確認期日"),
            (evaluation(status="failed"), "failed", "失敗した工程"),
            (evaluation(status="not_started"), "not_started", "実施の可否"),
        ):
            with self.subTest(hold=hold):
                draft = self.draft(result)
                self.assertEqual(draft.hold_reason, hold)
                self.assertIsNone(draft.facts.outcome)
                self.assertIn(check, " ".join(draft.next_checks))
        self.assert_denied(result=evaluation((20,)), allowed=lambda *_: None)

    def test_provisional_measurements_stay_visible_as_provisional(self):
        result = evaluation()
        first, second = result.actuals.observations
        actuals = replace(result.actuals, history=(replace(first, finality="provisional"), second))
        draft = self.draft(review(result.plan, result.execution, actuals, result.reference))
        self.assertEqual(draft.facts.outcome, 40)
        self.assertTrue(draft.facts.includes_provisional)

    def test_draft_preserves_both_errors_on_the_same_measured_days(self):
        for values, baseline, candidate, worse in (
            ((20, 20), 10, 0, False),
            ((25, 25), 5, 5, False),
            ((30, 30), 0, 10, True),
            ((30,), 0, 10, True),
        ):
            with self.subTest(values=values):
                facts = self.draft(evaluation(values)).facts
                self.assertEqual(facts.scored_days, len(values))
                self.assertEqual(facts.baseline_score.method, "last_observed_value_v1")
                self.assertEqual(facts.candidate_score.method, "three_day_observed_mean_v1")
                self.assertEqual(facts.baseline_score.mean_absolute_error, baseline)
                self.assertEqual(facts.candidate_score.mean_absolute_error, candidate)
                self.assertIs(facts.candidate_forecast_worse, worse)

        facts = self.draft(evaluation(())).facts
        self.assertEqual(facts.scored_days, 0)
        self.assertIsNone(facts.baseline_score)
        self.assertIsNone(facts.candidate_score)
        self.assertIsNone(facts.candidate_forecast_worse)

    def test_partial_forecast_score_discloses_provisional_days_without_a_period_total(self):
        for cutoff, status in ((at(6), "waiting"), (at(7), "missing")):
            for finality in ("provisional", "final"):
                with self.subTest(status=status, finality=finality):
                    result = evaluation((30,), cutoff=cutoff)
                    only = replace(result.actuals.measured[0], finality=finality)
                    actuals = replace(result.actuals, history=(only,))
                    draft = self.draft(review(result.plan, result.execution, actuals, result.reference))
                    self.assertEqual(draft.hold_reason, status)
                    facts = draft.facts
                    self.assertIsNone(facts.outcome)
                    self.assertIsNone(facts.outcome_provisional)
                    self.assertIsNone(facts.reference_provisional)
                    self.assertEqual(facts.scored_days, 1)
                    self.assertTrue(facts.candidate_forecast_worse)
                    self.assertIn("基準手法と再比較", " ".join(draft.next_checks))
                    self.assertIs(facts.forecast_score_provisional, finality == "provisional")
                    self.assertIs(facts.includes_provisional, finality == "provisional")

    def test_only_observations_used_by_each_result_affect_its_finality(self):
        result = evaluation()

        def provisional(snapshot):
            first, *rest = snapshot.measured
            return replace(snapshot, history=(replace(first, finality="provisional"), *rest))

        reference = provisional(result.reference)
        facts = self.draft(review(result.plan, result.execution, result.actuals, reference)).facts
        self.assertIs(facts.outcome_provisional, False)
        self.assertIs(facts.reference_provisional, True)
        self.assertIs(facts.forecast_score_provisional, False)
        self.assertTrue(facts.includes_provisional)

        plan = replace(result.plan, history=provisional(result.plan.history))
        facts = self.draft(review(plan, result.execution, result.actuals, result.reference)).facts
        self.assertIs(facts.outcome_provisional, False)
        self.assertIs(facts.reference_provisional, False)
        self.assertIs(facts.forecast_score_provisional, True)
        self.assertEqual(facts.scored_days, 2)

        no_actuals = replace(result.actuals, history=())
        facts = self.draft(review(plan, result.execution, no_actuals, reference)).facts
        self.assertEqual(facts.scored_days, 0)
        self.assertIsNone(facts.forecast_score_provisional)
        self.assertIsNone(facts.reference_provisional)
        self.assertFalse(facts.includes_provisional)

    def test_each_different_scope_and_future_sources_are_denied_before_permission_lookup(self):
        calls = []

        def unexpected(*args):
            calls.append(args)
            return None

        for field, value in (
            ("business_id", "別の架空事業"), ("purpose", "集客"), ("work_id", "別の仕事"), ("region", "US"),
        ):
            with self.subTest(field=field):
                different = replace(SCOPE, **{field: value})
                selected = replace(KNOWLEDGE, version=replace(KNOWLEDGE.version, scope=different))
                self.assert_denied(selected=selected, allowed=unexpected)
                self.assert_denied(scope=different, allowed=unexpected)

        future = replace(KNOWLEDGE, version=replace(KNOWLEDGE.version, available_at=at(9)))
        self.assert_denied(selected=future, allowed=unexpected)
        self.assert_denied(result=evaluation(cutoff=at(9)), allowed=unexpected)
        self.assertEqual(calls, [])
        self.draft(allowed=permit)

    def test_invalid_restored_inputs_are_rejected_before_source_lookup(self):
        original = evaluation()
        calls = []

        def lookup(*args):
            calls.append(args)
            return None

        for name in ("plan", "execution", "actuals", "reference", "accuracy", "method"):
            with self.subTest(name=name):
                invalid = replace(original, **{name: {"error": "復元できなかった資料"}})
                self.assert_denied(result=invalid, allowed=lookup)
        future = replace(original.reference, history=original.reference.observations, as_of=at(9))
        self.assert_denied(result=replace(original, reference=future), allowed=lookup)
        self.assertEqual(calls, [])
        self.assertEqual(self.draft(original, allowed=permit).facts.reference_outcome, 41)

    def test_read_only_stale_expired_unknown_or_failed_permission_discloses_no_source_content(self):
        def unavailable(*_):
            raise PermissionError(f"{KNOWLEDGE.finding}: 40")

        self.assert_denied(allowed=unavailable)
        self.assert_denied(allowed=lambda *_: None)
        for position in (0, 1):
            for change in (
                {"use": "read"}, {"valid_until": None}, {"valid_until": NOW},
                {"checked_at": NOW - timedelta(seconds=1)}, {"checked_at": NOW + timedelta(seconds=1)},
            ):
                def changed(*args):
                    grants = list(permit(*args))
                    grants[position] = replace(grants[position], **change)
                    return tuple(grants)

                with self.subTest(position=position, change=change):
                    self.assert_denied(allowed=changed)
        self.draft(allowed=permit)

    def test_reopening_rechecks_both_sources_after_revocation(self):
        missing_grant = None
        calls = []

        def allowed(*args):
            calls.append(args[-1])
            grants = list(permit(*args))
            if missing_grant is not None:
                grants[missing_grant] = None
            return tuple(grants)

        self.assertEqual(self.draft(allowed=allowed).facts.outcome, 40)
        for position in (0, 1):
            missing_grant = position
            self.assert_denied(allowed=allowed)
        self.assertEqual(calls, [NOW, NOW, NOW])

    def test_correction_updates_the_used_observation_and_old_versions_cannot_mix(self):
        earlier = self.draft(evaluation())
        current = self.draft(evaluation(corrected=25))
        self.assertEqual((earlier.facts.outcome, current.facts.outcome), (40, 45))
        self.assertEqual((earlier.facts.status, current.facts.status), ("below_goal", "achieved"))
        self.assertEqual(current.evaluation.actuals.observations[-1][1], Evidence("土曜の教室-6", 2))
        self.assertEqual(earlier.evaluation.actuals.as_of, current.evaluation.actuals.as_of)
        revised_knowledge = replace(KNOWLEDGE.version, evidence=Evidence(KNOWLEDGE.version.evidence.source_id, 5))

        def approved_current(_evaluation, _knowledge, now):
            return permit(current.evaluation, revised_knowledge, now, original=evaluation(corrected=25))

        latest_selection = replace(KNOWLEDGE, version=revised_knowledge)
        self.assert_denied(result=evaluation(), selected=latest_selection, allowed=approved_current)
        self.assert_denied(result=evaluation(corrected=25), allowed=approved_current)
        accepted = self.draft(evaluation(corrected=25), latest_selection, allowed=approved_current)
        self.assertEqual(accepted.knowledge.evidence.revision, 5)
        self.assertEqual(accepted.facts.outcome, 45)

    def test_adjusting_review_results_or_mixing_inputs_cannot_reuse_a_permission(self):
        result = evaluation()
        approved = self.draft(result)

        def approved_review(_evaluation, _knowledge, now):
            return permit(approved.evaluation, approved.knowledge, now)

        first, second = result.actuals.observations
        changed_actuals = replace(result.actuals, history=(replace(first, value=999), second))
        changed_execution = replace(result.execution, proposal=Evidence(PROPOSAL.source_id, 1))
        different_cutoff = replace(result.reference, history=result.reference.observations, as_of=at(7, 1))
        for name, inconsistent in (
            ("total", replace(result, outcome=999)),
            ("measurement", replace(result, actuals=changed_actuals)),
            ("proposal", replace(result, execution=changed_execution)),
            ("comparison cutoff", replace(result, reference=different_cutoff)),
        ):
            with self.subTest(name=name):
                # 不整合な資料に許可が返った場合も、内容の照合なしに下書きに進まない。
                self.assert_denied(result=inconsistent)
                self.assert_denied(result=inconsistent, allowed=approved_review)

        elapsed = replace(result.accuracy.candidate, elapsed_ns=10**9)
        differing_clock = replace(result, accuracy=replace(result.accuracy, candidate=elapsed))
        self.assertEqual(self.draft(differing_clock, allowed=approved_review), approved)

    def test_recalculated_review_requires_the_authorized_inputs_even_at_the_same_revision(self):
        original = evaluation()
        approved = self.draft(original)

        def approved_only(_evaluation, _knowledge, now):
            return permit(approved.evaluation, approved.knowledge, now, original=original)

        # 同じ条件から独立に作成した計画の予測・採点所要時間は比較に使わない。
        self.assertEqual(self.draft(evaluation(), allowed=approved_only), approved)
        plan = original.plan
        execution = original.execution
        actuals = original.actuals
        reference = original.reference

        def changed(snapshot, **fields):
            first, *rest = snapshot.observations
            return replace(snapshot, history=(replace(first, **fields), *rest))

        altered_goal = review(replace(plan, goal=40), execution, actuals, reference)
        self.assertEqual((original.status, altered_goal.status), ("below_goal", "achieved"))
        for name, recalculated in (
            ("goal", altered_goal),
            ("history", review(replace(plan, history=changed(plan.history, value=17)), execution, actuals, reference)),
            ("effort", review(plan, replace(execution, candidate=Effort(0, 5)), actuals, reference)),
            ("failed", review(plan, replace(execution, status="failed"), actuals, reference)),
            ("measured", review(plan, execution, changed(actuals, value=30), reference)),
            ("provisional", review(plan, execution, changed(actuals, finality="provisional"), reference)),
            ("reference", review(plan, execution, actuals, changed(reference, value=30))),
        ):
            with self.subTest(name=name):
                self.assert_denied(result=recalculated, allowed=approved_only)

        def no_inputs(*args):
            grant, knowledge = permit(*args)
            return replace(grant, evaluation_inputs=None), knowledge

        self.assert_denied(result=original, allowed=no_inputs)

    def test_permission_identifies_both_issued_predictions_except_for_timing(self):
        original = evaluation()
        issued = original.plan.prediction

        def issued_only(*args):
            return permit(*args, original=original)

        def reassess(prediction):
            # 発行時の予測だけが違う同じ条件の計画を使う。
            with patch("strait_analysis.effects.forecast", return_value=prediction):
                plan = replace(original.plan)
            return review(plan, original.execution, original.actuals, original.reference)

        for side in ("candidate", "baseline"):
            recorded = getattr(issued, side)
            for key, value in (
                ("daily_value", recorded.daily_value * 2),
                ("method", "another_method"),
                ("training_observations", ()),
            ):
                with self.subTest(side=side, field=key):
                    other = replace(recorded, **{key: value})
                    recalculated = reassess(replace(issued, **{side: other}))
                    if side == "candidate" and key == "daily_value":
                        self.assertFalse(original.accuracy.candidate_worse)
                        self.assertTrue(recalculated.accuracy.candidate_worse)
                    self.assert_denied(result=recalculated, allowed=issued_only)

            timed = replace(recorded, elapsed_ns=recorded.elapsed_ns + 1)
            same = reassess(replace(issued, **{side: timed}))
            self.assertEqual(self.draft(same, allowed=issued_only), self.draft(original))

        history = original.plan.history
        short = replace(history, history=history.observations[1:])
        unavailable = review(replace(original.plan, history=short), original.execution,
                             original.actuals, original.reference)
        self.assertIsNone(self.draft(unavailable).facts.candidate_forecast_worse)
        self.assert_denied(result=unavailable, allowed=issued_only)

    def test_planned_reference_is_bound_even_before_comparison_data_arrives(self):
        original = evaluation()
        issued = review(original.plan, original.execution, original.actuals)
        without_reference = review(replace(issued.plan, reference_term=None), issued.execution, issued.actuals)

        def issued_only(*args):
            return permit(*args, original=issued)

        self.draft(issued, allowed=issued_only)
        self.assert_denied(result=without_reference, allowed=issued_only)

    def test_file_review_with_only_details_cannot_discard_its_original_revision(self):
        previous = FileReport(SCOPE, "架空の予約案内", "ga4", Period(at(1).date(), at(3).date()), "実施前")
        expected = replace(previous, period=Period(at(5).date(), at(6).date()), source_id="実施後")

        def evaluation_access(now):
            return lambda report, operation: EvaluationPermission(report, operation, now, at(20), "予約案内")

        def parse(report, text, revision, received):
            return parse_file_report(
                report, text, revision=revision, acquired_at=received, available_at=received,
                finality="final", allowed=evaluation_access(received),
            )

        incoming = parse(previous, "Date,Views\n2026-05-01,10\n2026-05-02,20\n2026-05-03,30", 1, at(4))
        issued = issue_file_plan(
            previous, (incoming,), expected, proposal=PROPOSAL, goal=42,
            now=at(4, 12), allowed=evaluation_access(at(4, 12)),
        )
        details = parse(expected, "day,kind,detail,page_views\n2026-05-05,detail,/reserve,99", 2, at(7))
        file_review = review_file_plan(
            issued, evaluation().execution, (details,), now=NOW, allowed=evaluation_access(NOW),
        )
        self.assertEqual(file_review.actuals.evidence, Evidence(expected.source_id, 2))
        self.assertEqual(file_review.review.actuals.observations, ())
        self.assert_denied(result=file_review.review)
        self.assertEqual(self.draft().facts.outcome, 40)

    def test_next_period_must_leave_room_for_the_plan_deadline(self):
        last_day = date.max - timedelta(days=1)
        proposed = self.draft(period=Period(last_day, last_day))
        plan = replace(evaluation().plan, period=proposed.period)
        self.assertEqual(plan.due_at.date(), date.max)
        with self.assertRaisesRegex(ValueError, "future observation period"):
            self.draft(period=Period(last_day, date.max))

    def test_next_period_cannot_reuse_prior_or_current_days(self):
        for day in (6, 7, 8):
            period = Period(at(day).date(), at(day + 2).date())
            with self.subTest(day=day), self.assertRaisesRegex(ValueError, "future observation period"):
                self.draft(period=period)
        self.assert_denied(period=Period(at(5).date(), at(6).date()), allowed=lambda *_: None)
