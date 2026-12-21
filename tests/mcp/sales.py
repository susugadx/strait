"""HTTP に保存した架空の仕事を MCP で再開し、許可の撤回と両入口の分離を確認する。"""
from pathlib import Path
import sys

from smoke import LOCAL_PURPOSES, McpClient, check_stdio, expect_rpc_error
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from lab import OTHER, SCOPE, fixture, laboratory, packet, uid


def run(lab):
    with McpClient([str(lab.path / "strait-mcp")], env={}) as client:
        client.initialize()
        for purpose in LOCAL_PURPOSES:
            assert client.read_work({"purpose": purpose}) == {"status": "error", "code": "invalid_input"}
            assert client.read_work({**SCOPE, "purpose": purpose}) == {"status": "error", "code": "unavailable"}
    with lab.http():
        save = fixture("save_draft.request")
        read = fixture("read_work.request")
        saved = lab.post("work", save)["result"]
        original = lab.post("work", read)["result"]["drafts"]
        assert len(original) == 1
        assert original[0]["artifact_id"] == saved["artifact_id"]
        assert original[0]["draft"] == save["draft"]
        assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "0"
    lab.ingest(packet(True))

    with McpClient([str(lab.path / "strait-mcp")], env=lab.mcp_env) as client:
        check_stdio(client, SCOPE)
        print("PASS: stdio 初期化・読取専用ツール・不正要求と変更要求の拒否")
        after = client.read_work(SCOPE)
        assert after["result"]["drafts"] == original
        assert after["result"]["candidates"][2]["in_comparison"] is False
        denied = {"status": "error", "code": "denied"}
        assert client.read_work({**SCOPE, "business_id": OTHER}) == denied
        with lab.http():
            assert lab.post("work", read) == after
            contact = {"operation": "record_contact", "scope": SCOPE, "kind": "contacted",
                       "request_id": uid(61), "artifact_id": saved["artifact_id"],
                       "revision": saved["revision"], "note": "無送信での動作確認"}
            args = {key: value for key, value in contact.items() if key != "operation"}
            expect_rpc_error(client.request("tools/call", {"name": "record_contact", "arguments": args}), -32602)
            assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "0"
            assert client.read_work(SCOPE) == after
            lab.sql("DELETE FROM strait.work_grants WHERE entry='mcp'")
            assert client.read_work(SCOPE) == denied
            assert lab.post("work", read) == after
            events = lab.post("contact", contact)["result"]["events"]
            assert len(events) == 1 and events[0]["kind"] == "contacted"
            assert client.read_work(SCOPE) == denied
            print("PASS: 保存時の版と引用を復元、MCP 接続中に撤回しても許可済み Web は継続")
        with lab.http():
            assert lab.post("contact", {"operation": "list_contacts", "scope": SCOPE})["result"]["events"] == events
            lab.sql("DELETE FROM strait.work_grants WHERE entry='web'")
            assert lab.post("work", read) == denied
            assert lab.post("contact", contact) == denied
            assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "1"
            print("PASS: 別の Web プロセスで接触結果を再確認、撤回後に更新なし")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as instance:
        run(instance)
