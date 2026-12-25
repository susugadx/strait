from dataclasses import replace
from datetime import UTC, datetime
from fractions import Fraction
import unittest

from strait_analysis.file_metrics import FilePermission, FileReport
from strait_analysis.observations import Evidence, Period, Scope
from strait_analysis.search_files import RetainedSearchFile, SearchFileAccess, compare_search_file, parse_search_file
from strait_analysis.search_mix import CtrContribution, SelectedTotals, compare_search_mix, reopen_search_mix


def at(day):
    return datetime(2026, 5, day, tzinfo=UTC)


BEFORE = Period(at(1).date(), at(1).date())
AFTER = Period(at(4).date(), at(4).date())
REPORT = FileReport(
    Scope("架空事業", "自社集客", "架空教室", "JP"),
    "架空の教室サイト", "search_console", Period(BEFORE.start, AFTER.end), "架空の原本",
)
PAIRS = (("甲", "/a"), ("乙", "/b"))
HEADER = "day,query,page,search_clicks,search_impressions\n"
BODY = """2026-05-01,甲,/a,90,900
2026-05-01,乙,/b,1,100
2026-05-04,甲,/a,11,100
2026-05-04,乙,/b,18,900
"""
OTHER = "2026-05-01,甲,/b,70,100\n2026-05-04,乙,/a,30,100\n2026-05-02,甲,/a,60,100\n"


def access(report, operation):
    return SearchFileAccess(FilePermission(report, operation, at(10), at(20)), "架空の取得条件")


def parse(body=BODY, report=REPORT, **changes):
    options = dict(revision=1, acquired_at=at(5), available_at=at(6), finality="final",
                   now=at(10), allowed=access)
    return parse_search_file(report, HEADER + body, **(options | changes))


def compare(history, **changes):
    options = dict(pairs=PAIRS, before=BEFORE, after=AFTER, as_of=at(10), now=at(10), allowed=access)
    return compare_search_mix(REPORT, history, **(options | changes))


class SearchMixTests(unittest.TestCase):
    def test_reopen_preserves_order_and_recomputes_the_whole_mix(self):
        old = parse(BODY + OTHER)
        empty = parse("", revision=2, confirmed_empty=True)
        saved = compare([empty, old], pairs=reversed(PAIRS), evidence=old.evidence)
        self.assertIsNone(compare([empty, old]).reversal)
        self.assertTrue(saved.reversal)
        stored = RetainedSearchFile(saved.origin, at(11), old)
        actual = reopen_search_mix(REPORT, saved, now=at(10), allowed=access, read=lambda _: stored)
        self.assertEqual([item.comparison.series.term for item in actual.items], ["乙", "甲"])
        self.assertEqual(actual.contribution, CtrContribution(Fraction(-72, 1000), Fraction(1, 100)))
        with self.assertRaises(ValueError):
            reopen_search_mix(REPORT, replace(saved, reversal=False), now=at(10),
                              allowed=access, read=lambda _: stored)

    def test_reversal_uses_only_selected_pairs_in_one_read_and_keeps_their_basis(self):
        original = parse(BODY + OTHER)
        calls = []

        def grant(report, operation):
            calls.append((report, operation))
            return access(report, operation)

        mix = compare(iter([original, original]), pairs=iter(PAIRS), allowed=grant)
        self.assertEqual(calls, [(REPORT, "read")])
        self.assertEqual(mix, compare([parse()]))
        self.assertEqual(mix.origin, original.imported.origin)
        self.assertEqual(mix.selected_before, SelectedTotals(BEFORE, 91, 1000, Fraction(91, 1000)))
        self.assertEqual(mix.selected_after, SelectedTotals(AFTER, 29, 1000, Fraction(29, 1000)))
        self.assertEqual(mix.ctr_delta, Fraction(-62, 1000))
        self.assertIs(mix.reversal, True)
        self.assertEqual(mix.contribution, CtrContribution(Fraction(-72, 1000), Fraction(1, 100)))
        self.assertEqual(mix.items[0].contribution, CtrContribution(Fraction(-8, 100), Fraction(1, 1000)))
        self.assertEqual(mix.items[1].contribution, CtrContribution(Fraction(8, 1000), Fraction(9, 1000)))
        for item, (query, page) in zip(mix.items, PAIRS, strict=True):
            single = compare_search_file(
                REPORT, [original], query=query, page=page, before=BEFORE, after=AFTER,
                as_of=at(10), now=at(10), allowed=access,
            )
            self.assertEqual(item.comparison, single.comparison)
            self.assertEqual(item.comparison.ctr_delta, Fraction(1, 100))
            self.assertEqual(item.comparison.before.days[0].clicks.evidence, original.evidence)

    def test_reverse_direction_and_unequal_impression_totals(self):
        body = """2026-05-01,甲,/a,11,100
2026-05-01,乙,/b,18,900
2026-05-04,甲,/a,180,1800
2026-05-04,乙,/b,2,200
"""
        mix = compare([parse(body)], pairs=reversed(PAIRS))
        self.assertEqual(mix.items[0].comparison.series.term, "乙")
        self.assertIs(mix.reversal, True)
        self.assertEqual(mix.contribution, CtrContribution(Fraction(72, 1000), Fraction(-1, 100)))
        self.assertEqual(mix.ctr_delta, Fraction(62, 1000))
        self.assertEqual(mix.contribution.allocation + mix.contribution.within, mix.ctr_delta)
        for item in mix.items:
            c = item.comparison
            self.assertEqual(item.contribution.within, c.fixed_ctr_scenario.difference_from_assumed / 2000)
            self.assertEqual(item.contribution.allocation + item.contribution.within,
                             Fraction(c.after.click_count, 2000) - Fraction(c.before.click_count, 1000))

    def test_reversal_requires_strict_opposite_changes_for_every_pair(self):
        for body in (
            BODY.replace("11,100", "10,100"),  # 片方が横ばい
            BODY.replace("11,100", "0,100"),   # 一方だけ改善
            BODY.replace("18,900", "80,900"),  # 計が横ばい
            BODY.replace("18,900", "81,900"),  # 計も改善
        ):
            with self.subTest(body=body):
                mix = compare([parse(body)])
                self.assertIs(mix.reversal, False)
                self.assertEqual(mix.contribution.allocation + mix.contribution.within, mix.ctr_delta)
        single = compare([parse()], pairs=PAIRS[:1])
        self.assertEqual(single.contribution, CtrContribution(Fraction(0), Fraction(1, 100)))
        self.assertIs(single.reversal, False)

    def test_count_totals_wait_independently_of_each_other(self):
        for row, clicks, shown in ((",900", None, 1000), ("18,", 29, None)):
            with self.subTest(row=row):
                mix = compare([parse(BODY.replace("18,900", row))])
                self.assertEqual(mix.selected_after, SelectedTotals(AFTER, clicks, shown, None))
                self.assertEqual(mix.selected_before.ctr, Fraction(91, 1000))
                self.assertIsNone(mix.ctr_delta)
                self.assertIsNone(mix.reversal)
                self.assertIsNone(mix.contribution)
                self.assertIsNotNone(mix.items[0].comparison.fixed_ctr_scenario)
        pending = compare([parse(finality="provisional")])
        self.assertEqual(pending.items[1].comparison.after.days[0].click_count, 18)
        self.assertEqual(pending.selected_after, SelectedTotals(AFTER, None, None, None))
        self.assertIsNone(pending.contribution)

    def test_zero_impressions_keep_counts_but_only_zero_clicks_can_be_pooled(self):
        mix = compare([parse(BODY.replace("18,900", "0,0"))])
        self.assertEqual(mix.selected_after, SelectedTotals(AFTER, 11, 100, Fraction(11, 100)))
        self.assertEqual(mix.ctr_delta, Fraction(19, 1000))
        self.assertIsNone(mix.reversal)
        self.assertIsNone(mix.contribution)
        self.assertTrue(all(item.contribution is None for item in mix.items))
        empty = compare([parse(BODY.replace("18,900", "0,0").replace("11,100", "0,0"))])
        self.assertEqual(empty.selected_after, SelectedTotals(AFTER, 0, 0, None))

        # 同じ組に表示のある別の日があっても、表示0でクリックのある日を隠さない。
        extra = "2026-05-02,甲,/a,0,0\n2026-05-02,乙,/b,0,0\n2026-05-03,甲,/a,0,0\n"
        for n, ctr in ((0, Fraction(29, 1000)), (1, None)):
            mix = compare([parse(BODY + extra + f"2026-05-03,乙,/b,{n},0\n")],
                          before=Period(at(1).date(), at(2).date()), after=Period(at(3).date(), at(4).date()))
            self.assertEqual(mix.selected_after.click_count, 29 + n)
            self.assertEqual(mix.selected_after.ctr, ctr)

    def test_replayed_import_and_revision_are_independent_of_row_order(self):
        original = parse(BODY + OTHER)
        expected = compare([original])
        reversed_rows = original.pairs[::-1]
        imported = replace(original.imported, pairs=reversed_rows)
        for case, rows in (
            ("shared", reversed_rows),
            ("separate", original.pairs[::-1]),
            ("import only", original.pairs),
        ):
            with self.subTest(case=case):
                replay = replace(original, imported=imported, pairs=rows)
                self.assertEqual(compare([original, replay]), expected)
                self.assertEqual(replay, original)

    def test_reordered_import_cannot_hide_changes_outside_the_selection(self):
        original = parse(BODY + OTHER)
        changed = parse(BODY + OTHER.replace("70,100", "71,100"))
        self.assertEqual(compare([changed]), compare([original]))
        with self.assertRaisesRegex(ValueError, "original import"):
            replace(original, imported=replace(original.imported, pairs=changed.pairs[::-1]))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            compare([original, changed])

    def test_whole_file_replay_correction_empty_and_pinned_revision(self):
        old = parse()
        corrected = parse(BODY.removesuffix("2026-05-04,乙,/b,18,900\n"), revision=2, available_at=at(7))
        empty = parse("", revision=3, available_at=at(8), confirmed_empty=True)
        history = [empty, corrected, old, corrected, old]
        self.assertIsNone(compare(history, as_of=at(5)))
        self.assertEqual(compare(history, as_of=at(6)), compare([old], as_of=at(6)))
        self.assertEqual(compare(history, evidence=old.evidence), compare([old]))
        mix = compare(history, as_of=at(7))
        self.assertEqual(mix.origin.evidence, corrected.evidence)
        self.assertEqual(mix.items[0].comparison.after.click_count, 11)
        self.assertIsNone(mix.items[1].comparison.after.days[0].clicks)
        self.assertIsNone(mix.selected_after.click_count)
        self.assertIsNone(mix.contribution)
        latest = compare(history)
        self.assertEqual(latest.origin.evidence, empty.evidence)
        self.assertIsNone(latest.selected_before.impression_count)
        self.assertIsNone(latest.reversal)
        with self.assertRaises(ValueError):
            compare(history, as_of=at(7), evidence=empty.evidence)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            compare([*history, parse(BODY + OTHER)], evidence=empty.evidence)

    def test_current_grant_and_valid_pairs_precede_history_even_for_pinned_reads(self):
        def untouched():
            self.fail("history opened")
            yield

        for entry, selection in ((compare_search_mix, dict(pairs=())), (compare_search_file, dict(query="", page=""))):
            with self.assertRaises(PermissionError):
                entry(REPORT, untouched(), before=BEFORE, after=AFTER, as_of=at(6), now=at(10),
                      allowed=lambda *_: None, evidence=Evidence(REPORT.source_id, 1), **selection)
            with self.assertRaises(ValueError):
                entry(REPORT, untouched(), before=BEFORE, after=AFTER, as_of=at(6), now=at(10),
                      allowed=access, **selection)
        for pairs in ((*PAIRS, PAIRS[0]), (("甲", " /a"),), ("甲乙",)):
            with self.assertRaises(ValueError):
                compare(untouched(), pairs=pairs)
        with self.assertRaises(PermissionError):
            compare(untouched(), evidence=Evidence(REPORT.source_id, 1), allowed=lambda *_: None)

    def test_whole_history_requires_one_target_source_period_and_coverage(self):
        original = parse()
        for different in (
            parse(report=replace(REPORT, target_id="別サイト")),
            parse(report=replace(REPORT, source_id="別原本")),
            parse(report=replace(REPORT, period=Period(at(1).date(), at(5).date())), acquired_at=at(6)),
            parse(allowed=lambda *args: replace(access(*args), coverage_id="別条件")),
        ):
            with self.assertRaises(ValueError):
                compare([original, different], evidence=original.evidence)
        with self.assertRaises(ValueError):
            compare([original], after=BEFORE)
