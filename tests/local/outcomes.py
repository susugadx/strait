"""手動で実施した施策の結果を HTTP で記録し、専用 MCP で読み直す。"""

from datetime import datetime
import json
from pathlib import Path
import sys
from uuid import UUID

from actions import INVALID, PERFORMED, allow_actions, check_event, defer, receipt as action_receipt
from folio import _load, configure, save
from lab import fixture, laboratory, uid
from outcome_store import allow as allow_outcomes
from sales import CONFLICT, DENIED, result, same_time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp"))
from smoke import McpClient, check_scope_denials, check_tool_list, expect_rpc_error


def save_implementation(lab, scope):
    draft_request = save(scope)
    saved = result(lab.post("work", draft_request))
    assert saved["revision"] == 1
    allow_actions(lab, scope)
    pending = defer(saved)
    assert result(lab.post("action", pending)) == action_receipt(pending)

    target = {"mode": "revise", "artifact_id": saved["artifact_id"], "revision": 1}
    edited = {**draft_request, "target": target, "request_id": uid(501),
              "draft": {**draft_request["draft"], "body": "架空の説明を改訂した。"}}
    revised = result(lab.post("work", edited))
    assert revised["artifact_id"] == saved["artifact_id"] and revised["revision"] == 2

    performed = {**pending, "request_id": uid(722), "disposition": "accepted",
                 "note": "初版で決めた説明を手動で追加した。", "performed_at": PERFORMED}
    assert result(lab.post("action", performed)) == action_receipt(performed)
    read = {"operation": "read_work", "scope": scope}
    work = result(lab.post("work", read))
    first, second = work["actions"]
    check_event(first, pending)
    check_event(second, performed)
    assert work["outcomes"] == [] and work["can_record_outcome"] is False
    assert {draft["revision"] for draft in work["drafts"]} == {1, 2}
    assert all(draft["artifact_id"] == saved["artifact_id"] for draft in work["drafts"])
    return second["implementation_id"], work


def observation(scope, implementation):
    return {
        "operation": "record_outcome", "scope": scope, "request_id": uid(741),
        "implementation_id": implementation, "outcome_id": uid(751), "expected_revision": 0,
        "metric": "visits" if scope["purpose"] == "acquisition" else "receptions",
        "period": {"start_at": PERFORMED, "end_at": "2025-02-03T10:00:00+09:00", "time_zone": "+09:00"},
        "observation_status": "not_collected", "finality": None, "value": None,
        "note": "架空の集計が届く前の記録。",
    }


def correction(first):
    return {**first, "request_id": uid(742), "expected_revision": 1, "observation_status": "observed",
            "finality": "final", "value": 0, "note": "架空の集計で0件と確認した。"}


def receipt(request, revision):
    keys = ("operation", "scope", "request_id", "implementation_id", "outcome_id")
    return {"status": "ok", "result": {**{key: request[key] for key in keys}, "revision": revision}}


def read_both(lab, client, read):
    web = result(lab.post("work", read))
    assert client.read_work(read["scope"]) == {
        "status": "ok", "result": {**web, "can_record_action": False, "can_record_outcome": False},
    }
    return web


def check_event_fields(event, request, revision):
    keys = ("implementation_id", "outcome_id", "metric", "period", "observation_status", "finality", "value", "note")
    kind = "other" if request["scope"]["purpose"] == "acquisition" else "supported_business_result"
    expected = {**{key: request[key] for key in keys}, "revision": revision, "kind": kind,
                "source_revision": 1, "unit": "count"}
    refs = {"measurement_run_id", "source_id", "observed_at"}
    assert set(event) == set(expected) | refs
    assert all(event[key] == value and type(event[key]) is type(value) for key, value in expected.items())
    assert UUID(event["measurement_run_id"]).int and UUID(event["source_id"]).int
    assert datetime.fromisoformat(event["observed_at"]) >= datetime.fromisoformat(request["period"]["end_at"])


def rejected_inputs(lab, first, pending):
    for field in first:
        body = {key: value for key, value in first.items() if key != field}
        assert lab.post("outcome", body) == INVALID, field
    for key, value in (("note", '"先行"'), ("purpose", '"sales"'), ("start_at", '"2025-02-01T00:00:00Z"')):
        duplicate = json.dumps(first).replace(f'"{key}":', f'"{key}":{value},"{key}":')
        assert lab.post("outcome", duplicate.encode()) == INVALID, key

    period = first["period"]
    for change in ({"time_zone": "+08:00"}, {"start_at": period["end_at"]},
                   {"start_at": period["start_at"].replace("T", "X")},
                   {"start_at": "0001-01-01T00:00:00+09:00"}):
        assert lab.post("outcome", {**first, "period": {**period, **change}}) == INVALID, change
    for change in ({"expected_revision": -1}, {"observation_status": "observed"},
                   {"value": 0}, {"finality": "final"}):
        assert lab.post("outcome", {**first, **change}) == INVALID, change
    assert lab.post("outcome", {**first, "implementation_id": pending["action_id"]}) == DENIED


def workflow(lab, purpose):
    scope = configure(lab, purpose)
    read = {"operation": "read_work", "scope": scope}
    with McpClient([str(lab.path / "strait-mcp")], env=lab.mcp_env) as client, lab.http():
        client.initialize()
        check_tool_list(client)
        implementation, initial = save_implementation(lab, scope)
        first = observation(scope, implementation)
        assert read_both(lab, client, read) == initial
        assert lab.post("outcome", first) == DENIED
        allow_outcomes(lab, purpose)
        rejected_inputs(lab, first, initial["actions"][0])
        assert read_both(lab, client, read) == {**initial, "can_record_outcome": True}

        assert same_time(lab, "outcome", first) == receipt(first, 1)["result"]
        before = read_both(lab, client, read)
        original, = before["outcomes"]
        check_event_fields(original, first, 1)
        assert before == {**initial, "outcomes": [original], "can_record_outcome": True}

        second = correction(first)
        assert lab.post("outcome", second) == receipt(second, 2)
        assert lab.post("outcome", second) == receipt(second, 2)
        assert lab.post("outcome", first) == receipt(first, 1)
        assert lab.post("outcome", {**second, "value": 1}) == CONFLICT
        assert lab.post("outcome", {**second, "request_id": save(scope)["request_id"]}) == CONFLICT
        assert lab.post("outcome", {**second, "request_id": uid(743)}) == CONFLICT
        after = read_both(lab, client, read)
        again, revised = after["outcomes"]
        assert again == original
        check_event_fields(revised, second, 2)
        for key in ("measurement_run_id", "source_id"):
            assert revised[key] != original[key]
        assert after == {**before, "outcomes": [original, revised]}
        print(f"PASS: {purpose} 保留を経て旧版で実施した施策に HTTP で結果を記録し、MCP で未取得と確定0件の各版を読める")

        sibling = "client_operations" if purpose == "acquisition" else "acquisition"
        assert lab.post("outcome", {**first, "scope": {**scope, "purpose": sibling}}) == DENIED
        check_scope_denials(client, scope)
        args = {key: value for key, value in second.items() if key != "operation"}
        expect_rpc_error(client.request("tools/call", {"name": "record_outcome", "arguments": args}), -32602)

        lab.sql("DELETE FROM strait_lab.outcome_grants")
        assert lab.post("outcome", second) == DENIED
        assert read_both(lab, client, read) == {**after, "can_record_outcome": False}
        lab.sql("DELETE FROM strait.work_grants WHERE entry='web' AND operation='read_work' AND purpose=:'purpose'",
                "-v", "purpose=" + purpose)
        assert lab.post("work", read) == DENIED
        audit = "SELECT count(*) FROM strait.access_audit WHERE entry='web' AND NOT allowed"
        denied = int(lab.sql(audit))
        assert lab.post("outcome", first) == DENIED
        assert int(lab.sql(audit)) == denied + 1
        assert result(client.read_work(scope))["outcomes"] == after["outcomes"]
        lab.sql("DELETE FROM strait.work_grants WHERE entry='mcp' AND purpose=:'purpose'",
                "-v", "purpose=" + purpose)
        assert client.read_work(scope) == DENIED
        assert lab.sql("SELECT count(*) FROM strait.outcomes") == "2"
        print(f"PASS: {purpose} 不正入力・競合・別業務・MCP からの書込みを拒否し、接続中の許諾撤回を確認")


def measurement_definition_change(lab):
    scope = configure(lab, "client_operations")
    with lab.http():
        implementation, _ = save_implementation(lab, scope)
        first = observation(scope, implementation)
        allow_outcomes(lab, scope["purpose"])
        assert lab.post("outcome", first) == receipt(first, 1)
        changed = {**fixture("report/corrected"), "event_definition": "架空の別のイベント"}
        _load(lab, scope, 2, changed)
        counts = """
            SELECT (SELECT count(*) FROM strait.outcomes),
                   (SELECT count(*) FROM strait_lab.outcome_receipts),
                   (SELECT count(*) FROM strait.work_runs WHERE is_measurement),
                   (SELECT count(*) FROM strait.source_revisions)
        """
        baseline = lab.sql(counts)
        assert baseline.split("|")[:3] == ["1", "1", "1"]
        assert lab.post("outcome", correction(first)) == lab.post("outcome", first) == INVALID
        assert lab.sql(counts) == baseline
        print("PASS: 顧客運用で計測定義が変わると結果訂正を取り消し、旧要求の再送も拒否する")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    for purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as instance:
            workflow(instance, purpose)
    with laboratory(sys.argv[1]) as instance:
        measurement_definition_change(instance)
