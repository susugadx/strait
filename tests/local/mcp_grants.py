"""接続別の MCP 許可を、使い捨て DB と専用の実行ロールで確かめる。"""
import os
import sys
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from folio import configure
from lab import OTHER, SCOPE, laboratory, uid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "db" / "tests"))
from access_concurrency import connection


BUSINESS, WORK = SCOPE["business_id"], SCOPE["work_id"]
ACTOR = uid(27)
READ, SAVE = "read_work", "save_draft"
TX = "BEGIN; SET LOCAL ROLE strait_app; SET LOCAL statement_timeout='5s';"
SALES = f"'{BUSINESS}','sales','{WORK}'"
GRANT = f"""SELECT grant_id FROM strait.work_grants WHERE actor_id='{ACTOR}'
    AND business_id='{BUSINESS}' AND purpose='sales' AND work_id='{WORK}' AND entry='mcp'"""
INSERT = f"INSERT INTO strait.artifacts VALUES ({SALES},'{uid(700)}','proposal')"


def app(lab, statement, reject=False):
    return lab.sql(f"{TX} {statement}; COMMIT;", "-U", "strait_local",
                   "-v", "VERBOSITY=sqlstate", reject=reject)


def issue(lab, purpose="sales", save=False):
    column, value = (",can_save", ",true") if save else ("", "")
    issued = lab.sql(f"""
        INSERT INTO strait_lab.mcp_issuances(grant_id{column})
        SELECT grant_id{value} FROM strait.work_grants
        WHERE actor_id='{ACTOR}' AND entry='mcp' AND operation='read_work'
          AND business_id='{BUSINESS}' AND purpose=:'purpose' AND work_id='{WORK}'
        RETURNING issuance
    """, "-v", "purpose=" + purpose)
    return UUID(issued)


def begin(key, operation, *, actor=ACTOR, business=BUSINESS, purpose="sales", work=WORK):
    # psql 16 の標準入力から拡張問い合わせで渡し、失敗時にも SQL 本文に資格を含めない。
    return (f"SELECT strait_lab.begin_mcp($1,'{actor}','{business}','{purpose}','{work}','{operation}')"
            f" \\bind '{UUID(str(key))}' \\g\n")


def issuance_no(lab, key):
    return int(lab.sql("SELECT issuance_no FROM strait_lab.mcp_issuances WHERE issuance=$1"
                       f" \\bind '{UUID(str(key))}' \\g\n"))


def check(lab, key, operation, allowed, **scope):
    prior = begin(key, READ, **scope) + ";" if operation == SAVE else ""
    result = app(lab, f"""
        {prior}
        {begin(key, operation, **scope)};
        SELECT strait.current_actor_id() IS NOT NULL, (SELECT count(*) FROM strait.works),
            strait.has_access('{BUSINESS}','{scope.get("purpose", "sales")}','{WORK}','save_draft'),
            strait_lab.may_record_action()
    """)
    if prior:
        read, result = result.split("\n", 1)
        if allowed:
            assert read == "t"
    if not allowed:
        assert result == "f\nf|0|f|f"
    elif operation == READ:
        assert result == "t\nt|1|f|f"
    else:
        assert operation == SAVE and result == "t\nt|0|t|f"


def ordinary(lab):
    assert app(lab, f"""
        SELECT strait.begin_access('{ACTOR}',{SALES},'mcp','read_work');
        SELECT count(*) FROM strait.works;
        SELECT strait.begin_access('{ACTOR}',{SALES},'mcp','save_draft');
        SELECT count(*) FROM strait.works;
        SELECT strait.begin_access('{uid(26)}',{SALES},'web','save_draft');
        SELECT strait.has_access({SALES},'save_draft')
    """) == "t\n1\nf\n0\nt\nt"
    assert lab.sql("""
        SELECT entry, operation, allowed, to_jsonb(a)->>'mcp_issuance_no' IS NULL
        FROM strait.access_audit a ORDER BY access_id DESC LIMIT 3
    """) == "web|save_draft|t|t\nmcp|save_draft|f|t\nmcp|read_work|t|t"
    lab.sql(f"INSERT INTO strait.work_grants VALUES ('{ACTOR}',{SALES},'mcp','save_draft')",
            "-v", "VERBOSITY=sqlstate", reject="23514")


def boundaries(lab):
    reader, writer = issue(lab), issue(lab, save=True)
    check(lab, reader, READ, True)
    check(lab, reader, SAVE, False)
    check(lab, writer, READ, True)
    check(lab, writer, SAVE, True)
    assert app(lab, begin(writer, SAVE)) == "f"
    assert app(lab, f"{begin(reader, READ)}; {begin(writer, SAVE)}") == "t\nf"
    assert app(lab, f"{begin(writer, READ)}; {begin(writer, SAVE)}; {begin(writer, SAVE)}") == "t\nt\nf"
    assert app(lab, f"""
        {begin(writer, READ)};
        SELECT current_setting('strait.access_id') AS saved \\gset
        {begin(writer, READ, business=OTHER)};
        SET LOCAL strait.access_id=:'saved';
        {begin(writer, SAVE)}
    """) == "t\nf\nf"
    for purpose in ("acquisition", "client_operations"):
        configure(lab, purpose)
        own = issue(lab, purpose, save=True)
        for op in (READ, SAVE):
            check(lab, own, op, True, purpose=purpose)
            check(lab, writer, op, False, purpose=purpose)
            check(lab, own, op, False)
    for op in (READ, SAVE):
        for mismatch in ({"business": OTHER}, {"work": uid(799)}, {"actor": uid(26)},
                         {"purpose": "exploration"}, {"purpose": "unknown"}):
            check(lab, writer, op, False, **mismatch)
        check(lab, uid(711), op, False)
    for operation in ("record_contact", "record_action", "request_research", "external_send",
                      "cross_business_aggregate", "shared_training", "unknown"):
        check(lab, writer, operation, False)
    assert app(lab, f"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ; {begin(writer, READ)}") == "f"
    for statement in ("SELECT * FROM strait_lab.mcp_issuances", "SELECT * FROM strait_lab.latest_access()",
                      "UPDATE strait_lab.mcp_issuances SET can_save=true",
                      "SELECT * FROM strait.current_grant()", "SELECT * FROM strait.access_audit",
                      "INSERT INTO strait_lab.mcp_issuances(grant_id) VALUES (1)",
                      f"{begin(reader, READ)}; {INSERT}",
                      f"{begin(writer, SAVE)}; {INSERT}",
                      f"{begin(writer, READ)}; {begin(writer, SAVE)}; {INSERT.replace(BUSINESS, OTHER)}"):
        app(lab, statement, reject="42501")
    assert app(lab, f"""
        {begin(writer, READ)};
        {begin(writer, SAVE)};
        SELECT current_setting('strait.access_id') AS saved \\gset
        {begin(reader, SAVE)};
        SET LOCAL strait.access_id=:'saved';
        SELECT strait.current_actor_id() IS NULL, strait.has_access({SALES},'save_draft')
    """) == "t\nt\nf\nt|f"
    assert lab.sql(f"""
        SELECT count(*) FILTER (WHERE allowed AND operation='save_draft'
                AND grant_id=({GRANT}) AND mcp_issuance_no IS NOT NULL) > 0,
            bool_and(allowed OR (grant_id IS NULL AND mcp_issuance_no IS NULL)),
            bool_and(operation IS DISTINCT FROM 'unknown'),
            bool_and(NOT EXISTS (
                SELECT FROM strait_lab.mcp_issuances i
                WHERE strpos(to_jsonb(a)::text, i.issuance::text) > 0
            ))
        FROM strait.access_audit a WHERE entry='mcp'
    """) == "t|t|t|t"
    print("PASS: 3業務・主体・事業・仕事の分離、初期閲覧、保存専用の行制限、監査と拒否後の失効")


def lifecycle(lab):
    first, second = issue(lab, save=True), issue(lab, save=True)
    number = issuance_no(lab, first)
    lab.sql(f"UPDATE strait_lab.mcp_issuances SET can_save=false WHERE issuance_no={number}")
    check(lab, first, READ, True)
    check(lab, first, SAVE, False)
    replacement = issue(lab, save=True)
    check(lab, replacement, SAVE, True)
    check(lab, first, SAVE, False)
    lab.sql(f"UPDATE strait_lab.mcp_issuances SET grant_id=NULL WHERE issuance_no={number}")
    for op in (READ, SAVE):
        check(lab, first, op, False)
        check(lab, second, op, True)
    lab.sql(f"""
        DELETE FROM strait.work_grants WHERE grant_id=({GRANT});
        INSERT INTO strait.work_grants VALUES ('{ACTOR}',{SALES},'mcp','read_work')
    """)
    fresh = issue(lab, save=True)
    for op in (READ, SAVE):
        for old in (first, second, replacement):
            check(lab, old, op, False)
        check(lab, fresh, op, True)
    lab.sql(f"INSERT INTO strait.work_grants VALUES ('{ACTOR}',{SALES},'worker','read_work')")
    for entry in ("worker", "web"):
        lab.sql(f"""INSERT INTO strait_lab.mcp_issuances(grant_id)
                    SELECT grant_id FROM strait.work_grants WHERE entry='{entry}'""",
                "-v", "VERBOSITY=sqlstate", reject="23514")
    # 失敗する SQL と一意制約の DETAIL に発行 UUID を残さない。
    for change in ("can_save=true", f"grant_id=({GRANT})", "issuance=gen_random_uuid()"):
        lab.sql(f"UPDATE strait_lab.mcp_issuances SET {change} WHERE issuance_no={number}",
                "-v", "VERBOSITY=sqlstate", reject="23514")
    lab.sql(f"""
        DO $$ BEGIN
            INSERT INTO strait_lab.mcp_issuances(issuance,grant_id)
            SELECT issuance,({GRANT}) FROM strait_lab.mcp_issuances WHERE issuance_no={number};
            RAISE EXCEPTION 'duplicate issuance was not rejected';
        EXCEPTION WHEN unique_violation THEN NULL;
        END $$;
    """)
    lab.sql("DELETE FROM strait_lab.mcp_issuances", "-v", "VERBOSITY=sqlstate", reject="55000")
    print("PASS: 同じ主体の別接続、保存だけの撤回、閲覧の撤回・再発行、旧資格の再利用不可")


def concurrent(lab):
    writer = issue(lab, save=True)
    number = issuance_no(lab, writer)
    revoke = f"UPDATE strait_lab.mcp_issuances SET can_save=false WHERE issuance_no={number} RETURNING 1"
    env = {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}
    with patch.dict(os.environ, env, clear=True), connection() as owner, connection() as service:
        # 両方で試験用のクラスタと DB を照合してから、業務側の権限を落とす。
        service.expect(f"SET SESSION AUTHORIZATION strait_local; {TX}"
                       " SELECT session_user='strait_local' AND current_user='strait_app'", "t")
        service.expect(begin(writer, READ), "t")
        service.expect(begin(writer, SAVE), "t")
        # タイムアウトする管理操作でも発行 UUID をログに残さない。
        lab.sql(f"SET lock_timeout='80ms'; {revoke}", "-v", "VERBOSITY=sqlstate", reject="55P03")
        owner.send(revoke)
        service.wait_for_blocked(owner)
        service.expect(f"{INSERT}; COMMIT; SELECT 1", "1")
        assert owner.receive() == "1"
        service.expect(f"{TX} {begin(writer, READ)}", "t")
        service.expect(begin(writer, SAVE), "f")
        service.expect("COMMIT; SELECT 1", "1")
        owner.expect(f"BEGIN; DELETE FROM strait.work_grants WHERE grant_id=({GRANT}) RETURNING 1", "1")
        # 閲覧側の失敗も、後で発行した全資格と DB ログを照合する。
        app(lab, f"SET LOCAL lock_timeout='80ms'; {begin(writer, READ)}", reject="55P03")
        service.send(f"{TX} {begin(writer, READ)}")
        owner.wait_for_blocked(service)
        owner.expect("COMMIT; SELECT 1", "1")
        assert service.receive() == "f"
        service.expect("SELECT count(*) FROM strait.works", "0")
        service.expect("COMMIT; SELECT 1", "1")
    assert lab.sql("SELECT count(*) FROM strait.artifacts") == "1"
    print("PASS: 保存先行と閲覧撤回先行の両方で別接続の待機を確認、保存は1件")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    with laboratory(sys.argv[1]) as instance:
        ordinary(instance)
        instance.sql("", "-f", "db/fixtures/mcp_grants.sql")
        boundaries(instance)
        ordinary(instance)
        print("PASS: 専用試験の追加前後で既定の MCP は閲覧のみ、Web の保存は継続")
        lifecycle(instance)
        concurrent(instance)
        issued = instance.sql("SELECT issuance FROM strait_lab.mcp_issuances").splitlines()
        log = Path(instance.pg["PGHOST"], "postgres.log").read_bytes().lower()
        assert issued and log and not any(key.encode("ascii") in log for key in issued)
        print("PASS: 発行した全 UUID が試験用 DB のログにない")
        for table in ("strait_lab.contact_events", "strait.implementations", "strait_jobs.outbox"):
            assert instance.sql(f"SELECT count(*) FROM {table}") == "0"
        print("PASS: 営業接触・実施・外部依頼は0件")
