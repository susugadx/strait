from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from strait_analysis import Evidence, Scope
from strait_analysis.purchase_evidence import Extraction, Fact, PurchaseAccess
from strait_analysis.purchase_review import Finding, Material, purchase_review


WORK = Scope("example", "exploration", "trip", "JP")
OPTION = Evidence("practice-room", 1)
NOW = datetime(2026, 6, 8, tzinfo=timezone.utc)
THEN = NOW - timedelta(days=1)
TASKS = ("空室検索", "夜間予約")
PAID = Fact("payment", "buyer", "練習室の予約支援", "paid_trial", observed_at=THEN)
FREE = Finding("search", TASKS[0], "free_covers", "無料の空室表で検索できた", THEN)
GAP = Finding("booking", TASKS[1], "free_gap", "無料の空室表では夜間の予約ができなかった", THEN)
COST = Finding("updates", TASKS[1], "upkeep_burden", "毎晩の空室更新に人件費がかかった", THEN)


def material(name, *findings, revision=1, facts=(), indirect=False):
    def groups(items):
        return (frozenset(), frozenset(items)) if indirect else (frozenset(items), frozenset())

    return Material(Extraction(WORK, OPTION, Evidence(name, revision), *groups(facts)), *groups(findings))


def access(*rows, history=()):
    current = frozenset(row.extraction.source for row in rows)
    allowed = current.union(row.extraction.source for row in history)
    return PurchaseAccess(WORK, OPTION, NOW, NOW + timedelta(hours=1), current, allowed)


def review(*rows, grant=None, tasks=TASKS):
    return purchase_review(WORK, OPTION, tasks, rows, now=NOW, check=lambda *_: grant or access(*rows))


class PurchaseReviewTests(unittest.TestCase):
    def test_room_payment_then_narrow_defer_and_reconsider(self):
        account = material("account", facts=(PAID,))
        initial = review(account)
        self.assertEqual(initial.proposed_tasks, TASKS)
        self.assertEqual(initial.report.buyers, {"buyer"})
        self.assertIn("料金を提示", initial.tasks[1].next_checks[-1])

        free = material("test", FREE, GAP)
        narrow = review(account, free)
        self.assertEqual(narrow.proposed_tasks, ("夜間予約",))
        self.assertEqual(narrow.tasks[0].defer_reasons[0].finding, FREE)
        self.assertIn("完了できない", narrow.tasks[0].reconsider_when[0])
        self.assertIn("部分だけ", narrow.tasks[1].next_checks[0])

        cost = material("log", COST)
        deferred = review(account, free, cost)
        self.assertEqual(deferred.proposed_tasks, ())
        self.assertEqual(deferred.tasks[1].defer_reasons[0].finding, COST)
        self.assertIn("維持費", deferred.tasks[1].reconsider_when[0])
        self.assertIn("対象を絞って", deferred.tasks[1].next_checks[1])

        changed = replace(COST, kind="upkeep_eased", detail="夜間枠だけの更新で工数が減った", observed_at=NOW)
        update = material("log", changed, revision=2)
        grant = access(account, free, update, history=(cost,))
        later = review(update, account, cost, free, grant=grant)
        self.assertEqual(later.proposed_tasks, ("夜間予約",))
        self.assertEqual(later.tasks[1].reconsider_when, ())
        self.assertEqual(later.tasks[1].observations[-1].direct_sources, {Evidence("log", 2)})
        self.assertEqual(later.tasks[1].observations[-1].finding, changed)
        self.assertEqual(later.report.payments, initial.report.payments)
        self.assertEqual(deferred.proposed_tasks, ())

    def test_reposts_and_renewal_do_not_multiply_observations_or_buyers(self):
        copies = tuple(material(f"copy{i}", FREE, facts=(PAID,), indirect=True) for i in range(3))
        indirect = review(*copies)
        self.assertEqual(indirect.proposed_tasks, TASKS)
        self.assertEqual(indirect.report.payments, ())
        self.assertIn("実際の決済", indirect.tasks[0].next_checks[-1])
        self.assertFalse(indirect.tasks[0].observations[0].confirmed)
        renewal = replace(PAID, kind="renewal", original_id="renewal")
        original = material("direct", FREE, facts=(PAID, renewal))
        result = review(original, *copies, original)
        self.assertEqual(result, review(*reversed(copies), original))
        self.assertEqual(len(result.report.payments), 2)
        self.assertEqual(result.report.buyers, {"buyer"})
        row, = result.tasks[0].defer_reasons
        self.assertEqual(len(row.sources), 4)
        self.assertEqual(row.direct_sources, {Evidence("direct", 1)})

    def test_undated_observations_and_unconfirmed_payment_are_not_filled_in(self):
        row = material("note", replace(COST, observed_at=None), facts=(replace(PAID, observed_at=None),))
        result = review(row)
        self.assertEqual(result.proposed_tasks, TASKS)
        self.assertIsNone(result.tasks[1].observations[0].finding.observed_at)
        self.assertIn("観測時点", result.tasks[1].next_checks[0])
        self.assertIn("内訳", result.tasks[1].next_checks[-1])
        self.assertEqual(len(result.report.payments), 1)
        self.assertEqual(review().tasks[0].observations, ())

    def test_independent_conflicts_require_comparison_not_a_newest_wins_rule(self):
        first = material("one", FREE, COST)
        other_free = replace(GAP, observation_id="other-search", task=TASKS[0], observed_at=NOW)
        other_cost = replace(COST, observation_id="other-cost", kind="upkeep_eased", detail="更新費が減った")
        second = material("two", other_free, other_cost)
        result = review(first, second)
        self.assertEqual(result, review(second, first))
        self.assertIn("利用条件", result.tasks[0].next_checks[0])
        self.assertIn("再測定", result.tasks[1].next_checks[1])
        self.assertTrue(all(len(row.observations) == 2 and not row.defer_reasons for row in result.tasks))

    def test_missing_or_withdrawn_correction_never_restores_the_old_reason(self):
        old, clear = material("source", COST), material("source", revision=2)
        grant = access(clear, history=(old,))
        with self.assertRaises(ValueError):
            review(old, grant=grant)
        self.assertEqual(review(old, clear, grant=grant).tasks[1].observations, ())
        for denied in (access(clear), replace(grant, current=frozenset()), replace(grant, valid_until=NOW)):
            with self.assertRaises(PermissionError):
                review(old, clear, grant=denied)

    def test_recheck_permission_per_call_without_revealing_errors(self):
        row = material("note", FREE)
        calls = []

        def check(scope, option, now):
            calls.append((scope, option, now))
            if len(calls) == 1:
                return access(row)
            raise OSError("private")

        purchase_review(WORK, OPTION, TASKS, (row,), now=NOW, check=check)
        with self.assertRaises(PermissionError) as failure:
            purchase_review(WORK, OPTION, TASKS, (row,), now=NOW, check=check)
        self.assertNotIn("private", str(failure.exception))
        self.assertEqual(calls, [(WORK, OPTION, NOW)] * 2)

    def test_other_work_or_option_version_is_rejected(self):
        row = material("source", COST)
        for wrong in (replace(row.extraction, scope=replace(WORK, work_id="other")),
                      replace(row.extraction, option=Evidence("practice-room", 2))):
            with self.assertRaises(ValueError):
                review(replace(row, extraction=wrong))

    def test_conflicting_extraction_or_observation_and_invalid_task(self):
        row = material("source", FREE)
        for bad in (material("source"), material("other", replace(FREE, detail="different")),
                    material("other", replace(GAP, observed_at=NOW + timedelta(seconds=1))),
                    material("other", replace(COST, task="other"))):
            with self.assertRaises(ValueError):
                review(row, bad)
        for tasks in ((), TASKS * 2, (" ",)):
            with self.assertRaises(ValueError):
                review(row, tasks=tasks)
        with self.assertRaises(ValueError):
            replace(row, indirect=row.direct)
        with self.assertRaises(ValueError):
            replace(COST, observed_at=NOW.replace(tzinfo=None))
