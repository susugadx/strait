from dataclasses import replace
from datetime import UTC, date, datetime
from fractions import Fraction
from io import BytesIO
import unittest

from strait_analysis.file_metrics import FilePermission, FileReport, parse_file_report, read_file_report
from strait_analysis.observations import Evidence, Period, Scope
from strait_analysis.search_files import (
    RetainedSearchFile, SearchFileAccess, compare_search_file, parse_search_file, reopen_search_file,
)
from strait_analysis.search_mix import compare_search_mix, reopen_search_mix


def at(day):
    return datetime(2026, 5, day, tzinfo=UTC)


BEFORE = Period(at(1).date(), at(2).date())
AFTER = Period(at(3).date(), at(4).date())
REPORT = FileReport(
    Scope("架空の教室", "自社集客", "予約案内", "JP"),
    "架空の教室サイト", "search_console", Period(BEFORE.start, AFTER.end), "架空の検索語とページ",
)
HEADER = "day,query,page,search_clicks,search_impressions\n"
OTHER = '2026-05-01,"練習,予約",/other,70,100\n2026-05-02,別の検索,/lesson,3,50\n'
BODY = """2026-05-01,"練習,予約",/lesson,1,2
2026-05-02,"練習,予約",/lesson,9,98
2026-05-03,"練習,予約",/lesson,0,0
2026-05-04,"練習,予約",/lesson,8,40
"""
CSV = HEADER + BODY + OTHER


def access(report, operation):
    return SearchFileAccess(FilePermission(report, operation, at(10), at(20)), "架空の対象条件")


def parse(text=CSV, report=REPORT, **changes):
    options = dict(revision=1, acquired_at=at(5), available_at=at(6), finality="final",
                   now=at(10), allowed=access)
    return parse_search_file(report, text, **(options | changes))


def compare(history, **changes):
    options = dict(query="練習,予約", page="/lesson", before=BEFORE, after=AFTER,
                   as_of=at(10), now=at(10), allowed=access)
    return compare_search_file(REPORT, history, **(options | changes))


def saved_comparisons(revision):
    single = compare([revision], as_of=at(6))
    mix = compare_search_mix(
        REPORT, [revision], pairs=(("練習,予約", "/lesson"), ("練習,予約", "/other")),
        before=BEFORE, after=AFTER, as_of=at(6), now=at(10), allowed=access,
    )
    return ((reopen_search_file, single), (reopen_search_mix, mix))


class ReopenSearchTests(unittest.TestCase):
    def test_only_the_saved_revision_is_requested_after_current_access(self):
        old = parse(CSV.replace("8,40", ",40"))
        corrected = parse(revision=2, acquired_at=at(7), available_at=at(8))
        self.assertEqual(compare([old, corrected]).comparison.after.click_count, 8)
        for reopen, saved in saved_comparisons(old):
            calls = []

            def grant(report, operation):
                calls.append((report, operation))
                return access(report, operation)

            def read(origin):
                calls.append(origin)
                return RetainedSearchFile(old.imported.origin, at(11), old)

            restored = reopen(REPORT, saved, now=at(10), allowed=grant, read=read)
            self.assertEqual(calls, [(REPORT, "read"), old.imported.origin])
            self.assertEqual(restored, saved)
            self.assertIsNot(restored, saved)
            result = restored.comparison if reopen is reopen_search_file else restored.items[0].comparison
            self.assertEqual(result.as_of, at(6))
            self.assertEqual(result.after.days[0].click_count, 0)
            self.assertEqual(result.after.days[1].clicks.state, "missing")

    def test_scope_and_current_conditions_precede_any_revision_request(self):
        def untouched(origin):
            self.fail("read a revision before confirming the current scope")

        other = replace(REPORT, scope=replace(REPORT.scope, work_id="別の仕事"))
        for reopen, saved in saved_comparisons(parse()):
            for report in (other, replace(REPORT, target_id="別の対象")):
                with self.assertRaises(ValueError):
                    reopen(report, saved, now=at(10), allowed=access, read=untouched)
            for grant in (None, access(REPORT, "read").permission,
                          replace(access(REPORT, "read"), coverage_id="変更後の条件")):
                with self.assertRaises(PermissionError):
                    reopen(REPORT, saved, now=at(10), allowed=lambda *_: grant, read=untouched)

    def test_renewed_permission_does_not_extend_a_revision_deadline(self):
        old = parse()
        newer = parse(revision=2)
        for reopen, saved in saved_comparisons(old):
            for deadline in (None, at(9), at(10)):
                retained = RetainedSearchFile(saved.origin, deadline, old)
                with self.assertRaises(PermissionError):
                    reopen(REPORT, saved, now=at(10), allowed=access, read=lambda _: retained)
            wrong_deadline = RetainedSearchFile(newer.imported.origin, at(20), old)
            with self.assertRaises(ValueError):
                reopen(REPORT, saved, now=at(10), allowed=access, read=lambda _: wrong_deadline)

    def test_missing_or_changed_revision_cannot_replace_the_saved_result(self):
        old = parse()
        changed = (
            parse(revision=2), parse(acquired_at=at(6)), parse(available_at=at(7)),
            parse(allowed=lambda *args: replace(access(*args), coverage_id="別の条件")),
            parse(CSV.replace("/lesson,0,0", "/lesson,,0")), parse(CSV.replace("8,40", "7,40")),
        )
        for reopen, saved in saved_comparisons(old):
            with self.assertRaises(ValueError):
                reopen(REPORT, saved, now=at(10), allowed=access, read=lambda _: None)
            for other in changed:
                retained = RetainedSearchFile(saved.origin, at(11), other)
                with self.assertRaises(ValueError):
                    reopen(REPORT, saved, now=at(10), allowed=access, read=lambda _: retained)


class SearchFileTests(unittest.TestCase):
    def test_replayed_pairs_match_after_restoring_in_a_different_order(self):
        first = parse()
        restored = replace(first, pairs=first.pairs[::-1])
        padded = parse(CSV.replace("/lesson,1,2", "/lesson," + "0" * 40 + "1,2"))
        self.assertEqual(compare((restored, first, padded)), compare((first,)))
        changed = parse(CSV.replace("/lesson,1,2", "/lesson,0,2"))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            compare((restored, changed))

    def test_only_the_exact_query_and_page_contribute_to_weighted_rates(self):
        binary = BytesIO(("\ufeff" + CSV.replace("\n", "\r\n")).encode())
        first = parse(binary)
        same = parse(HEADER + OTHER + BODY)
        result = compare([first, same])
        self.assertEqual(result.origin.report, REPORT)
        self.assertEqual(result.origin.evidence, Evidence(REPORT.source_id, 1))
        self.assertEqual((result.origin.acquired_at, result.origin.available_at), (at(5), at(6)))
        diff = result.comparison
        self.assertEqual((diff.period, diff.covered_period), (REPORT.period, REPORT.period))
        self.assertEqual(diff, compare([parse(HEADER + BODY)]).comparison)
        self.assertEqual((diff.click_delta, diff.impression_delta), (-2, -60))
        self.assertEqual((diff.relative_click_change, diff.ctr_delta), (Fraction(-1, 5), Fraction(1, 10)))
        self.assertEqual(diff.after.days[0].impression_count, 0)
        self.assertEqual(compare([first], page="/other").comparison.before.days[0].click_count, 70)
        self.assertIsNone(compare([first], page="/Lesson").comparison.before.click_count)

    def test_select_file_before_filtering_and_never_backfill_dropped_pairs(self):
        old = parse()
        new = parse(HEADER + OTHER, revision=2, acquired_at=at(7), available_at=at(8))
        history = [new, old, old]
        self.assertIsNone(compare(history, as_of=at(5)))
        self.assertEqual(compare(history, as_of=at(7)).comparison.after.click_count, 8)
        latest = compare(history, as_of=at(8))
        self.assertEqual(latest.origin.evidence, Evidence(REPORT.source_id, 2))
        self.assertEqual(latest.origin.available_at, at(8))
        self.assertIsNone(latest.comparison.after.days[0].clicks)
        self.assertIsNone(latest.comparison.click_delta)
        self.assertEqual(compare(history, as_of=at(6)).comparison.before.click_count, 10)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            compare([old, parse(CSV.replace("70,100", "71,100"))])

    def test_confirmed_empty_revision_supersedes_every_pair_without_reporting_zero(self):
        old = parse(HEADER + BODY)
        empty = parse(HEADER, revision=2, acquired_at=at(7), available_at=at(8), confirmed_empty=True)
        history = (empty, old, empty, old)
        self.assertEqual(compare(history, as_of=at(7)), compare([old], as_of=at(7)))
        latest = compare(history, as_of=at(8))
        self.assertEqual(latest.origin.evidence, empty.evidence)
        self.assertEqual(latest.origin.available_at, at(8))
        for window in (latest.comparison.before, latest.comparison.after):
            self.assertTrue(all(day.clicks is None and day.impressions is None for day in window.days))
            self.assertIsNone(window.click_count)
            self.assertIsNone(window.impression_count)
            self.assertIsNone(window.ctr)
        self.assertIsNone(latest.comparison.click_delta)
        self.assertEqual(compare(history, evidence=old.evidence).comparison.after.click_count, 8)
        with self.assertRaises(PermissionError):
            compare(history, allowed=lambda *_: None)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            compare([empty, parse(revision=2, acquired_at=at(7), available_at=at(8))])
        restored = parse(revision=3, acquired_at=at(8), available_at=at(9))
        self.assertEqual(compare([restored, *history]).comparison.after.click_count, 8)

    def test_empty_confirmation_stays_bound_to_the_imported_origin_and_coverage(self):
        empty = parse(HEADER, revision=2, confirmed_empty=True)
        self.assertEqual(compare([replace(empty), empty]), compare([empty]))
        other = replace(REPORT, target_id="別サイト")
        foreign = parse(HEADER, report=other, revision=2, confirmed_empty=True)
        for change in (
            dict(report=other), dict(report=replace(REPORT, period=BEFORE)),
            dict(report=replace(REPORT, scope=replace(REPORT.scope, work_id="別の仕事"))),
            dict(coverage_id="別の条件"), dict(evidence=Evidence(REPORT.source_id, 3)),
            dict(acquired_at=at(6)), dict(available_at=at(7)),
            dict(imported=None), dict(imported=foreign.imported),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace(empty, **change)
        with self.assertRaises(ValueError):
            compare([parse(), foreign])

    def test_import_time_is_preserved_with_or_without_matching_rows(self):
        for body in (BODY, OTHER, ""):
            with self.subTest(body=body):
                opt = dict(confirmed_empty=not body)
                original = parse(HEADER + body, **opt)
                restored = replace(original, pairs=original.pairs[::-1])
                current = compare([restored])
                self.assertEqual((current.origin.acquired_at, current.origin.available_at), (at(5), at(6)))
                self.assertEqual(compare([restored], evidence=original.evidence), current)
                with self.assertRaises(ValueError):
                    replace(original, acquired_at=at(6))
                with self.assertRaises(ValueError):
                    replace(original, available_at=at(7))
                other_import = parse(HEADER + body, acquired_at=at(6), **opt)
                with self.assertRaisesRegex(ValueError, "conflicting"):
                    compare([original, other_import])

    def test_incomplete_restoration_is_not_a_correction(self):
        original = parse()
        with self.assertRaises(ValueError):
            replace(original, pairs=original.pairs[1:])
        corrected = parse(HEADER + OTHER, revision=2)
        self.assertIsNone(compare([original, corrected]).comparison.after.click_count)

    def test_same_size_restoration_must_match_the_imported_observations(self):
        original = parse()
        self.assertNotIn("練習,予約", repr(original.imported))
        self.assertNotIn("/lesson", repr(original.imported))
        for change, rows in (
            ("clicks", parse(CSV.replace("8,40", "7,40"))),
            ("impressions", parse(CSV.replace("8,40", "8,41"))),
            ("missing clicks", parse(CSV.replace("/lesson,0,0", "/lesson,,0"))),
            ("missing impressions", parse(CSV.replace("/lesson,0,0", "/lesson,0,"))),
            ("query", parse(CSV.replace("別の検索", "他の検索"))),
            ("page", parse(CSV.replace("/other", "/another"))),
            ("day", parse(CSV.replace("05-02,別の検索", "05-03,別の検索"))),
            ("finality", parse(finality="provisional")),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "original import"):
                replace(original, pairs=rows.pairs)

    def test_pinned_single_and_multiple_pairs_use_the_restored_version_before_correction(self):
        original = parse()
        same = parse(HEADER + OTHER + BODY.replace("8,40", "008,040"))
        restored = replace(original, pairs=same.pairs[::-1])
        corrected = parse(CSV.replace("8,40", "7,40"), revision=2, available_at=at(8))
        history = [corrected, restored, same]
        for evidence, expected in ((original.evidence, 8), (None, 7)):
            single = compare(history, evidence=evidence)
            mix = compare_search_mix(
                REPORT, history, pairs=(("練習,予約", "/lesson"), ("練習,予約", "/other")),
                before=BEFORE, after=AFTER, as_of=at(10), now=at(10), allowed=access, evidence=evidence,
            )
            self.assertEqual(single.comparison.after.click_count, expected)
            self.assertEqual(mix.origin, single.origin)
            self.assertEqual(mix.items[0].comparison, single.comparison)
            self.assertEqual(mix.items[1].comparison.before.days[0].click_count, 70)

    def test_zero_rows_require_positive_confirmation_and_a_valid_header(self):
        for invalid in ("", "\n", "day,query,page\n", HEADER + ",,,,", CSV):
            with self.assertRaises(ValueError):
                parse(invalid, confirmed_empty=True)
        for flag in (False, None, 1, "true"):
            with self.assertRaises(ValueError):
                parse(HEADER, confirmed_empty=flag)
        with self.assertRaises(ValueError):
            replace(parse(), pairs=())
        with self.assertRaises(ValueError):
            replace(parse(HEADER, confirmed_empty=True), pairs=parse().pairs)

    def test_pinned_search_reuses_the_whole_original_at_a_shared_cutoff(self):
        old = parse()
        deleted = parse(HEADER + OTHER, revision=2)
        history = [old, deleted, old]
        self.assertIsNone(compare(history).comparison.after.click_count)
        pinned = compare(history, evidence=old.evidence)
        self.assertEqual(pinned.origin.evidence, old.evidence)
        self.assertEqual(pinned.comparison.after.click_count, 8)
        with self.assertRaises(ValueError):
            compare(history, evidence=Evidence("別サイト", 1))
        with self.assertRaises(PermissionError):
            compare(history, evidence=old.evidence, allowed=lambda *_: None)

    def test_missing_or_provisional_counts_do_not_complete_a_rate(self):
        diff = compare([parse(CSV.replace("8,40", ",40"))]).comparison
        self.assertEqual(diff.after.days[1].clicks.state, "missing")
        self.assertEqual(diff.impression_delta, -60)
        self.assertIsNone(diff.click_delta)
        self.assertIsNone(diff.ctr_delta)
        diff = compare([parse(CSV.replace("8,40", "8,"))]).comparison
        self.assertEqual(diff.click_delta, -2)
        self.assertIsNone(diff.impression_delta)
        diff = compare([parse(finality="provisional")]).comparison
        self.assertEqual(diff.after.days[1].click_count, 8)
        self.assertIsNone(diff.after.click_count)
        self.assertIsNone(diff.ctr_delta)

    def test_current_search_grant_required_before_file_or_history(self):
        def untouched():
            self.fail("opened history without a current grant")
            yield

        for change in (None, "plain", "old", "expired", "unknown", "site", "scope", "wrong", "empty"):
            def denied(report, operation):
                grant = access(report, operation)
                permit = grant.permission
                if change is None:
                    return None
                if change == "plain":
                    return permit
                if change == "empty":
                    return replace(grant, coverage_id="")
                altered = {
                    "old": dict(checked_at=at(9)), "expired": dict(retain_until=at(10)),
                    "unknown": dict(retain_until=None),
                    "site": dict(report=replace(report, target_id="別のサイト")),
                    "scope": dict(report=replace(report, scope=replace(report.scope, work_id="別の仕事"))),
                    "wrong": dict(operation="import" if operation == "read" else "read"),
                }
                return replace(grant, permission=replace(permit, **altered[change]))

            with self.subTest(reason=change):
                stream = BytesIO(CSV.encode())
                with self.assertRaises(PermissionError):
                    parse(stream, allowed=denied)
                self.assertEqual(stream.tell(), 0)
                with self.assertRaises(PermissionError):
                    compare(untouched(), as_of=at(6), allowed=denied)
        with self.assertRaises(ValueError):
            compare(untouched(), as_of=at(11))

    def test_different_axes_conditions_or_origins_cannot_mix(self):
        daily = "Date,Clicks,Impressions\n2026-05-01,7,100\n"
        options = dict(revision=1, acquired_at=at(5), available_at=at(6), finality="final",
                       allowed=lambda r, op: access(r, op).permission)
        site = parse_file_report(REPORT, daily, **options)
        page = parse()
        with self.assertRaises(ValueError):
            parse_file_report(REPORT, CSV, **options)
        with self.assertRaises(ValueError):
            read_file_report(REPORT, [page], as_of=at(9), allowed=options["allowed"])
        with self.assertRaises(PermissionError):
            read_file_report(REPORT, [site], as_of=at(9), allowed=access)
        self.assertEqual(site.totals[0].value, 7)
        for other in (site, parse(report=replace(REPORT, target_id="別のサイト")),
                      parse(report=replace(REPORT, scope=replace(REPORT.scope, region="別の地域"))),
                      parse(allowed=lambda r, op: replace(access(r, op), coverage_id="別の条件"))):
            with self.assertRaises(ValueError):
                compare([page, other])
        with self.assertRaises(ValueError):
            parse(report=replace(REPORT, medium="ga4"))

    def test_restored_rows_still_require_matching_sources_days_terms_and_conditions(self):
        version = parse()
        for report in (replace(REPORT, target_id="別のサイト"),
                       replace(REPORT, period=Period(date(2026, 4, 30), AFTER.end))):
            with self.assertRaises(ValueError):
                replace(version, report=report)
            other = parse(report=report)
            with self.assertRaises(ValueError):
                replace(version, pairs=other.pairs)
        # 行数の照合を通過した後に、組の不一致と重複を検出する。
        (click, shown), *remaining = version.pairs
        for wrong in (replace(shown, evidence=Evidence(REPORT.source_id, 2)),
                      replace(shown, series=replace(shown.series, term="別の語")),
                      replace(shown, series=replace(shown.series, page="/other")),
                      replace(shown, series=replace(shown.series, coverage_id="別の条件")),
                      replace(shown, finality="provisional"), replace(shown, day=at(3).date()),
                      replace(shown, value=-1)):
            with self.assertRaises(ValueError):
                replace(version, pairs=((click, wrong), *remaining))
        with self.assertRaisesRegex(ValueError, "duplicate daily search pair"):
            replace(version, pairs=(remaining[0], *remaining))

    def test_file_boundaries_apply_to_all_query_page_pairs(self):
        current = parse()
        provisional = parse(finality="provisional")
        with self.assertRaisesRegex(ValueError, "inconsistent measurement finality"):
            replace(current, pairs=(provisional.pairs[0], *current.pairs[1:]))
        with self.assertRaisesRegex(ValueError, "invalid file report CSV"):
            parse(CSV.replace("/other", '/bad"page'))
        with self.assertRaisesRegex(ValueError, "field too long"):
            parse(CSV.replace("/other", "a" * 131_073))

    def test_reject_bad_file_as_a_whole(self):
        for invalid in (
            HEADER, "Date,Clicks,Impressions\n2026-05-01,3,10", CSV + OTHER,
            CSV.replace("8,40", "8,4.0"), CSV.replace("8,40", "8,-1"),
            CSV.replace("8,40", "8,9223372036854775808"), CSV.replace("8,40", "8,40,9"),
            CSV.replace("/other", ""), CSV.replace("別の検索", " 余白"),
            CSV.replace("05-04", "05-05"), CSV + '"', CSV + "\0", BytesIO(b"\xff"),
        ):
            with self.assertRaises(ValueError):
                parse(invalid)
        for change in (dict(revision=0), dict(available_at=at(4)), dict(acquired_at=at(4)),
                       dict(acquired_at=at(11), available_at=at(11))):
            with self.assertRaises(ValueError):
                parse(**change)
