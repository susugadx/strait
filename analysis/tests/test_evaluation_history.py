from dataclasses import replace
from fractions import Fraction
import json
from unittest import TestCase
from unittest.mock import patch

from strait_analysis.evaluation_history import (
    HistoryKey, HistoryRecord, encode_evaluation, encode_plan, read_evaluation, read_plan,
)
from strait_analysis.next_study import EvaluationInputs, draft_next_study
from strait_analysis.observations import Evidence

from test_file_effects import issue as file_issue
from test_next_study import KNOWLEDGE, NEXT_PERIOD, NOW, PROPOSAL, SCOPE, at, evaluation, permit


ISSUE = HistoryKey(SCOPE, PROPOSAL, Evidence("発行", 1))
FIRST = replace(ISSUE, evaluation=Evidence("評価", 1))
SECOND = replace(ISSUE, evaluation=Evidence("評価", 2))


class Archive:
    """保管するのは発行・評価ごとのバイト列だけ。照会時には許可を取り直す。"""

    def __init__(self, plan):
        self.contents = {ISSUE: encode_plan(ISSUE, plan)}
        self.revoked = set()

    def read(self, key, now):
        if key not in self.contents or key in self.revoked:
            return None
        use = "read_plan" if key == ISSUE else "read_evaluation"
        return HistoryRecord(key, use, now, at(20), self.contents[key])

    def save(self, key, inputs):
        content = encode_evaluation(
            key, inputs.execution, inputs.actuals, inputs.reference, now=NOW, read=self.read,
        )
        if self.contents.setdefault(key, content) != content:
            raise ValueError("version already stored")

    def reopen(self, key):
        return read_evaluation(key, now=at(9), read=self.read)


class HistoryTests(TestCase):
    def test_reopen_both_versions_at_the_same_cutoff_in_reverse_order(self):
        archive = Archive(evaluation().plan)
        self.assertEqual(set(archive.contents), {ISSUE})
        issued = read_plan(ISSUE, now=at(4, 12), read=archive.read)
        self.assertEqual((issued.reference_term, issued.goal), ("日曜の教室", 42))
        archive.save(FIRST, evaluation())
        archive.save(SECOND, evaluation(corrected=25))
        with self.assertRaisesRegex(ValueError, "already stored"):
            archive.save(FIRST, evaluation(corrected=25))
        corrected, original = archive.reopen(SECOND), archive.reopen(FIRST)
        self.assertEqual((original.actuals.as_of, corrected.actuals.as_of), (at(7), at(7)))
        self.assertEqual((original.status, original.outcome), ("below_goal", 40))
        self.assertEqual((corrected.status, corrected.outcome), ("achieved", 45))
        self.assertEqual((original.outcome_difference, corrected.outcome_difference), (-1, 4))
        for result, revision, error in ((original, 1, 0), (corrected, 2, 2.5)):
            self.assertEqual(result.actuals.measured[-1].evidence.revision, revision)
            self.assertEqual(result.plan.prediction.candidate.daily_value, 20)
            self.assertEqual(result.accuracy.candidate.mean_absolute_error, error)
            self.assertEqual(result.effort_differences, {"processing_yen": -30, "minutes": 2, "reworks": None})
            self.assertEqual(result.execution, evaluation().execution)
            self.assertEqual(result.reference, evaluation().reference)
        self.assertEqual(EvaluationInputs.from_review(original), EvaluationInputs.from_review(evaluation()))

    def test_fraction_provisional_training_and_timing_independent_replay(self):
        plan = evaluation().plan
        first, *rest = plan.history.observations
        history = replace(plan.history, history=(replace(first, value=11, finality="provisional"), *rest))
        archive = Archive(replace(plan, history=history))
        archive.save(FIRST, evaluation())
        with patch("strait_analysis.forecast.perf_counter_ns", return_value=123):
            replay = archive.reopen(FIRST)
            archive.save(FIRST, replay)
        self.assertEqual(replay.plan.history, history)
        self.assertEqual(replay.plan.prediction.candidate.daily_value, Fraction(61, 3))
        self.assertEqual(replay.plan.prediction.baseline.daily_value, 30)
        self.assertEqual(replay.accuracy.candidate.elapsed_ns, 0)
        self.assertEqual(replay.execution.candidate.minutes, 12)
        for content in archive.contents.values():
            self.assertNotIn(b"elapsed_ns", content)

    def test_held_forecast_and_missing_reference_are_distinct_from_no_planned_comparison(self):
        before = evaluation().plan
        history = replace(before.history, history=before.history.observations[1:], as_of=at(4))
        for term in (before.reference_term, None):
            archive = Archive(replace(before, history=history, reference_term=term))
            archive.save(FIRST, replace(evaluation((0,)), reference=None))
            replay = archive.reopen(FIRST)
            self.assertEqual(replay.plan.reference_term, term)
            self.assertIsNone(replay.reference)
            self.assertEqual(replay.status, "missing")
            self.assertEqual(replay.actuals.measured[0].value, 0)
            self.assertTrue(replay.plan.prediction.start_too_late)
            self.assertTrue(replay.plan.prediction.missing_recent_actuals)
            self.assertEqual(replay.accuracy.reason, "forecast_unavailable")

    def test_each_read_requires_current_access_to_both_originals(self):
        archive = Archive(evaluation().plan)
        archive.save(FIRST, evaluation())
        self.assertEqual(archive.reopen(FIRST).outcome, 40)
        for key in (FIRST, ISSUE):
            archive.revoked = {key}
            with self.assertRaises(PermissionError):
                archive.reopen(FIRST)
            for change in (
                {"checked_at": NOW}, {"valid_until": at(9)}, {"valid_until": None},
                {"use": "next_study"}, {"key": SECOND}, {"content": b"private"},
            ):
                def wrong(requested, now):
                    grant = archive.read(requested, now)
                    return replace(grant, **change) if requested == key else grant

                archive.revoked.clear()
                with self.subTest(key=key, change=change), self.assertRaises(PermissionError):
                    read_evaluation(FIRST, now=at(9), read=wrong)
        archive.revoked.add(ISSUE)
        with self.assertRaises(PermissionError):
            archive.save(SECOND, evaluation(corrected=25))
        with self.assertRaises(PermissionError):
            read_plan(ISSUE, now=NOW, read=archive.read)

    def test_another_scope_or_version_cannot_relabel_an_authorized_body(self):
        archive = Archive(evaluation().plan)
        archive.save(FIRST, evaluation())
        for key in (
            SECOND, replace(FIRST, issue=Evidence("発行", 2)), replace(FIRST, proposal=Evidence("案内", 1)),
            replace(FIRST, scope=replace(SCOPE, work_id="別件")),
            replace(FIRST, scope=replace(SCOPE, region="別地域")),
        ):
            def relabel(requested, now):
                original = FIRST if requested.evaluation else ISSUE
                return replace(archive.read(original, now), key=requested)

            with self.subTest(key=key), self.assertRaises(PermissionError):
                read_evaluation(key, now=NOW, read=relabel)
        with self.assertRaises(PermissionError):
            read_plan(ISSUE, now=at(4), read=archive.read)
        with self.assertRaises(PermissionError):
            read_evaluation(FIRST, now=at(6), read=archive.read)

    def test_inconsistent_inputs_and_results_or_missing_fields_are_not_replayed(self):
        archive = Archive(evaluation().plan)
        archive.save(FIRST, evaluation())
        for key, path, value in (
            (ISSUE, ("candidate", "daily_value"), [61, 3]),
            (ISSUE, ("baseline", "method"), "unknown"),
            (ISSUE, ("history", "rows", 0, "value"), 11),
            (ISSUE, ("reference_term",), None),
            (FIRST, ("execution", "candidate", "minutes"), None),
            (FIRST, ("actuals", "rows", 0, "value"), 21),
            (FIRST, ("reference", "rows", 0, "value"), 0),
            (FIRST, ("accuracy", "candidate_worse"), 0),
            (FIRST, ("outcome",), 45),
            (FIRST, ("format",), 2),
        ):
            original = archive.contents[key]
            data = target = json.loads(original)
            for name in path[:-1]:
                target = target[name]
            if value is None:
                del target[path[-1]]
            else:
                target[path[-1]] = value
            archive.contents[key] = json.dumps(
                data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode()
            with self.subTest(path=path), self.assertRaises(PermissionError):
                archive.reopen(FIRST)
            archive.contents[key] = original
        # 目標を1増やしても未達のまま。判定だけでは発行版の入れ替わりを検出できない。
        archive.contents[ISSUE] = encode_plan(ISSUE, replace(evaluation().plan, goal=43))
        with self.assertRaises(PermissionError):
            archive.reopen(FIRST)

    def test_lookup_failure_is_private_and_file_series_cannot_lose_its_origin(self):
        def broken(*_):
            raise RuntimeError("private source")

        with self.assertRaises(PermissionError) as caught:
            read_evaluation(FIRST, now=NOW, read=broken)
        self.assertNotIn("private", str(caught.exception))
        self.assertIsNone(caught.exception.__context__)
        plan = file_issue().plan
        key = HistoryKey(plan.history.scope, plan.proposal, ISSUE.issue)
        with self.assertRaisesRegex(ValueError, "standard daily"):
            encode_plan(key, plan)

    def test_reopened_review_still_needs_both_next_study_permissions(self):
        archive = Archive(evaluation().plan)
        archive.save(FIRST, evaluation())
        replay = archive.reopen(FIRST)

        def draft(allowed):
            return draft_next_study(SCOPE, replay, KNOWLEDGE, NEXT_PERIOD, now=at(9), allowed=allowed)

        self.assertEqual(draft(permit).facts.outcome, 40)
        for index in (0, 1):
            def missing(*args):
                grants = list(permit(*args))
                grants[index] = archive.read(FIRST, at(9))
                return grants

            with self.assertRaises(PermissionError):
                draft(missing)
