from dataclasses import FrozenInstanceError, replace
from datetime import UTC, date, datetime, timedelta
import unittest
from unittest.mock import patch

from strait_analysis.file_days import read_file_days
from strait_analysis.file_metrics import FilePermission, FileReport, parse_file_report
from strait_analysis.observations import Evidence, Period, Scope


FIRST = date(2026, 5, 1)
SECOND = date(2026, 5, 2)
THIRD = date(2026, 5, 3)
ACQUIRED = datetime(2026, 5, 4, tzinfo=UTC)
LOADED = ACQUIRED + timedelta(hours=1)
LATER = LOADED + timedelta(days=1)
REPORT = FileReport(Scope("business", "acquisition", "work", "JP"), "site", "search_console",
                    Period(FIRST, THIRD), "source")
OLD = '''day,kind,detail,search_clicks
2026-05-01,total,,9
2026-05-01,detail,"架空, query",4
2026-05-01,detail,別の検索語,
2026-05-02,total,,0
2026-05-03,total,,
'''
NEW = '''day,kind,detail,search_clicks
2026-05-01,total,,6
2026-05-01,detail,新しい語,6
2026-05-02,total,,
'''


def allowed(report, operation):
    return FilePermission(report, operation, LATER, LATER + timedelta(days=1))


def parse(text, revision=1, available_at=LOADED, report=REPORT):
    return parse_file_report(report, text, revision=revision, acquired_at=ACQUIRED,
                             available_at=available_at, finality="final", allowed=allowed)


class FileDaysTests(unittest.TestCase):
    def test_csv_correction_replay_pinning_and_missing_days(self):
        old = parse(OLD)
        new = parse(NEW, 2, LATER)
        history = (new, old, parse(OLD))
        self.assertIsNone(read_file_days(REPORT, history, as_of=ACQUIRED, allowed=allowed))
        first = read_file_days(REPORT, history, as_of=LOADED, allowed=allowed)
        self.assertEqual((first.origin.report, first.origin.evidence, first.origin.acquired_at,
                          first.origin.available_at), (REPORT, old.evidence, ACQUIRED, LOADED))
        self.assertEqual([row.day for row in first.days], [FIRST, SECOND, THIRD])
        self.assertEqual((first.days[0].total.value, first.days[1].total.value), (9, 0))
        self.assertEqual((first.days[2].total.state, first.days[2].total.value), ("missing", None))
        self.assertEqual([(r.series.term, r.value) for r in first.days[0].details],
                         [("query:別の検索語", None), ("query:架空, query", 4)])
        self.assertEqual(first.days[0].site_impressions, None)
        latest = read_file_days(REPORT, history, as_of=LATER, allowed=allowed)
        self.assertEqual([row.day for row in latest.days], [FIRST, SECOND])
        self.assertEqual((latest.days[0].total.value, latest.days[1].total.state), (6, "missing"))
        self.assertEqual([r.series.term for r in latest.days[0].details], ["query:新しい語"])
        self.assertEqual(read_file_days(REPORT, history, as_of=LATER, allowed=allowed,
                                        evidence=Evidence("source", 1)), first)
        with self.assertRaises(FrozenInstanceError):
            first.days[0].total = None

    def test_permissions_and_single_selection(self):
        old = parse(OLD)
        calls = []
        def tracked(report, operation):
            calls.append((report, operation))
            return allowed(report, operation)
        with patch("strait_analysis.file_days.read_file_report", wraps=__import__(
                "strait_analysis.file_metrics", fromlist=["read_file_report"]).read_file_report) as select:
            read_file_days(REPORT, (old,), as_of=LOADED, allowed=tracked)
            self.assertEqual(select.call_count, 1)
        self.assertEqual(calls, [(REPORT, "read")])
        def untouched():
            self.fail("history read after permission denied")
            yield old
        for permission in (lambda *_: None,
                           lambda report, operation: FilePermission(report, operation, LATER, LATER)):
            with self.subTest(permission=permission), self.assertRaises(PermissionError):
                read_file_days(REPORT, untouched(), as_of=LOADED, allowed=permission)
        other = replace(REPORT, target_id="other")
        with self.assertRaises(PermissionError):
            read_file_days(other, (old,), as_of=LOADED,
                           allowed=lambda *_: allowed(REPORT, "read"))

    def test_impressions_and_details_only_and_ga4(self):
        paired = parse("Date,Clicks,Impressions\n2026-05-02,0,\n2026-05-01,5,40\n")
        rows = read_file_days(REPORT, (paired,), as_of=LOADED, allowed=allowed).days
        self.assertEqual([(r.total.value, r.site_impressions.value) for r in rows], [(5, 40), (0, None)])
        self.assertEqual(rows[1].site_impressions.state, "missing")
        ga4 = replace(REPORT, medium="ga4", source_id="ga4")
        detail = parse('day,kind,detail,page_views\n2026-05-02,detail,"/a,b",0\n', report=ga4)
        rows = read_file_days(ga4, (detail,), as_of=LOADED, allowed=allowed).days
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].day, rows[0].total, rows[0].details[0].series.term,
                          rows[0].details[0].value, rows[0].site_impressions),
                         (SECOND, None, "page:/a,b", 0, None))

    def test_large_period_only_returns_observed_rows_and_stable_detail_order(self):
        wide = replace(REPORT, period=Period(date(1, 1, 1), THIRD))
        revision = parse('day,kind,detail,search_clicks\n2026-05-01,detail,z,1\n'
                         '2026-05-01,detail,a,2\n', report=wide)
        revision = replace(revision, details=tuple(reversed(revision.details)))
        result = read_file_days(wide, (revision,), as_of=LOADED, allowed=allowed)
        self.assertEqual(len(result.days), 1)
        self.assertEqual([r.series.term for r in result.days[0].details], ["query:a", "query:z"])


if __name__ == "__main__":
    unittest.main()
