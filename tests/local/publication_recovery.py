"""明細の版競合で待機中の顧客報告を、別の隔離 DB に復元して再開する。"""

import json
from subprocess import CalledProcessError, PIPE, run
import sys

from folio import save
from intake import COST, INVALID, RECEPTIONS, receipt, request, row
from lab import empty_cluster, laboratory
from published import (McpClient, check_publication, check_waiting, enable_publication,
                       prepare, read_report)
from recovery import connection, permissions as common_permissions, reconcile
from sales import DENIED, result
from unit_cost import calculated, measured


def permissions(lab):
    # 演習では更新を止めた状態で共通の一覧と発行許可を読み出す。
    current = common_permissions(lab)
    current["publication"] = json.loads(lab.sql("""
        SELECT coalesce(jsonb_agg(g ORDER BY grant_id), '[]') FROM strait_lab.publication_grants g
    """))
    return current


def restore(lab, archive, backed_up, current):
    command = ["pg_restore", *connection(lab), "--single-transaction"]
    lab.sql("CREATE ROLE strait_app NOLOGIN NOINHERIT; CREATE ROLE strait_local NOLOGIN NOINHERIT;")
    run(command, env=lab.pg, input=archive, check=True, stdout=PIPE, stderr=PIPE)
    assert lab.sql("SELECT rolcanlogin FROM pg_roles WHERE rolname='strait_local'") == "f"
    assert permissions(lab) == backed_up
    # 発行だけの撤回を先に反映する。通常の照合が業務ロールを有効にする。
    assert current == {**backed_up, "publication": []}
    lab.sql("DELETE FROM strait_lab.publication_grants")
    assert permissions(lab) == current
    assert reconcile(lab, current)
    print("PASS: 元クラスタでの発行許可の撤回を復元先に反映してから業務ロールを有効化")


def counts(lab):
    return lab.sql("""
        SELECT (SELECT count(*) FROM strait_lab.intake_receipts),
               count(*) FILTER (WHERE input->>'kind'='intake_status'),
               count(*) FILTER (WHERE input->>'kind'='editorial_sources')
        FROM strait.work_runs;
    """)


def exercise(binaries):
    cost = measured(12000)
    with laboratory(binaries) as source:
        read = prepare(source)
        scope = read["scope"]
        enable_publication(source)
        original = request(scope, 0x901, "both", row(COST, 1, "円", "12000"), row(RECEPTIONS, 1, "件", "8"))
        conflict = request(scope, 0x902, "receptions", row(RECEPTIONS, 1, "件", "99"))
        original_receipt = receipt(original, 1, ["first", "first"])
        with source.http(), McpClient([source.path / "strait-mcp"], env=source.mcp_env) as client:
            client.initialize()
            assert source.post("intake", original) == original_receipt
            published = read_report(source, client, read)
            unit = check_publication(published, 2, 1, 1, cost, measured(8), calculated(1500))
            assert published["comparison"]["assessment"] == "check_measurement"
            report = save(scope)
            report["draft"]["after"] = published["sources"][-1]["evidence"]["source"]
            saved = result(source.post("work", report))
            assert source.post("intake", conflict) == receipt(conflict, 2, ["conflict"], [RECEPTIONS])
            waiting = read_report(source, client, read)
            check_waiting(waiting)
            draft, = waiting["drafts"]
            assert draft["artifact_id"] == saved["artifact_id"] and draft["revision"] == saved["revision"] == 1
            assert draft["draft"] == report["draft"] and draft["unit_cost"] == unit
            assert draft["cited_sources"] == [entry["evidence"] for entry in published["sources"]]
            assert draft["cited_content"] == [entry["content"] for entry in published["sources"]]
            assert draft["comparison"] == published["comparison"]
        assert counts(source) == "2|2|2"
        backed_up = permissions(source)
        publication, = backed_up["publication"]
        assert backed_up["intake"] == [{**publication, "history_only": False}]
        dump = ["pg_dump", *connection(source), "--format=custom"]
        archive = run(dump, env=source.pg, check=True, stdout=PIPE, stderr=PIPE).stdout
        source.sql("DELETE FROM strait_lab.publication_grants")
        current = permissions(source)

    correction = request(scope, 0x903, "receptions", row(RECEPTIONS, 2, "件", "5"))
    with empty_cluster(binaries) as target:
        restore(target, archive, backed_up, current)
        target.scope["STRAIT_PURPOSE"] = target.mcp_env["STRAIT_PURPOSE"] = scope["purpose"]
        with target.http(), McpClient([target.path / "strait-mcp"], env=target.mcp_env) as client:
            client.initialize()
            assert read_report(target, client, read) == waiting
            assert target.post("intake", original) == original_receipt
            malformed = {**correction, "expected": "unknown"}
            assert target.post("intake", malformed) == DENIED
            assert target.post("intake", correction) == DENIED
            assert read_report(target, client, read) == waiting
            assert counts(target) == "2|2|2"
            print("PASS: 既存の受付と報告を保持し、新規取込を拒否して両入口の最新比較を待機のまま維持")

            enable_publication(target)
            assert target.post("intake", malformed) == INVALID
            assert counts(target) == "2|2|2"
            assert target.post("intake", correction) == receipt(correction, 3, ["updated"])
            latest = read_report(target, client, read)
            check_publication(latest, 3, 1, 2, cost, measured(5), calculated(2400))
            assert latest["comparison"]["assessment"] == "both_decreased_cause_unknown"
            assert latest["drafts"] == [draft]
            assert counts(target) == "3|3|3"
            print("PASS: 再許可後の新しい受付で受付5件の最新比較が復帰し、保存時の8件と引用を保持")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("実行方法: python3 -B tests/local/publication_recovery.py バイナリディレクトリ")
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    try:
        exercise(sys.argv[1])
    except CalledProcessError as error:
        raise SystemExit(f"{error.cmd[0]} 終了値 {error.returncode}") from None
