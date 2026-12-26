"""Windows の隔離 DB に対する実際の MCP 読取・保存と接続拒否を照合する。"""
import json
import os
from secrets import token_hex
import socket
import sys
from time import monotonic

from drafts import SCOPE, call_save, connection, fixture, issue, laboratory
from windows_cluster import HOST, local_file


def counters(lab):
    # 業務表を直接 SELECT して測定値を増やさない。MCP 終了後、管理用の新しい
    # セッションで接続の消失と統計を一緒に確認する。未反映のままなら失敗させる。
    deadline = monotonic() + 15
    while True:
        snapshot = json.loads(lab.sql("""
            SELECT json_build_object(
                'idle', NOT EXISTS (
                    SELECT FROM pg_catalog.pg_stat_activity
                    WHERE datname = current_database() AND usename = 'strait_local'
                ),
                'reset', stats_reset,
                'tables', (
                    SELECT json_object_agg(schemaname || '.' || relname,
                        json_build_object('id', relid, 'scans', seq_scan + coalesce(idx_scan, 0),
                                          'reads', seq_tup_read + coalesce(idx_tup_fetch, 0),
                                          'inserted', n_tup_ins, 'updated', n_tup_upd, 'deleted', n_tup_del))
                    FROM pg_catalog.pg_stat_user_tables
                )
            )
            FROM pg_catalog.pg_stat_database
            WHERE datname = current_database() AND current_setting('track_counts') = 'on';
        """))
        if snapshot["idle"]:
            assert "strait.artifact_revisions" in snapshot["tables"]
            return snapshot
        if monotonic() >= deadline:
            raise RuntimeError("MCP の DB 接続終了を確認できません")


def unavailable(client, name, arguments):
    reply = client.request("tools/call", {"name": name, "arguments": arguments})
    # エラー本文のほか、診断用の追加フィールドや別の content も許可しない。
    text = reply["result"]["content"][0]["text"]
    assert reply == {"jsonrpc": "2.0", "id": client.next_id,
                     "result": {"isError": True, "content": [{"type": "text", "text": text}]}}
    assert json.loads(text) == {"status": "error", "code": "unavailable"}


def rejected(lab, settings, arguments, change):
    before = counters(lab)
    with connection(lab, **settings, **change) as client:
        unavailable(client, "read_work", {"scope": SCOPE})
        unavailable(client, "save_draft", arguments)
    assert counters(lab) == before


def read(lab, settings):
    with connection(lab, **settings) as client:
        reply = client.read_work(SCOPE)
        assert reply["status"] == "ok"
        return reply["result"]


def run(lab):
    lab.sql("", "-f", "db/fixtures/mcp_grants.sql")
    lab.issued = set()
    settings = {"STRAIT_MCP_SAVE_DRAFT": "1", "STRAIT_MCP_ISSUANCE": issue(lab, "sales")}
    arguments = fixture("save_draft.request")
    operation = arguments.pop("operation")
    assert operation == "save_draft" and arguments["scope"] == SCOPE

    # 正しい設定と同じ形式を守り、毎回ひとつの値だけを変更する。
    password, cluster = token_hex(32), token_hex(16)
    assert password != lab.windows.password and cluster != lab.windows.name
    lab.issued.update((password, cluster, lab.windows.password, lab.windows.name))

    before = counters(lab)
    work = read(lab, settings)
    assert work["drafts"] == [] and work["candidates"]
    after = counters(lab)
    assert before["reset"] == after["reset"]
    assert any(row["scans"] > before["tables"][name]["scans"]
               for name, row in after["tables"].items() if name.startswith("strait."))
    print("PASS: MCP 正常読取と業務表の走査を確認")

    # 空きポートを探して手放すと別の待受先が使える。非待受のまま終了まで専有する。
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as guard:
        guard.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        guard.bind((HOST, 0))
        port = guard.getsockname()[1]
        assert 1024 <= port <= 65535 and str(port) != lab.windows.port
        rejected(lab, settings, arguments, {"STRAIT_LAB_PORT": str(port)})
    print("PASS: 別ポートで読取・保存を拒否し、業務表の読取・更新なし")
    rejected(lab, settings, arguments, {"STRAIT_LAB_PASSWORD": password})
    print("PASS: 誤った資格で読取・保存を拒否し、業務表の読取・更新なし")
    rejected(lab, settings, arguments, {"STRAIT_LAB_CLUSTER": cluster})
    print("PASS: 異なる識別値で読取・保存を拒否し、業務表の読取・更新なし")

    before = counters(lab)
    with connection(lab, **settings) as client:
        reply = call_save(client, arguments)
        assert reply["status"] == "ok"
    after = counters(lab)
    assert before["reset"] == after["reset"]
    table = "strait.artifact_revisions"
    assert after["tables"][table]["inserted"] == before["tables"][table]["inserted"] + 1
    receipt = reply["result"]
    saved, = read(lab, settings)["drafts"]
    assert receipt["scope"] == SCOPE and receipt["request_id"] == arguments["request_id"]
    assert receipt["artifact_id"] == saved["artifact_id"] and receipt["revision"] == saved["revision"] == 1
    assert saved["draft"] == arguments["draft"]
    assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "1"
    log = local_file(lab.directory / "postgres.log").read_bytes().lower()
    assert log and not any(secret.encode("ascii") in log for secret in lab.issued)


if __name__ == "__main__":
    if os.name != "nt" or not __debug__ or len(sys.argv) != 2:
        raise RuntimeError("Windows で assert を有効にし、検査用バイナリのディレクトリを指定してください")
    with laboratory(sys.argv[1]) as instance:
        run(instance)
    print("PASS: 同じ要求で正常保存し、更新と再読を確認")
