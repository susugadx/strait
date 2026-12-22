from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
import unittest

from strait_analysis.file_metrics import FilePermission, FileReport, parse_file_report, read_file_report
from strait_analysis.indicators import summarize
from strait_analysis.observations import Evidence, Period, Scope, Series, Snapshot


START = date(2026, 5, 1)
SECOND = date(2026, 5, 2)
END = date(2026, 5, 3)
ACQUIRED = datetime(2026, 5, 4, 10, tzinfo=UTC)
LOADED = ACQUIRED + timedelta(hours=1)
LATER = LOADED + timedelta(days=1)
REPORT = FileReport(
    Scope("sample-business", "acquisition", "sample-work", "JP"),
    "sample-site", "search_console", Period(START, END), "sample-search-report",
)

SEARCH = """day,kind,detail,search_clicks
2026-05-02,total,,0
2026-05-01,detail,"sample, query",4
2026-05-01,total,,9
2026-05-03,total,,
2026-05-01,detail,other query,
"""
CORRECTED = """day,kind,detail,search_clicks
2026-05-01,total,,6
2026-05-01,detail,new query,6
2026-05-02,total,,
"""


def permission(report, operation):
    return FilePermission(report, operation, LATER, LATER + timedelta(days=30))


def allow_report(candidate, operation):
    return permission(REPORT, operation) if candidate == REPORT else None


def parse(text=SEARCH, *, report=REPORT, **changes):
    options = {
        "revision": 1,
        "acquired_at": ACQUIRED,
        "available_at": LOADED,
        "finality": "final",
        "allowed": allow_report,
    }
    return parse_file_report(report, text, **(options | changes))


class FileMetricsTests(unittest.TestCase):
    def test_restored_rows_match_a_replayed_file_in_any_valid_order(self):
        entries = (
            parse(),
            parse("Date,Clicks,Impressions\n2026-05-02,0,0\n2026-05-01,9,12"),
            parse("day,kind,detail,search_clicks\n2026-05-02,detail,a,1\n2026-05-01,detail,b,"),
        )
        for original in entries:
            restored = replace(
                original, totals=original.totals[::-1], details=original.details[::-1],
                site_impressions=original.site_impressions[::-1],
            )
            self.assertEqual(restored, original)
            for history in ((original, restored), (restored, original)):
                self.assertEqual(read_file_report(REPORT, history, as_of=LOADED, allowed=allow_report), original)
        first, second = entries[1].totals
        self.assertEqual([first.day, second.day], [START, SECOND])
        changed = replace(entries[1], totals=(replace(first, value=8), second))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            read_file_report(REPORT, (entries[1], changed), as_of=LOADED, allowed=allow_report)

    def test_zero_padding_does_not_change_daily_counts_or_bypass_the_limit(self):
        zeroes = "0" * 5000
        header = "Date,Clicks,Impressions\n2026-05-01,"
        for value in (0, 1, 2**63 - 1):
            with self.subTest(value=value):
                self.assertEqual(parse(f"{header}{zeroes}{value},{zeroes}"), parse(f"{header}{value},0"))
        for bad in (str(2**63), "1" * 5000):
            with self.assertRaisesRegex(ValueError, "count outside"):
                parse(f"{header}{zeroes}{bad},1")
        for bad in ("+1", "１", " ", "1.0", "-0"):
            with self.assertRaisesRegex(ValueError, "nonnegative"):
                parse(f"{header}{zeroes}{bad},1")

    def test_binary_report_and_current_permission_are_checked_before_reading(self):
        class ShortReads(BytesIO):
            def read(self, size):
                return super().read(min(size, 7))

        loaded = parse(ShortReads(SEARCH.encode()))
        partial = BytesIO(SEARCH.encode())
        partial.seek(1)
        with self.assertRaisesRegex(ValueError, "offset zero"):
            parse(partial)
        self.assertEqual(loaded, parse())
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            parse(BytesIO(b"Date,Clicks\n\xff"))
        with self.assertRaisesRegex(ValueError, "bounded"):
            parse(BytesIO(b"Date,Clicks\n\x00"))
        for checked, end in ((LATER, LATER), (LATER, LOADED), (LATER, None)):
            with self.subTest(checked=checked, end=end):
                def expired(report, operation):
                    return FilePermission(report, operation, checked, end)

                stream = BytesIO(SEARCH.encode())
                with self.assertRaises(PermissionError):
                    parse(stream, allowed=expired)
                self.assertEqual(stream.tell(), 0)
                with self.assertRaises(PermissionError):
                    read_file_report(REPORT, (loaded,), as_of=LOADED, allowed=expired)

    def test_wrong_operation_and_other_report_do_not_authorize_a_read(self):
        loaded = parse()
        for grant in (permission(REPORT, "import"),
                      permission(replace(REPORT, target_id="another-property"), "read")):
            with self.assertRaises(PermissionError):
                read_file_report(REPORT, (loaded,), as_of=LOADED, allowed=lambda *_: grant)

    def test_totals_and_partial_details_stay_separate_with_measured_zero(self):
        loaded = parse()
        self.assertEqual(
            [(row.day, row.state, row.value) for row in loaded.totals],
            [(START, "measured", 9), (SECOND, "measured", 0), (END, "missing", None)],
        )
        self.assertEqual(
            [(row.series.term, row.state, row.value) for row in loaded.details],
            [("query:other query", "missing", None), ("query:sample, query", "measured", 4)],
        )
        self.assertEqual(loaded.acquired_at, ACQUIRED)
        self.assertEqual(loaded.available_at, LOADED)
        self.assertTrue(all(row.evidence == Evidence(REPORT.source_id, 1) for row in loaded.totals))
        total_series = loaded.totals[0].series
        self.assertEqual((total_series.metric, total_series.unit), ("search_clicks", "count"))
        snapshot = Snapshot(REPORT.scope, total_series, REPORT.period, LOADED, loaded.totals)
        self.assertEqual([row.value for row in snapshot.measured], [9, 0])
        summary = summarize(snapshot)
        self.assertEqual((summary.measured_count, summary.missing_count, summary.mean), (2, 1, 4.5))

    def test_ga4_detail_shape_keeps_page_views_separate_from_search_clicks(self):
        ga4 = replace(REPORT, medium="ga4", source_id="sample-ga4-report")
        loaded = parse(
            "day,kind,detail,page_views\n2026-05-01,total,,15\n2026-05-01,detail,/sample,7\n",
            report=ga4,
            allowed=lambda candidate, operation: permission(ga4, "import"),
        )
        self.assertEqual(loaded.totals[0].series.metric, "page_views")
        self.assertEqual(loaded.totals[0].value, 15)
        self.assertEqual(loaded.details[0].series.term, "page:/sample")
        self.assertEqual(loaded.details[0].value, 7)

    def test_short_daily_formats_accept_only_the_matching_metric(self):
        ga4 = replace(REPORT, medium="ga4", source_id="sample-ga4-report")
        for report, header, metric in (
            (REPORT, "日付,クリック数", "search_clicks"),
            (REPORT, "Date,Clicks", "search_clicks"),
            (ga4, "日付,表示回数", "page_views"),
            (ga4, "Date,Views", "page_views"),
        ):
            with self.subTest(header=header):
                loaded = parse(
                    f"\ufeff{header}\r\n2026-05-01,12\r\n2026-05-02,\r\n",
                    report=report,
                    allowed=lambda candidate, operation: permission(report, "import"),
                    finality="provisional",
                )
                self.assertEqual(loaded.details, ())
                self.assertEqual(
                    [(row.day, row.series.metric, row.value, row.finality) for row in loaded.totals],
                    [(START, metric, 12, "provisional"), (SECOND, metric, None, None)],
                )
        with self.assertRaisesRegex(ValueError, "columns"):
            parse("Date,Views\n2026-05-01,21\n")

    def test_daily_site_impressions_stay_separate_from_clicks_and_page_views(self):
        for header in ("Date,Clicks,Impressions", "日付,クリック数,表示回数"):
            with self.subTest(header=header):
                text = f"{header}\n2026-05-03,,0\n2026-05-02,0,\n2026-05-01,7,210\n"
                loaded = parse(BytesIO(text.encode()), finality="provisional")
                self.assertEqual([row.value for row in loaded.totals], [7, 0, None])
                self.assertEqual([row.value for row in loaded.site_impressions], [210, None, 0])
                self.assertEqual(loaded.details, ())
                for clicks, shown in zip(loaded.totals, loaded.site_impressions, strict=True):
                    self.assertEqual(shown.day, clicks.day)
                    self.assertEqual(shown.series, replace(clicks.series, metric="site_impressions"))
                    self.assertEqual(shown.evidence, clicks.evidence)
                    self.assertEqual(shown.finality, None if shown.value is None else "provisional")
                ga4 = replace(REPORT, medium="ga4", source_id="page-views")
                with self.assertRaisesRegex(ValueError, "columns"):
                    parse(text, report=ga4, allowed=permission)

    def test_site_impressions_must_match_the_file_and_the_days_of_its_clicks(self):
        loaded = parse("Date,Clicks,Impressions\n2026-05-01,5,40\n2026-05-02,0,0\n")
        first, second = loaded.site_impressions
        for rows in (
            (first,), (first, first), (second, first), loaded.totals,
            (replace(first, finality="provisional"), second),
            (replace(first, series=replace(first.series, term="target:other")), second),
            (replace(first, evidence=Evidence(REPORT.source_id, 2)), second),
            (replace(first, value=-1), second),
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                replace(loaded, site_impressions=rows)
        for fields in ("1,-1", "2,1%", "1", "1,20,5%"):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                parse(f"Date,Clicks,Impressions\n2026-05-01,{fields}\n")

    def test_new_click_file_cannot_inherit_historic_site_impressions(self):
        old = parse("Date,Clicks,Impressions\n2026-05-01,5,100\n")
        updated = parse("Date,Clicks\n2026-05-01,4\n", revision=2, available_at=LATER)
        history = (old, updated, old)
        earlier = read_file_report(REPORT, history, as_of=LOADED, allowed=allow_report)
        latest = read_file_report(REPORT, history, as_of=LATER, allowed=allow_report)
        self.assertEqual(earlier.site_impressions[0].value, 100)
        self.assertEqual(latest.totals[0].value, 4)
        self.assertEqual(latest.site_impressions, ())
        changed = parse("Date,Clicks,Impressions\n2026-05-01,5,90\n")
        with self.assertRaisesRegex(ValueError, "conflicting file report revision"):
            read_file_report(REPORT, (old, changed), as_of=LOADED, allowed=allow_report)

    def test_missing_total_does_not_turn_detail_into_a_total(self):
        for total in ("", "2026-05-01,total,,\n"):
            with self.subTest(total=total):
                loaded = parse(
                    "day,kind,detail,search_clicks\n" + total + "2026-05-01,detail,sample,4\n"
                )
                self.assertEqual(loaded.details[0].value, 4)
                if total:
                    self.assertEqual([(row.state, row.value) for row in loaded.totals], [("missing", None)])
                else:
                    self.assertEqual(loaded.totals, ())

    def test_duplicate_details_and_totals_or_details_exceeding_total_hold_the_file(self):
        pairs = (
            ("2026-05-01,total,,9\n", "duplicate daily total"),
            ('2026-05-01,detail,"sample, query",4\n', "duplicate daily detail"),
            ("2026-05-01,detail,new query,6\n", "details exceed daily total"),
            ("2026-05-02,detail,new query,1\n", "details exceed daily total"),
        )
        self.assertEqual(parse().totals[0].value, 9)
        for additional, error in pairs:
            with self.subTest(error=error, additional=additional):
                with self.assertRaisesRegex(ValueError, error):
                    parse(SEARCH + additional)

    def test_unsupported_columns_counts_dates_and_malformed_csv_are_held(self):
        for text, error in (
            (SEARCH.replace("search_clicks", "click_rate"), "columns"),
            (SEARCH.replace("total,,9", "total,,9.0"), "integer count"),
            (SEARCH.replace("total,,9", "total,,-1"), "integer count"),
            (SEARCH.replace("total,,9", "total,,9223372036854775808"), "count outside"),
            (SEARCH.replace("2026-05-03", "2026-05-04"), "outside report period"),
            (SEARCH.replace("2026-05-03", "20260503"), "ISO calendar date"),
            (SEARCH.replace('"sample, query"', '"sample, query'), "invalid file report CSV"),
            (SEARCH.replace("total,,9", "total,wrong,9"), "row kind or detail"),
            ("day,kind,detail,search_clicks\n", "no observations"),
            ("x" * 1_048_577, "bounded"),
        ):
            with self.subTest(error=error):
                with self.assertRaisesRegex(ValueError, error):
                    parse(text)

    def test_quotes_must_start_a_field_and_escaped_quotes_stay_in_the_detail(self):
        for broken in ('bad"query', 'bad""query', 'bad"', ' "query"'):
            text = SEARCH.replace("other query", broken)
            with self.subTest(detail=broken), self.assertRaisesRegex(ValueError, "invalid file report CSV"):
                parse(BytesIO(text.encode("utf-8-sig")))

        for quoted, expected in (
            ('"bad""query"', 'bad"query'),
            ('"multi,\r\n""quoted"""', 'multi,\r\n"quoted"'),
            ('""""', '"'),
        ):
            text = SEARCH.replace('"sample, query"', quoted)
            with self.subTest(detail=quoted):
                parsed = parse(BytesIO(text.encode("utf-8-sig")))
                self.assertIn("query:" + expected, [item.series.term for item in parsed.details])

    def test_field_size_counts_decoded_characters_and_distinguishes_csv_damage(self):
        for size in (131_072, 131_073):
            for field in ("あ" * size, '"' + '""' * size + '"'):
                text = SEARCH.replace("other query", field)
                with self.subTest(size=size, quoted=field.startswith('"')):
                    if size == 131_072:
                        rows = parse(text).details
                        self.assertEqual(max(len(row.series.term) for row in rows), size + len("query:"))
                    else:
                        with self.assertRaisesRegex(ValueError, "field too long"):
                            parse(text)

    def test_rebuilt_file_keeps_one_finality_across_days_and_dimensions(self):
        measured = parse()
        for kind in ("totals", "details"):
            rows = getattr(measured, kind)
            changed = tuple(replace(row, finality="provisional") if row.value in (0, 4) else row for row in rows)
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "inconsistent measurement finality"):
                replace(measured, **{kind: changed})

        # 各日に片方の指標しかなくても、同じ原本の確度を照合する。
        text = "Date,Clicks,Impressions\n2026-05-01,0,\n2026-05-02,,3\n"
        provisional = parse(text, finality="provisional")
        self.assertEqual(replace(provisional), provisional)
        with self.assertRaisesRegex(ValueError, "inconsistent measurement finality"):
            replace(provisional, site_impressions=parse(text).site_impressions)

    def test_rejects_end_date_acquisition_and_future_acquisition(self):
        self.assertEqual(parse().available_at, LOADED)
        future = LATER + timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError, "in the future"):
            parse(acquired_at=future, available_at=future)
        with self.assertRaisesRegex(ValueError, "in the future"):
            read_file_report(REPORT, (parse(),), as_of=future, allowed=allow_report)
        with self.assertRaisesRegex(ValueError, "after its report period"):
            parse(acquired_at=datetime(2026, 5, 3, 23, 59, tzinfo=UTC))
        with self.assertRaisesRegex(ValueError, "before use"):
            parse(available_at=ACQUIRED - timedelta(seconds=1))
        with self.assertRaisesRegex(ValueError, "UTC timestamp"):
            parse(acquired_at=ACQUIRED.replace(tzinfo=None))

    def test_correction_replaces_file_and_old_exact_replay_does_not_backfill_details(self):
        old = parse()
        new = parse(CORRECTED, revision=2, available_at=LATER)
        history = (new, old, parse())
        before_load = read_file_report(REPORT, history, as_of=ACQUIRED, allowed=allow_report)
        historic = read_file_report(REPORT, history, as_of=LOADED, allowed=allow_report)
        latest = read_file_report(REPORT, history, as_of=LATER, allowed=allow_report)
        self.assertIsNone(before_load)
        self.assertEqual(historic, old)
        self.assertEqual(latest, new)
        self.assertEqual([(row.day, row.value) for row in historic.totals], [(START, 9), (SECOND, 0), (END, None)])
        self.assertEqual([(row.day, row.value) for row in latest.totals], [(START, 6), (SECOND, None)])
        self.assertEqual([row.series.term for row in latest.details], ["query:new query"])
        self.assertEqual(latest.details[0].evidence, Evidence(REPORT.source_id, 2))

    def test_pinned_report_requires_an_available_matching_edition_and_valid_history(self):
        first = parse()
        next_version = parse(CORRECTED, revision=2)
        conflict = parse(CORRECTED.replace(",,6", ",,7"), revision=2)

        def read(history, pin, **changes):
            options = dict(as_of=LOADED, allowed=allow_report, evidence=pin)
            return read_file_report(REPORT, history, **(options | changes))

        for history in ((first, next_version), (next_version, first, first)):
            self.assertEqual(read(history, None), next_version)
            self.assertEqual(read(history, first.evidence), first)
        for invalid in (Evidence(REPORT.source_id, 3), Evidence("another-site", 1), 1):
            with self.assertRaises(ValueError):
                read((first,), invalid)
        with self.assertRaises(ValueError):
            read((first,), first.evidence, as_of=ACQUIRED)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            read((first, next_version, conflict), first.evidence)
        with self.assertRaises(PermissionError):
            read((first,), first.evidence, allowed=lambda *_: None)

    def test_same_revision_with_different_available_contents_holds_read(self):
        old = parse()
        new = parse(CORRECTED, revision=2, available_at=LATER)
        conflicting = parse(CORRECTED.replace(",,6", ",,7"), revision=2, available_at=LATER)
        history = (old, new, conflicting)
        self.assertEqual(read_file_report(REPORT, history, as_of=LOADED, allowed=allow_report), old)
        with self.assertRaisesRegex(ValueError, "conflicting file report revision"):
            read_file_report(REPORT, history, as_of=LATER, allowed=allow_report)

    def test_other_business_or_site_with_the_same_source_id_cannot_mix_into_history(self):
        for foreign in (
            replace(REPORT, scope=replace(REPORT.scope, business_id="another-business")),
            replace(REPORT, target_id="another-site"),
        ):
            with self.subTest(report=foreign):
                other = parse(report=foreign, allowed=lambda candidate, operation: permission(foreign, "import"))
                with self.assertRaisesRegex(ValueError, "scope mismatch"):
                    read_file_report(REPORT, (parse(), other), as_of=LOADED, allowed=allow_report)
                with self.assertRaises(PermissionError):
                    read_file_report(foreign, (other,), as_of=LOADED, allowed=allow_report)

    def test_details_retain_their_property_and_all_rows_retain_the_original_period(self):
        for medium, metric in (("search_console", "search_clicks"), ("ga4", "page_views")):
            report = replace(REPORT, medium=medium)
            other = replace(report, target_id="another-property")
            shorter = replace(report, period=Period(START, SECOND))
            header = f"day,kind,detail,{metric}\n"
            rows = header + "2026-05-01,detail,sample,4\n"
            detail = parse(rows, report=report, allowed=permission)
            total = parse(header + "2026-05-01,total,,9\n", report=report, allowed=permission)
            mixed = parse(rows + "2026-05-01,total,,9\n", report=report, allowed=permission)
            self.assertEqual(read_file_report(report, [mixed], as_of=LOADED, allowed=permission), mixed)
            for original, changed in ((detail, other), (detail, shorter), (total, shorter)):
                with self.subTest(medium=medium, target=changed, detail=bool(original.details)):
                    with self.assertRaises(ValueError):
                        replace(original, report=changed)
            foreign = parse(rows, report=other, allowed=permission)
            with self.assertRaises(ValueError):
                replace(total, details=foreign.details)

        shown = "Date,Clicks,Impressions\n2026-05-01,3,25\n"
        current = parse(shown)
        part = parse(shown, report=replace(REPORT, period=Period(START, SECOND)), allowed=permission)
        with self.assertRaises(ValueError):
            replace(current, site_impressions=part.site_impressions)

    def test_rebuilding_file_rows_rejects_extra_page_dimensions_even_with_matching_names(self):
        @dataclass(frozen=True)
        class PageSeries(Series):
            page: str

        def by_page(row):
            s = row.series
            return replace(row, series=PageSeries(s.term, s.metric, s.unit, s.source, "/practice"))

        paired = parse("Date,Clicks,Impressions\n2026-05-01,3,25\n2026-05-02,4,75\n")
        detailed = parse()
        for original, field in ((paired, "totals"), (paired, "site_impressions"), (detailed, "details")):
            rows = getattr(original, field)
            with self.subTest(field=field), self.assertRaises(ValueError):
                replace(original, **{field: (by_page(rows[0]), *rows[1:])})
        self.assertEqual(sum(row.value for row in replace(paired).totals), 7)

    def test_rebuilding_revision_rejects_mixed_business_or_source_before_read(self):
        valid = parse()
        foreign = replace(REPORT, scope=replace(REPORT.scope, business_id="another-business"))
        other = parse(report=foreign, allowed=permission)
        corrected = parse(CORRECTED, revision=2, available_at=LATER)
        for change in (
            {"totals": other.totals}, {"details": other.details},
            {"details": corrected.details}, {"evidence": corrected.evidence},
            {"evidence": Evidence("another-source", 1)},
            {"available_at": LATER}, {"totals": valid.details},
            {"report": replace(REPORT, medium="ga4")},
            {"report": replace(REPORT, target_id="another-site")},
            {"report": replace(REPORT, period=Period(SECOND, END))},
        ):
            with self.subTest(field=next(iter(change))), self.assertRaises(ValueError):
                replace(valid, **change)
        self.assertEqual(read_file_report(REPORT, [replace(valid)], as_of=LATER, allowed=allow_report), valid)

    def test_rebuilding_revision_checks_the_same_counts_as_an_import(self):
        valid = parse()
        first = valid.totals[0]
        for change in (
            {"totals": (), "details": ()},
            {"totals": valid.totals * 2}, {"details": valid.details * 2},
            {"totals": (replace(first, value=3),)},
            {"totals": (replace(first, value=-1),)},
            {"totals": (replace(first, state="estimated", finality=None),)},
        ):
            with self.subTest(fields=list(change)), self.assertRaises(ValueError):
                replace(valid, **change)

    def test_revocation_blocks_import_and_all_reuse_even_with_old_cutoff(self):
        permitted = {"import", "read"}

        def allowed(candidate, operation):
            return allow_report(candidate, operation) if operation in permitted else None

        loaded = parse(allowed=allowed)
        self.assertEqual(read_file_report(REPORT, (loaded,), as_of=LOADED, allowed=allowed), loaded)
        permitted.remove("import")
        with self.assertRaises(PermissionError):
            parse(allowed=allowed)
        self.assertEqual(read_file_report(REPORT, (loaded,), as_of=LOADED, allowed=allowed), loaded)

        def untouched_history():
            self.fail("history was read after revocation")
            yield loaded

        permitted.clear()
        with self.assertRaises(PermissionError):
            read_file_report(REPORT, untouched_history(), as_of=LOADED, allowed=allowed)
        with self.assertRaises(PermissionError):
            parse("invalid input also stays unread", allowed=allowed)


if __name__ == "__main__":
    unittest.main()
