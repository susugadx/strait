"""HTTP で記録した観測を期間目標と照合し、専用 MCP から保存版を再確認する。"""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
import sys
from unittest import TestCase

from folio import configure
from lab import laboratory, uid
from outcomes import McpClient, allow_outcomes, check_event_fields, observation, read_both, receipt, save_implementation
from sales import DENIED, result

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analysis"))
from strait_analysis.effects import Execution
from strait_analysis.file_effects import issue_file_plan
from strait_analysis.file_forecast import EvaluationPermission
from strait_analysis.file_metrics import FileReport, parse_file_report
from strait_analysis.observations import Evidence, Period, Scope
from strait_analysis.outcome_review import Target, compare
from strait_analysis.recorded_effects import FileImplementation, review_recorded_file


EVIDENCE_FIELDS = ("source_id", "source_revision", "measurement_run_id", "observed_at")


def record_and_compare(lab, read, target, request, revision, status):
    assert lab.post("outcome", request) == receipt(request, revision)
    work = result(lab.post("work", read))
    event, = (
        row for row in work["outcomes"]
        if (row["outcome_id"], row["revision"]) == (request["outcome_id"], revision)
    )
    check_event_fields(event, request, revision)
    decision = compare(target, work)
    assert decision.target == target
    assert (decision.revision, decision.status, decision.value, decision.finality) == (
        revision, status, request["value"], request["finality"],
    )
    assert tuple(getattr(decision, key) for key in EVIDENCE_FIELDS) == tuple(event[key] for key in EVIDENCE_FIELDS)
    return decision


def file_reviews(scope, action, read_http):
    """実施記録の読取は各入口を使う。UTC 日次のファイルとその許可・時計は架空。"""
    target = Scope(**scope, region="JP")
    proposal = Evidence(action["artifact_id"], action["revision"])
    implementation = action["implementation_id"]
    attempted = datetime.fromisoformat(action["performed_at"]).astimezone(UTC)
    recorded = datetime.fromisoformat(action["recorded_at"]).astimezone(UTC)
    issued_at = datetime(2025, 2, 1, 0, 30, tzinfo=UTC)
    old = FileReport(
        target, "架空のサイト", "search_console", Period(date(2025, 1, 29), date(2025, 1, 31)), "先月",
    )
    new = replace(old, period=Period(date(2025, 2, 2), date(2025, 2, 3)), source_id="今月")
    acquired = max(recorded, datetime(2025, 2, 4, tzinfo=UTC))

    def permit(when):
        def allowed(report, operation):
            if report not in (old, new):
                return None
            return EvaluationPermission(report, operation, when, acquired + timedelta(days=4), "架空サイト全体・UTC")
        return allowed

    def parse(report, csv, revision, loaded):
        return parse_file_report(
            report, "Date,Clicks\n" + csv, revision=revision, acquired_at=loaded,
            available_at=loaded, finality="final", allowed=permit(loaded),
        )

    training = parse(old, "2025-01-29,10\n2025-01-30,20\n2025-01-31,30", 1, issued_at)
    plan = issue_file_plan(
        old, [training], new, proposal=proposal, goal=23,
        now=issued_at, allowed=permit(issued_at),
    )
    binding = FileImplementation(
        plan, implementation, lambda requested: result(read_http()) if requested == target else None,
        lambda: datetime.now(UTC),
    )
    assert binding.recorded_at == recorded
    first = max(binding.read_at, acquired)
    second = first + timedelta(days=1)
    now = second + timedelta(days=1)
    execution = Execution(target, proposal, Evidence(implementation, 1), first, "implemented",
                          attempted, "季節性は未確認", "他施策は未確認")
    days = "2025-02-02,20\n2025-02-03,"
    original = parse(new, days + "0", 1, acquired)
    corrected = parse(new, days + "5", 2, second)

    def check(read, denied=False):
        def current(requested):
            assert requested == target
            response = read()
            if response == DENIED:
                return None
            return result(response)

        def score(cutoff, history, pin=None):
            return review_recorded_file(
                binding, replace(execution, as_of=cutoff), history, now=now,
                read_work=current, allowed=permit(now), actual_evidence=pin,
            )

        def untouched():
            raise AssertionError("閲覧不可または受付前に実績を参照した")
            yield

        if denied:
            with TestCase().assertRaises(PermissionError):
                score(first, untouched())
            return
        with TestCase().assertRaises(ValueError):
            score(recorded - timedelta(microseconds=1), untouched())
        with TestCase().assertRaises(ValueError):
            score(binding.read_at - timedelta(microseconds=1), untouched())
        for cutoff, revision, expected, status in (
            (first, 1, 20, "below_goal"), (second, 2, 25, "achieved"), (first, 1, 20, "below_goal"),
        ):
            checked = score(cutoff, [corrected, original, original])
            assert checked.recorded_at == recorded
            assert checked.binding.implementation_id == implementation
            assert checked.result.review.plan.prediction is plan.plan.prediction
            assert checked.result.actuals.evidence == Evidence(new.source_id, revision)
            assert (checked.result.review.outcome, checked.result.review.status) == (expected, status)
        saved = score(second, [corrected, original], original.evidence).result
        assert saved.actuals.evidence == original.evidence
        assert saved.review.outcome == 20 and saved.review.status == "below_goal"

    return check


def workflow(lab, purpose):
    scope = configure(lab, purpose)
    read = {"operation": "read_work", "scope": scope}
    with lab.http():
        implementation, work = save_implementation(lab, scope)
        first = observation(scope, implementation)
        performed = work["actions"][1]
        # 施策を実施した原稿の初版と、観測前の目標を固定する。
        target = Target(
            **scope, artifact_id=performed["artifact_id"], revision=1,
            implementation_id=implementation, outcome_id=first["outcome_id"],
            metric=first["metric"], **first["period"], goal=1,
        )
        check_file = file_reviews(scope, performed, lambda: lab.post("work", read))
        check_file(lambda: lab.post("work", read))
        waiting = compare(target, work)
        assert waiting.target == target and waiting.status == "waiting"
        assert all(getattr(waiting, key) is None for key in ("revision", "value", "finality", *EVIDENCE_FIELDS))

        allow_outcomes(lab, purpose)
        missing = record_and_compare(lab, read, target, first, 1, "missing")
        second = {**first, "request_id": uid(742), "expected_revision": 1, "observation_status": "observed",
                  "finality": "provisional", "value": 0, "note": "架空の集計では暫定0件。"}
        provisional = record_and_compare(lab, read, target, second, 2, "below_goal")
        third = {**second, "request_id": uid(743), "expected_revision": 2,
                 "finality": "final", "value": 2, "note": "架空の集計で2件と確定した。"}
        final = record_and_compare(lab, read, target, third, 3, "achieved")

        # 同じ施策・指標・期間でも、後から記録した別の観測を混ぜない。
        separate = {**third, "request_id": uid(744), "outcome_id": uid(752), "expected_revision": 0,
                    "value": 0, "note": "架空の別の観測では確定0件。"}
        other = record_and_compare(lab, read, replace(target, outcome_id=separate["outcome_id"]),
                                   separate, 1, "below_goal")
        assert other.source_id != final.source_id

    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        assert compare(target, read_both(lab, client, read)) == final
        check_file(lambda: client.read_work(scope))
        reopened = result(client.read_work(scope))
        assert compare(target, reopened) == final
        assert compare(target, reopened, revision=1) == missing
        assert compare(target, reopened, revision=2) == provisional
        assert compare(target, reopened, revision=3) == final

        lab.sql("""
            DELETE FROM strait.work_grants
            WHERE business_id=:'business' AND purpose=:'purpose' AND work_id=:'work'
              AND entry IN ('web','mcp') AND operation='read_work';
        """, "-v", "business=" + scope["business_id"], "-v", "purpose=" + scope["purpose"],
                "-v", "work=" + scope["work_id"])
        assert lab.post("work", read) == client.read_work(scope) == DENIED
        check_file(lambda: lab.post("work", read), denied=True)
        check_file(lambda: client.read_work(scope), denied=True)

    print(f"PASS: {purpose} HTTP の待ち・未取得・暫定0件・確定2件、MCP での再訪と観測版、閲覧の撤回")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    for purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as instance:
            workflow(instance, purpose)
