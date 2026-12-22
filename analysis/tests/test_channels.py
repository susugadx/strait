from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from io import BytesIO
import unittest

from strait_analysis import Evidence, Period, Scope
from strait_analysis.channels import (
    ChannelAccess, ChannelObservation, ChannelSeries, ChannelTotals, aggregate_channel,
    aggregate_file_report, file_channel,
)
from strait_analysis.file_metrics import FilePermission, FileReport, parse_file_report


SEARCH = ChannelSeries(
    Scope("架空事業", "自社集客", "架空の観測", "JP"),
    target_id="架空サイト",
    medium="search_console",
    period=Period(date(2026, 5, 1), date(2026, 5, 2)),
    metric="search_clicks",
    definition="架空のサイト合計・検索クリック対表示・第1版",
    unit="count",
    visibility="authorized",
    route="official_file",
)
NOW = datetime(2026, 5, 4, tzinfo=timezone.utc)
RETAIN_UNTIL = NOW + timedelta(days=1)


def observed(day, count, impressions=None, *, series=SEARCH):
    return ChannelObservation(
        series, date(2026, 5, day), datetime(2026, 5, day + 1, tzinfo=timezone.utc),
        Evidence(f"架空の根拠-{day}", 1), "measured", count, impressions, "final",
    )


def aggregate(*rows, series=SEARCH, access=None, now=NOW):
    if access is None:
        access = ChannelAccess(series, "allowed", RETAIN_UNTIL)
    return aggregate_channel(series, access, rows, now=now)


class FileChannelTests(unittest.TestCase):
    def setUp(self):
        self.report = FileReport(SEARCH.scope, SEARCH.target_id, "search_console", SEARCH.period, "range-a")
        self.access = ChannelAccess(file_channel(self.report), "allowed", RETAIN_UNTIL)

    @staticmethod
    def allowed(report, operation):
        return FilePermission(report, operation, NOW, RETAIN_UNTIL)

    def load(self, text, *, report=None, revision=1, available=NOW):
        return parse_file_report(
            report or self.report, text, revision=revision, acquired_at=NOW - timedelta(hours=2),
            available_at=available, finality="final", allowed=self.allowed,
        )

    def read(self, history, *, report=None, access=None, allowed=None, as_of=NOW):
        return aggregate_file_report(
            report or self.report, history, access or self.access,
            as_of=as_of, now=NOW, allowed=allowed or self.allowed,
        )

    def test_missing_daily_denominator_holds_only_the_rate_until_correction(self):
        old = self.load("Date,Clicks,Impressions\n2026-05-01,3,0\n2026-05-02,4,75\n")
        new = self.load("Date,Clicks,Impressions\n2026-05-01,3,25\n2026-05-02,4,75\n", revision=2)
        history = [old, new, old]
        original = aggregate_file_report(
            self.report, history, self.access, as_of=NOW, now=NOW, allowed=self.allowed,
            evidence=old.evidence,
        )
        self.assertIsNone(original.click_through_rate)
        self.assertEqual((original.reason, original.count, original.impressions), ("unpaired_clicks", 7, 75))
        self.assertEqual([item.evidence for item in original.observations], [old.evidence] * 2)
        corrected = self.read(history)
        self.assertEqual((corrected.reason, corrected.click_through_rate), (None, Fraction(7, 100)))
        self.assertEqual(corrected.finality, "final")

    def test_pinned_total_keeps_the_denominator_and_current_permissions(self):
        old = self.load("Date,Clicks,Impressions\n2026-05-01,3,25\n2026-05-02,4,75\n")
        new = self.load("Date,Clicks,Impressions\n2026-05-01,1,20\n2026-05-02,0,60\n", revision=2)
        history = [new, old, old]
        self.assertEqual(self.read(history).count, 1)

        def pinned(allowed):
            return aggregate_file_report(
                self.report, history, self.access, as_of=NOW, now=NOW, allowed=allowed,
                evidence=old.evidence,
            )

        result = pinned(self.allowed)
        self.assertEqual((result.count, result.impressions), (7, 100))
        self.assertTrue(all(row.evidence == old.evidence for row in result.observations))
        self.assertEqual(pinned(lambda *_: None).reason, "file_access_denied")

    def test_one_site_revision_and_same_daily_denominator(self):
        before = NOW - timedelta(hours=1)
        old = self.load("Date,Clicks,Impressions\n2026-05-02,4,75\n2026-05-01,3,25\n", available=before)
        new = self.load("日付,クリック数,表示回数\n2026-05-01,1,20\n2026-05-02,0,60\n", revision=2)
        history = [new, old, old]
        original = self.read(history, as_of=before)
        self.assertEqual(original.click_through_rate, Fraction(7, 100))
        current = self.read(history)
        self.assertEqual((current.count, current.impressions, current.click_through_rate), (1, 80, Fraction(1, 80)))
        self.assertEqual([row.evidence for row in current.observations], [new.evidence] * 2)
        self.assertEqual(current.observations[0].acquired_at, new.acquired_at)
        for text in (
            "Date,Clicks\n2026-05-01,4\n2026-05-02,9\n",
            "Date,Clicks,Impressions\n2026-05-01,1,\n2026-05-02,0,60\n",
            "Date,Clicks,Impressions\n2026-05-01,,4\n2026-05-02,0,60\n",
        ):
            with self.subTest(text=text):
                incomplete = self.read([*history, self.load(text, revision=3)])
                self.assertEqual(incomplete, ChannelTotals(self.access.series, reason="missing"))

    def test_two_year_file_reopens_from_start_and_replays_without_double_counting(self):
        period = Period(date(2024, 1, 1), date(2025, 12, 31))
        self.report = replace(self.report, period=period, source_id="two-years")
        self.access = replace(self.access, series=file_channel(self.report))
        rows = [f"{period.start + timedelta(days=i)},{i % 10},50" for i in range(period.length)]
        data = ("Date,Clicks,Impressions\n" + "\n".join(rows)).encode()
        before = NOW - timedelta(hours=1)
        old = self.load(BytesIO(data), available=before)
        corrected = data.replace(b"2024-02-29,9,50", b"2024-02-29,10,50")

        class InterruptedFile(BytesIO):
            def read(self, size):
                if self.tell():
                    raise OSError("interrupted")
                return super().read(min(100, size))

        with self.assertRaisesRegex(OSError, "interrupted"):
            self.load(InterruptedFile(corrected), revision=2)
        self.assertEqual(self.read([old]).count, 3285)
        latest = self.load(BytesIO(corrected), revision=2)
        result = self.read([latest, old, latest, old])
        self.assertEqual(len(result.observations), 731)
        self.assertEqual((result.count, result.impressions), (3286, 36550))
        self.assertEqual(result.observations[59].day, date(2024, 2, 29))
        self.assertEqual(result.observations[59].count, 10)

        # 途切れた箇所が行末ならCSVとしては正しい。期間の不足を集計で検出する。
        short = self.load(BytesIO(corrected.rsplit(b"\n", 1)[0]), revision=3)
        self.assertEqual(self.read([old, latest, short]), ChannelTotals(self.access.series, reason="missing"))

    def test_ga4_page_totals_exclude_details_and_search_impressions(self):
        report = replace(self.report, medium="ga4", source_id="views-a")
        rows = self.load(
            "day,kind,detail,page_views\n2026-05-01,total,,7\n2026-05-01,detail,/a,5\n2026-05-02,total,,0\n",
            report=report,
        )
        access = replace(self.access, series=file_channel(report))
        result = self.read([rows], report=report, access=access)
        self.assertEqual((result.series.metric, result.count, result.impressions), ("page_views", 7, None))
        self.assertEqual([r.count for r in result.observations], [7, 0])
        self.assertIsNone(result.click_through_rate)

    def test_current_grants_for_both_operations_are_required_before_any_read(self):
        def unread():
            self.fail("history was opened")
            yield

        past = NOW - timedelta(days=1)
        for access, reason in (
            (replace(self.access, status="revoked"), "access_revoked"),
            (replace(self.access, retain_until=NOW), "retention_unavailable"),
            (replace(self.access, series=replace(self.access.series, definition="range-b")), "access_scope_mismatch"),
            (replace(self.access, series=replace(self.access.series, route="automatic")), "access_scope_mismatch"),
        ):
            with self.subTest(access=access):
                self.assertEqual(self.read(unread(), access=access, as_of=past),
                                 ChannelTotals(self.access.series, reason=reason))
        for grant in (None, FilePermission(self.report, "read", NOW, NOW),
                      FilePermission(self.report, "read", past, RETAIN_UNTIL),
                      FilePermission(self.report, "import", NOW, RETAIN_UNTIL)):
            with self.subTest(grant=grant):
                result = self.read(unread(), as_of=past, allowed=lambda *_: grant)
                self.assertEqual(result, ChannelTotals(self.access.series, reason="file_access_denied"))


class ChannelTests(unittest.TestCase):
    def assert_pending(self, result, reason):
        self.assertEqual(result.reason, reason)
        self.assertIsNone(result.count)
        self.assertIsNone(result.impressions)
        self.assertIsNone(result.click_through_rate)
        self.assertEqual(result.observations, ())

    def test_complete_search_period_counts_replays_once_and_keeps_source(self):
        first = replace(observed(1, 3, 25), finality="provisional")
        second = observed(2, 4, 75)
        result = aggregate(second, first, replace(first), replace(second))
        self.assertEqual((result.count, result.impressions, result.click_through_rate), (7, 100, Fraction(7, 100)))
        self.assertIsNone(result.reason)
        self.assertEqual(result.series, SEARCH)
        self.assertEqual(result.observations, (first, second))
        self.assertEqual(result.finality, "provisional")

    def test_zero_clicks_with_zero_impressions_do_not_remove_the_next_days_rate(self):
        quiet = observed(1, 0, 0)
        active = observed(2, 4, 75)
        result = aggregate(active, quiet)
        self.assertEqual((result.reason, result.click_through_rate), (None, Fraction(4, 75)))
        self.assertEqual(result.finality, "final")
        self.assertIsNone(aggregate(quiet).finality)
        unpaired = aggregate(replace(quiet, count=3), active)
        self.assertEqual((unpaired.reason, unpaired.click_through_rate), ("unpaired_clicks", None))

    def test_measured_zero_impressions_leaves_rate_unavailable(self):
        result = aggregate(observed(1, 0, 0), observed(2, 0, 0))
        self.assertEqual((result.count, result.impressions, result.click_through_rate), (0, 0, None))
        self.assertEqual(result.reason, "zero_impressions")
        self.assertEqual(len(result.observations), 2)

    def test_measured_zero_clicks_with_impressions_has_a_rate(self):
        result = aggregate(observed(1, 0, 2), observed(2, 0, 3))
        self.assertEqual((result.count, result.impressions, result.click_through_rate), (0, 5, Fraction(0)))
        self.assertIsNone(result.reason)

    def test_missing_day_does_not_turn_the_period_into_a_partial_total(self):
        row = observed(1, 0, 0)
        for rows in ((), (row,), (row, row)):
            with self.subTest(rows=len(rows)):
                self.assert_pending(aggregate(*rows), "missing")

    def test_failed_or_missing_observation_blocks_counts_and_rate(self):
        first, second = observed(1, 3, 25), observed(2, 4, 75)
        for state in ("missing", "not_acquired", "failed", "forbidden", "rate_limited"):
            with self.subTest(state=state):
                unavailable = replace(second, state=state, count=None, impressions=None, finality=None)
                self.assert_pending(aggregate(first, unavailable), state)
        self.assertEqual(aggregate(first, second).count, 7)

    def test_future_acquisition_cannot_replace_the_current_actual(self):
        rows = observed(1, 3, 25), observed(2, 4, 75)
        self.assert_pending(aggregate(*rows, now=datetime(2026, 5, 2, tzinfo=timezone.utc)), "observation_unavailable")
        self.assertEqual(aggregate(*rows).count, 7)

    def test_conflicting_value_source_or_revision_on_same_day_is_pending_in_either_order(self):
        first, second = observed(1, 3, 25), observed(2, 4, 75)
        for variant in (
            replace(first, count=4), replace(first, impressions=26),
            replace(first, evidence=Evidence("別原本", 1)),
            replace(first, evidence=Evidence(first.evidence.source_id, 2)),
        ):
            with self.subTest(variant=variant):
                self.assert_pending(aggregate(first, variant, second), "conflicting_observations")
                self.assert_pending(aggregate(variant, first, second), "conflicting_observations")
        self.assertEqual(aggregate(first, first, second).count, 7)

    def test_corrected_input_keeps_the_references_used_on_each_run(self):
        original = observed(1, 3, 25)
        second = observed(2, 4, 75)
        before = aggregate(original, second)
        revised = replace(original, count=5, evidence=Evidence(original.evidence.source_id, 2))
        after = aggregate(revised, second)
        self.assertEqual((before.count, after.count), (7, 9))
        self.assertEqual((before.observations[0].evidence.revision, after.observations[0].evidence.revision), (1, 2))

    def test_rows_and_permissions_cannot_mix_measurement_scopes(self):
        first, second = observed(1, 3, 25), observed(2, 4, 75)
        variants = (
            replace(SEARCH, scope=replace(SEARCH.scope, business_id="別事業")),
            replace(SEARCH, scope=replace(SEARCH.scope, work_id="別仕事")),
            replace(SEARCH, scope=replace(SEARCH.scope, purpose="営業")),
            replace(SEARCH, target_id="別サイト"),
            replace(SEARCH, medium="ga4", metric="measurement_events", definition="架空イベント"),
            replace(SEARCH, period=Period(SEARCH.period.start, date(2026, 5, 3))),
            replace(SEARCH, definition="別定義"),
            replace(SEARCH, unit="count_per_day"),
            replace(SEARCH, visibility="public"),
            replace(SEARCH, route="automatic"),
        )
        for variant in variants:
            with self.subTest(series=variant):
                # 別媒体では Search Console の表示数を持たない。
                other = observed(2, 4, 75 if variant.medium == "search_console" else None, series=variant)
                self.assert_pending(aggregate(first, other), "observation_scope_mismatch")
                self.assert_pending(
                    aggregate(first, second, access=ChannelAccess(variant, "allowed", RETAIN_UNTIL)),
                    "access_scope_mismatch",
                )
        self.assert_pending(aggregate(first, second, observed(3, 1, 5)), "observation_scope_mismatch")
        self.assertEqual(aggregate(first, second).count, 7)

    def test_reuse_of_the_same_rows_requires_current_rights_and_retention(self):
        rows = observed(1, 3, 25), observed(2, 4, 75)
        self.assertEqual(aggregate(*rows).count, 7)
        for access, reason in (
            (ChannelAccess(SEARCH, "unknown", RETAIN_UNTIL), "access_unknown"),
            (ChannelAccess(SEARCH, "revoked", RETAIN_UNTIL), "access_revoked"),
            (ChannelAccess(SEARCH, "paid", RETAIN_UNTIL), "access_paid"),
            (ChannelAccess(SEARCH, "allowed", NOW), "retention_unavailable"),
            (ChannelAccess(SEARCH, "allowed", NOW - timedelta(seconds=1)), "retention_unavailable"),
            (ChannelAccess(SEARCH, "allowed", None), "retention_unavailable"),
        ):
            with self.subTest(access=access):
                self.assert_pending(aggregate(*rows, access=access), reason)

    def test_all_eight_media_keep_their_own_measure_and_count_additive_days(self):
        examples = (
            ("search_console", "search_clicks", "authorized"),
            ("ga4", "page_views", "authorized"),
            ("posthog", "measurement_events", "authorized"),
            ("cloudflare", "http_requests", "authorized"),
            ("instagram", "post_reactions", "public"),
            ("youtube", "video_views", "authorized"),
            ("line_official", "message_reactions", "authorized"),
            ("x", "post_reactions", "public"),
        )
        for medium, metric, visibility in examples:
            with self.subTest(medium=medium):
                series = replace(
                    SEARCH, medium=medium, metric=metric, visibility=visibility,
                    definition=f"架空の {medium} の {metric} の定義",
                )
                impressions = 7 if medium == "search_console" else None
                first = observed(1, 1, impressions, series=series)
                second = observed(2, 1, impressions, series=series)
                result = aggregate(first, second, first, series=series)
                self.assertEqual(result.count, 2)
                self.assertEqual(result.series, series)
                self.assertEqual(result.observations, (first, second))
                self.assertIsNone(result.reason)

    def test_public_data_still_needs_permission_and_does_not_mix_with_account_data(self):
        public = replace(SEARCH, medium="instagram", metric="post_reactions", visibility="public")
        authorized = replace(public, visibility="authorized")
        first, second = (observed(day, 2, series=public) for day in (1, 2))
        self.assertEqual(aggregate(first, second, series=public).count, 4)
        self.assert_pending(
            aggregate(first, replace(second, series=authorized), series=public), "observation_scope_mismatch",
        )
        self.assert_pending(
            aggregate(first, second, series=public, access=ChannelAccess(public, "unknown", RETAIN_UNTIL)),
            "access_unknown",
        )

    def test_draft_and_disconnected_routes_do_not_produce_measured_counts(self):
        for route in ("draft", "disconnected"):
            with self.subTest(route=route):
                series = replace(SEARCH, route=route)
                rows = tuple(observed(day, 1, 4, series=series) for day in (1, 2))
                self.assert_pending(aggregate(*rows, series=series), route)

    def test_no_market_forecast_or_real_receptions_from_media_values(self):
        for medium, metric, unit, visibility in (
            ("search_console", "market_search_volume", "count", "authorized"),
            ("ga4", "actual_receptions", "count", "authorized"),
            ("cloudflare", "page_views", "count", "authorized"),
            ("posthog", "measurement_events", "count_per_day", "authorized"),
            ("search_console", "search_clicks", "count", "public"),
            ("unknown_medium", "page_views", "count", "authorized"),
        ):
            with self.subTest(medium=medium, metric=metric, unit=unit, visibility=visibility):
                series = replace(SEARCH, medium=medium, metric=metric, unit=unit, visibility=visibility)
                impressions = 25 if metric == "search_clicks" else None
                row = observed(1, 10, impressions, series=series)
                self.assert_pending(aggregate(row, series=series), "unsupported_series")

    def test_malformed_counts_and_missing_search_denominator_are_rejected(self):
        row = observed(1, 1, 4)
        for changes in (
            {"count": True}, {"count": -1}, {"count": 1.5}, {"impressions": None},
            {"impressions": False}, {"impressions": -1}, {"finality": None}, {"state": "missing"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    replace(row, **changes)
        non_search = replace(SEARCH, medium="ga4", metric="measurement_events")
        with self.assertRaises(ValueError):
            replace(row, series=non_search)
