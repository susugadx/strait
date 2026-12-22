"""隔離 DB だけで、受付と資料組の同時確定を検査する。"""

import json
import os
from pathlib import Path
from unittest.mock import patch

from folio import configure
from intake_store import (ACCEPTED, ANOTHER_WEB, BUSINESS, MCP, OTHER_WORK, PURPOSE,
                          TX, WEB, WORK, access, allow, app, begin, commit, connection,
                          grants, literal, state)
from lab import OTHER, empty_cluster, fixture, uid


READY = "SELECT strait_lab.publication_ready()"
GRANT = """
    INSERT INTO strait_lab.publication_grants
    SELECT grant_id,permission_id FROM strait_lab.intake_grants
"""
REVOKE = "DELETE FROM strait_lab.publication_grants"
COST = uid(0x304)
RECEPTIONS = uid(0x305)


def prepare(lab):
    for migration in sorted(Path("db/migrations").glob("*.sql")):
        lab.sql("", "-f", str(migration))
    assert lab.sql("SELECT to_regclass('strait_lab.publication_grants') IS NULL") == "t"
    lab.sql("", "-v", "business=" + BUSINESS, "-v", "other=" + OTHER,
            "-v", "work=" + WORK, "-v", "web=" + WEB, "-v", "mcp=" + MCP,
            "-f", "db/fixtures/setup.sql")
    for name in ("contacts", "intake", "publication"):
        lab.sql("", "-f", f"db/fixtures/{name}.sql")
    configure(lab, PURPOSE)
    assert allow(lab).isdigit()


def entry(rev, value):
    observation = {"state": "missing"} if value is None else {
        "state": "measured", "value": str(value), "finality": "final"}
    return {"revision": rev, "acquired_at": "2026-12-17T09:00:00+09:00", "observation": observation}


def changes(rev, cost_rev, reception_rev, count, cost, receptions):
    after = fixture("report/after")
    after["receptions"]["value"] = str(count)
    after["unit_cost_sources"] = {
        "cost": {"source_id": COST, "revision": cost_rev},
        "receptions": {"source_id": RECEPTIONS, "revision": reception_rev},
    }
    return {"revision": rev, "after": after, "cost": cost, "receptions": receptions}


def publish(request, generation, mode="waiting", data=None):
    body = literal(None if data is None else json.dumps(data))
    return f"SELECT strait_lab.publish_intake('{request}',{generation},{literal(mode)},{body})"


def accept(lab, generation, mode, data=None, **options):
    request = uid(900 + generation)
    result = app(lab, ";".join([begin(request), READY, commit(request, generation - 1),
                               publish(request, generation, mode, data)]), **options)
    if not options.get("reject"):
        initial, ready, new, issued = result.splitlines()
        assert json.loads(initial) == [[generation - 1, "11" if generation > 1 else None, None]]
        assert (ready, new, issued) == ("t", str(generation), "t")


def history(lab):
    return json.loads(app(lab, """
        SELECT coalesce(jsonb_agg(jsonb_build_array(s.input->'generation',s.input->'waiting',src.refs)
                                  ORDER BY (s.input->>'generation')::bigint), 'null'::jsonb)
        FROM strait.work_runs s JOIN strait.work_runs r ON s.input->>'report_run_id'=r.run_id::text
        CROSS JOIN LATERAL (
            SELECT jsonb_agg(source_revision ORDER BY source_id) AS refs
            FROM strait.run_sources WHERE run_id=r.run_id
        ) src
        WHERE s.input->>'kind'='intake_status' AND r.input->>'kind'='editorial_sources'
    """))


def lifecycle(lab):
    old, second, third = uid(901), uid(902), uid(903)
    assert app(lab, READY) == "f"
    assert app(lab, commit(old, 0)) == "1"
    assert app(lab, publish(old, 1)) == "f"
    lab.sql(GRANT)
    app(lab, publish(old, 1), reject="P0001")
    for sql in ("SELECT * FROM strait_lab.publication_pending", REVOKE, GRANT,
                "DELETE FROM strait_lab.publication_pending", "SELECT * FROM strait_lab.publication_grants"):
        app(lab, sql, reject="42501")
    for scope in ({"entry": "mcp", "actor": MCP}, {"operation": "save_draft"},
                  {"business": OTHER}, {"purpose": "sales"}, {"authorize": False}):
        assert app(lab, READY + ";" + publish(second, 2), **scope) == "f\nf"

    save = commit(second, 1)
    app(lab, save, reject="P0001")
    app(lab, "SET CONSTRAINTS ALL IMMEDIATE;" + save, reject="P0001")
    for bad in (publish(old, 2), publish(second, 1), publish(second, 3),
                publish(second, 2, "unchanged"), publish(second, 2, "waiting", {}),
                publish(second, 2, None), publish(second, 2) + ";" + publish(second, 2)):
        app(lab, save + ";" + bad, rollback=True, reject="P0001")
    state(lab, second, [[1, "11", None]])
    assert history(lab) is None
    accept(lab, 2, "waiting")
    assert history(lab) == [[2, True, [1, 1]]]
    print("PASS: 取込のみから発行へ移行、旧受付・省略・重複・世代違い・直接操作を拒否")

    first = changes(2, 1, 1, 8, [entry(1, 12000)], [entry(1, 8)])
    for bad in ({**first, "revision": 3}, {**first, "receptions": []},
                {**first, "after": {**first["after"], "unit": "人"}},
                {**first, "receptions": [entry(2, 8)]}):
        accept(lab, 3, "publish", bad, reject="P0001", rollback=True)
    accept(lab, 3, "publish", first, rollback=True)
    state(lab, third, [[2, "11", None]])
    assert lab.sql("SELECT count(*) FROM strait.source_revisions") == "2"
    accept(lab, 3, "publish", first)
    accept(lab, 4, "waiting")
    state(lab, third, [[3, None, ACCEPTED]])
    app(lab, publish(third, 3, "publish", first), reject="P0001")
    accept(lab, 5, "unchanged")
    correction = changes(3, 1, 3, 5, [], [entry(2, None), entry(3, 5)])
    accept(lab, 6, "publish", {**correction, "receptions": correction["receptions"][::-1]},
           reject="P0001", rollback=True)
    accept(lab, 6, "publish", correction)
    accept(lab, 7, "publish", changes(4, 2, 3, 5, [entry(2, 13001)], []))
    assert history(lab) == [
        [2, True, [1, 1]], [3, False, [1, 2, 1, 1]], [4, True, [1, 2, 1, 1]],
        [5, False, [1, 2, 1, 1]], [6, False, [1, 3, 1, 3]], [7, False, [1, 4, 2, 3]],
    ]
    assert json.loads(lab.sql("""
        SELECT jsonb_agg(content->'observation' ORDER BY revision)
        FROM strait.source_revisions WHERE source_id=:'id'
    """, "-v", "id=" + RECEPTIONS)) == [entry(i, n)["observation"] for i, n in enumerate([8, None, 5], 1)]
    assert app(lab, f"SELECT count(*) FROM strait.source_revisions WHERE source_id='{RECEPTIONS}'") == "2"
    print("PASS: 取消しと再送、保留解除、未引用の欠測を挟む訂正、費用だけの訂正と旧版を照合")


def first_grant(lab):
    env = {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}
    with patch.dict(os.environ, env, clear=True), connection() as service, connection() as owner:
        # 受領だけで開始した取引に、後から発行義務を追加しない。
        service.expect(f"SET SESSION AUTHORIZATION strait_local; {TX} {access()}", "t")
        service.send(begin(uid(901)))
        assert json.loads(service.receive()) == [[0, None, None]]
        service.expect(READY, "f")
        owner.send("SET statement_timeout='10s'; " + GRANT + " RETURNING 1")
        service.wait_for_blocked(owner)
        service.expect(commit(uid(901), 0), "1")
        service.expect(READY, "f")
        service.expect("COMMIT; SELECT 1", "1")
        assert owner.receive() == "1"
        assert history(lab) is None

        # 発行許可の追加が先なら、その確定を待ってから発行する。
        owner.expect(REVOKE + " RETURNING 1", "1")
        owner.expect("BEGIN; " + GRANT + " RETURNING 1", "1")
        service.expect(f"{TX} {access()}", "t")
        service.send(begin(uid(902)))
        owner.wait_for_blocked(service)
        owner.expect("COMMIT; SELECT 1", "1")
        assert json.loads(service.receive()) == [[1, "11", None]]
        service.expect(READY, "t")
        service.expect(commit(uid(902), 1), "2")
        service.expect(publish(uid(902), 2), "t")
        service.expect("COMMIT; SELECT 1", "1")
    assert history(lab) == [[2, True, [1, 1]]]
    state(lab, uid(901), [[1, None, ACCEPTED]])
    state(lab, uid(902), [[2, None, ACCEPTED]])
    assert lab.sql("SELECT count(*) FROM strait_lab.publication_pending") == "0"
    print("PASS: 初回の発行許可と受領を両順序で直列化し、確定した受付を再送可能にする")


def revocation(lab):
    env = {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}
    with patch.dict(os.environ, env, clear=True), connection() as service, connection() as owner:
        service.expect(f"SET SESSION AUTHORIZATION strait_local; {TX} {access()}", "t")
        service.expect(READY, "t")
        owner.send(REVOKE + " RETURNING 1")
        service.wait_for_blocked(owner)
        service.expect(commit(uid(908), 7), "8")
        service.expect(publish(uid(908), 8, "unchanged"), "t")
        service.expect("COMMIT; SELECT 1", "1")
        assert owner.receive() == "1"

    app(lab, READY, reject="42501")
    app(lab, commit(uid(909), 8), reject="42501")
    state(lab, uid(908), [[8, None, ACCEPTED]])
    assert app(lab, publish(uid(909), 9)) == "f"
    lab.sql(GRANT)
    old = lab.sql("SELECT permission_id FROM strait_lab.intake_grants")
    lab.sql("DELETE FROM strait_lab.intake_grants")
    assert allow(lab) != old
    assert lab.sql("SELECT count(*) FROM strait_lab.publication_grants") == "0"
    lab.sql("INSERT INTO strait_lab.publication_grants SELECT grant_id,:'old' FROM strait_lab.intake_grants",
            "-v", "old=" + old, "-v", "VERBOSITY=sqlstate", reject="23503")
    app(lab, READY, reject="42501")
    app(lab, begin(uid(908)), reject="P0001")
    lab.sql(GRANT)
    accept(lab, 9, "unchanged")
    grants(lab, "DELETE FROM strait.work_grants WHERE purpose='client_operations' AND entry='web'")
    assert app(lab, READY) == "f"
    assert app(lab, commit(uid(910), 9)) == "null"
    state(lab, uid(909), [])
    assert lab.sql("SELECT count(*) FROM strait_lab.publication_grants") == "0"
    print("PASS: 発行が終わるまで撤回を待機、発行だけ・取込・閲覧の失効と再許可を区別")


def isolation(lab):
    lab.sql("""
        INSERT INTO strait.works (business_id,purpose,work_id,objective) VALUES
            (:'business','client_operations',:'other_work','架空の別の仕事'),
            (:'other','client_operations',:'work','架空の別事業');
        INSERT INTO strait.work_grants(actor_id,business_id,purpose,work_id,entry,operation) VALUES
            (:'web',:'business','client_operations',:'other_work','web','read_work'),
            (:'web',:'other','client_operations',:'work','web','read_work'),
            (:'another',:'business','client_operations',:'work','web','read_work');
    """, "-v", "business=" + BUSINESS, "-v", "work=" + WORK, "-v", "web=" + WEB,
            "-v", "other_work=" + OTHER_WORK, "-v", "other=" + OTHER, "-v", "another=" + ANOTHER_WEB)
    scopes = ({"work": OTHER_WORK}, {"business": OTHER}, {"actor": ANOTHER_WEB})
    for scope in scopes:
        assert allow(lab, **scope).isdigit()
    lab.sql(GRANT)
    for scope in scopes:
        assert app(lab, READY, **scope) == "t"
        app(lab, ";".join([commit(uid(901), 0), access(**scope), publish(uid(901), 1)]),
            rollback=True, reject="P0001")
    accept(lab, 1, "publish", changes(2, 1, 1, 8, [entry(1, 12000)], [entry(1, 8)]))
    lab.sql("""
        INSERT INTO strait.work_runs(business_id,purpose,work_id,run_id,request_id,input)
        VALUES (:'business','client_operations',:'other_work',:'run',gen_random_uuid(),'{}');
        INSERT INTO strait.run_sources
        VALUES (:'business','client_operations',:'other_work',:'run',:'cost',1)
    """, "-v", "business=" + BUSINESS, "-v", "other_work=" + OTHER_WORK,
            "-v", "run=" + uid(950), "-v", "cost=" + COST)
    accept(lab, 2, "publish", changes(3, 2, 1, 8, [entry(2, 13000)], []), reject="P0001", rollback=True)
    state(lab, uid(902), [[1, "11", None]])
    print("PASS: 両側に発行許可があっても主体・仕事・事業の切替と別仕事の出典衝突を拒否")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    with empty_cluster(".") as instance:
        prepare(instance)
        lifecycle(instance)
        revocation(instance)
        assert instance.sql("SELECT count(*) FROM strait_lab.intake_receipts") == "9"
        assert instance.sql("SELECT count(*) FROM strait_lab.publication_pending") == "0"
        assert instance.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
    with empty_cluster(".") as instance:
        prepare(instance)
        isolation(instance)
    with empty_cluster(".") as instance:
        prepare(instance)
        first_grant(instance)
