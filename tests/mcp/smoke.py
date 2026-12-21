"""隔離した架空データで、実プロセスの stdio と共通読取を検査する。"""

import argparse
import json
from pathlib import Path

from client import McpClient, PROTOCOL_VERSION, expect, tool_response


LOCAL_PURPOSES = ("sales", "acquisition", "client_operations")
DENIED = {"status": "error", "code": "denied"}


def expect_rpc_error(reply, code):
    expect(reply.get("error", {}).get("code") == code, "Unexpected MCP protocol error")


def check_tool_list(client):
    tools = client.list_tools()
    expect(len(tools) == 1 and tools[0].get("name") == "read_work", "Unexpected MCP tools")
    expect(tools[0].get("annotations", {}).get("readOnlyHint") is True, "Read-only hint missing")
    fields = tools[0]["inputSchema"]["properties"]["scope"]["properties"]
    expect(fields["purpose"]["enum"] == list(LOCAL_PURPOSES), "Unexpected local purposes")


def check_scope_denials(client, scope):
    absent_id = "00000000-0000-4000-8000-ffffffffffff"
    for purpose in (*LOCAL_PURPOSES, "exploration"):
        if purpose != scope["purpose"]:
            expect(client.read_work({**scope, "purpose": purpose}) == DENIED, "Other purpose allowed")
    expect(
        client.read_work({**scope, "work_id": absent_id}) == DENIED,
        "Unknown work returned a different outcome",
    )
    expect(
        client.read_work({**scope, "business_id": absent_id}) == DENIED,
        "Read outside the selected business returned a different outcome",
    )


def read_saved_work(client, scope):
    response = client.read_work(scope)
    result = response.get("result", {})
    expect(
        response.get("status") == "ok"
        and result.get("operation") == "read_work"
        and result.get("scope") == scope
        and isinstance(result.get("candidates"), list)
        and isinstance(result.get("drafts"), list)
        and isinstance(result.get("metrics"), list),
        "Authorized MCP read_work failed",
    )
    return response


def check_stdio(client, scope):
    expect_rpc_error(client.request("tools/list"), -32002)
    client.notify("notifications/initialized")
    expect_rpc_error(client.request("tools/list"), -32002)

    for invalid in (["client", "1"], None, {}, {"name": " ", "version": "1"}):
        params = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": invalid}
        expect_rpc_error(client.request("initialize", params), -32602)
        expect_rpc_error(client.request("tools/list"), -32002)
    init = client.initialize()
    expect(init.get("serverInfo", {}).get("name") == "strait-mcp", "Unexpected MCP server")
    check_tool_list(client)

    saved_work = read_saved_work(client, scope)

    for key, error_key in ((2**80, 2**81), (-(2**80), -(2**81)), ("番号", "番号2"), ("123", "456")):
        message = {"jsonrpc": "2.0", "id": key, "method": "ping"}
        expect(client.exchange_raw(json.dumps(message), key).get("result") == {}, "Ping failed")
        message.update(method="unknown", id=error_key)
        expect_rpc_error(client.exchange_raw(json.dumps(message), error_key), -32601)
    for invalid_id in (3.5, None, True, {}, []):
        message = {"jsonrpc": "2.0", "id": invalid_id, "method": "ping"}
        expect_rpc_error(client.exchange_raw(json.dumps(message), None), -32600)
    expect_rpc_error(client.exchange_raw("{", None), -32700)
    expect_rpc_error(client.exchange_raw("[]", None), -32600)

    for name in ("save_draft", "request_research", "record_contact", "record_result", "send_outreach"):
        reply = client.request("tools/call", {"name": name, "arguments": {"scope": scope}})
        expect_rpc_error(reply, -32602)
    expect_rpc_error(client.request("save_draft", {"scope": scope}), -32601)

    invalid = {"status": "error", "code": "invalid_input"}
    for arguments in (
        {},
        {"scope": [scope["business_id"], scope["purpose"], scope["work_id"]]},
        {"scope": scope, "entry": "web"},
        {"scope": scope, "operation": "save_draft"},
        {"scope": scope, "operation": "request_research"},
        {"scope": {**scope, "purpose": "unsupported-purpose"}},
        {"scope": {**scope, "business_id": "00000000-0000-0000-0000-000000000000"}},
        {"scope": {key: value for key, value in scope.items() if key != "work_id"}},
    ):
        reply = client.request("tools/call", {"name": "read_work", "arguments": arguments})
        expect(tool_response(reply) == invalid, "Unexpected malformed-scope outcome")
    for malformed in (None, [], False, 3, "scope"):
        expect_rpc_error(
            client.request("tools/call", {"name": "read_work", "arguments": malformed}), -32602
        )
    missing = client.request("tools/call", {"name": "read_work"})
    expect(tool_response(missing) == invalid, "Missing arguments must fail tool validation")

    duplicate_scope = '{"purpose":"exploration",' + json.dumps(scope)[1:]
    duplicate_request = (
        '{"jsonrpc":"2.0","id":"duplicate-key","method":"tools/call",'
        '"params":{"name":"read_work","arguments":{"scope":' + duplicate_scope + '}}}'
    )
    expect(
        tool_response(client.exchange_raw(duplicate_request, "duplicate-key")) == invalid,
        "MCP discarded a duplicate scope key",
    )

    check_scope_denials(client, scope)
    expect(read_saved_work(client, scope) == saved_work, "Read or rejected calls changed saved work")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path, help="ビルド済み strait-mcp のパス")
    parser.add_argument("scope_request", type=Path, help="隔離 DB に登録した架空の読取要求 JSON")
    args = parser.parse_args()
    with args.scope_request.open(encoding="utf-8") as fixture:
        scope = json.load(fixture)["scope"]
    with McpClient([str(args.server.resolve())]) as client:
        check_stdio(client, scope)
    print("MCP stdio smoke passed")


if __name__ == "__main__":
    main()
