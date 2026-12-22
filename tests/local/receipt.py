"""隔離 DB で、Web の受付照会とワーカーによる状態遷移を確かめる。"""
from contextlib import contextmanager
import sys

from lab import OTHER, SCOPE, laboratory, packet, uid
from research import RESEARCH, SECOND, direct, permit
from resume import STEPS, attempt, expire, grant_worker, revoke, state
from sales import DENIED, READ, result
from worker import accept, completed, reopen
from client import McpClient


INVALID = {"status": "error", "code": "invalid_input"}
OPERATION = "read_research"


def lookup(run_id, scope=SCOPE):
    return {"operation": OPERATION, "scope": scope, "run_id": run_id}


def read(lab, run_id):
    return lab.post("research", lookup(run_id))


def expect_receipt(lab, run_id, status, **counts):
    response = read(lab, run_id)
    assert response == {"status": "ok", "result": {**lookup(run_id), "state": status, **counts}}, response
    assert all(type(response["result"][key]) is int for key in counts)


def snapshot(lab):
    # 認可の監査記録は増えてよい。受付、キュー、確定結果と連絡記録を照合する。
    return lab.sql("""
        SELECT jsonb_build_array(
            (SELECT jsonb_agg(r ORDER BY business_id,purpose,work_id,run_id) FROM strait.work_runs r),
            (SELECT jsonb_agg(o ORDER BY run_id) FROM strait_jobs.outbox o),
            (SELECT jsonb_agg(i ORDER BY run_id) FROM strait_lab.research_inputs i),
            (SELECT jsonb_agg(l ORDER BY run_id,generation) FROM strait_lab.research_leases l),
            (SELECT jsonb_agg(r ORDER BY run_id) FROM strait_lab.research_results r),
            (SELECT count(*) FROM strait_lab.contact_events)
        );
    """)


@contextmanager
def observe(lab):
    before = snapshot(lab)
    yield
    assert snapshot(lab) == before, "照会後に業務データが変わった"


def test_lifecycle(lab, run_id):
    with lab.http(), observe(lab):
        expect_receipt(lab, run_id, "pending")
        expect_receipt(lab, run_id, "pending")

    # 予約後に処理が中断した状態を、専用の DB 補助で用意する。
    assert attempt(lab, run_id) == "1"
    with lab.http(), observe(lab):
        expect_receipt(lab, run_id, "leased")
    expire(lab, run_id)
    with lab.http(), observe(lab):
        expect_receipt(lab, run_id, "leased")
    assert attempt(lab, run_id, 1) == "f"
    completed(lab, run_id)
    assert state(lab, run_id) == "done|2|2|2|2"
    with lab.http(), observe(lab):
        expect_receipt(lab, run_id, "done", candidate_count=2, source_count=2)

    unknown = accept(lab, 121)
    assert attempt(lab, unknown) == "1"
    assert lab.sql("""
        SELECT strait_jobs.finish(ROW(actor_id,business_id,purpose,work_id,run_id)::strait_jobs.job_key,
                                  generation,'unknown') FROM strait_jobs.outbox WHERE run_id=:'run';
    """, "-v", "run=" + unknown) == "t"
    with lab.http(), observe(lab):
        expect_receipt(lab, unknown, "unknown")
        expect_receipt(lab, run_id, "done", candidate_count=2, source_count=2)
    print("PASS: 同じ HTTP 受付の未予約・予約中・再開後の確定と、別受付の結果不明を照会")

    # 受領記録だけでは内部の確認結果にならない。同じ許可で完了前後を照会する。
    assert lab.sql("""
        SELECT strait_jobs.confirm_receipt(
            ROW(actor_id,business_id,purpose,work_id,run_id)::strait_jobs.job_key,
            run_id, :'receipt') FROM strait_jobs.outbox WHERE run_id=:'run';
    """, "-v", "run=" + unknown, "-v", "receipt=" + uid(125)) == "t"
    assert state(lab, unknown) == "done|1|||"
    with lab.http(), observe(lab):
        assert read(lab, unknown) == DENIED
        expect_receipt(lab, run_id, "done", candidate_count=2, source_count=2)
    print("PASS: 受領記録だけで完了した受付は照会を拒否し、確認結果を持つ別の受付は件数を返す")


def test_result_generation(lab, run_id):
    # 隔離クラスタの所有者で、受付と結果の世代が食い違う状態だけを作る。
    change = "UPDATE strait_jobs.outbox SET generation=:'generation' WHERE run_id=:'run' RETURNING generation;"
    assert lab.sql(change, "-v", "run=" + run_id, "-v", "generation=1") == "1"
    assert state(lab, run_id) == "done|1|2|2|2"
    with lab.http(), observe(lab):
        assert read(lab, run_id) == DENIED
    assert lab.sql(change, "-v", "run=" + run_id, "-v", "generation=2") == "2"
    with lab.http(), observe(lab):
        expect_receipt(lab, run_id, "done", candidate_count=2, source_count=2)
    print("PASS: 確定結果が別世代なら拒否し、世代が一致すると件数を返す")


def test_visibility(lab, run_id, before_work):
    for operation in STEPS:
        permit(lab, operation, SECOND)
    allowed_read, allowed_request, other_run = direct(lab, [(SECOND, operation) for operation in STEPS])
    assert allowed_read == allowed_request == "t" and other_run != run_id
    assert state(lab, other_run) == "pending|0|||"

    with lab.http(), observe(lab), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as mcp:
        expect_receipt(lab, run_id, "done", candidate_count=2, source_count=2)
        for denied in (other_run, uid(40), uid(999)):
            assert read(lab, denied) == DENIED, denied
        for key, value in (("business_id", OTHER), ("work_id", uid(91)), ("purpose", "acquisition")):
            assert lab.post("research", lookup(run_id, {**SCOPE, key: value})) == DENIED, key
        for bad in ({"operation": OPERATION, "scope": SCOPE}, lookup("broken"),
                    {**lookup(run_id), "actor_id": SECOND}):
            assert lab.post("research", bad) == INVALID
        assert lab.post("research", lookup(run_id), 403, Authorization="") == DENIED

        mcp.initialize()
        assert OPERATION not in {tool["name"] for tool in mcp.list_tools()}
        response = mcp.request("tools/call", {"name": OPERATION, "arguments": lookup(run_id)})
        assert response.get("error", {}).get("code") == -32602
        assert result(lab.post("work", READ)) == result(mcp.read_work(SCOPE)) == before_work
    print("PASS: 別主体・別事業・別仕事・別目的・不在・不正形式を拒否し、Web と MCP の通常読取は同じ")


def test_revocation(lab, done):
    for number, operation in enumerate(STEPS, 122):
        with lab.http(), observe(lab):
            expect_receipt(lab, done, "done", candidate_count=2, source_count=2)
        revoke(lab, "web", operation)
        with lab.http(), observe(lab):
            assert read(lab, done) == DENIED, operation
        permit(lab, operation)
        with lab.http(), observe(lab):
            assert read(lab, done) == DENIED, operation

        fresh = accept(lab, number)
        completed(lab, fresh)
        with lab.http(), observe(lab):
            expect_receipt(lab, fresh, "done", candidate_count=2, source_count=2)
            assert read(lab, done) == DENIED, operation
        done = fresh
    print("PASS: 閲覧と追加調査のそれぞれで撤回・再発行後は旧受付を拒否し、新受付は照会可能")
    return done


def test_count_versions(lab, done):
    corrected = packet(True)
    blue, green = corrected["candidates"]
    green.update(evidence=blue["evidence"], proposal_basis=blue["proposal_basis"])
    lab.ingest(corrected)
    fresh = accept(lab, 124)
    completed(lab, fresh)
    with lab.http(), observe(lab):
        expect_receipt(lab, done, "done", candidate_count=2, source_count=2)
        expect_receipt(lab, fresh, "done", candidate_count=2, source_count=1)
    print("PASS: 受付時の出典版数を維持し、訂正後の新受付だけ共通出典を1件と数える")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as instance:
        instance.sql("", "-f", "db/fixtures/research.sql")
        instance.sql("", "-f", "db/fixtures/resume.sql")
        permit(instance, RESEARCH)
        for op in STEPS:
            grant_worker(instance, op)
        original_work = reopen(instance)
        original_run = accept(instance, 120)
        with instance.http(), observe(instance):
            assert read(instance, original_run) == DENIED
        print("PASS: 受付済みでも照会用 SQL を適用していない場合は拒否")
        instance.sql("", "-f", "db/fixtures/receipt.sql")
        test_lifecycle(instance, original_run)
        test_result_generation(instance, original_run)
        test_visibility(instance, original_run, original_work)
        latest_run = test_revocation(instance, original_run)
        test_count_versions(instance, latest_run)
