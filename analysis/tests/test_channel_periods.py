from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
import unittest

from strait_analysis import Evidence, Period, Scope
from strait_analysis.channels import (
    ChannelAccess, ChannelObservation, ChannelSeries, ChannelTotals,
    compare_channel_periods, compare_file_report_periods, file_channel,
)
from strait_analysis.file_metrics import FilePermission, FileReport, parse_file_report


def days(start, end):
    return Period(date(2026, 5, start), date(2026, 5, end))


BEFORE = days(1, 2)
AFTER = days(4, 5)
NOW = datetime(2026, 5, 7, tzinfo=timezone.utc)
EXPIRY = NOW + timedelta(days=1)
SEARCH = ChannelSeries(
    Scope("架空事業", "自社集客", "架空の観測", "JP"), "架空サイト", "search_console",
    days(1, 5), "search_clicks", "架空の検索範囲", "count", "authorized", "automatic",
)
ACCESS = ChannelAccess(SEARCH, "allowed", EXPIRY)


def samples(series=SEARCH):
    return tuple(
        ChannelObservation(
            series, date(2026, 5, day), NOW, Evidence(f"架空原本-{day}", 1), "measured",
            count, shown if series.medium == "search_console" else None, "final",
        )
        for day, (count, shown) in enumerate(((3, 25), (4, 75), (99, 100), (0, 0), (2, 40)), 1)
    )


def compare(rows, *, access=ACCESS, before=BEFORE, after=AFTER):
    return compare_channel_periods(SEARCH, access, rows, before=before, after=after, now=NOW)


class ChannelPeriodTests(unittest.TestCase):
    def assert_held(self, result, reason):
        self.assertEqual(result.reason, reason)
        for window in (result.before, result.after):
            self.assertEqual(window.totals, ChannelTotals(SEARCH, reason=reason))
        self.assertEqual((result.count_delta, result.impression_delta, result.ctr_delta), (None, None, None))

    def test_eight_media_preserve_series_evidence_and_exclude_gap_and_replays(self):
        for medium, metric in (
            ("search_console", "search_clicks"), ("ga4", "page_views"),
            ("posthog", "measurement_events"), ("cloudflare", "http_requests"),
            ("instagram", "post_reactions"), ("youtube", "video_views"),
            ("line_official", "message_reactions"), ("x", "post_reactions"),
        ):
            with self.subTest(medium=medium):
                series = replace(SEARCH, medium=medium, metric=metric, definition=f"架空の{metric}")
                rows = samples(series)
                result = compare_channel_periods(
                    series, replace(ACCESS, series=series), (*reversed(rows), rows[0]),
                    before=BEFORE, after=AFTER, now=NOW,
                )
                self.assertEqual((result.before.period, result.after.period), (BEFORE, AFTER))
                first, second = result.before.totals, result.after.totals
                self.assertEqual((first.series, second.series), (series, series))
                self.assertEqual((first.observations, second.observations), (rows[:2], rows[3:]))
                self.assertEqual((first.count, second.count, result.count_delta, result.reason), (7, 2, -5, None))
                self.assertEqual((first.finality, second.finality), ("final", "final"))
                if medium == "search_console":
                    self.assertEqual((first.impressions, second.impressions, result.impression_delta), (100, 40, -60))
                    self.assertEqual(first.click_through_rate, Fraction(7, 100))
                    self.assertEqual(result.ctr_delta, Fraction(-2, 100))
                else:
                    self.assertIsNone(result.impression_delta)
                    self.assertIsNone(result.ctr_delta)

    def test_unpaired_or_zero_denominator_holds_only_rate(self):
        rows = samples()
        for last, reason in ((replace(rows[4], impressions=0), "unpaired_clicks"),
                             (replace(rows[4], count=0, impressions=0), "zero_impressions")):
            with self.subTest(reason=reason):
                result = compare((*rows[:4], last))
                self.assertEqual(result.after.totals.reason, reason)
                self.assertEqual((result.count_delta, result.impression_delta), (last.count - 7, -100))
                self.assertIsNone(result.ctr_delta)
        zero = compare((*rows[:4], replace(rows[4], count=0)))
        self.assertEqual((zero.after.totals.click_through_rate, zero.ctr_delta), (0, Fraction(-7, 100)))

    def test_provisional_selected_day_is_visible_but_does_not_produce_deltas(self):
        rows = samples()
        result = compare((replace(rows[0], finality="provisional"), *rows[1:]))
        self.assertEqual((result.before.totals.count, result.before.totals.finality), (7, "provisional"))
        self.assertEqual((result.after.totals.finality, result.reason), ("final", "provisional"))
        self.assertEqual((result.count_delta, result.impression_delta, result.ctr_delta), (None, None, None))

    def test_windows_must_be_ordered_disjoint_equal_and_contained(self):
        for first, second in ((AFTER, BEFORE), (BEFORE, days(2, 3)), (BEFORE, days(3, 3)),
                              (BEFORE, days(5, 6)), (days(1, 1), days(1, 1))):
            with self.subTest(first=first, second=second), self.assertRaises(ValueError):
                compare(samples(), before=first, after=second)
        self.assertEqual(compare(samples(), after=days(3, 4)).count_delta, 92)

    def test_entire_period_must_pass_even_between_windows(self):
        rows = samples()
        gap = rows[2]
        for variant, reason in (
            (rows[:2] + rows[3:], "missing"),
            ((*rows, replace(gap, count=0)), "conflicting_observations"),
            ((*rows, replace(gap, series=replace(SEARCH, definition="別の定義"))), "observation_scope_mismatch"),
            ((*rows, replace(gap, series=replace(SEARCH, target_id="別サイト"))), "observation_scope_mismatch"),
            ((*rows[:2], replace(gap, state="not_acquired", count=None, impressions=None, finality=None),
              *rows[3:]), "not_acquired"),
        ):
            with self.subTest(reason=reason):
                self.assert_held(compare(variant), reason)

    def test_current_grant_must_match_full_series(self):
        for status in ("revoked", "unknown", "paid"):
            self.assert_held(compare(samples(), access=replace(ACCESS, status=status)), f"access_{status}")
        self.assert_held(compare(samples(), access=replace(ACCESS, retain_until=NOW)), "retention_unavailable")
        for series in (replace(SEARCH, period=BEFORE), replace(SEARCH, visibility="public"),
                       replace(SEARCH, scope=replace(SEARCH.scope, business_id="別事業"))):
            self.assert_held(compare(samples(), access=replace(ACCESS, series=series)), "access_scope_mismatch")


class FilePeriodTests(unittest.TestCase):
    @staticmethod
    def allowed(report, operation):
        return FilePermission(report, operation, NOW, EXPIRY)

    def test_both_windows_use_one_revision_and_recheck_permissions(self):
        for medium, columns, initial, revised in (
            ("search_console", "Clicks,Impressions", "3,25", "5,25"),
            ("ga4", "Views", "3", "5"),
        ):
            with self.subTest(medium=medium):
                report = FileReport(SEARCH.scope, SEARCH.target_id, medium, days(1, 2), "架空原本")
                access = ChannelAccess(file_channel(report), "allowed", EXPIRY)

                def load(version, value):
                    text = f"Date,{columns}\n2026-05-01,{value}\n2026-05-02,{initial}\n"
                    return parse_file_report(
                        report, text, revision=version, acquired_at=NOW, available_at=NOW,
                        finality="final", allowed=self.allowed,
                    )

                old, new = load(1, initial), load(2, revised)

                def read(evidence=None, allowed=self.allowed, grant=access):
                    return compare_file_report_periods(
                        report, iter((new, old, old)), grant, before=days(1, 1), after=days(2, 2),
                        now=NOW, as_of=NOW, allowed=allowed, evidence=evidence,
                    )

                current = read()
                self.assertEqual(current.count_delta, -2)
                for window in (current.before, current.after):
                    self.assertEqual(window.totals.observations[0].evidence, new.evidence)
                original = read(old.evidence)
                self.assertEqual(original.count_delta, 0)
                self.assertEqual(original.before.totals.observations[0].evidence, old.evidence)
                for denied in (read(old.evidence, lambda *_: None),
                               read(old.evidence, grant=replace(access, status="revoked"))):
                    self.assertIsNone(denied.count_delta)
                    self.assertEqual(denied.before.totals.observations, ())
                    self.assertEqual(denied.after.totals.observations, ())

    def test_file_analysis_checks_the_gap_and_preserves_provisional_totals(self):
        for medium, columns in (("search_console", "Clicks,Impressions"), ("ga4", "Views")):
            report = FileReport(SEARCH.scope, SEARCH.target_id, medium, days(1, 5), "架空原本")
            access = ChannelAccess(file_channel(report), "allowed", EXPIRY)

            def read(revision, *, omit_gap=False, finality="final"):
                lines = [f"Date,{columns}"]
                for day, (count, shown) in enumerate(((1, 3), (2, 8), (90, 91), (0, 0), (1, 6)), 1):
                    if omit_gap and day == 3:
                        continue
                    value = f"{count},{shown}" if medium == "search_console" else str(count)
                    lines.append(f"2026-05-{day:02},{value}")
                selected = parse_file_report(
                    report, "\n".join(lines), revision=revision, acquired_at=NOW, available_at=NOW,
                    finality=finality, allowed=self.allowed,
                )
                return compare_file_report_periods(
                    report, (selected,), access, before=BEFORE, after=AFTER,
                    now=NOW, as_of=NOW, allowed=self.allowed,
                )

            with self.subTest(medium=medium):
                complete = read(1)
                left, right = complete.before.totals, complete.after.totals
                self.assertEqual((left.count, right.count, complete.count_delta), (3, 1, -2))
                self.assertEqual((left.finality, right.finality, complete.reason), ("final", "final", None))
                if medium == "search_console":
                    self.assertEqual((complete.impression_delta, complete.ctr_delta), (-5, Fraction(-7, 66)))

                gap = read(3, omit_gap=True)
                self.assertEqual(gap.reason, "missing")
                for window in (gap.before, gap.after):
                    self.assertEqual(window.totals, ChannelTotals(access.series, reason="missing"))

                provisional = read(4, finality="provisional")
                self.assertEqual(provisional.reason, "provisional")
                self.assertEqual((provisional.before.totals.count, provisional.after.totals.count), (3, 1))
                for window in (provisional.before, provisional.after):
                    self.assertEqual(window.totals.finality, "provisional")
                for held in (gap, provisional):
                    self.assertIsNone(held.count_delta)
                    self.assertIsNone(held.impression_delta)
                    self.assertIsNone(held.ctr_delta)
