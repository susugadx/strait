"""架空営業の受付に続く内部処理を、予約と確定で別の DB 接続を使って試す。"""
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch
from uuid import UUID

from lab import OTHER, SCOPE, laboratory, packet, uid
from research import READ_WORK, REQUEST, RESEARCH, SECOND, WEB, direct, permit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "db/tests"))
from access_concurrency import connection


BUSINESS, WORK = SCOPE["business_id"], SCOPE["work_id"]
STEPS = (READ_WORK, RESEARCH)


def accept(lab, number):
    request = {**REQUEST, "request_id": uid(number)}
    read, submit, run = direct(lab, [(WEB, op) for op in STEPS], request)
    assert read == submit == "t" and UUID(run).int
    return run


def grant_worker(lab, op, actor=WEB, business=BUSINESS):
    lab.sql("""INSERT INTO strait.work_grants VALUES
               (:'actor',:'business','sales',:'work','worker',:'op');""",
            "-v", "actor=" + actor, "-v", "business=" + business, "-v", "work=" + WORK, "-v", "op=" + op)


def revoke(lab, entry, op):
    assert lab.sql("""DELETE FROM strait.work_grants
                      WHERE actor_id=:'actor' AND business_id=:'business' AND entry=:'entry'
                        AND operation=:'op' RETURNING 1;""",
                   "-v", "actor=" + WEB, "-v", "business=" + BUSINESS,
                   "-v", "entry=" + entry, "-v", "op=" + op) == "1"


def attempt(lab, run, generation=None, *, steps=STEPS, entry="worker", actor=WEB, business=BUSINESS,
            rollback=False):
    checks = "".join(
        f"SELECT strait.begin_access(:'actor',:'business','sales',:'work',:'entry','{op}');"
        for op in steps
    )
    call = ("SELECT coalesce(strait_lab.claim_research(:'run')::text,'denied');" if generation is None
            else "SELECT strait_lab.finish_research(:'run',:'generation');")
    return lab.sql("BEGIN; SET LOCAL ROLE strait_app;" + checks + call + ("ROLLBACK;" if rollback else "COMMIT;"),
                   "-v", "actor=" + actor, "-v", "business=" + business, "-v", "work=" + WORK,
                   "-v", "entry=" + entry, "-v", "run=" + run, "-v", "generation=" + str(generation)
                   ).splitlines()[-1]


def expire(lab, run):
    assert lab.sql("""UPDATE strait_jobs.outbox SET lease_until=clock_timestamp()-interval '1 second'
                      WHERE run_id=:'run' AND state='leased' RETURNING 1;""", "-v", "run=" + run) == "1"


def state(lab, run):
    return lab.sql("""
        SELECT o.state,o.generation,r.generation,r.candidate_count,r.source_count
        FROM strait_jobs.outbox o LEFT JOIN strait_lab.research_results r USING (run_id)
        WHERE o.run_id=:'run';
    """, "-v", "run=" + run)


def test_versions(lab, run):
    legacy = lab.sql("SELECT strait_jobs.submit_research(:'web',:'req'::jsonb);",
                     "-v", "web=" + WEB, "-v", "req=" + json.dumps(REQUEST))
    assert attempt(lab, legacy) == "denied"
    first, second = json.loads(lab.sql(
        "SELECT source_versions FROM strait_lab.research_inputs WHERE run_id=:'run';", "-v", "run=" + run))
    for versions, expected in (([second, first], "1"), ([first], "denied"),
                               ([first, second, first], "denied"),
                               ([first, {**second, "revision": 99}], "denied"), (None, "denied")):
        # 所有者が試験中だけ資料を補い、アプリから判定した取引ごと取り消す。
        assert lab.sql("""
            BEGIN;
            INSERT INTO strait_lab.research_inputs
                SELECT :'legacy',comparison_run_id,read_grant_id,research_grant_id,:'versions'::jsonb,settings
                FROM strait_lab.research_inputs WHERE run_id=:'run';
            SET LOCAL ROLE strait_app;
            SELECT strait.begin_access(:'actor',:'business','sales',:'work','worker','read_work');
            SELECT strait.begin_access(:'actor',:'business','sales',:'work','worker','request_research');
            SELECT coalesce(strait_lab.claim_research(:'legacy')::text,'denied');
            ROLLBACK;
        """, "-v", "legacy=" + legacy, "-v", "run=" + run, "-v", "versions=" + json.dumps(versions),
            "-v", "actor=" + WEB, "-v", "business=" + BUSINESS, "-v", "work=" + WORK
        ).splitlines() == ["t", "t", expected]
    assert attempt(lab, legacy) == "denied"
    print("PASS: 旧受付と出典の欠落・重複・別版・null は拒否、並び替えだけ許可")


def test_scope(lab):
    assert lab.sql("""
        SELECT has_schema_privilege('strait_app','strait_jobs','USAGE'),
               has_function_privilege('strait_app','strait_lab.checked_research(uuid)','EXECUTE'),
               has_table_privilege('strait_app','strait_lab.research_leases','SELECT,INSERT,UPDATE'),
               has_table_privilege('strait_app','strait_lab.research_results','SELECT,INSERT,UPDATE');
    """) == "f|f|f|f"
    run = accept(lab, 100)
    assert attempt(lab, run) == "denied"
    for op in STEPS:
        grant_worker(lab, op)
        grant_worker(lab, op, actor=SECOND)
        grant_worker(lab, op, business=OTHER)
    for invalid in (dict(steps=(RESEARCH,)), dict(steps=STEPS[::-1]), dict(entry="web"),
                    dict(steps=(READ_WORK, "external_send", RESEARCH)), dict(actor=SECOND), dict(business=OTHER)):
        assert attempt(lab, run, **invalid) == "denied"
    assert state(lab, run) == "pending|0|||"
    test_versions(lab, run)
    assert attempt(lab, run) == "1"
    assert attempt(lab, run, 1, actor=SECOND) == "f"
    assert attempt(lab, run, 1, steps=(RESEARCH,)) == "f"
    assert lab.sql("""
        SELECT strait_jobs.finish(ROW(actor_id,business_id,purpose,work_id,run_id)::strait_jobs.job_key,
                                  generation,'unknown') FROM strait_jobs.outbox WHERE run_id=:'run';
    """, "-v", "run=" + run) == "t"
    assert attempt(lab, run) == "denied" and attempt(lab, run, 1) == "f"
    assert state(lab, run) == "unknown|1|||"
    print("PASS: 専用入口の制約、認可順、別主体・別事業・旧受付の拒否と結果不明の維持")


def test_restart(lab):
    run = accept(lab, 101)
    assert attempt(lab, run, rollback=True) == "1"
    assert state(lab, run) == "pending|0|||"
    assert attempt(lab, run) == "1" and attempt(lab, run) == "denied"
    corrected = packet(True)
    blue, green = corrected["candidates"]
    green.update(evidence=blue["evidence"], proposal_basis=blue["proposal_basis"])
    lab.ingest(corrected)
    expire(lab, run)
    assert attempt(lab, run, 1) == "f"
    assert attempt(lab, run) == "2" and attempt(lab, run, 1) == "f"
    assert attempt(lab, run, 2, rollback=True) == "t"
    assert state(lab, run) == "leased|2|||"
    assert attempt(lab, run, 2) == "t"
    assert attempt(lab, run, 2) == "f" and attempt(lab, run) == "denied"
    assert state(lab, run) == "done|2|2|2|2"
    fresh = accept(lab, 102)
    assert attempt(lab, fresh) == "1" and attempt(lab, fresh, 1) == "t"
    assert state(lab, fresh) == "done|1|1|2|1"
    print("PASS: 期限切れ・旧世代・確定前の停止・確定後の再送、訂正前2版と訂正後共通1版")


def test_revocation(lab):
    for n, op in enumerate(STEPS):
        run = accept(lab, 103 + n)
        assert attempt(lab, run) == "1"
        revoke(lab, "worker", op)
        assert attempt(lab, run, 1) == "f"
        grant_worker(lab, op)
        assert attempt(lab, run, 1) == "f"
        expire(lab, run)
        revoke(lab, "worker", op)
        assert attempt(lab, run) == "denied"
        grant_worker(lab, op)
        assert attempt(lab, run) == "2" and attempt(lab, run, 2) == "t"

        run = accept(lab, 105 + n)
        assert attempt(lab, run) == "1"
        revoke(lab, "web", op)
        assert attempt(lab, run, 1) == "f"
        permit(lab, op)
        assert attempt(lab, run, 1) == "f"
        expire(lab, run)
        assert attempt(lab, run) == "denied" and state(lab, run) == "leased|1|||"
    print("PASS: 閲覧と追加調査を個別に撤回・再発行、worker は新世代だけ、Web は新受付だけ")


def test_lock(lab):
    run = accept(lab, 107)
    assert attempt(lab, run) == "1"
    with patch.dict(os.environ, {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}, clear=True), \
            connection() as worker, connection() as owner:
        worker.send("BEGIN; SET LOCAL ROLE strait_app")
        for op in STEPS:
            worker.expect(f"SELECT strait.begin_access('{WEB}','{BUSINESS}','sales','{WORK}','worker','{op}')", "t")
        worker.expect(f"SELECT strait_lab.finish_research('{UUID(run)}',1)", "t")
        owner.send(f"DELETE FROM strait.work_grants WHERE actor_id='{WEB}' AND entry='web' "
                   f"AND operation='{RESEARCH}' RETURNING 1")
        worker.wait_for_blocked(owner)
        worker.expect("ROLLBACK; SELECT 1", "1")
        assert owner.receive() == "1"
    assert attempt(lab, run, 1) == "f" and state(lab, run) == "leased|1|||"
    print("PASS: 別接続の撤回は確定を待ち、取消後に撤回されれば結果は残らず再試行も拒否")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as instance:
        instance.sql("", "-f", "db/fixtures/research.sql")
        instance.sql("", "-f", "db/fixtures/resume.sql")
        permit(instance, RESEARCH)
        test_scope(instance)
        test_restart(instance)
        test_revocation(instance)
        test_lock(instance)
