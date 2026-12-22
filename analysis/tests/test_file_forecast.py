from dataclasses import replace
from datetime import UTC, datetime
import unittest

from strait_analysis import Period, Scope, Snapshot, evaluate, forecast
from strait_analysis.file_forecast import EvaluationPermission, read_file_actuals, read_file_training
from strait_analysis.file_metrics import FilePermission, FileReport, parse_file_report


def at(day):
    return datetime(2026, 5, day, tzinfo=UTC)


BEFORE = FileReport(
    Scope("sample", "acquisition", "sample-work", "JP"), "property", "search_console",
    Period(at(1).date(), at(3).date()), "training",
)
AFTER = replace(BEFORE, period=Period(at(4).date(), at(5).date()), source_id="result")


def access(now):
    def allowed(report, operation):
        return EvaluationPermission(report, operation, now, at(20), "all-search-utc")
    return allowed


def parse(report, csv, received, revision=1):
    return parse_file_report(
        report, csv, revision=revision, acquired_at=received, available_at=received, finality="final",
        allowed=access(received),
    )


TRAINING = parse(BEFORE, "Date,Clicks\n2026-05-01,10\n2026-05-02,20\n2026-05-03,30", at(4))


class FileForecastTests(unittest.TestCase):
    def test_forecast_across_files_keeps_both_origins_and_rescores_only_the_result(self):
        later = parse(BEFORE, "Date,Clicks\n2026-05-03,300", at(5), 2)
        issued = read_file_training(BEFORE, (later, TRAINING), AFTER, now=at(4), allowed=access(at(4)))
        prediction = forecast(issued.history, issued.expected.period)
        self.assertEqual(prediction.candidate.daily_value, 20)
        self.assertEqual(issued.training.evidence, TRAINING.evidence)
        self.assertEqual(issued.history.measured[-1].evidence, TRAINING.evidence)
        first = parse(AFTER, "Date,Clicks\n2026-05-04,18\n2026-05-05,22", at(6))
        corrected = parse(AFTER, "Date,Clicks\n2026-05-04,0\n2026-05-05,", at(7), 2)
        for version, selected, days, baseline, candidate in (
            (None, corrected, 1, 30, 20), (first.evidence, first, 2, 10, 2),
        ):
            actuals, origin = read_file_actuals(
                issued, (corrected, first), as_of=at(7), now=at(8), allowed=access(at(8)), evidence=version,
            )
            result = evaluate(prediction, actuals)
            self.assertEqual(result.baseline.mean_absolute_error, baseline)
            self.assertEqual(result.candidate.mean_absolute_error, candidate)
            self.assertEqual(result.candidate.scored_days, days)
            self.assertIs(result.forecast, prediction)
            self.assertEqual(origin.evidence, selected.evidence)
            self.assertEqual(actuals.observations[0].evidence, selected.evidence)
            self.assertEqual(origin.report, AFTER)
            self.assertNotEqual(actuals.series, first.totals[0].series)
        with self.assertRaises(ValueError):
            evaluate(prediction, Snapshot(AFTER.scope, first.totals[0].series, AFTER.period, at(6), first.totals))

    def test_forecast_cannot_be_scored_with_another_issued_report_even_without_totals(self):
        alternate = replace(AFTER, source_id="other-result")
        issued = read_file_training(BEFORE, (TRAINING,), AFTER, now=at(4), allowed=access(at(4)))
        other = read_file_training(BEFORE, (TRAINING,), alternate, now=at(4), allowed=access(at(4)))
        prediction = forecast(issued.history, AFTER.period)
        with self.assertRaises(ValueError):
            replace(issued, expected=alternate)
        for history in (
            (),
            (parse(alternate, "Date,Clicks\n2026-05-04,9", at(6)),),
            (parse(alternate, "day,kind,detail,search_clicks\n2026-05-04,detail,item,9", at(6)),),
        ):
            actuals, _ = read_file_actuals(other, history, as_of=at(6), now=at(6), allowed=access(at(6)))
            with self.assertRaisesRegex(ValueError, "same forecast"):
                evaluate(prediction, actuals)
            matching = evaluate(forecast(other.history, alternate.period), actuals)
            if actuals.measured:
                self.assertEqual(matching.candidate.mean_absolute_error, 11)
            else:
                self.assertEqual(matching.reason, "actuals_unavailable")

    def test_scoring_cutoff_must_follow_issue_and_stop_at_the_current_check(self):
        issued = read_file_training(BEFORE, (TRAINING,), AFTER, now=at(4), allowed=access(at(4)))
        for cutoff in (at(3), at(4), at(9)):
            with self.subTest(cutoff=cutoff), self.assertRaises(ValueError):
                read_file_actuals(issued, (), as_of=cutoff, now=at(8), allowed=access(at(8)))
        with self.assertRaises(ValueError):
            read_file_training(BEFORE, (TRAINING,), AFTER, now=at(5), allowed=access(at(5)))
        actuals, origin = read_file_actuals(issued, (), as_of=at(8), now=at(8), allowed=access(at(8)))
        self.assertIsNone(origin)
        self.assertEqual(evaluate(forecast(issued.history, AFTER.period), actuals).reason, "actuals_unavailable")

    def test_restoring_training_applies_the_same_daily_counts_and_file_finality(self):
        issued = read_file_training(BEFORE, (TRAINING,), AFTER, now=at(4), allowed=access(at(4)))
        rows = issued.history.observations

        def restored(**changes):
            updated = replace(issued.history, history=(replace(rows[0], **changes), *rows[1:]))
            return replace(issued, history=updated)

        for changes in (
            {"value": -1}, {"value": 1.25}, {"value": 2**63}, {"finality": "provisional"},
            {"state": "estimated", "finality": None}, {"state": "failed", "value": None, "finality": None},
            {"state": "not_acquired", "value": None, "finality": None},
            {"evidence": replace(rows[0].evidence, revision=2)},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                restored(**changes)
        for count in (0, 2**63 - 1):
            self.assertEqual(restored(value=count).history.measured[0].value, count)
        missing = restored(state="missing", value=None, finality=None)
        self.assertEqual(len(missing.history.measured), 2)

    def test_different_reports_or_an_unverified_filter_cannot_be_paired(self):
        for report in (
            replace(AFTER, scope=replace(AFTER.scope, business_id="other")),
            replace(AFTER, medium="ga4"), replace(AFTER, target_id="other"),
            replace(AFTER, source_id=BEFORE.source_id), replace(AFTER, period=BEFORE.period),
        ):
            with self.subTest(report=report), self.assertRaises(ValueError):
                read_file_training(BEFORE, (TRAINING,), report, now=at(4), allowed=access(at(4)))
        with self.assertRaises(PermissionError):
            read_file_training(
                BEFORE, (TRAINING,), AFTER, now=at(4),
                allowed=lambda *args: FilePermission(*args, at(4), at(20)),
            )

    def test_both_grants_are_current_and_match_the_filter_at_issue_before_opening_actuals(self):
        issued = read_file_training(BEFORE, (TRAINING,), AFTER, now=at(4), allowed=access(at(4)))

        def unopened():
            self.fail("許可のない実績を参照した")
            yield

        for denied in ((BEFORE,), (AFTER,), (BEFORE, AFTER)):
            for changes in (None, {"coverage_id": "page-only"}, {"checked_at": at(6)}, {"retain_until": at(8)}):
                def allowed(report, operation):
                    grant = access(at(8))(report, operation)
                    if report not in denied:
                        return grant
                    return None if changes is None else replace(grant, **changes)

                with self.subTest(denied=denied, changes=changes), self.assertRaises(PermissionError):
                    read_file_actuals(issued, unopened(), as_of=at(6), now=at(8), allowed=allowed)
