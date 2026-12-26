from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest

from strait_analysis import Evidence, Scope
from strait_analysis.purchase_evidence import Amount, Extraction, Fact, PurchaseAccess, purchase_report


WORK = Scope("example", "exploration", "travel", "JP")
OPTION = Evidence("practice-room", 1)
NOW = datetime(2026, 6, 8, tzinfo=timezone.utc)
TRIAL = Fact("payment-A", "buyer-A", "練習室の予約支援", "paid_trial")


def extract(source, *facts, revision=1, direct=True):
    group = frozenset(facts)
    return Extraction(WORK, OPTION, Evidence(source, revision),
                      group if direct else frozenset(), frozenset() if direct else group)


def access(*rows):
    selected = frozenset(row.source for row in rows)
    return PurchaseAccess(WORK, OPTION, NOW, NOW + timedelta(hours=1), selected, selected)


def report(*rows, grant):
    return purchase_report(WORK, OPTION, rows, now=NOW, check=lambda *_: grant)


class PurchaseEvidenceTests(unittest.TestCase):
    def test_one_option_keeps_reposts_and_bundle_separate_from_payments(self):
        notice = Fact("notice-A", "buyer-B", "練習室の手配業務の募集", "notice")
        copies = tuple(extract(f"copy-{i}", notice, direct=False) for i in range(3))
        contract = extract("contract", Fact("bundle-A", "buyer-C", "旅行の手配一式", "bundle"))
        rows = (*copies, contract)
        result = report(*rows, grant=access(*rows))
        self.assertEqual(len(result.transactions), 2)
        self.assertEqual(result.transactions[1].sources, frozenset(row.source for row in copies))
        self.assertEqual(result.payments, ())
        self.assertEqual(result.buyers, frozenset())
        self.assertEqual((result.scope, result.option), (WORK, OPTION))

    def test_distinct_payments_keep_sources_but_count_each_buyer_once(self):
        trial = extract("account", TRIAL)
        copy = extract("article", TRIAL, direct=False)
        renewal = replace(TRIAL, original_id="payment-B", kind="renewal")
        second = replace(TRIAL, original_id="payment-C", buyer_id="buyer-D")
        statement = extract("statement", renewal, second)
        rows = (trial, copy, statement, trial)
        result = report(*rows, grant=access(*rows))
        self.assertEqual(tuple(row.fact for row in result.payments), (TRIAL, renewal, second))
        self.assertEqual(result.buyers, {"buyer-A", "buyer-D"})
        self.assertEqual(result.payments[0].sources, {trial.source, copy.source})
        self.assertEqual(result.payments[0].direct_sources, {trial.source})
        self.assertEqual(result, report(*reversed(rows), grant=access(*rows)))
        self.assertEqual(report(statement, grant=access(statement)).payments[0].fact, renewal)
        another = extract("trial-B", replace(TRIAL, original_id="payment-D"))
        two = report(trial, another, grant=access(trial, another))
        self.assertEqual([row.fact.kind for row in two.payments], ["paid_trial", "paid_trial"])
        self.assertEqual(two.buyers, {"buyer-A"})

    def test_unknown_or_indirect_facts_do_not_establish_a_payment(self):
        unknown = replace(TRIAL, original_id=None)
        partial = extract("notes", unknown, replace(TRIAL, buyer_id=None),
                          replace(TRIAL, original_id="B", subject=None),
                          replace(TRIAL, original_id="C", kind="unknown"))
        copy = extract("review", replace(TRIAL, original_id="D", kind="renewal"), direct=False)
        result = report(copy, partial, grant=access(copy, partial))
        self.assertEqual(result.unidentified, {(partial.source, unknown)})
        self.assertEqual(len(result.transactions), 4)
        self.assertEqual(result.payments, ())
        self.assertEqual(report(grant=access()).reviewed, frozenset())

    def test_revision_replaces_all_facts_even_when_empty(self):
        original = extract("notes", TRIAL)
        correction = extract("notes", replace(TRIAL, kind="bundle"), revision=2)
        cleared = extract("notes", revision=3)
        history = (original, correction, cleared)
        before = report(original, grant=access(original))
        grant = replace(access(correction), allowed=access(original, correction).allowed)
        self.assertEqual(report(correction, original, grant=grant).transactions[0].fact.kind, "bundle")
        result = report(*history, grant=replace(access(cleared), allowed=access(*history).allowed))
        self.assertEqual(result.transactions, ())
        self.assertEqual(result.reviewed, {cleared.source})
        self.assertEqual(before.payments[0].direct_sources, {original.source})

    def test_absent_correction_or_withdrawal_never_revives_old_payment(self):
        old = extract("receipt", TRIAL)
        new = extract("receipt", revision=2)
        both = access(old, new)
        with self.assertRaises(ValueError):
            report(old, grant=replace(access(new), allowed=both.allowed))
        for grant in (both, replace(access(old), allowed=both.allowed),
                      replace(access(new), allowed=access(old).allowed), access(new), access()):
            with self.assertRaises(PermissionError):
                report(old, grant=grant)

    def test_rejects_changed_scope_option_and_expired_or_unknown_access(self):
        row = extract("receipt", TRIAL)
        other = replace(WORK, work_id="other")
        option = replace(OPTION, revision=2)
        grant = access(row)
        for invalid in (None, replace(grant, valid_until=NOW), replace(grant, checked_at=NOW - timedelta(seconds=1)),
                        replace(grant, scope=other), replace(grant, option=option)):
            with self.assertRaises(PermissionError):
                report(row, grant=invalid)
        for invalid in (replace(row, scope=other), replace(row, option=option),
                        replace(row, scope=replace(WORK, business_id="other")),
                        replace(row, option=Evidence("rental", 1))):
            with self.assertRaises(ValueError):
                report(invalid, grant=grant)
        with self.assertRaises(ValueError):
            purchase_report(WORK, None, (), now=NOW, check=lambda *_: grant)

    def test_rechecks_each_call_and_hides_permission_errors(self):
        row = extract("receipt", TRIAL)
        calls = []

        def check(scope, option, now):
            calls.append((scope, option, now))
            if len(calls) == 1:
                return access(row)
            raise RuntimeError("private")

        self.assertEqual(len(purchase_report(WORK, OPTION, (row,), now=NOW, check=check).payments), 1)
        with self.assertRaises(PermissionError) as failure:
            purchase_report(WORK, OPTION, (row,), now=NOW, check=check)
        self.assertNotIn("private", str(failure.exception))
        self.assertEqual(calls, [(WORK, OPTION, NOW)] * 2)

    def test_conflicts_in_source_or_transaction_are_not_resolved_by_order(self):
        row = extract("receipt", TRIAL)
        for conflict in (extract("receipt"), extract("claim", replace(TRIAL, buyer_id="buyer-B")),
                         extract("claim", replace(TRIAL, kind="renewal"))):
            for rows in ((row, conflict), (conflict, row)):
                with self.assertRaises(ValueError):
                    report(*rows, grant=access(*rows))
        with self.assertRaises(ValueError):
            replace(row, indirect=row.direct)
        with self.assertRaises(ValueError):
            replace(TRIAL, original_id=" payment-A")

    def test_seven_stages_keep_details_and_count_only_target_payments(self):
        paid = Amount(Decimal("1200.50"), "JPY", "paid")
        budget = Amount(Decimal("3000"), "JPY", "budget")
        stages = ("complaint", "workaround", "search", "budget", "similar_payment", "paid_trial", "renewal")
        items = (
            Fact("1", None, "予約先が分かりにくい", "complaint", user_role="演奏者"),
            Fact("2", None, "空室を電話で確認", "workaround", burden="毎回30分を要する"),
            Fact("3", None, "予約の代行先を探す", "search"),
            Fact("4", "buyer-A", "予約支援", "budget", decision_role="会計担当", amount=budget),
            Fact("5", "buyer-B", "機材手配", "similar_payment", amount=paid),
            replace(TRIAL, original_id="6", user_role="演奏者", decision_role="運営担当",
                    region="架空の港町", observed_at=NOW, amount=paid),
            replace(TRIAL, original_id="7", kind="renewal"),
        )
        row = extract("survey", *items, revision=2)
        result = report(row, grant=access(row))
        self.assertEqual(tuple(tx.stage for tx in result.transactions), stages)
        self.assertEqual(tuple(tx.fact for tx in result.transactions), items)
        self.assertEqual(result.payments[0].direct_sources, {Evidence("survey", 2)})
        self.assertIsNone(result.payments[1].fact.amount)
        self.assertIsNone(result.transactions[0].fact.region)
        self.assertEqual(len(result.payments), 2)
        self.assertEqual(result.buyers, {"buyer-A"})
        indirect = extract("article", *items, direct=False)
        copies = report(indirect, grant=access(indirect))
        self.assertEqual([tx.stage for tx in copies.transactions], ["unknown"] * 7)
        self.assertEqual(copies.payments, ())

    def test_amount_kinds_do_not_imply_budget_or_payment(self):
        examples = (
            ("discount_request", "requested_price"), ("job", "salary"), ("notice", "advertised"),
            ("award", "award"), ("bundle", "contract"), ("contract", "contract"),
        )
        for kind, meaning in examples:
            with self.subTest(kind=kind):
                amount = Amount(Decimal("1000"), "JPY", meaning)
                row = extract("source", replace(TRIAL, kind=kind, amount=amount))
                result = report(row, grant=access(row))
                self.assertEqual(result.transactions[0].stage, "search" if kind == "notice" else "unknown")
                self.assertEqual(result.transactions[0].fact.amount.meaning, meaning)
                self.assertEqual(result.payments, ())
                for other in ("budget", "similar_payment", "paid_trial", "renewal"):
                    with self.assertRaises(ValueError):
                        replace(TRIAL, kind=other, amount=amount)

    def test_incomplete_evidence_does_not_advance_stage(self):
        incomplete = (
            replace(TRIAL, kind="budget"), replace(TRIAL, kind="workaround"),
            replace(TRIAL, kind="similar_payment", buyer_id=None), replace(TRIAL, subject=None),
            replace(TRIAL, kind="renewal", buyer_id=None),
        )
        for item in incomplete:
            row = extract("notes", item)
            result = report(row, grant=access(row))
            self.assertEqual(result.transactions[0].stage, "unknown")
            self.assertEqual(result.payments, ())

    def test_rejects_invalid_amounts_or_observation_time(self):
        for value in (Decimal("NaN"), Decimal("Infinity"), Decimal("-1"), Decimal("0"), True):
            with self.assertRaises(ValueError):
                Amount(value, "JPY", "paid")
        with self.assertRaises(ValueError):
            replace(TRIAL, observed_at=NOW.replace(tzinfo=None))
        future = extract("tomorrow", replace(TRIAL, observed_at=NOW + timedelta(seconds=1)))
        with self.assertRaises(ValueError):
            report(future, grant=access(future))
