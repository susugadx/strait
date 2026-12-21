"""顧客報告の単価と根拠版を、隔離した HTTP と stdio MCP から確認する。"""

import json
from pathlib import Path
import sys

from folio import configure, save
from lab import fixture, laboratory, uid
from sales import CONFLICT, DENIED, result

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp"))
from client import McpClient
from drafts import WEB_ACTOR, call_save, connection, grant_actor, issue, revoke_save


COST_ID = uid(0x304)
RECEPTIONS_ID = uid(0x305)
NOT_ACQUIRED = {"state": "not_acquired"}


def measured(value, finality="final"):
    return {"state": "measured", "value": str(value), "finality": finality}


def add_run(lab, scope, revision, cost_revision, receptions_revision, *, cost=None,
            receptions=None, link_cost=True):
    """後期集計を進め、指定した明細だけを新しい版にする。"""
    draft = fixture("report/draft")
    values = {
        "business": scope["business_id"], "work": scope["work_id"], "revision": revision,
        "before_id": draft["before"]["source_id"], "after_id": draft["after"]["source_id"],
        "after": json.dumps(fixture("report/after")), "cost_id": COST_ID, "cost_revision": cost_revision,
        "cost": json.dumps(cost), "receptions_id": RECEPTIONS_ID, "receptions_revision": receptions_revision,
        "receptions": json.dumps(receptions), "link_cost": str(link_cost).lower(),
    }
    args = [part for key, value in values.items() for part in ("-v", f"{key}={value}")]
    lab.sql("", *args, "-f", "db/fixtures/unit_cost.sql")


def calculated(quotient, finality="final", remainder=0):
    return {"state": "calculated", "quotient_yen": str(quotient),
            "remainder_yen": str(remainder), "finality": finality}


def read_both(lab, client, read):
    web = lab.post("work", read)
    assert client.read_work(read["scope"]) == web
    return result(web)


def check_unit_cost(work, revision, cost_revision, receptions_revision, cost, receptions, expected):
    before, after = work["sources"]
    draft = fixture("report/draft")
    assert before["evidence"]["source"] == draft["before"]
    assert before["content"] == fixture("report/before")
    assert after["evidence"]["source"] == {**draft["after"], "revision": revision}
    refs = {"cost": {"source_id": COST_ID, "revision": cost_revision},
            "receptions": {"source_id": RECEPTIONS_ID, "revision": receptions_revision}}
    report = after["content"]
    assert report["unit_cost_sources"] == refs
    assert report["receptions"] == {k: v for k, v in receptions.items() if k != "finality"}
    unit_cost = work["unit_cost"]
    assert unit_cost.keys() == {"cost", "receptions", "result"}
    assert unit_cost["result"] == expected
    for key, locator, unit, observation in (
        ("cost", "架空の費用明細", "円", cost),
        ("receptions", "架空の実受付明細", "件", receptions),
    ):
        material = unit_cost[key]
        evidence = material["evidence"]
        assert evidence["source"] == refs[key]
        assert evidence["locator"] == locator
        assert evidence["usage_terms"] == "架空資料の比較用"
        assert evidence["period"] == after["evidence"]["period"] == report["period"]
        assert evidence["acquired_at"]
        assert material["content"] == {
            "subject_id": report["subject_id"], "reception_definition": report["reception_definition"],
            "unit": unit, "observation": observation,
        }
    return unit_cost


def workflow(lab):
    scope = configure(lab, "client_operations")
    read = {"operation": "read_work", "scope": scope}
    legacy_request = save(scope)
    with lab.http():
        result(lab.post("work", legacy_request))

    cost = measured(12000)
    six, eight, five = measured(6, "provisional"), measured(8), measured(5)
    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        legacy = read_both(lab, client, read)
        legacy_draft, = legacy["drafts"]
        assert "unit_cost" not in legacy and "unit_cost" not in legacy_draft

        add_run(lab, scope, 2, 1, 1, cost=cost, receptions=six)
        provisional = check_unit_cost(read_both(lab, client, read), 2, 1, 1,
                                      cost, six, calculated(2000, "provisional"))
        add_run(lab, scope, 3, 1, 2, receptions=eight)
        current = read_both(lab, client, read)
        final = check_unit_cost(current, 3, 1, 2, cost, eight, calculated(1500))
        assert final["cost"] == provisional["cost"]

        request = save(scope)
        request["request_id"] = uid(0x306)
        request["draft"]["after"] = current["sources"][1]["evidence"]["source"]
        saved = result(lab.post("work", request))
        drafts = read_both(lab, client, read)["drafts"]
        assert len(drafts) == 2 and legacy_draft in drafts
        original, = [item for item in drafts if item["artifact_id"] == saved["artifact_id"]]
        assert original["revision"] == saved["revision"] == 1 and original["draft"] == request["draft"]
        assert original["unit_cost"] == final
        assert original["cited_sources"] == [s["evidence"] for s in current["sources"]]
        assert original["cited_content"] == [s["content"] for s in current["sources"]]

    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        add_run(lab, scope, 4, 1, 3, receptions=five)
        corrected = read_both(lab, client, read)
        latest = check_unit_cost(corrected, 4, 1, 3, cost, five, calculated(2400))
        assert latest["cost"] == final["cost"] and corrected["drafts"] == drafts
        assert result(lab.post("work", request)) == saved
        print("PASS: HTTP と MCP で暫定6件・確定8件・訂正5件を照合し、旧資料と保存時の確定単価を維持")

        new_cost = measured(13001)
        add_run(lab, scope, 5, 2, 3, cost=new_cost)
        updated = read_both(lab, client, read)
        corrected_cost = check_unit_cost(updated, 5, 2, 3, new_cost, five, calculated(2600, remainder=1))
        assert corrected_cost["receptions"] == latest["receptions"] and updated["drafts"] == drafts
        for revision, reception, state in (
            (6, measured(0), "zero_receptions"), (7, NOT_ACQUIRED, "not_acquired"),
        ):
            add_run(lab, scope, revision, 2, revision - 2, receptions=reception)
            work = read_both(lab, client, read)
            unavailable = check_unit_cost(work, revision, 2, revision - 2, new_cost, reception, {"state": state})
            assert unavailable["cost"] == corrected_cost["cost"] and work["drafts"] == drafts
        print("PASS: 費用だけを訂正して受付版を維持し、受付ゼロと未取得を区別")

        lab.sql("DELETE FROM strait.work_grants WHERE purpose='client_operations' AND entry='mcp'")
        assert client.read_work(scope) == DENIED
        assert result(lab.post("work", read)) == work
        lab.sql("DELETE FROM strait.work_grants WHERE purpose='client_operations' AND entry='web'")
        assert lab.post("work", read) == lab.post("work", request) == DENIED
        assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "2"
        assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
        print("PASS: 接続中の許諾撤回後は読取と再送を拒否し、下書きの増加とジョブ実行を防止")


def unrelated_run(lab):
    scope = configure(lab, "client_operations")
    read = {"operation": "read_work", "scope": scope}
    cost, receptions = measured(12000), measured(8)
    add_run(lab, scope, 2, 1, 1, cost=cost, receptions=receptions)
    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        check_unit_cost(read_both(lab, client, read), 2, 1, 1, cost, receptions, calculated(1500))
        # 業務・仕事・出典・版が同じでも、先の run にしか紐付かない費用は利用できない。
        add_run(lab, scope, 3, 1, 1, link_cost=False)
        assert lab.post("work", read) == client.read_work(scope) == DENIED
        request = save(scope)
        request["draft"]["after"]["revision"] = 3
        assert lab.post("work", request) == DENIED
        assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "0"
        assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
        print("PASS: 明細が同じ仕事の別 run にしかない場合は読取・保存を拒否")


def repeat_sources(lab, scope, draft, with_cost):
    # 同じ集計版をもう一度読み込む。明細の有無だけを変え、既存の出典は更新しない。
    return lab.sql("""
        WITH copy AS (
            INSERT INTO strait.work_runs (business_id,purpose,work_id,run_id,request_id,recorded_at,input)
            SELECT business_id,purpose,work_id,gen_random_uuid(),gen_random_uuid(),
                   recorded_at+interval '1 hour',input
              FROM strait.work_runs
             WHERE business_id=:'business' AND purpose='client_operations' AND work_id=:'work'
               AND input->>'kind'='editorial_sources'
             ORDER BY recorded_at DESC,run_id DESC LIMIT 1
            RETURNING business_id,purpose,work_id,run_id
        ), linked AS (
            INSERT INTO strait.run_sources (business_id,purpose,work_id,run_id,source_id,source_revision)
            SELECT c.business_id,c.purpose,c.work_id,c.run_id,s.source_id,s.revision
              FROM copy c JOIN strait.source_revisions s USING (business_id,purpose)
             WHERE (s.source_id,s.revision) IN ((:'before'::uuid,1),(:'after'::uuid,3),(:'receptions'::uuid,1))
                OR (:'with_cost'::boolean AND s.source_id=:'cost' AND s.revision=1)
        )
        SELECT run_id FROM copy
    """, "-v", "business=" + scope["business_id"], "-v", "work=" + scope["work_id"],
            "-v", "before=" + draft["before"]["source_id"], "-v", "after=" + draft["after"]["source_id"],
            "-v", "cost=" + COST_ID, "-v", "receptions=" + RECEPTIONS_ID, "-v", "with_cost=" + str(with_cost))


def recover_receipt(lab):
    purpose = "client_operations"
    scope = configure(lab, purpose)
    read = {"operation": "read_work", "scope": scope}
    add_run(lab, scope, 2, 1, 1, cost=measured(12000), receptions=measured(8))
    lab.sql("", "-f", "db/fixtures/mcp_grants.sql")
    lab.issued = set()
    grant_actor(lab, purpose, WEB_ACTOR)
    key = issue(lab, purpose, WEB_ACTOR)
    request = save(scope)
    request["draft"]["after"]["revision"] = 2
    args = {k: v for k, v in request.items() if k != "operation"}
    with lab.http(), connection(lab, STRAIT_MCP_SAVE_DRAFT="1", STRAIT_MCP_ISSUANCE=key,
                                STRAIT_MCP_ACTOR=WEB_ACTOR) as client:
        original = lab.post("work", request)
        assert result(original)["revision"] == 1
        add_run(lab, scope, 3, 1, 1, link_cost=False)
        assert lab.post("work", read) == client.read_work(scope) == DENIED
        assert call_save(client, args) == lab.post("work", request) == original
        assert call_save(client, {**args, "draft": {**args["draft"], "body": "別の本文"}}) == CONFLICT
        revoke_save(lab, key)
        assert call_save(client, args) == DENIED

        newer = save(scope)
        newer["request_id"] = uid(918)
        newer["draft"]["after"]["revision"] = 3
        assert lab.post("work", newer) == DENIED
        selected = repeat_sources(lab, scope, newer["draft"], True)
        assert result(lab.post("work", read))["unit_cost"]["result"] == calculated(1500)
        saved = lab.post("work", newer)
        artifact = result(saved)["artifact_id"]
        assert lab.sql("SELECT run_id FROM strait.artifact_revisions WHERE artifact_id=:'artifact'",
                       "-v", "artifact=" + artifact) == selected
        repeat_sources(lab, scope, newer["draft"], False)
        assert lab.post("work", read) == DENIED
        assert lab.post("work", {**newer, "request_id": uid(919)}) == DENIED
        assert lab.post("work", newer) == saved
        lab.sql("DELETE FROM strait.work_grants WHERE entry='web' AND operation='save_draft'")
        assert lab.post("work", newer) == DENIED
        assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "2"
        print("PASS: 同じ出典版の欠落と再取込を両順で照合、再送は保存時の実行と現在の許可を使用")


def multiple_versions(lab):
    scope = configure(lab, "client_operations")
    read = {"operation": "read_work", "scope": scope}
    add_run(lab, scope, 2, 1, 1, cost=measured(12000), receptions=measured(8))
    add_run(lab, scope, 3, 1, 2, receptions=measured(5))
    req = save(scope)
    lab.sql("""        INSERT INTO strait.run_sources (business_id,purpose,work_id,run_id,source_id,source_revision)
        SELECT r.business_id,r.purpose,r.work_id,r.run_id,s.source_id,s.revision
        FROM (SELECT * FROM strait.work_runs WHERE purpose='client_operations'
              AND input->>'kind'='editorial_sources' ORDER BY recorded_at DESC,run_id DESC LIMIT 1) r
        JOIN strait.source_revisions s USING (business_id,purpose)
        WHERE (s.source_id,s.revision) IN ((:'after'::uuid,1),(:'after'::uuid,2),(:'receptions'::uuid,1))
    """, "-v", "after=" + req["draft"]["after"]["source_id"], "-v", "receptions=" + RECEPTIONS_ID)
    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        # 最新表示で集計の組を推測しない。保存時は指定した版だけで比較できる。
        assert lab.post("work", read) == client.read_work(scope) == DENIED
        receipts = {}
        for revision in (1, 2, 3):
            request = save(scope)
            request["request_id"] = uid(920 + revision)
            request["draft"]["after"]["revision"] = revision
            saved = lab.post("work", request)
            receipts[result(saved)["artifact_id"]] = (request, saved)
        assert len(receipts) == 3
        add_run(lab, scope, 4, 1, 2)
        current = read_both(lab, client, read)
        assert current["unit_cost"]["result"] == calculated(2400)
        assert len(current["drafts"]) == 3
        for draft in current["drafts"]:
            request, saved = receipts[draft["artifact_id"]]
            assert lab.post("work", request) == saved
            assert draft["draft"] == request["draft"]
            revision = request["draft"]["after"]["revision"]
            if revision == 1:
                assert "unit_cost" not in draft
            else:
                unit = draft["unit_cost"]
                assert unit["result"] == calculated(1500 if revision == 2 else 2400)
                assert unit["receptions"]["evidence"]["source"]["revision"] == revision - 1
        print("PASS: 一つの実行の集計3版・明細2版から指定版で保存、最新表示と保存当時の単価を分離")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    with laboratory(sys.argv[1]) as instance:
        workflow(instance)
    with laboratory(sys.argv[1]) as instance:
        unrelated_run(instance)
    with laboratory(sys.argv[1]) as instance:
        recover_receipt(instance)
    with laboratory(sys.argv[1]) as instance:
        multiple_versions(instance)
