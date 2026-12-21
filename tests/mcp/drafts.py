"""専用 stdio の下書き保存と HTTP での再開を架空データで検査する。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch
from uuid import UUID

from client import McpClient, tool_response
from smoke import DENIED, LOCAL_PURPOSES, check_scope_denials, check_tool_list, expect_rpc_error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from folio import configure, correct, save
from lab import OTHER, SCOPE, fixture, laboratory, packet, uid
from sales import CONFLICT, result

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "db" / "tests"))
from access_concurrency import connection as db_connection


ACTOR = uid(27)
WEB_ACTOR = uid(26)
INVALID = {"status": "error", "code": "invalid_input"}


# 発行資格と区別した未発行の値で、不正な引数の拒否と応答への反射を調べる。
DUMMY = uid(899)


class DraftClient(McpClient):
    def __init__(self, lab, env):
        super().__init__([str(lab.path / "strait-mcp")], env=env)
        self.issued = lab.issued

    def _send(self, message):
        # 通常の要求・通知・重複キーを含む生のフレームも書き込む前に検査する。
        assert not any(key in message.lower() for key in self.issued)
        super()._send(message)

    def _next_output(self):
        data = super()._next_output()
        if data:
            assert not any(key.encode("ascii") in data.lower() for key in self.issued)
        return data


def issue(lab, purpose, actor=ACTOR, *, can_save=True):
    key = lab.sql("""
        INSERT INTO strait_lab.mcp_issuances(grant_id, can_save)
        SELECT grant_id, :'can_save'::boolean FROM strait.work_grants
        WHERE actor_id=:'actor' AND business_id=:'business' AND purpose=:'purpose'
          AND work_id=:'work' AND entry='mcp' AND operation='read_work'
        RETURNING issuance
    """, "-v", f"actor={actor}", "-v", f"business={SCOPE['business_id']}", "-v", f"purpose={purpose}",
        "-v", f"work={SCOPE['work_id']}", "-v", f"can_save={can_save}")
    assert key != DUMMY
    lab.issued.add(key)
    return key


@contextmanager
def connection(lab, **settings):
    env = {**lab.mcp_env, **settings}
    with DraftClient(lab, env) as client:
        client.initialize()
        yield client


def call_save(client, arguments):
    return tool_response(client.request("tools/call", {"name": "save_draft", "arguments": arguments}))


def check_read_only(lab, scope, key, arguments):
    for settings, may_read in (
        ({}, True),
        ({"STRAIT_MCP_ISSUANCE": key}, True),
        ({"STRAIT_MCP_ISSUANCE": key, "STRAIT_MCP_SAVE_DRAFT": "true"}, True),
        ({"STRAIT_MCP_ISSUANCE": ""}, False),
        ({"STRAIT_MCP_ISSUANCE": "無効な資格"}, False),
        ({"STRAIT_MCP_ISSUANCE": "00000000-0000-0000-0000-000000000000", "STRAIT_MCP_SAVE_DRAFT": "1"},
         False),
        ({"STRAIT_MCP_SAVE_DRAFT": "1"}, False),
        ({"STRAIT_MCP_SAVE_DRAFT": ""}, False),
        ({"STRAIT_MCP_SAVE_DRAFT": "true"}, False),
    ):
        with connection(lab, **settings) as client:
            check_tool_list(client)
            expect_rpc_error(
                client.request("tools/call", {"name": "save_draft", "arguments": arguments}), -32602
            )
            reply = client.read_work(scope)
            if may_read:
                assert result(reply)["scope"] == scope
            else:
                assert reply == DENIED


def check_schemas(schema):
    # 実際の要求例を使って一覧の全目的・原稿別の必須項目を照合する。
    choices = {item["properties"]["scope"]["properties"]["purpose"]["const"]: item["properties"]["draft"]
               for item in schema["oneOf"]}
    assert len(schema["oneOf"]) == len(choices) == 3

    def fields(shape, draft):
        assert shape["additionalProperties"] is False
        assert set(shape["required"]) == set(shape["properties"]) == set(draft)
        return shape["properties"]

    sales = fields(choices["sales"], fixture("save_draft.request")["draft"])
    report = fields(choices["client_operations"], fixture("report/draft"))
    for name in ("before", "after"):
        fields(report[name], fixture("report/draft")[name])
    assert sales["source_versions"]["type"] == sales["outcome_versions"]["type"] == "array"
    assert sales["outcome_versions"]["maxItems"] == 0
    for kind in ("article", "social", "site"):
        draft = fixture("acquisition/" + kind)
        matching = []
        for shape in choices["acquisition"]["oneOf"]:
            kinds = shape["properties"]["kind"]
            if kind == kinds.get("const") or kind in kinds.get("enum", []):
                matching.append(shape)
        shape, = matching
        props = fields(shape, draft)
        fields(props["source_versions"]["items"], draft["source_versions"][0])
        if kind != "article":
            fields(props["article"], draft["article"])


def check_input(client, arguments):
    tools = client.list_tools()
    assert [item["name"] for item in tools] == ["read_work", "save_draft"]
    schema = tools[1]["inputSchema"]
    check_schemas(schema)
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"]) == set(arguments)
    assert tools[1]["annotations"]["readOnlyHint"] is False

    for name in ("request_research", "record_contact", "record_action", "send_outreach", "publish"):
        expect_rpc_error(client.request("tools/call", {"name": name, "arguments": arguments}), -32602)
    expect_rpc_error(client.request("tools/call", {"name": "save_draft", "arguments": []}), -32602)
    for extra in (
        {"operation": "request_research"}, {"issuance": DUMMY}, {"entry": "web"},
        {"draft": {**arguments["draft"], "private_test_field": DUMMY}},
        {"target": {"mode": "create", "note": DUMMY}},
    ):
        reply = client.request("tools/call", {"name": "save_draft", "arguments": {**arguments, **extra}})
        assert tool_response(reply) == INVALID
        assert DUMMY not in json.dumps(reply)

    raw = json.dumps(arguments)
    content_field = '"proposal":' if "proposal" in arguments["draft"] else '"body":'
    for duplicate in (
        f'{{"request_id":"{uid(800)}",' + raw[1:],
        raw.replace('"work_id":', f'"work_id":"{OTHER}","work_id":'),
        raw.replace('"mode":', '"mode":"revise","mode":'),
        raw.replace(content_field, f'{content_field}"{DUMMY}",{content_field}'),
    ):
        message = (
            '{"jsonrpc":"2.0","id":"duplicate","method":"tools/call","params":'
            '{"name":"save_draft","arguments":' + duplicate + '}}'
        )
        reply = client.exchange_raw(message, "duplicate")
        assert tool_response(reply) == INVALID and DUMMY not in json.dumps(reply)

    scope = arguments["scope"]
    if scope["purpose"] == "sales":
        observed = {**arguments["draft"], "outcome_versions": [{"outcome_id": uid(865), "revision": 1}]}
        assert call_save(client, {**arguments, "draft": observed}) == DENIED
    check_scope_denials(client, scope)
    assert call_save(client, {**arguments, "scope": {**scope, "business_id": OTHER}}) == DENIED


def grant_actor(lab, purpose, actor):
    lab.sql("""
        INSERT INTO strait.work_grants (actor_id,business_id,purpose,work_id,entry,operation)
        VALUES (:'actor',:'business',:'purpose',:'work','mcp','read_work')
    """, "-v", f"actor={actor}", "-v", f"business={SCOPE['business_id']}",
        "-v", f"purpose={purpose}", "-v", f"work={SCOPE['work_id']}")


def revoke_save(lab, key):
    lab.sql("UPDATE strait_lab.mcp_issuances SET can_save=false WHERE issuance=$1"
            f" \\bind '{UUID(key)}' \\g\n")


def race_revision(lab, client, arguments):
    request = {**arguments, "operation": "save_draft"}
    env = {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}
    # 両入口が照合を終えて INSERT を待つまで、隔離 DB で改訂の書き込みだけを止める。
    with patch.dict(os.environ, env, clear=True), db_connection() as owner, ThreadPoolExecutor(2) as pool:
        owner.expect("BEGIN; LOCK TABLE strait.artifact_revisions IN SHARE MODE; SELECT 1", "1")
        try:
            web = pool.submit(lab.post, "work", request)
            mcp = pool.submit(call_save, client, arguments)
            limit = time.monotonic() + 4
            while True:
                owner.send("""SELECT count(*) FROM pg_locks WHERE NOT granted
                              AND relation='strait.artifact_revisions'::regclass AND mode='RowExclusiveLock'
                              AND pg_backend_pid()=ANY(pg_blocking_pids(pid))""")
                if owner.receive() == "2":
                    break
                if time.monotonic() >= limit or web.done() or mcp.done():
                    raise RuntimeError("両入口の保存待ちを同時に確認できません")
                time.sleep(0.02)
        finally:
            owner.expect("COMMIT; SELECT 1", "1")
        reply = web.result()
        assert reply == mcp.result()
        return result(reply)


def workflow(lab, purpose):
    scope = SCOPE if purpose == "sales" else configure(lab, purpose)
    request = fixture("save_draft.request") if purpose == "sales" else save(scope)
    args = {key: value for key, value in request.items() if key != "operation"}
    read = {"operation": "read_work", "scope": scope}
    change = "proposal" if purpose == "sales" else "body"
    modified = {**args, "draft": {**args["draft"], change: "架空例の本文を変更"}}
    fresh = {**args, "request_id": uid(860)}

    lab.sql("", "-f", "db/fixtures/mcp_grants.sql")
    lab.issued = set()
    writer = issue(lab, purpose)
    reader = issue(lab, purpose, can_save=False)
    flag = {"STRAIT_MCP_SAVE_DRAFT": "1"}
    settings = {**flag, "STRAIT_MCP_ISSUANCE": writer}

    if purpose == "sales":
        check_read_only(lab, scope, writer, args)
    with connection(lab, **flag, STRAIT_MCP_ISSUANCE=uid(999)) as unknown:
        assert unknown.read_work(scope) == DENIED
        assert call_save(unknown, args) == DENIED
    with connection(lab, **flag, STRAIT_MCP_ISSUANCE=reader) as read_only:
        assert result(read_only.read_work(scope))["drafts"] == []
        assert call_save(read_only, args) == DENIED
    with connection(lab, **settings) as client:
        check_input(client, args)
        assert result(client.read_work(scope))["drafts"] == []
        # 受け付けた応答を業務側で記録せず、新しい接続から同じ要求を再送する。
        client.request("tools/call", {"name": "save_draft", "arguments": args})

    with lab.http(), connection(lab, **settings) as client:
        work = result(lab.post("work", read))
        saved, = work["drafts"]
        receipt = result(call_save(client, args))
        assert receipt["scope"] == scope and receipt["request_id"] == args["request_id"]
        assert receipt["artifact_id"] == saved["artifact_id"] and receipt["revision"] == saved["revision"] == 1
        assert saved["draft"] == args["draft"]
        assert result(client.read_work(scope)) == work
        assert call_save(client, modified) == CONFLICT
        assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "1"

        if purpose == "sales":
            root = saved["draft"]["candidate_id"]
            candidate = next(item for item in work["candidates"] if item["candidate_id"] == root)
            assert saved["cited_sources"] == candidate["evidence"]
            lab.ingest(packet(True))
            latest = result(lab.post("work", read))
            assert any(c["in_comparison"] and c["name"] == candidate["name"]
                       and c["candidate_id"] != root for c in latest["candidates"])
        else:
            assert saved["cited_sources"] == [source["evidence"] for source in work["sources"]]
            assert saved["cited_content"] == [source["content"] for source in work["sources"]]
            correct(lab, scope)
            latest = result(lab.post("work", read))
            assert latest["sources"][-1]["evidence"]["source"]["revision"] == 2
        assert latest["drafts"] == [saved]
        assert result(client.read_work(scope)) == latest

        grant_actor(lab, purpose, WEB_ACTOR)
        web_key = issue(lab, purpose, WEB_ACTOR)
        web_args = {**modified, "target": {
            "mode": "revise", "artifact_id": saved["artifact_id"], "revision": saved["revision"],
        }}
        web_saved = lab.post("work", {**web_args, "operation": "save_draft"})
        assert result(web_saved) == {**receipt, "revision": 2}
        with connection(lab, **flag, STRAIT_MCP_ISSUANCE=web_key, STRAIT_MCP_ACTOR=WEB_ACTOR) as same_actor:
            assert call_save(same_actor, web_args) == web_saved
            assert call_save(same_actor, args) == CONFLICT
        assert lab.post("work", request) == CONFLICT
        assert result(call_save(client, args)) == receipt
        assert call_save(client, modified) == CONFLICT
        assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "2"
        versions = result(lab.post("work", read))["drafts"]
        original, revision = sorted(versions, key=lambda version: version["revision"])
        assert original == saved
        assert revision["artifact_id"] == saved["artifact_id"] and revision["revision"] == 2
        assert revision["draft"] == web_args["draft"]
        # 第2版は Web で確定済み。第3版は MCP が初めて受け付ける改訂。
        advance = {**web_args, "request_id": uid(861),
                   "target": {**web_args["target"], "revision": 2},
                   "draft": {**web_args["draft"], change: "引用を保って再度改訂した架空例"}}
        third = result(call_save(client, advance))
        assert third == {**receipt, "request_id": advance["request_id"], "revision": 3}
        assert result(call_save(client, advance)) == third
        assert call_save(client, {**advance, "request_id": uid(862)}) == CONFLICT
        updated = result(lab.post("work", read))
        assert result(client.read_work(scope)) == updated
        versions = updated["drafts"]
        first, second, last = sorted(versions, key=lambda version: version["revision"])
        assert first == saved and second == revision
        assert last["artifact_id"] == saved["artifact_id"] and last["revision"] == 3
        assert last["draft"] == advance["draft"] and last["cited_sources"] == saved["cited_sources"]
        if purpose != "sales":
            assert last["cited_content"] == saved["cited_content"]
        assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "3"
        print(f"PASS: {purpose} MCP→HTTP→MCP で3版を保存、引用・再送と競合を照合")

        concurrent = {**advance, "request_id": uid(863),
                      "target": {**advance["target"], "revision": 3},
                      "draft": {**advance["draft"], change: "第4版を両方の入口から保存する架空例"}}
        with connection(lab, **flag, STRAIT_MCP_ISSUANCE=web_key, STRAIT_MCP_ACTOR=WEB_ACTOR) as same_actor:
            fourth = race_revision(lab, same_actor, concurrent)
            assert fourth == {**receipt, "request_id": concurrent["request_id"], "revision": 4}
            assert result(call_save(same_actor, concurrent)) == fourth
            revoke_save(lab, web_key)
            assert call_save(same_actor, concurrent) == DENIED
            assert result(lab.post("work", {**concurrent, "operation": "save_draft"})) == fourth
        final = result(lab.post("work", read))
        assert result(client.read_work(scope)) == final
        versions = final["drafts"]
        ordered = sorted(versions, key=lambda version: version["revision"])
        assert ordered[:3] == [first, second, last] and len(ordered) == 4
        assert ordered[-1]["draft"] == concurrent["draft"] and ordered[-1]["revision"] == 4
        assert ordered[-1]["cited_sources"] == saved["cited_sources"]
        assert lab.sql("SELECT count(*) FROM strait.draft_receipts") == "4"
        assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "4"
        print(f"PASS: {purpose} Web と MCP の同時改訂で第4版は1件、撤回後は Web だけ再送可")

        revoke_save(lab, writer)
        assert [tool["name"] for tool in client.list_tools()] == ["read_work", "save_draft"]
        assert result(client.read_work(scope))["scope"] == scope
        assert call_save(client, args) == call_save(client, modified) == call_save(client, fresh) == DENIED
        assert call_save(client, advance) == DENIED
        replacement = issue(lab, purpose)
        with connection(lab, **flag, STRAIT_MCP_ISSUANCE=replacement) as other_client:
            assert result(call_save(other_client, args)) == receipt
            lab.sql("DELETE FROM strait.work_grants WHERE actor_id=:'actor' AND entry='mcp' "
                    "AND purpose=:'purpose'", "-v", f"actor={ACTOR}", "-v", f"purpose={purpose}")
            assert client.read_work(scope) == other_client.read_work(scope) == DENIED
            assert call_save(client, args) == call_save(other_client, fresh) == DENIED
        grant_actor(lab, purpose, ACTOR)
        reissued = issue(lab, purpose)
        assert client.read_work(scope) == call_save(client, args) == DENIED
        with connection(lab, **flag, STRAIT_MCP_ISSUANCE=writer) as old_client:
            assert old_client.read_work(scope) == call_save(old_client, args) == DENIED
        with connection(lab, STRAIT_MCP_ISSUANCE=writer) as old_reader:
            check_tool_list(old_reader)
            assert old_reader.read_work(scope) == DENIED
        with connection(lab, **flag, STRAIT_MCP_ISSUANCE=reissued) as new_client:
            assert result(call_save(new_client, args)) == receipt
        assert result(lab.post("work", read))["drafts"] == versions
        for table in ("strait.implementations", "strait.outcomes", "strait_jobs.outbox", "strait_lab.contact_events"):
            assert lab.sql(f"SELECT count(*) FROM {table}") == "0"
        print(f"PASS: {purpose} 閲覧と保存の撤回・再発行・旧接続と旧資格の拒否")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    for selected_purpose in LOCAL_PURPOSES:
        with laboratory(sys.argv[1]) as instance:
            workflow(instance, selected_purpose)
            keys = instance.sql("SELECT issuance FROM strait_lab.mcp_issuances").splitlines()
            log = Path(instance.pg["PGHOST"], "postgres.log").read_bytes().lower()
            assert set(keys) == instance.issued
            assert keys and log and not any(key.encode("ascii") in log for key in keys)
