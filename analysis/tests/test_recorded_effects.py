from dataclasses import replace
from datetime import timedelta
import unittest
from uuid import UUID

from strait_analysis.effects import suggest_next
from strait_analysis.file_effects import issue_file_plan
from strait_analysis.observations import Evidence, Scope
from strait_analysis.recorded_effects import FileImplementation, review_recorded_file

from test_file_effects import BEFORE, AFTER, EXECUTION, at, access, parse


def uid(n):
    return str(UUID(int=n))


SCOPE = Scope(uid(1), "acquisition", uid(2), "JP")
PROPOSAL = Evidence(uid(3), 2)
IMPL = uid(4)
TRAIN = replace(BEFORE, scope=SCOPE)
TEST = replace(AFTER, scope=SCOPE)
DRAFT = {"artifact_id": PROPOSAL.source_id, "revision": PROPOSAL.revision}
ACTION = {
    **DRAFT, "action_id": uid(6), "disposition": "accepted", "implementation_id": IMPL,
    "performed_at": "2026-05-04T21:00:00+09:00", "recorded_at": "2026-05-07T09:00:00+09:00",
}
OTHER = {**ACTION, "implementation_id": uid(5), "action_id": uid(7)}
WORK = {
    "operation": "read_work",
    "scope": {"business_id": uid(1), "purpose": "acquisition", "work_id": uid(2)},
    "drafts": [DRAFT, {**DRAFT, "revision": 3}], "actions": [OTHER, ACTION], "outcomes": [],
}
EXEC = replace(EXECUTION, scope=SCOPE, proposal=PROPOSAL, evidence=Evidence(IMPL, 1))


class RecordedFileTests(unittest.TestCase):
    def setUp(self):
        training = parse(TRAIN, "Date,Clicks\n2026-05-01,10\n2026-05-02,20\n2026-05-03,30", 1, at(4))
        issued = issue_file_plan(
            TRAIN, [training], TEST, proposal=PROPOSAL, goal=20,
            now=at(4, 1), allowed=access(at(4, 1)),
        )
        self.fixed = FileImplementation(issued, IMPL, lambda _: WORK, lambda: at(7))
        data = "Date,Clicks\n2026-05-05,20\n2026-05-06,"
        self.initial = parse(TEST, data + "0", 1, at(7))
        self.correction = parse(TEST, data + "5", 2, at(8))

    def score(self, execution=EXEC, work=WORK, *, allowed=None, history=None, pin=None):
        if history is None:
            history = self.correction, self.initial, self.initial
        return review_recorded_file(
            self.fixed, execution, history, now=at(10), allowed=allowed or access(at(10)),
            read_work=lambda scope: work if scope == SCOPE else None, actual_evidence=pin,
        )

    def untouched(self):
        self.fail("opened observations without a usable action and both current permissions")
        yield

    def test_correction_and_historical_revisit_preserve_the_issued_prediction(self):
        for day, expected in ((7, 20), (8, 25), (7, 20)):
            record = self.score(replace(EXEC, as_of=at(day)))
            self.assertEqual(record.recorded_at, at(7))
            self.assertEqual(record.binding.implementation_id, IMPL)
            self.assertIs(record.result.review.plan, self.fixed.issued.plan)
            self.assertIsNotNone(record.result.review.accuracy.candidate)
            self.assertEqual(record.result.review.outcome, expected)
            self.assertNotIn("比較対象", "".join(suggest_next(record.result.review)))
            self.assertEqual(record.result.actuals.evidence.revision, day - 6)

    def test_same_instant_correction_can_be_rescored_by_exact_evidence(self):
        corrected = parse(TEST, "Date,Clicks\n2026-05-05,20\n2026-05-06,5", 2, at(7))
        history = [corrected, self.initial, corrected]
        pin = self.initial.evidence
        latest = self.score(history=history).result
        saved = self.score(history=history, pin=pin).result
        self.assertEqual((latest.review.outcome, saved.review.outcome), (25, 20))
        self.assertEqual(saved.actuals.evidence, pin)
        self.assertIs(saved.review.plan.prediction, latest.review.plan.prediction)
        self.assertEqual(saved.review.accuracy.candidate.mean_absolute_error, 10)
        self.assertEqual(latest.review.accuracy.candidate.mean_absolute_error, 7.5)
        with self.assertRaises(ValueError):
            self.score(pin=self.correction.evidence)
        with self.assertRaises(ValueError):
            self.score(pin=self.fixed.issued.training.evidence)
        with self.assertRaises(PermissionError):
            self.score(work=None, pin=pin, history=self.untouched())
        with self.assertRaises(PermissionError):
            self.score(allowed=lambda *_: None, pin=pin, history=self.untouched())

    def test_same_version_other_action_or_another_work_does_not_match(self):
        for work in (
            WORK | {"actions": [OTHER]}, WORK | {"actions": [ACTION, ACTION]},
            WORK | {"actions": [ACTION | {"revision": 3}]},
            WORK | {"actions": [ACTION | {"disposition": "deferred"}]},
            WORK | {"actions": [ACTION | {"performed_at": "2026-05-04T12:00:01Z"}]},
            WORK | {"drafts": []}, WORK | {"scope": WORK["scope"] | {"work_id": uid(9)}},
        ):
            with self.assertRaises(ValueError):
                self.score(work=work, history=self.untouched())
        for change in (dict(evidence=Evidence(uid(5), 1)), dict(proposal=Evidence(uid(3), 3)),
                       dict(as_of=at(11)), dict(status="failed")):
            with self.assertRaises(ValueError):
                self.score(replace(EXEC, **change), history=self.untouched())

    def test_only_use_implementation_after_successful_read_even_if_already_recorded(self):
        events = []

        def current(scope):
            self.assertEqual(scope, SCOPE)
            events.append("read")
            return WORK

        def clock():
            events.append("clock")
            return at(7) + timedelta(microseconds=2)

        issued = self.fixed.issued
        self.fixed = FileImplementation(issued, IMPL, current, clock)
        self.assertEqual(events, ["read", "clock"])
        self.assertEqual(self.fixed.recorded_at, at(7))
        for us in (0, 1):
            with self.assertRaises(ValueError):
                self.score(replace(EXEC, as_of=at(7) + timedelta(microseconds=us)), history=self.untouched())
        eligible = replace(EXEC, as_of=self.fixed.read_at)
        self.assertEqual(self.score(eligible).result.review.outcome, 20)
        with self.assertRaises(PermissionError):
            self.score(eligible, work=None, history=self.untouched())
        with self.assertRaises(PermissionError):
            FileImplementation(issued, IMPL, lambda _: None, lambda: self.fail("clock after denial"))
        with self.assertRaises(ValueError):
            FileImplementation(issued, IMPL, current, lambda: at(6))

    def test_late_recording_and_current_permissions_are_independent(self):
        later = WORK | {"actions": [OTHER, ACTION | {"recorded_at": "2026-05-08T00:00:00Z"}]}
        with self.assertRaises(ValueError):
            self.score(work=later, history=self.untouched())
        with self.assertRaises(ValueError):
            self.score(replace(EXEC, as_of=at(8)), work=later, history=self.untouched())
        delayed = FileImplementation(self.fixed.issued, IMPL, lambda _: later, lambda: at(8))
        ready = review_recorded_file(
            delayed, replace(EXEC, as_of=at(8)), [self.initial, self.correction],
            now=at(10), read_work=lambda _: later, allowed=access(at(10)),
        )
        self.assertEqual(ready.result.review.outcome, 25)
        with self.assertRaises(PermissionError):
            self.score(work=None, history=self.untouched())
        for revoked in (TRAIN, TEST):
            def allowed(report, op):
                return None if report == revoked else access(at(10))(report, op)

            with self.assertRaises(PermissionError):
                self.score(allowed=allowed, history=self.untouched())
