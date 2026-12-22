"""営業提案の保存版に、専用 stdio から架空の接触結果を追記する。"""

from contextlib import contextmanager
import json
from pathlib import Path
import sys
from uuid import UUID

from client import tool_response
from drafts import DUMMY, INVALID, WEB_ACTOR, call_save, connection, grant_actor
from lab import OTHER, SCOPE, fixture, laboratory, packet, uid
from sales import CONFLICT, result
from smoke import DENIED, expect_rpc_error


SAVE = fixture("save_draft.request")
SAVE_ARGS = {key: value for key, value in SAVE.items() if key != "operation"}
READ = fixture("read_work.request")
LIST = {"operation": "list_contacts", "scope": SCOPE}
RECORDED = {"status": "ok", "result": {"recorded": True}}
RECORD = {"STRAIT_MCP_RECORD_CONTACT": "1"}
SAVE_FLAG = {"STRAIT_MCP_SAVE_DRAFT": "1"}


def issue(lab, *, can_record, can_save):
    key = lab.sql("""
        INSERT INTO strait_lab.mcp_issuances(grant_id, can_save, can_record_contact)
        SELECT grant_id, :'save'::boolean, :'record'::boolean
        FROM strait.work_grants
        WHERE actor_id=:'actor' AND business_id=:'business' AND purpose='sales'
          AND work_id=:'work' AND entry='mcp' AND operation='read_work'
        RETURNING issuance
    """, "-v", f"actor={WEB_ACTOR}", "-v", f"business={SCOPE['business_id']}",
        "-v", f"work={SCOPE['work_id']}", "-v", f"save={can_save}", "-v", f"record={can_record}")
    assert UUID(key).int and key != DUMMY and key not in lab.issued
    lab.issued.add(key)
    return key


def sales_connection(lab, key, **settings):
    return connection(lab, STRAIT_MCP_ACTOR=WEB_ACTOR, STRAIT_MCP_ISSUANCE=key, **settings)


def tool_names(client):
    return [tool["name"] for tool in client.list_tools()]


def record(client, arguments):
    return client.request("tools/call", {"name": "record_contact", "arguments": arguments})


@contextmanager
def checked_http(lab):
    with lab.http():
        lab.issued.add(lab.token)
        yield


def checked_web(lab, path, body):
    reply = lab.post(path, body)
    encoded = json.dumps(reply).lower()
    assert not any(secret in encoded for secret in lab.issued)
    return reply


def check_tool_access(lab, writer, saver, arguments, work):
    with connection(lab) as client:
        assert tool_names(client) == ["read_work"]
        assert result(client.read_work(SCOPE))["drafts"] == work["drafts"]
        expect_rpc_error(record(client, arguments), -32602)
    with sales_connection(lab, saver, **SAVE_FLAG) as client:
        assert tool_names(client) == ["read_work", "save_draft"]
        expect_rpc_error(record(client, arguments), -32602)
        assert result(call_save(client, SAVE_ARGS))["revision"] == 1
    with sales_connection(lab, writer, STRAIT_PURPOSE="acquisition", **RECORD) as client:
        assert tool_names(client) == ["read_work"]
        expect_rpc_error(record(client, arguments), -32602)
    for settings in (RECORD, {**RECORD, "STRAIT_MCP_ISSUANCE": "無効な資格"}):
        with connection(lab, **settings) as client:
            assert tool_names(client) == ["read_work"]
            expect_rpc_error(record(client, arguments), -32602)
            assert client.read_work(SCOPE) == DENIED

    # 保存資格を持つ別接続で追記を要求しても、同じ親許可の追記資格は使えない。
    with sales_connection(lab, saver, **SAVE_FLAG, **RECORD) as client:
        assert tool_names(client) == ["read_work", "save_draft", "record_contact"]
        assert result(client.read_work(SCOPE))["drafts"] == work["drafts"]
        assert result(call_save(client, SAVE_ARGS))["revision"] == 1
        assert tool_response(record(client, arguments)) == DENIED
    with sales_connection(lab, DUMMY, **RECORD) as client:
        assert tool_names(client) == ["read_work", "record_contact"]
        assert client.read_work(SCOPE) == tool_response(record(client, arguments)) == DENIED
    print("PASS: 追記ツールの公開条件、発行ごとの閲覧・保存・追記の許可")


def check_record_input(client, arguments):
    read_tool, record_tool = client.list_tools()
    assert read_tool["name"] == "read_work" and record_tool["name"] == "record_contact"
    schema = record_tool["inputSchema"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"]) == set(arguments)

    for name in ("list_contacts", "request_research", "send_outreach", "publish"):
        expect_rpc_error(client.request("tools/call", {"name": name, "arguments": arguments}), -32602)
    expect_rpc_error(record(client, []), -32602)
    for field in arguments:
        incomplete = {key: value for key, value in arguments.items() if key != field}
        assert tool_response(record(client, incomplete)) == INVALID, field
    for changes in (
        {"operation": "record_contact"}, {"issuance": DUMMY}, {"entry": "web"},
        {"request_id": "無効"}, {"artifact_id": "無効"}, {"revision": 0}, {"revision": True},
        {"kind": "sent"}, {"note": "架" * 2001}, {"note": "記録\0"},
        {"scope": {**SCOPE, "extra": DUMMY}},
    ):
        reply = record(client, {**arguments, **changes})
        assert tool_response(reply) == INVALID
        assert DUMMY not in json.dumps(reply)

    raw = json.dumps(arguments)
    duplicate = raw.replace('"kind":', '"kind":"lost","kind":')
    duplicate_scope = raw.replace('"work_id":', f'"work_id":"{OTHER}","work_id":')
    for body in (duplicate, duplicate_scope):
        message = (
            '{"jsonrpc":"2.0","id":"duplicate","method":"tools/call","params":'
            '{"name":"record_contact","arguments":' + body + '}}'
        )
        assert tool_response(client.exchange_raw(message, "duplicate")) == INVALID

    for scope in ({**SCOPE, "business_id": OTHER}, {**SCOPE, "work_id": uid(805)},
                  {**SCOPE, "purpose": "acquisition"}):
        assert tool_response(record(client, {**arguments, "scope": scope})) == DENIED


def recording_workflow(lab):
    lab.issued = set()
    with checked_http(lab):
        receipt = result(checked_web(lab, "work", SAVE))
        first_work = result(checked_web(lab, "work", READ))
        first, = first_work["drafts"]
        assert first["artifact_id"] == receipt["artifact_id"] and first["revision"] == receipt["revision"] == 1
        original = next(c for c in first_work["candidates"] if c["candidate_id"] == first["draft"]["candidate_id"])
        assert first["draft"] == SAVE["draft"] and first["cited_sources"] == original["evidence"]
        assert result(checked_web(lab, "contact", LIST)) == {"events": []}

    # 翌日相当の訂正後、既存の提案を改訂しても初版の宛先と出典を保つ。
    lab.ingest(packet(True))
    contact = {"scope": SCOPE, "request_id": uid(810), "artifact_id": first["artifact_id"],
               "revision": first["revision"], "kind": "contacted", "note": "架空の接触を確認"}
    revised = {
        **SAVE, "request_id": uid(811),
        "target": {"mode": "revise", "artifact_id": first["artifact_id"], "revision": 1},
        "draft": {**SAVE["draft"], "proposal": "改訂した架空の提案"},
    }
    with checked_http(lab):
        assert result(checked_web(lab, "work", revised))["revision"] == 2
        work = result(checked_web(lab, "work", READ))
        current = [c for c in work["candidates"] if c["in_comparison"]]
        left, right = current
        assert left["name"] == right["name"] == original["name"]
        assert len({left["candidate_id"], right["candidate_id"], original["candidate_id"]}) == 3
        assert any(c["evidence"][0]["source"]["revision"] == 2 for c in current)
        saved, revision = sorted(work["drafts"], key=lambda draft: draft["revision"])
        assert saved == first and revision["draft"] == revised["draft"]
        assert revision["artifact_id"] == first["artifact_id"] and revision["cited_sources"] == first["cited_sources"]

    lab.sql("", "-f", "db/fixtures/mcp_grants.sql")
    grant_actor(lab, "sales", WEB_ACTOR)
    writer = issue(lab, can_record=True, can_save=False)
    saver = issue(lab, can_record=False, can_save=True)
    check_tool_access(lab, writer, saver, contact, work)
    with sales_connection(lab, writer, **RECORD) as client:
        check_record_input(client, contact)
        mcp_work = result(client.read_work(SCOPE))
        assert mcp_work["drafts"] == work["drafts"]
        expect_rpc_error(client.request("tools/call", {"name": "save_draft", "arguments": SAVE_ARGS}), -32602)
        assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "0"
        assert tool_response(record(client, {**contact, "request_id": SAVE["request_id"]})) == CONFLICT

    # 同じ主体の Web 専用許可だけを撤回し、同じ入力で両入口を比較する。
    lab.sql("DELETE FROM strait_lab.record_grants")
    with checked_http(lab), sales_connection(lab, writer, **SAVE_FLAG, **RECORD) as client:
        assert checked_web(lab, "contact", {"operation": "record_contact", **contact}) == DENIED
        assert result(checked_web(lab, "contact", LIST)) == {"events": []}
        assert call_save(client, SAVE_ARGS) == DENIED
        # サーバーの確定後、呼出元が記録結果を取得できない場合。応答を解釈せずに破棄する。
        client._send(json.dumps({
            "jsonrpc": "2.0", "id": "discard", "method": "tools/call",
            "params": {"name": "record_contact", "arguments": contact},
        }))
        assert client._next_output() is not None
        assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "1"
    print("PASS: 同名候補と提案改訂後、保存時の初版への追記を確認")

    # 最初の応答を業務状態として保持せず、新しい子プロセスから同じ要求を送る。
    no_reply = {**contact, "request_id": uid(812), "kind": "no_reply", "note": ""}
    with sales_connection(lab, writer, **RECORD) as client:
        assert tool_response(record(client, contact)) == RECORDED
        assert tool_response(record(client, {**contact, "note": "異なる架空の記録"})) == CONFLICT
        assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "1"
        with sales_connection(lab, saver, **SAVE_FLAG) as save_client:
            assert call_save(save_client, {**SAVE_ARGS, "request_id": contact["request_id"]}) == CONFLICT

        lab.sql("UPDATE strait_lab.mcp_issuances SET can_record_contact=false WHERE issuance=$1"
                f" \\bind '{UUID(writer)}' \\g\n", "-v", "VERBOSITY=sqlstate")
        assert tool_names(client) == ["read_work", "record_contact"]
        assert result(client.read_work(SCOPE))["drafts"] == work["drafts"]
        assert tool_response(record(client, contact)) == tool_response(record(client, no_reply)) == DENIED
        lab.sql("DELETE FROM strait.work_grants WHERE actor_id=:'actor' AND entry='mcp' AND purpose='sales'",
                "-v", f"actor={WEB_ACTOR}")
        assert client.read_work(SCOPE) == tool_response(record(client, contact)) == DENIED

        grant_actor(lab, "sales", WEB_ACTOR)
        replacement = issue(lab, can_record=True, can_save=True)
        assert client.read_work(SCOPE) == tool_response(record(client, contact)) == DENIED
        with sales_connection(lab, writer, **RECORD) as old_client:
            assert old_client.read_work(SCOPE) == tool_response(record(old_client, contact)) == DENIED
        with sales_connection(lab, replacement, **SAVE_FLAG, **RECORD) as new_client:
            assert result(new_client.read_work(SCOPE)) == mcp_work
            assert result(call_save(new_client, SAVE_ARGS)) == receipt
            assert tool_response(record(new_client, contact)) == RECORDED
            assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "1"
            assert tool_response(record(new_client, no_reply)) == RECORDED
            for number, kind, note in ((813, "replied", "架" * 2000), (814, "lost", "架空の見送り")):
                next_result = {**contact, "request_id": uid(number), "kind": kind, "note": note}
                assert tool_response(record(new_client, next_result)) == RECORDED
            assert result(new_client.read_work(SCOPE)) == mcp_work
    print("PASS: 最初の応答を破棄した後の再送と競合、同一接続の撤回と新旧資格の再送")

    with checked_http(lab):
        events = result(checked_web(lab, "contact", LIST))["events"]
        assert [e["kind"] for e in events] == ["contacted", "no_reply", "replied", "lost"]
        assert [e["note"] for e in events] == [contact["note"], "", "架" * 2000, "架空の見送り"]
        assert all(e["revision"] == 1 and e["artifact_id"] == first["artifact_id"] for e in events)
        assert result(checked_web(lab, "work", READ))["drafts"] == work["drafts"]
    assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "4"
    operations = lab.sql("SELECT operation, count(*) FROM strait_jobs.request_keys "
                         "GROUP BY operation ORDER BY operation")
    assert operations == "record_contact|4\nsave_draft|2"
    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
    assert lab.sql("SELECT count(*) FROM strait.implementations") == "0"
    log = Path(lab.pg["PGHOST"], "postgres.log").read_bytes().lower()
    assert log and not any(secret.encode("ascii") in log for secret in lab.issued)
    print("PASS: 再起動した HTTP の履歴と操作予約を照合、外部ジョブと施策の実施は0件")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as instance:
        recording_workflow(instance)
