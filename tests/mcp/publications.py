"""HTTP で保存した記事と顧客報告を別プロセスの MCP から読み直す。"""

from pathlib import Path
import sys

from smoke import DENIED, McpClient, check_scope_denials, check_tool_list, expect_rpc_error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from actions import allow_actions, check_event, defer, receipt
from folio import configure, correct, save
from lab import OTHER, fixture, laboratory, uid


def revise(lab, scope, original, latest):
    parent = {"artifact_id": original["artifact_id"], "revision": 1}
    expected = {}
    request = save(scope)
    draft = request["draft"]
    if scope["purpose"] == "acquisition":
        for index, kind in enumerate(("social", "site")):
            child = fixture("acquisition/" + kind)
            child["article"] = parent
            reply = lab.post("work", {**request, "draft": child, "request_id": uid(1010 + index)})
            expected[reply["result"]["artifact_id"]] = child
        assert len(expected) == 2
        draft["source_versions"] = [latest]
    else:
        draft["after"] = latest
    draft["body"] = "資料を確認して改訂した原稿"
    request.update(request_id=uid(1020), target={"mode": "revise", **parent})
    response = lab.post("work", request)["result"]
    assert response["artifact_id"] == parent["artifact_id"] and response["revision"] == 2
    return expected, draft


def run(lab, purpose):
    scope = configure(lab, purpose)
    read = {"operation": "read_work", "scope": scope}
    request = save(scope)
    with lab.http():
        saved = lab.post("work", request)["result"]

    with McpClient([str(lab.path / "strait-mcp")], env=lab.mcp_env) as client, lab.http():
        client.initialize()
        check_tool_list(client)
        first = client.read_work(scope)
        assert first == lab.post("work", read)
        work = first["result"]
        assert work["operation"] == "read_work" and work["scope"] == scope
        assert work["actions"] == [] and work["can_record_action"] is False
        draft, = work["drafts"]
        sources = work["sources"]
        assert draft["artifact_id"] == saved["artifact_id"]
        assert draft["revision"] == saved["revision"] == 1
        assert draft["draft"] == request["draft"]
        assert draft["cited_sources"] == [source["evidence"] for source in sources]
        assert draft["cited_content"] == [source["content"] for source in sources]
        if purpose == "acquisition":
            assert len(sources) == 1 and draft["comparison"] is None
        else:
            assert len(sources) == 2
            assert draft["comparison"]["assessment"] == "both_decreased_cause_unknown"
        assert work["comparison"] == draft["comparison"]

        check_scope_denials(client, scope)
        assert client.read_work({**scope, "business_id": OTHER}) == DENIED
        args = {key: value for key, value in request.items() if key != "operation"}
        args["request_id"] = uid(1000)
        expect_rpc_error(client.request("tools/call", {"name": "save_draft", "arguments": args}), -32602)
        assert client.read_work(scope) == first == lab.post("work", read)

        correct(lab, scope, after="steady_receptions")
        revised = client.read_work(scope)
        assert revised == lab.post("work", read)
        current_sources = revised["result"]["sources"]
        if purpose == "acquisition":
            assert work["previous_sources"] == []
            assert revised["result"]["previous_sources"] == sources
        else:
            assert "previous_sources" not in revised["result"]
        assert current_sources[:-1] == sources[:-1]
        previous_source = sources[-1]["evidence"]["source"]
        assert previous_source["revision"] == 1
        assert current_sources[-1]["evidence"]["source"] == {**previous_source, "revision": 2}
        assert current_sources[-1]["content"] != sources[-1]["content"]
        assert revised["result"]["drafts"] == [draft]
        if purpose == "client_operations":
            assert current_sources[-1]["content"]["receptions"]["value"] == "8"
            assert revised["result"]["comparison"]["assessment"] == "check_measurement"
            saved_report, = revised["result"]["drafts"]
            assert saved_report["cited_content"][-1]["receptions"]["value"] == "4"
            assert saved_report["comparison"]["assessment"] == "both_decreased_cause_unknown"

        expected, change = revise(lab, scope, draft, current_sources[-1]["evidence"]["source"])

    with McpClient([str(lab.path / "strait-mcp")], env=lab.mcp_env) as client, lab.http():
        client.initialize()
        revised = client.read_work(scope)
        assert revised == lab.post("work", read)
        versions = revised["result"]["drafts"]
        assert draft in versions and len(versions) == 2 + len(expected)
        second, = [item for item in versions if item["revision"] == 2]
        assert second["artifact_id"] == draft["artifact_id"] and second["draft"] == change
        assert second["cited_content"] == [s["content"] for s in current_sources]
        assert second["comparison"] == revised["result"]["comparison"]
        for artifact_id, child in expected.items():
            saved_child, = [item for item in versions if item["artifact_id"] == artifact_id]
            assert saved_child["revision"] == 1 and saved_child["draft"] == child
            assert saved_child["cited_sources"] == draft["cited_sources"]
            assert saved_child["cited_content"] == draft["cited_content"]

        allow_actions(lab, scope)
        pending = defer(saved)
        args = {key: value for key, value in pending.items() if key != "operation"}
        expect_rpc_error(client.request("tools/call", {"name": "record_action", "arguments": args}), -32602)
        assert client.read_work(scope) == revised
        assert lab.post("action", pending)["result"] == receipt(pending)
        first, = client.read_work(scope)["result"]["actions"]
        check_event(first, pending)
        skipped = {**pending, "request_id": uid(1050), "disposition": "rejected",
                   "note": "改訂を確認し、初版の対応を見送った。", "review_at": None}
        assert lab.post("action", skipped)["result"] == receipt(skipped)
        web = lab.post("work", read)
        assert web["result"]["can_record_action"] is True
        mcp = client.read_work(scope)
        assert mcp == {"status": "ok", "result": {**web["result"], "can_record_action": False}}
        again, second = mcp["result"]["actions"]
        assert again == first
        check_event(second, skipped)
        assert mcp["result"]["drafts"] == versions
        check_scope_denials(client, scope)
        lab.sql("DELETE FROM strait.work_grants WHERE entry='mcp'")
        assert client.read_work(scope) == DENIED
        assert lab.post("work", read) == web
    print(f"PASS: {purpose} Web 保存、MCP で再開、訂正・派生元と保留から見送り、範囲と書込の拒否、接続中の許諾撤回")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    for purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as instance:
            run(instance, purpose)
