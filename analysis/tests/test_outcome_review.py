"""架空の read_work のうち、期間照合で読む項目を使う。"""

from dataclasses import FrozenInstanceError, replace
import unittest
from uuid import UUID

from strait_analysis.outcome_review import Target, compare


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


class ReviewTests(unittest.TestCase):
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
