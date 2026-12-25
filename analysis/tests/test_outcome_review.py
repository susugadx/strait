"""架空の read_work のうち、期間照合で読む項目を使う。"""

from dataclasses import FrozenInstanceError, replace
import unittest
from uuid import UUID

from strait_analysis.outcome_review import (
    Target, TargetKey, compare, compare_history, compare_revisions, compare_saved_target_revisions,
    compare_saved_targets, issue_target, restore_target,
)


def uid(number):
    return str(UUID(int=number))


SCOPE = {"business_id": uid(1), "work_id": uid(2), "purpose": "client_operations"}
DRAFT = {"artifact_id": uid(3), "revision": 1}
PERIOD = {"start_at": "2025-02-01T10:00:00.123400+09:00",
          "end_at": "2025-02-03T10:00:00.000001+09:00", "time_zone": "+09:00"}
UTC_PERIOD = {"start_at": "2025-02-01T01:00:00.1234Z",
              "end_at": "2025-02-03T01:00:00.000001Z", "time_zone": "+00:00"}
PLAN = Target(**SCOPE, **DRAFT, implementation_id=uid(4), outcome_id=uid(5),
              metric="receptions", **PERIOD, goal=1)
KEY = TargetKey(**SCOPE, **DRAFT, implementation_id=uid(4), outcome_id=uid(5))
VISITS_KEY = replace(KEY, outcome_id=uid(6))
VISITS_PLAN = replace(PLAN, outcome_id=VISITS_KEY.outcome_id, metric="visits", goal=3,
                      start_at="2025-02-01T10:00:00.1234+09:00")
ACTION = {**DRAFT, "disposition": "accepted", "implementation_id": uid(4),
          "performed_at": "2025-02-01T01:00:00.1234Z"}


def work(*rows, **changes):
    return {
        "operation": "read_work", "scope": SCOPE, "drafts": [DRAFT, {**DRAFT, "revision": 2}],
        "actions": [{**DRAFT, "disposition": "deferred", "implementation_id": None}, ACTION],
        "outcomes": list(rows), **changes,
    }


def observation(revision=1, **changes):
    return {
        "outcome_id": uid(5), "implementation_id": uid(4), "revision": revision,
        "kind": "supported_business_result", "metric": "receptions", "unit": "count",
        "period": PERIOD, "observed_at": f"2025-02-03T01:00:00.{revision:06d}Z",
        "measurement_run_id": uid(10 + revision), "source_id": uid(20 + revision),
        "source_revision": 1, "observation_status": "observed", "value": 1, "finality": "final",
        **changes,
    }


class SavedTargetTests(unittest.TestCase):
    def test_restore_original_goal_before_and_after_correction(self):
        other = observation(outcome_id=uid(6), value=99)
        saved = issue_target(PLAN, work(other))
        self.assertIs(type(saved), bytes)
        self.assertEqual(saved, issue_target(PLAN, work()))
        waiting = restore_target(saved, KEY, work(other))
        self.assertEqual(waiting, PLAN)
        self.assertIsNot(waiting, PLAN)
        self.assertEqual(compare(waiting, work(other)).status, "waiting")

        first, corrected = observation(value=2), observation(2, value=0)
        original = compare(restore_target(saved, KEY, work(first)), work(first))
        current = work(first, other, corrected)
        target = restore_target(saved, KEY, current)
        pair = compare_revisions(target, current, revision=1)
        self.assertEqual(pair.selected.review, original)
        self.assertEqual((pair.selected.review.target.goal, pair.latest.review.target.goal), (1, 1))
        self.assertEqual((pair.selected.review.status, pair.latest.review.status), ("achieved", "below_goal"))
        self.assertEqual((pair.selected_goal_difference, pair.latest_goal_difference), (1, -1))
        with self.assertRaises(ValueError):
            issue_target(replace(PLAN, goal=0), current)

    def test_first_registration_closes_issuance_even_without_a_final_measurement(self):
        for row in (
            observation(), observation(value=0, finality="provisional"),
            *(observation(observation_status=state, value=None, finality=None)
              for state in ("missing", "failed", "not_collected")),
            observation(implementation_id=uid(8)),
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                issue_target(PLAN, work(row))

    def test_issue_and_restore_require_the_current_implemented_version(self):
        saved = issue_target(PLAN, work())
        for invalid in (
            None, {"status": "error", "code": "denied"}, work(operation="save_draft"),
            work(scope={**SCOPE, "business_id": uid(9)}), work(drafts=[]), work(actions=[]),
            work(actions=[{**ACTION, "revision": 2}]), work(actions=[{**ACTION, "disposition": "deferred"}]),
            work(actions=[{**ACTION, "performed_at": "2025-02-01T01:00:00.123401Z"}]),
            work(outcomes=None), work({}),
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    issue_target(PLAN, invalid)
                with self.assertRaises(ValueError):
                    restore_target(saved, KEY, invalid)
        for change in ({"implementation_id": uid(8)}, {"metric": "visits"}, {"period": UTC_PERIOD}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                restore_target(saved, KEY, work(observation(), observation(2, **change)))

    def test_valid_plan_for_another_selection_cannot_replace_the_expected_one(self):
        saved = issue_target(PLAN, work())
        for change in (
            {"business_id": uid(9)}, {"purpose": "acquisition"}, {"work_id": uid(9)},
            {"artifact_id": uid(9)}, {"revision": 2}, {"implementation_id": uid(9)}, {"outcome_id": uid(9)},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                restore_target(saved, replace(KEY, **change), work())
        second = replace(PLAN, revision=2, implementation_id=uid(8), outcome_id=uid(7))
        current = work(actions=[ACTION, {**ACTION, "implementation_id": uid(8), "revision": 2}])
        another = issue_target(second, current)
        with self.assertRaises(ValueError):
            restore_target(another, KEY, current)
        with self.assertRaises(ValueError):
            restore_target(saved, PLAN, current)
        key = replace(KEY, revision=2, implementation_id=uid(8), outcome_id=uid(7))
        self.assertEqual(restore_target(another, key, current), second)

    def test_rejects_invalid_or_ambiguous_saved_data(self):
        saved = issue_target(PLAN, work())
        for bad in (
            None, saved.decode(), b"\xff", b"[]", b"{}", saved[:-1], saved + b" ",
            saved.replace(b'"version":1', b'"version":2'),
            saved.replace(b'"goal":1', b'"goal":0,"goal":1'),
            saved.replace(b'"goal":1', b'"goal":true'),
            saved.replace(b'"goal":1', b'"goal":-1'),
            saved.replace(b'"goal":1,', b""),
            saved.replace(b'"goal":1', b'"goal":1,"unknown":0'),
            saved.replace(PERIOD["end_at"].encode(), PERIOD["start_at"].encode()),
            saved.replace(uid(5).encode(), uid(0).encode()),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                restore_target(bad, KEY, work())


class SavedTargetPairTests(unittest.TestCase):
    def test_reopens_both_purposes_and_keeps_each_latest_status_and_evidence(self):
        for purpose, kind in (("acquisition", "other"), ("client_operations", "supported_business_result")):
            with self.subTest(purpose=purpose):
                scope = {**SCOPE, "purpose": purpose}
                before = work(scope=scope)
                visits = replace(VISITS_PLAN, purpose=purpose)
                receptions = replace(PLAN, purpose=purpose)
                plans = {
                    "saved_visits": issue_target(visits, before), "expected_visits": replace(VISITS_KEY, purpose=purpose),
                    "saved_receptions": issue_target(receptions, before), "expected_receptions": replace(KEY, purpose=purpose),
                }
                waiting = compare_saved_targets(before, **plans)
                self.assertEqual((waiting.visits.latest.status, waiting.receptions.latest.status), ("waiting", "waiting"))
                provisional = observation(outcome_id=VISITS_KEY.outcome_id, metric="visits", kind=kind,
                                          value=3, finality="provisional")
                one = compare_saved_targets(work(provisional, scope=scope), **plans)
                self.assertEqual((one.visits.latest.status, one.visits.latest.value, one.visits.latest.finality),
                                 ("achieved", 3, "provisional"))
                self.assertEqual(one.receptions, waiting.receptions)

                missing = observation(kind=kind, observation_status="missing", finality=None, value=None,
                                      source_id=uid(31))
                zero = observation(2, outcome_id=VISITS_KEY.outcome_id, metric="visits", kind=kind, value=0)
                partial = compare_saved_targets(work(provisional, missing, zero, scope=scope), **plans)
                self.assertEqual((partial.visits.latest.status, partial.visits.latest.value, partial.visits.latest.finality),
                                 ("below_goal", 0, "final"))
                self.assertEqual((partial.receptions.latest.status, partial.receptions.latest.value), ("missing", None))
                self.assertEqual(partial.receptions.revisions[0].observation_status, "missing")

                confirmed = observation(2, kind=kind, value=1, source_id=uid(32), source_revision=2)
                distractor = observation(kind=kind, value=99, outcome_id=uid(8))
                latest = compare_saved_targets(work(provisional, missing, distractor, zero, confirmed, scope=scope), **plans)
                self.assertEqual(latest.visits, partial.visits)
                self.assertEqual(latest.visits.revisions[0].review, one.visits.latest)
                self.assertEqual(latest.receptions.revisions[0].review, partial.receptions.latest)
                self.assertEqual((latest.visits.latest.target, latest.receptions.latest.target), (visits, receptions))
                self.assertEqual((latest.receptions.latest.status, latest.receptions.latest.value,
                                  latest.receptions.latest.finality), ("achieved", 1, "final"))
                self.assertEqual((latest.visits.latest.source_id, latest.receptions.latest.source_id,
                                  latest.receptions.latest.source_revision), (zero["source_id"], uid(32), 2))

    def test_individually_valid_plans_must_have_distinct_metrics_and_share_implementation_and_period(self):
        initial = work(actions=[ACTION, {**ACTION, "implementation_id": uid(8)},
                                {**ACTION, "implementation_id": uid(9), "revision": 2}])
        saved_visits = issue_target(VISITS_PLAN, initial)
        for change, message in (
            ({"metric": "visits"}, "separate visits and receptions"),
            ({"outcome_id": VISITS_KEY.outcome_id}, "distinct observation IDs"),
            ({"work_id": uid(7)}, "same implementation"),
            ({"implementation_id": uid(8)}, "same implementation"),
            ({"implementation_id": uid(9), "revision": 2}, "same implementation"),
            ({"end_at": "2025-02-04T10:00:00+09:00"}, "same period and offset"),
            (UTC_PERIOD, "same period and offset"),
        ):
            with self.subTest(change=change):
                other = replace(PLAN, **change)
                other_key = replace(KEY, work_id=other.work_id, revision=other.revision,
                                    implementation_id=other.implementation_id, outcome_id=other.outcome_id)
                own_work = {**initial, "scope": {**SCOPE, "work_id": other.work_id}}
                saved_other = issue_target(other, own_work)
                self.assertEqual(restore_target(saved_other, other_key, own_work), other)
                with self.assertRaisesRegex(ValueError, message):
                    compare_saved_targets(initial, saved_visits=saved_visits, expected_visits=VISITS_KEY,
                                          saved_receptions=saved_other, expected_receptions=other_key)

    def test_invalid_target_selection_or_observation_on_either_side_rejects_the_pair(self):
        plans = {
            "saved_visits": issue_target(VISITS_PLAN, work()), "expected_visits": VISITS_KEY,
            "saved_receptions": issue_target(PLAN, work()), "expected_receptions": KEY,
        }
        visits = observation(outcome_id=VISITS_KEY.outcome_id, metric="visits", value=3)
        receptions = observation()
        valid = work(visits, receptions)
        for name, bad in (
            ("expected_receptions", replace(KEY, outcome_id=uid(7))),
            ("expected_visits", replace(VISITS_KEY, outcome_id=uid(7))),
            ("saved_receptions", b"{}"), ("saved_visits", b"{}"),
        ):
            with self.subTest(argument=name), self.assertRaises(ValueError):
                compare_saved_targets(valid, **{**plans, name: bad})
        for snapshot in (
            None, {"status": "error", "code": "denied"},
            work(visits, receptions, scope={**SCOPE, "work_id": uid(7)}),
            work(visits, {**receptions, "period": UTC_PERIOD}),
            work({**visits, "value": True}, receptions),
            work(visits, receptions, observation(2, implementation_id=uid(8))),
        ):
            with self.subTest(snapshot=snapshot), self.assertRaises(ValueError):
                compare_saved_targets(snapshot, **plans)
        result = compare_saved_targets(valid, **plans)
        self.assertEqual((result.visits.latest.value, result.receptions.latest.value), (3, 1))

    def test_compares_independently_selected_versions_from_both_saved_targets(self):
        plans = {
            "saved_visits": issue_target(VISITS_PLAN, work()), "expected_visits": VISITS_KEY,
            "saved_receptions": issue_target(PLAN, work()), "expected_receptions": KEY,
        }
        visits = [
            observation(1, value=3, source_id=uid(41), finality="provisional"),
            observation(2, value=4, source_id=uid(42), source_revision=2),
            observation(3, value=0, source_id=uid(43), source_revision=3),
        ]
        visits = [{**row, "outcome_id": VISITS_KEY.outcome_id, "metric": "visits"} for row in visits]
        receptions = [
            observation(1, value=2, source_id=uid(51), source_revision=4),
            observation(2, observation_status="not_collected", value=None, finality=None, source_id=uid(52)),
            observation(3, value=1, source_id=uid(53), source_revision=5),
        ]
        snapshot = work(*visits, *receptions)
        compared = compare_saved_target_revisions(snapshot, **plans, visits_revision=2, receptions_revision=1)
        for comparison, rows, target, differences in (
            (compared.visits, (visits[1], visits[2]), VISITS_PLAN, (1, -3, -4)),
            (compared.receptions, (receptions[0], receptions[2]), PLAN, (1, 0, -1)),
        ):
            with self.subTest(metric=target.metric):
                self.assertEqual(comparison, compare_revisions(target, snapshot, revision=rows[0]["revision"]))
                self.assertFalse(comparison.same_revision)
                for entry, row in zip((comparison.selected, comparison.latest), rows, strict=True):
                    fields = ("revision", "value", "source_id", "source_revision", "measurement_run_id", "observed_at")
                    self.assertEqual(tuple(getattr(entry.review, key) for key in fields),
                                     tuple(row[key] for key in fields))
                    self.assertEqual(entry.review.target, target)
                self.assertEqual((comparison.selected_goal_difference, comparison.latest_goal_difference,
                                  comparison.value_difference), differences)

        pending = compare_saved_target_revisions(snapshot, **plans, visits_revision=1, receptions_revision=2)
        self.assertEqual((pending.visits.selected.review.value, pending.visits.selected.review.finality),
                         (3, "provisional"))
        self.assertEqual((pending.receptions.selected.observation_status, pending.receptions.selected.review.value),
                         ("not_collected", None))
        for comparison, latest_difference in ((pending.visits, -3), (pending.receptions, 0)):
            self.assertEqual((comparison.selected_goal_difference, comparison.latest_goal_difference,
                              comparison.value_difference), (None, latest_difference, None))

        same = compare_saved_target_revisions(snapshot, **plans, visits_revision=3, receptions_revision=1)
        self.assertTrue(same.visits.same_revision)
        self.assertEqual(same.visits.selected, same.visits.latest)
        self.assertEqual((same.visits.selected_goal_difference, same.visits.latest_goal_difference,
                          same.visits.value_difference), (-3, -3, None))
        self.assertEqual(same.receptions, compared.receptions)

    def test_rejects_missing_selection_or_invalid_read_without_a_partial_comparison(self):
        plans = {
            "saved_visits": issue_target(VISITS_PLAN, work()), "expected_visits": VISITS_KEY,
            "saved_receptions": issue_target(PLAN, work()), "expected_receptions": KEY,
        }
        visits = observation(outcome_id=VISITS_KEY.outcome_id, metric="visits", value=3)
        receptions = observation()
        valid = work(visits, receptions)
        for snapshot, visits_revision, receptions_revision in (
            (valid, 2, 1), (valid, 1, 2), (work(receptions), 1, 1), (work(visits), 1, 1),
        ):
            with self.subTest(snapshot=snapshot, visits_revision=visits_revision, receptions_revision=receptions_revision):
                with self.assertRaisesRegex(ValueError, "observation revision not found"):
                    compare_saved_target_revisions(
                        snapshot, **plans, visits_revision=visits_revision, receptions_revision=receptions_revision,
                    )
        for snapshot in (
            {"status": "error", "code": "denied"},
            work(visits, receptions, scope={**SCOPE, "work_id": uid(7)}),
            work(visits, receptions, observation(2, implementation_id=uid(8))),
        ):
            with self.subTest(snapshot=snapshot), self.assertRaises(ValueError):
                compare_saved_target_revisions(snapshot, **plans, visits_revision=1, receptions_revision=1)
        for visits_revision, receptions_revision in ((True, 1), (1, 0)):
            with self.subTest(visits_revision=visits_revision, receptions_revision=receptions_revision):
                with self.assertRaisesRegex(ValueError, "invalid revision"):
                    compare_saved_target_revisions(
                        valid, **plans, visits_revision=visits_revision, receptions_revision=receptions_revision,
                    )
        both = compare_saved_target_revisions(valid, **plans, visits_revision=1, receptions_revision=1)
        self.assertTrue(both.visits.same_revision and both.receptions.same_revision)


class ReviewTests(unittest.TestCase):
    def test_compare_selected_middle_revision_with_latest_in_one_history(self):
        first = observation(value=5)
        selected = observation(2, value=2, source_revision=3)
        missing = observation(3, observation_status="missing", value=None, finality=None)
        corrected = observation(4, value=0, source_revision=8)
        unrelated = observation(outcome_id=uid(6), implementation_id=uid(8), value=100)
        snapshot = work(first, selected, missing, corrected, unrelated)
        history = compare_history(PLAN, snapshot)

        pair = compare_revisions(PLAN, snapshot, revision=2)
        self.assertEqual((pair.selected, pair.latest), (history.revisions[1], history.revisions[3]))
        self.assertEqual((pair.selected.review.status, pair.latest.review.status), ("achieved", "below_goal"))
        self.assertEqual((pair.selected.review.source_revision, pair.latest.review.source_revision), (3, 8))
        self.assertEqual((pair.selected_goal_difference, pair.latest_goal_difference, pair.value_difference),
                         (1, -1, -2))
        self.assertFalse(pair.same_revision)

        before = compare_revisions(PLAN, work(first, selected, missing), revision=2)
        self.assertEqual(before.latest.observation_status, "missing")
        self.assertEqual((before.selected_goal_difference, before.latest_goal_difference, before.value_difference),
                         (1, None, None))
        gap = compare_revisions(PLAN, snapshot, revision=3)
        self.assertEqual(gap.selected.observation_status, "missing")
        self.assertEqual((gap.selected_goal_difference, gap.latest_goal_difference, gap.value_difference),
                         (None, -1, None))

    def test_compare_provisional_or_unavailable_counts_without_imputing_a_difference(self):
        final = observation(value=0)
        for state, value, finality in (
            ("observed", 0, "provisional"), ("not_collected", None, None), ("failed", None, None),
        ):
            with self.subTest(state=state):
                unconfirmed = observation(2, observation_status=state, value=value, finality=finality)
                pair = compare_revisions(PLAN, work(final, unconfirmed), revision=1)
                self.assertEqual(pair.latest.observation_status, state)
                self.assertEqual(pair.latest.review.value, value)
                self.assertEqual((pair.selected_goal_difference, pair.latest_goal_difference, pair.value_difference),
                                 (-1, None, None))

    def test_same_value_with_updated_source_is_distinct_from_selecting_latest(self):
        first = observation(value=0)
        updated = observation(2, value=0, source_id=first["source_id"], source_revision=2)
        plan = replace(PLAN, goal=0)
        different = compare_revisions(plan, work(first, updated), revision=1)
        same = compare_revisions(plan, work(first, updated), revision=2)
        self.assertFalse(different.same_revision)
        self.assertEqual((different.selected.review.source_revision, different.latest.review.source_revision), (1, 2))
        self.assertEqual((different.selected_goal_difference, different.latest_goal_difference, different.value_difference),
                         (0, 0, 0))
        self.assertTrue(same.same_revision)
        self.assertEqual(same.selected, same.latest)
        self.assertEqual((same.selected_goal_difference, same.latest_goal_difference, same.value_difference),
                         (0, 0, None))

    def test_compare_rejects_unavailable_revision_or_invalid_current_read(self):
        first, second = observation(), observation(2)
        snapshot = work(first, second)
        for version in (None, True, 0, -1, 1.0, 3):
            with self.subTest(version=version), self.assertRaises(ValueError):
                compare_revisions(PLAN, snapshot, revision=version)
        for rejected in (
            None, {"status": "error", "code": "denied"}, work(),
            work(first, second, scope={**SCOPE, "work_id": uid(51)}),
            work(first, second, observation(3, implementation_id=uid(7))),
            work(first, second, observation(4)),
        ):
            with self.subTest(rejected=rejected), self.assertRaises(ValueError):
                compare_revisions(PLAN, rejected, revision=1)
        self.assertEqual(compare_revisions(PLAN, snapshot, revision=1).latest.review.revision, 2)

    def test_history_keeps_each_reason_and_decision_in_receipt_order(self):
        rows = (
            observation(observation_status="not_collected", value=None, finality=None),
            observation(2, observation_status="failed", value=None, finality=None),
            observation(3, observation_status="missing", value=None, finality=None),
            observation(4, value=0, finality="provisional"),
            observation(5, value=2),
            observation(6, value=0, observed_at="2025-02-03T02:00:00.000001+01:00"),
        )
        same_implementation = observation(outcome_id=uid(6), value=99)
        other_implementation = observation(outcome_id=uid(7), implementation_id=uid(8), value=98)
        snapshot = work(
            *rows[:3], same_implementation, *rows[3:5], other_implementation, rows[5],
            actions=[ACTION, {**ACTION, "revision": 2, "implementation_id": uid(8)}],
        )
        history = compare_history(PLAN, snapshot)
        self.assertEqual(
            [(entry.review.revision, entry.observation_status, entry.previous_status,
              entry.review.status, entry.review.value, entry.review.finality) for entry in history.revisions],
            [(1, "not_collected", "waiting", "missing", None, None),
             (2, "failed", "missing", "missing", None, None),
             (3, "missing", "missing", "missing", None, None),
             (4, "observed", "missing", "below_goal", 0, "provisional"),
             (5, "observed", "below_goal", "achieved", 2, "final"),
             (6, "observed", "achieved", "below_goal", 0, "final")],
        )
        for row, entry in zip(rows, history.revisions, strict=True):
            review = entry.review
            with self.subTest(revision=review.revision):
                self.assertEqual(review, compare(PLAN, snapshot, revision=row["revision"]))
                self.assertEqual(
                    (review.source_id, review.source_revision, review.measurement_run_id, review.observed_at),
                    (row["source_id"], row["source_revision"], row["measurement_run_id"], row["observed_at"]),
                )
        self.assertIs(history.latest, history.revisions[-1].review)
        self.assertEqual(history.latest, compare(PLAN, snapshot))

        # 別版の実施は、その版に結び付けた目標でだけ判定する。
        plan = replace(PLAN, revision=2, implementation_id=uid(8), outcome_id=uid(7))
        other_history = compare_history(plan, snapshot)
        self.assertEqual(len(other_history.revisions), 1)
        self.assertEqual((other_history.latest.target, other_history.latest.value), (plan, 98))

    def test_history_rejects_a_failed_reread_or_mismatched_correction(self):
        first, corrected = observation(), observation(2, value=0)
        valid = work(first, corrected)
        self.assertEqual(compare_history(PLAN, valid).latest.status, "below_goal")
        for denied in (
            None, {"status": "error", "code": "denied"},
            work(first, corrected, scope={**SCOPE, "work_id": uid(7)}),
            work(first, observation(2, implementation_id=uid(8))),
            work(first, observation(3)), work(corrected, first),
            work(first, observation(2, observed_at="2025-02-03T01:00:00Z")),
        ):
            with self.subTest(denied=denied), self.assertRaises(ValueError):
                compare_history(PLAN, denied)
        self.assertEqual(compare_history(PLAN, valid).revisions[0].review.value, 1)

    def test_corrected_count_and_pinned_evidence_survive_revisit(self):
        missed = observation(observation_status="not_collected", value=None, finality=None)
        zero = observation(2, value=0, finality="provisional")
        corrected = observation(3, value=2)
        sibling = observation(outcome_id=uid(6), source_id=uid(31), measurement_run_id=uid(32), value=99)
        history = work(missed, zero, sibling, corrected)
        for row, status, value, finality in (
            (missed, "missing", None, None), (zero, "below_goal", 0, "provisional"),
            (corrected, "achieved", 2, "final"),
        ):
            with self.subTest(status=status):
                version = row["revision"]
                saved = compare(PLAN, history, revision=version)
                self.assertEqual(saved, compare(PLAN, work(*(missed, zero, corrected)[:version])))
                self.assertIs(saved.target, PLAN)
                self.assertEqual((saved.revision, saved.status, saved.value, saved.finality),
                                 (version, status, value, finality))
                self.assertEqual((saved.source_id, saved.source_revision, saved.measurement_run_id, saved.observed_at),
                                 (row["source_id"], 1, row["measurement_run_id"], row["observed_at"]))
        latest = compare(PLAN, history)
        self.assertEqual(latest, compare(PLAN, history, revision=3))
        history["outcomes"][-1]["value"] = 4
        self.assertEqual(latest.value, 2)
        with self.assertRaises(FrozenInstanceError):
            latest.value = 3
        with self.assertRaises(FrozenInstanceError):
            latest.target.goal = 2

    def test_waiting_only_when_no_revision_requested_and_no_matching_observation(self):
        for snapshot in (work(), work(observation(outcome_id=uid(6)))):
            waiting = compare(PLAN, snapshot)
            self.assertEqual(waiting.status, "waiting")
            history = compare_history(PLAN, snapshot)
            self.assertEqual((history.latest, history.revisions), (waiting, ()))
            for field in ("revision", "value", "finality", "source_id", "source_revision",
                          "measurement_run_id", "observed_at"):
                self.assertIsNone(getattr(waiting, field))
            with self.assertRaises(ValueError):
                compare(PLAN, snapshot, revision=1)

    def test_latest_missing_does_not_reuse_a_previous_measurement_or_count_as_zero(self):
        plan = replace(PLAN, goal=0)
        self.assertEqual(compare(plan, work(observation(value=0))).status, "achieved")
        for state in ("failed", "missing", "not_collected"):
            row = observation(2, observation_status=state, value=None, finality=None)
            result = compare(plan, work(observation(), row))
            self.assertEqual((result.status, result.revision, result.value), ("missing", 2, None))

    def test_acquisition_uses_visits_and_keeps_provisional_at_exact_goal(self):
        plan = replace(PLAN, purpose="acquisition", metric="visits")
        row = observation(metric="visits", kind="other", finality="provisional")
        result = compare(plan, work(row, scope={**SCOPE, "purpose": "acquisition"}))
        self.assertEqual((result.status, result.value, result.finality), ("achieved", 1, "provisional"))
        history = compare_history(plan, work(row, scope={**SCOPE, "purpose": "acquisition"}))
        self.assertEqual(history.latest, result)
        self.assertEqual(len(history.revisions), 1)

    def test_instants_include_fraction_and_original_offset(self):
        shortened = {**PERIOD, "start_at": "2025-02-01T10:00:00.1234+09:00"}
        self.assertEqual(compare(PLAN, work(observation(period=shortened))).value, 1)
        utc_plan = replace(PLAN, **UTC_PERIOD)
        explicit_utc = {**UTC_PERIOD, "start_at": "2025-02-01T01:00:00.123400+00:00"}
        self.assertEqual(compare(utc_plan, work(observation(period=explicit_utc))).value, 1)
        for period in (UTC_PERIOD, {**PERIOD, "start_at": "2025-02-01T10:00:00.123401+09:00"},
                       {**PERIOD, "end_at": "2025-02-03T10:00:00+09:00"}, {**PERIOD, "time_zone": "+00:00"}):
            with self.subTest(period=period), self.assertRaises(ValueError):
                compare(PLAN, work(observation(period=period)))

    def test_registration_and_readback_timestamp_spellings(self):
        for separator, suffix in (("t", "z"), ("T", "z"), ("t", "Z"), (" ", "Z"), ("t", "+00:00")):
            with self.subTest(separator=separator, suffix=suffix):
                typed = {**UTC_PERIOD, "start_at": f"2025-02-01{separator}01:00:00.1234{suffix}"}
                target = replace(PLAN, **typed)
                self.assertEqual(compare(target, work(observation(period=UTC_PERIOD))).value, 1)
                self.assertEqual(compare(replace(PLAN, **UTC_PERIOD), work(observation(period=typed))).value, 1)
        for start in ("2025-02-01X01:00:00Z", "2025-02-01t01:00:00-00:00",
                      "2025-02-01t01:00:00.1234567z", "2025-02-01t01:00:00+01:00"):
            with self.subTest(start=start), self.assertRaises(ValueError):
                replace(PLAN, **{**UTC_PERIOD, "start_at": start})

    def test_invalid_target(self):
        for change in ({"purpose": "sales"}, {"metric": "clicks"}, {"outcome_id": uid(0)},
                       {"work_id": ""}, {"revision": True}, {"revision": 0},
                       {"goal": False}, {"goal": -1}, {"goal": 1.0},
                       {"start_at": PERIOD["end_at"]}, {"time_zone": None},
                       {"start_at": "2025-02-01T10:00:00.1234001+09:00"},
                       {"start_at": "0001-01-01T00:00:00+09:00"},
                       {"start_at": "2025-02-01T10:00:00"},
                       {"start_at": "2025-02-01T10:00:00-00:00", "time_zone": "-00:00"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace(PLAN, **change)

    def test_work_and_implemented_revision_must_match_even_while_waiting(self):
        for change in ({"business_id": uid(51)}, {"work_id": uid(52)}, {"purpose": "acquisition"},
                       {"implementation_id": uid(53)}, {"artifact_id": uid(54)}, {"revision": 2}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                compare(replace(PLAN, **change), work())
        for snapshot in (
            {"status": "error", "code": "denied"}, work(operation="save_draft"), work(outcomes={}),
            work(drafts=[]), work(drafts=[DRAFT, DRAFT]), work(drafts=[{**DRAFT, "revision": True}]),
            work(actions=[]), work(actions=[ACTION, ACTION]), work(actions=[{**ACTION, "revision": 2}]),
            work(actions=[{**ACTION, "disposition": "rejected"}]),
            work(actions=[{**ACTION, "performed_at": "2025-02-01T01:00:00.123401Z"}]),
        ):
            with self.subTest(snapshot=snapshot), self.assertRaises(ValueError):
                compare(PLAN, snapshot)

    def test_revision_order_and_full_series_are_checked_before_selection(self):
        first, second = observation(), observation(2)
        for rows in ((first, first), (second,), (second, first), (first, observation(3)),
                     (first, observation(2, implementation_id=uid(8))), (first, observation(2, metric="visits")),
                     (first, observation(2, period=UTC_PERIOD)), (first, observation(2, value=True))):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                compare(PLAN, work(*rows), revision=1)
        for version in (False, True, 0, -1, 1.0, 3):
            with self.subTest(version=version), self.assertRaises(ValueError):
                compare(PLAN, work(first, second), revision=version)

    def test_invalid_measurements_and_evidence_are_not_filled_in(self):
        self.assertEqual(compare(PLAN, work(observation(value=2_147_483_647))).value, 2_147_483_647)
        for change in (
            {"unit": "hours"}, {"kind": "other"}, {"revision": True}, {"outcome_id": None},
            {"source_revision": 0}, {"measurement_run_id": ""}, {"source_id": uid(0)},
            {"observed_at": "2025-02-03T01:00:00Z"}, {"value": 2_147_483_648}, {"value": -1},
            {"value": 0.0}, {"value": None}, {"finality": None}, {"observation_status": "unknown"},
            {"observation_status": "missing", "value": 0, "finality": None},
            {"observation_status": "failed", "value": None},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                compare(PLAN, work(observation(**change)))
        for key in ("outcome_id", "period", "source_id", "value", "finality"):
            row = observation()
            del row[key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                compare(PLAN, work(row))
