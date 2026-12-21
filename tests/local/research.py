"""追加調査の受付専用。実行・外部接続なしで確定した入力を照合する。"""
from contextlib import closing
from http.client import HTTPConnection
import json
import sys
from urllib.parse import urlsplit
from uuid import UUID

from lab import OTHER, SCOPE, fixture, laboratory, packet, uid
from sales import CONFLICT, DENIED, READ, SAVE, result, same_time


WEB, SECOND = uid(26), uid(90)
REQUEST = fixture("request_research.request")
RESEARCH = "request_research"
READ_WORK = "read_work"


def permit(lab, operation, actor=WEB):
    return lab.sql("""
        INSERT INTO strait.work_grants(actor_id,business_id,purpose,work_id,entry,operation)
        VALUES (:'actor',:'business','sales',:'work','web',:'op') RETURNING grant_id;
    """, "-v", "actor=" + actor, "-v", "business=" + SCOPE["business_id"],
                   "-v", "work=" + SCOPE["work_id"], "-v", "op=" + operation)


def direct(lab, actions, request=REQUEST):
    checks = "".join(
        f"SELECT strait.begin_access('{actor}',:'business','sales',:'work','web','{action}');"
        for actor, action in actions
    )
    return lab.sql("BEGIN; SET LOCAL ROLE strait_app;" + checks +
                   "SELECT coalesce(strait_lab.request_research(:'req'::jsonb)::text,'denied'); COMMIT;",
                   "-v", "business=" + SCOPE["business_id"], "-v", "work=" + SCOPE["work_id"],
                   "-v", "req=" + json.dumps(request)).splitlines()


def test_db(lab):
    assert lab.sql("""
        SELECT has_schema_privilege('strait_app','strait_jobs','USAGE'),
               has_table_privilege('strait_app','strait.work_runs','INSERT'),
               has_table_privilege('strait_app','strait_lab.research_inputs','SELECT'),
               has_function_privilege('strait_app','strait_lab.research_access()','EXECUTE');
    """) == "f|f|f|f"
    permit(lab, READ_WORK, SECOND)
    permit(lab, RESEARCH, SECOND)
    read, submit = (WEB, READ_WORK), (WEB, RESEARCH)
    assert direct(lab, [submit]) == ["t", "denied"]
    assert direct(lab, [read, (WEB, "external_send"), submit]) == ["t", "f", "t", "denied"]
    assert direct(lab, [(SECOND, READ_WORK), submit]) == ["t", "t", "denied"]
    assert direct(lab, [read, submit, read]) == ["t", "t", "t", "denied"]
    assert direct(lab, [read, submit], SAVE) == ["t", "t", "denied"]
    for field, value in (("business_id", OTHER), ("work_id", uid(91)), ("purpose", "acquisition")):
        other = {**REQUEST, "scope": {**SCOPE, field: value}}
        assert direct(lab, [read, submit], other) == ["t", "t", "denied"]
    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
    print("PASS: 直前の拒否、別主体の閲覧、操作順・仕事の違いをDBで拒否")

    # Web と同じ要求 ID でも主体ごとに独立した実行。
    actions = [(SECOND, READ_WORK), (SECOND, RESEARCH)]
    first = direct(lab, actions)
    assert first[:2] == ["t", "t"] and UUID(first[2]).int
    assert direct(lab, actions) == first
    legacy = {**REQUEST, "request_id": uid(92)}
    stored = lab.sql("SELECT strait_jobs.submit_research(:'web',:'req'::jsonb);",
                     "-v", "web=" + WEB, "-v", "req=" + json.dumps(legacy))
    assert UUID(stored).int
    assert lab.sql("""
        BEGIN;
        INSERT INTO strait.work_runs(business_id,purpose,work_id,run_id,request_id,input)
            SELECT business_id,purpose,work_id,gen_random_uuid(),gen_random_uuid(),'{}'
            FROM strait.works WHERE business_id=:'business' AND purpose='sales';
        SELECT count(*) FROM strait_lab.research_inputs;
        ROLLBACK;
    """, "-v", "business=" + SCOPE["business_id"]) == "1"
    print("PASS: 別主体の確定と再送、所有者の旧受付には資料を付けない")
    return first[2], legacy


def check_inputs(lab, run_id, request, comparison):
    stored = lab.sql("""
        SELECT jsonb_build_array(r.input,i.comparison_run_id,i.settings,i.source_versions)
        FROM strait_jobs.outbox o JOIN strait.work_runs r USING (business_id,purpose,work_id,run_id)
        JOIN strait_lab.research_inputs i USING (run_id)
        WHERE o.run_id=:'run' AND o.actor_id=:'actor' AND o.state='pending' AND o.generation=0;
    """, "-v", "run=" + run_id, "-v", "actor=" + WEB)
    body, source_run, settings, versions = json.loads(stored)
    assert (body, source_run, settings) == (request, comparison["run_id"], "fixture-only-v1")
    expected = [c["evidence"][0]["source"] for c in comparison["candidates"]]
    assert sorted(versions, key=lambda v: v["source_id"]) == expected


def lose_reply(lab, request):
    # HTTP の受付後、本文中の実行 ID を一切読まずに接続を閉じる。
    with closing(HTTPConnection("127.0.0.1", urlsplit(lab.url).port, timeout=16)) as conn:
        conn.request("POST", "/api/work", json.dumps(request).encode(), {
            "Content-Type": "application/json", "Authorization": "Bearer " + lab.token,
        })
        with conn.getresponse() as response:
            assert response.status == 200
    stored = lab.sql("SELECT run_id FROM strait_jobs.outbox WHERE actor_id=:'actor' AND request_id=:'req';",
                     "-v", "actor=" + WEB, "-v", "req=" + request["request_id"])
    assert UUID(stored).int
    return stored


def test_http(lab, other_run, legacy):
    with lab.http():
        assert lab.post("work", legacy) == CONFLICT
        assert lab.post("work", REQUEST, 403, Authorization="") == DENIED
        assert lab.post("work", {**REQUEST, "actor_id": SECOND})["code"] == "invalid_input"
        assert lab.post("work", {**REQUEST, "scope": {**SCOPE, "business_id": OTHER}}) == DENIED
        before = result(lab.post("work", READ))
        accepted = same_time(lab, "work", REQUEST)
        run_id = accepted["run_id"]
        assert UUID(run_id).int and run_id != other_run
        assert accepted == {**fixture("request_research.response")["result"], "run_id": run_id}
        check_inputs(lab, run_id, REQUEST, packet())
        assert lab.sql("SELECT count(*) FROM strait_lab.research_inputs") == "2"
        assert result(lab.post("work", READ)) == before
        print("PASS: 同時4要求が1件に確定、別主体と分離、比較結果は不変")

        for field, key, value in (("target", "region", "別の市"), ("target", "industry", "別業種"),
                                  ("period", "start_at", "2026-12-02T00:00:00+09:00")):
            changed = {**REQUEST, field: {**REQUEST[field], key: value}}
            assert lab.post("work", changed) == CONFLICT
            assert lab.post("work", {**changed, "request_id": uid(93)}) == DENIED
        assert lab.post("work", {**SAVE, "request_id": REQUEST["request_id"]}) == CONFLICT
        assert result(lab.post("work", SAVE))["revision"] == 1
        assert lab.post("work", {**REQUEST, "request_id": SAVE["request_id"]}) == CONFLICT
        assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "3"
        assert lab.sql("SELECT count(*) FROM strait.work_runs") == "4"
        print("PASS: 条件の相違・保存とのキー流用を拒否、失敗した業務行と後続処理は0件")

        lost = {**REQUEST, "request_id": uid(93)}
        lost_id = lose_reply(lab, lost)
    lab.ingest(packet(True))
    with lab.http():
        equivalent = {**REQUEST, "period": {**REQUEST["period"], "start_at": "2026-12-01T00:00:00.000+09:00"}}
        assert result(lab.post("work", equivalent)) == accepted
        assert result(lab.post("work", lost))["run_id"] == lost_id
        check_inputs(lab, lost_id, lost, packet())
        check_inputs(lab, run_id, REQUEST, packet())
        newer = {**REQUEST, "request_id": uid(94)}
        new_id = result(lab.post("work", newer))["run_id"]
        assert len({new_id, lost_id, run_id}) == 3
        check_inputs(lab, new_id, newer, packet(True))
        print("PASS: 応答本文消失・再起動・訂正後の再送は元の版、新IDだけが訂正版")

        for number, operation in enumerate([RESEARCH, READ_WORK], 95):
            lab.sql("DELETE FROM strait.work_grants WHERE actor_id=:'actor' AND operation=:'op';",
                    "-v", "actor=" + WEB, "-v", "op=" + operation)
            fresh = {**REQUEST, "request_id": uid(number)}
            for body in [newer, fresh, legacy, {**REQUEST, "request_id": SAVE["request_id"]}]:
                assert lab.post("work", body) == DENIED
            permit(lab, operation)
            assert lab.post("work", newer) == CONFLICT
            new_id = result(lab.post("work", fresh))["run_id"]
            check_inputs(lab, new_id, fresh, packet(True))
            newer = fresh
        assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "7"
        assert lab.sql("SELECT count(*) FROM strait_lab.research_inputs") == "6"
        assert lab.sql("SELECT count(*) FROM strait.work_runs") == "9"
        print("PASS: いずれかの許可撤回中は拒否、再発行後は確定済みの旧IDと新規を区別")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as instance:
        with instance.http():
            permit(instance, RESEARCH)
            assert instance.post("work", REQUEST) == DENIED
        instance.sql("", "-f", "db/fixtures/research.sql")
        test_http(instance, *test_db(instance))
