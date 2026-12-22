"""HTTP で記録した観測を期間目標と照合し、専用 MCP から保存版を再確認する。"""

from dataclasses import replace
from pathlib import Path
import sys

from folio import configure
from lab import laboratory, uid
from outcomes import McpClient, allow_outcomes, check_event_fields, observation, read_both, receipt, save_implementation
from sales import DENIED, result

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analysis"))
from strait_analysis.outcome_review import Target, compare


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

    print(f"PASS: {purpose} HTTP の待ち・未取得・暫定0件・確定2件、MCP での再訪と観測版、閲覧の撤回")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    for purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as instance:
            workflow(instance, purpose)
