"""通常移行後の使い捨て DB で明細取込の受付とチェックポイントを照合する。"""

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

from lab import OTHER, SCOPE, empty_cluster, uid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "db/tests"))
from access_concurrency import connection


BUSINESS = SCOPE["business_id"]
WORK = SCOPE["work_id"]
OTHER_WORK = uid(802)
WEB = uid(26)
MCP = uid(27)
ANOTHER_WEB = uid(803)
PURPOSE = "client_operations"
FINGERPRINT = b"\x01" * 32
CHANGED = b"\x02" * 32
ACCEPTED = {"rows": ["accepted"]}
HELD = {"rows": ["held"]}
ZERO = "00000000-0000-0000-0000-000000000000"
TX = "BEGIN; SET LOCAL ROLE strait_app; SET LOCAL statement_timeout='10s';"


def access(*, actor=WEB, business=BUSINESS, work=WORK, purpose=PURPOSE,
           entry="web", operation="read_work"):
    return f"SELECT strait.begin_access('{actor}','{business}','{purpose}','{work}','{entry}','{operation}')"


def literal(value):
    # 入力はこの試験で生成した架空値だけ。
    return "NULL" if value is None else "'" + value.replace("'", "''") + "'"


def bytea(value):
    return "NULL" if value is None else f"decode('{value.hex()}','hex')"


def begin(request, fingerprint=FINGERPRINT):
    return f"""
        SELECT coalesce(jsonb_agg(jsonb_build_array(generation,encode(checkpoint,'hex'),replay)),'[]')
        FROM strait_lab.intake_begin({literal(request)},{bytea(fingerprint)})
    """


def commit(request, generation, checkpoint=b"\x11", response=ACCEPTED, fingerprint=FINGERPRINT):
    answer = literal(json.dumps(response)) if response is not None else "NULL"
    return (f"SELECT coalesce(strait_lab.intake_commit({literal(request)},{bytea(fingerprint)},"
            f"{'NULL' if generation is None else generation},{bytea(checkpoint)},{answer})::text,'null')")


def app(lab, sql, *, rollback=False, authorize=True, reject=False, **scope):
    permit = access(**scope) + r" AS allowed \gset" if authorize else ""
    end = "ROLLBACK" if rollback else "COMMIT"
    return lab.sql(f"{TX}\n{permit}\n{sql}; {end};",
                   "-U", "strait_local", "-v", "VERBOSITY=sqlstate", reject=reject)


def state(lab, request, expected, **scope):
    assert json.loads(app(lab, begin(request), **scope)) == expected


def grants(lab, sql):
    lab.sql(sql, "-v", "actor=" + WEB, "-v", "business=" + BUSINESS, "-v", "work=" + WORK)


def allow(lab, business=BUSINESS, work=WORK, *, actor=WEB):
    return lab.sql("""
        INSERT INTO strait_lab.intake_grants(grant_id)
        SELECT grant_id FROM strait.work_grants
        WHERE actor_id=:'actor' AND business_id=:'business' AND work_id=:'work'
          AND purpose='client_operations' AND entry='web' AND operation='read_work'
        RETURNING permission_id
    """, "-v", "actor=" + actor, "-v", "business=" + business, "-v", "work=" + work)


def prepare(lab):
    for migration in sorted(Path("db/migrations").glob("*.sql")):
        lab.sql("", "-f", str(migration))
    assert lab.sql("SELECT to_regclass('strait_lab.intake_receipts') IS NULL") == "t"
    lab.sql("", "-v", "business=" + BUSINESS, "-v", "other=" + OTHER,
            "-v", "work=" + WORK, "-v", "web=" + WEB, "-v", "mcp=" + MCP,
            "-f", "db/fixtures/setup.sql")
    lab.sql("", "-f", "db/fixtures/contacts.sql")
    lab.sql("", "-f", "db/fixtures/intake.sql")
    assert lab.sql("SELECT count(*) FROM strait_lab.intake_grants") == "0"
    lab.sql("""
        INSERT INTO strait.works (business_id,purpose,work_id,objective) VALUES
            (:'business','client_operations',:'work','架空の受付明細'),
            (:'business','client_operations',:'other_work','架空の別の仕事'),
            (:'other','client_operations',:'work','架空の別事業');
        INSERT INTO strait.work_grants(actor_id,business_id,purpose,work_id,entry,operation)
        SELECT :'web'::uuid,business_id,purpose,work_id,'web','read_work'
        FROM strait.works WHERE purpose='client_operations';
        INSERT INTO strait.work_grants(actor_id,business_id,purpose,work_id,entry,operation) VALUES
            (:'web',:'business','client_operations',:'work','web','save_draft'),
            (:'another_web',:'business','client_operations',:'work','web','read_work'),
            (:'mcp',:'business','client_operations',:'work','mcp','read_work');
    """, "-v", "business=" + BUSINESS, "-v", "other=" + OTHER, "-v", "work=" + WORK,
            "-v", "other_work=" + OTHER_WORK, "-v", "web=" + WEB, "-v", "mcp=" + MCP,
            "-v", "another_web=" + ANOTHER_WEB)


def invalid_inputs(lab, request):
    for sql in (begin(None), begin(ZERO), begin(request, None), begin(request, b"\x01" * 31),
                begin(request, b"\x01" * 33), commit(None, 0), commit(ZERO, 0),
                commit(request, 0, fingerprint=None), commit(request, 0, fingerprint=b""),
                commit(request, None), commit(request, -1), commit(request, 0, checkpoint=None),
                commit(request, 0, checkpoint=b""), commit(request, 0, response=None),
                commit(request, 0, response=[]), commit(request, 0, response="架空の応答")):
        app(lab, sql, reject="P0001")
    state(lab, request, [[0, None, None]])
    print("PASS: 不正な引数16例を拒否し、正常な受付は未確定のまま")


def lifecycle(lab):
    first, second, repeat, stale, foreign = (uid(n) for n in range(810, 815))
    state(lab, first, [])
    assert app(lab, commit(first, 0)) == "null"
    assert app(lab, begin(None)) == "[]"
    assert app(lab, commit(None, None)) == "null"
    permission = allow(lab)
    assert permission.isdigit()
    invalid_inputs(lab, first)

    state(lab, first, [[0, None, None]])
    assert app(lab, commit(first, 0), rollback=True) == "1"
    state(lab, first, [[0, None, None]])
    assert lab.sql("SELECT count(*) FROM strait_lab.intake_receipts") == "0"
    assert lab.sql("SELECT count(*) FROM strait_lab.intake_checkpoints") == "0"
    assert lab.sql("SELECT count(*) FROM strait_jobs.request_keys") == "0"
    assert app(lab, commit(first, 0)) == "1"
    state(lab, second, [[1, "11", None]])
    assert app(lab, commit(second, 1, b"\x22", HELD)) == "2"
    state(lab, first, [[1, None, ACCEPTED]])
    state(lab, second, [[2, None, HELD]])
    state(lab, repeat, [[2, "22", None]])
    assert app(lab, commit(repeat, 2, b"\x33")) == "3"
    state(lab, first, [[1, None, ACCEPTED]])
    state(lab, second, [[2, None, HELD]])
    app(lab, begin(first, CHANGED), reject="P0001")
    app(lab, commit(first, 3), reject="P0001")
    app(lab, commit(stale, 2), reject="P0001")
    state(lab, stale, [[3, "33", None]])
    print("PASS: 初回の取消し、同内容の新規受付、2世代前の再送、指紋・世代・重複の競合")

    lab.sql("""
        INSERT INTO strait_jobs.request_keys(business_id,actor_id,request_id,operation)
        VALUES (:'business',:'actor',:'req','save_draft')
    """, "-v", "business=" + BUSINESS, "-v", "actor=" + WEB, "-v", "req=" + foreign)
    app(lab, begin(foreign), reject="P0001")
    app(lab, commit(foreign, 3), reject="P0001")
    assert app(lab, f"SELECT strait.save_key_used('{first}')", operation="save_draft") == "t"
    assert app(lab, f"SELECT strait.save_key_used('{stale}')", operation="save_draft") == "f"

    for sql in ("SELECT count(*) FROM strait_lab.intake_receipts",
                "SELECT count(*) FROM strait_lab.intake_checkpoints",
                "INSERT INTO strait_lab.intake_grants(grant_id) VALUES (1)",
                "DELETE FROM strait_lab.intake_receipts", "DELETE FROM strait_lab.intake_checkpoints"):
        app(lab, sql, reject="42501")

    for scope in ({"entry": "mcp", "actor": MCP}, {"operation": "save_draft"}, {"purpose": "sales"},
                  {"business": OTHER}, {"work": OTHER_WORK}, {"actor": ANOTHER_WEB}, {"authorize": False}):
        state(lab, first, [], **scope)
        assert app(lab, commit(stale, 3), **scope) == "null"
    assert allow(lab, work=OTHER_WORK).isdigit()
    assert allow(lab, business=OTHER).isdigit()
    assert allow(lab, actor=ANOTHER_WEB).isdigit()
    state(lab, stale, [[0, None, None]], work=OTHER_WORK)
    app(lab, begin(first), work=OTHER_WORK, reject="P0001")
    app(lab, commit(first, 0), work=OTHER_WORK, reject="P0001")
    state(lab, first, [[3, "33", None]], actor=ANOTHER_WEB)
    state(lab, first, [[0, None, None]], business=OTHER)
    assert app(lab, commit(first, 0, b"\x44", HELD), business=OTHER) == "1"
    state(lab, first, [[1, None, HELD]], business=OTHER)
    state(lab, first, [[1, None, ACCEPTED]])
    print("PASS: 操作の衝突、アプリロールの直接操作拒否、入口・仕事・主体・事業の分離")

    grants(lab, f"DELETE FROM strait_lab.intake_grants WHERE permission_id={int(permission)}")
    assert app(lab, access(), authorize=False) == "t"
    state(lab, first, [])
    assert app(lab, commit(stale, 3)) == "null"
    renewed = allow(lab)
    assert renewed.isdigit() and renewed != permission
    app(lab, begin(first), reject="P0001")
    app(lab, commit(first, 3), reject="P0001")
    state(lab, stale, [[3, "33", None]])
    assert app(lab, commit(stale, 3, b"\x55")) == "4"

    grants(lab, """
        DELETE FROM strait.work_grants WHERE actor_id=:'actor' AND business_id=:'business'
            AND work_id=:'work' AND purpose='client_operations' AND entry='web' AND operation='read_work';
    """)
    assert lab.sql(f"SELECT count(*) FROM strait_lab.intake_grants WHERE permission_id={int(renewed)}") == "0"
    state(lab, stale, [])
    assert app(lab, commit(uid(815), 4)) == "null"
    grants(lab, """
        INSERT INTO strait.work_grants(actor_id,business_id,purpose,work_id,entry,operation)
        VALUES (:'actor',:'business','client_operations',:'work','web','read_work');
    """)
    state(lab, stale, [])
    assert allow(lab).isdigit()
    app(lab, begin(stale), reject="P0001")
    state(lab, uid(815), [[4, "55", None]])
    print("PASS: 追加許可のみ・閲覧許可の撤回と再発行後に、旧受付を拒否して最新状態を維持")


def concurrent(lab):
    env = {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}
    with patch.dict(os.environ, env, clear=True), connection() as first, connection() as second:
        for client in (first, second):
            client.expect("SET SESSION AUTHORIZATION strait_local; SELECT session_user", "strait_local")

        for generation, previous, checkpoint, repeat in (
            (4, "55", b"\x66", True), (5, "66", b"\x67", False),
        ):
            request = uid(820 + generation)
            follow = request if repeat else uid(829)
            for client in (first, second):
                client.expect(f"{TX} {access()}", "t")
            first.send(begin(request))
            assert json.loads(first.receive()) == [[generation, previous, None]]
            second.send(begin(follow))
            first.wait_for_blocked(second)
            first.expect(commit(request, generation, checkpoint, HELD), str(generation + 1))
            first.expect("COMMIT; SELECT 1", "1")
            expected = [generation + 1, None, HELD] if repeat else [generation + 1, checkpoint.hex(), None]
            assert json.loads(second.receive()) == [expected]
            if not repeat:
                second.expect(commit(follow, generation + 1, b"\x77"), str(generation + 2))
            second.expect("COMMIT; SELECT 1", "1")
    state(lab, uid(830), [[7, "77", None]])
    state(lab, uid(824), [[5, None, HELD]])
    print("PASS: 同一要求が待機して元の応答を受取り、別要求は直前の確定世代から順に更新")


def missing_state(lab):
    allow(lab)
    first, second, pending = uid(831), uid(832), uid(833)
    assert app(lab, commit(first, 0)) == "1"
    assert app(lab, commit(second, 1)) == "2"
    for damage, previous in (("UPDATE strait_lab.intake_checkpoints SET generation=1", 1),
                             ("DELETE FROM strait_lab.intake_checkpoints", 0)):
        lab.sql(damage)
        app(lab, begin(pending), reject="55000")
        app(lab, commit(pending, previous), reject="55000")
        state(lab, first, [[1, None, ACCEPTED]])
        assert lab.sql("SELECT count(*) FROM strait_lab.intake_receipts") == "2"
    print("PASS: 保存状態の世代遅れと欠落を開始・確定で拒否し、受付済みの応答だけを返す")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    with empty_cluster(".") as instance:
        prepare(instance)
        missing_state(instance)
    with empty_cluster(".") as instance:
        prepare(instance)
        lifecycle(instance)
        concurrent(instance)
        assert instance.sql("SELECT count(*) FROM strait_lab.intake_receipts") == "8"
        assert instance.sql("SELECT count(*) FROM strait_lab.intake_checkpoints") == "2"
        assert instance.sql("SELECT count(*) FROM strait_jobs.request_keys WHERE operation='intake'") == "8"
        assert instance.sql("SELECT count(*) FROM strait_jobs.request_keys") == "9"
        assert instance.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
        print("PASS: 受付8件、2仕事の最新状態2件、取込の要求ID予約8件、外部依頼0件")
