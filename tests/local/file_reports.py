"""架空の自社集客の実績を、出典・版・許可ごとに使い捨て DB で照合する。"""

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

from lab import OTHER, SCOPE, empty_cluster, uid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "db/tests"))
from access_concurrency import connection


BUSINESS, WORK = SCOPE["business_id"], SCOPE["work_id"]
WEB, MCP, ANOTHER, OTHER_WORK = uid(26), uid(27), uid(900), uid(901)
SEARCH, GA, EXPIRED = uid(902), uid(903), uid(904)
START, END = "2020-01-01", "2020-01-03"
ACQUIRED, CORRECTED = "2020-01-04T00:00:00Z", "2020-01-05T00:00:00Z"
# DB は総計や日ごとの値を計算せず、空欄・ゼロ・行なしを含む版をそのまま保存する。
FIRST = (b'{"2020-01-01":{"total":9,"details":{"sample":4}},'
         b'"2020-01-02":{"total":0},"2020-01-03":{"total":null}}')
FIXED = b'{"2020-01-01":{"total":6},"2020-01-02":{"total":null}}'
TX = "BEGIN; SET LOCAL ROLE strait_app; SET LOCAL statement_timeout='10s';"
GRANT = f"""SELECT grant_id FROM strait.work_grants
    WHERE actor_id='{WEB}' AND business_id='{BUSINESS}' AND work_id='{WORK}'
      AND purpose='acquisition' AND entry='web' AND operation='read_work'"""


def prepare(lab):
    for migration in sorted(Path("db/migrations").glob("*.sql")):
        lab.sql("", "-f", str(migration))
    assert lab.sql("SELECT to_regclass('strait_lab.file_report_versions') IS NULL") == "t"
    lab.sql("", "-v", "business=" + BUSINESS, "-v", "other=" + OTHER,
            "-v", "work=" + WORK, "-v", "web=" + WEB, "-v", "mcp=" + MCP,
            "-f", "db/fixtures/setup.sql")
    lab.sql("", "-f", "db/fixtures/contacts.sql")
    lab.sql(f"""
        INSERT INTO strait.works (business_id,purpose,work_id,objective) VALUES
            ('{BUSINESS}','acquisition','{WORK}','架空の自社集客'),
            ('{BUSINESS}','acquisition','{OTHER_WORK}','架空の別の仕事'),
            ('{OTHER}','acquisition','{WORK}','架空の別事業');
        INSERT INTO strait.work_grants(actor_id,business_id,purpose,work_id,entry,operation)
        SELECT '{WEB}',business_id,purpose,work_id,'web','read_work'
        FROM strait.works WHERE purpose='acquisition';
        INSERT INTO strait.work_grants VALUES
            ('{ANOTHER}','{BUSINESS}','acquisition','{WORK}','web','read_work'),
            ('{MCP}','{BUSINESS}','acquisition','{WORK}','mcp','read_work'),
            ('{WEB}','{BUSINESS}','acquisition','{WORK}','web','save_draft');
    """)
    install_sources(lab)


def install_sources(lab):
    lab.sql("", "-f", "db/fixtures/file_reports.sql")
    lab.sql(f"""
        INSERT INTO strait_lab.file_report_sources VALUES
            ('{SEARCH}','{WEB}','{BUSINESS}','acquisition','{WORK}','search_console',
                'example','{START}','{END}',clock_timestamp()+interval '7 days'),
            ('{GA}','{WEB}','{BUSINESS}','acquisition','{WORK}','ga4',
                'example','{START}','{END}',clock_timestamp()+interval '7 days'),
            ('{EXPIRED}','{WEB}','{BUSINESS}','acquisition','{WORK}','search_console',
                'example','{START}','{END}',clock_timestamp()-interval '1 day');
    """)


def allow(lab, operation, source=SEARCH, *, expires="1 day", retention="10 days", grant=GRANT):
    limit = f"clock_timestamp()+interval '{retention}'" if operation == "import" else "NULL"
    return int(lab.sql(f"""
        INSERT INTO strait_lab.file_report_grants
            (grant_id,source_id,operation,expires_at,version_retain_until)
        VALUES (({grant}),'{source}','{operation}',clock_timestamp()+interval '{expires}',{limit})
        RETURNING permission_id
    """))


def revoke(permission):
    return f"DELETE FROM strait_lab.file_report_grants WHERE permission_id={permission}"


def access(*, actor=WEB, business=BUSINESS, work=WORK, entry="web", operation="read_work", purpose="acquisition"):
    return f"SELECT strait.begin_access('{actor}','{business}','{purpose}','{work}','{entry}','{operation}')"


def app(lab, sql, *, authorize=True, rollback=False, reject=False, **scope):
    permit = access(**scope) + r" AS allowed \gset" if authorize else ""
    end = "ROLLBACK" if rollback else "COMMIT"
    return lab.sql(f"{TX}\n{permit}\n{sql}; {end};", "-U", "strait_local",
                   "-v", "VERBOSITY=sqlstate", reject=reject)


# SQL の入力はこの試験が作る架空値と、隔離 DB が発行した時刻・番号だけ。
def store(permission, revision=1, body=FIRST, *, source=SEARCH, medium="search_console",
          prop="example", start=START, end=END, acquired=ACQUIRED):
    data = "NULL" if body is None else f"decode('{body.hex()}','hex')"
    return f"""SELECT strait_lab.store_file_report('{source}',{permission},'{medium}','{prop}',
        '{start}','{end}',{revision},'{acquired}',{data})"""


def read(permission, *, source=SEARCH, cutoff="clock_timestamp()", revision="NULL"):
    return f"""
        SELECT coalesce(json_agg(json_build_array(source_id,medium,property_id,period_start,period_end,
            revision,acquired_at AT TIME ZONE 'UTC',available_at,encode(payload,'hex'))),'[]')
        FROM strait_lab.read_file_report('{source}',{permission},{cutoff},{revision})
    """


def versions(lab):
    assert app(lab, store(1)) == "f"
    assert app(lab, read(1)) == "[]"
    reader = allow(lab, "read")
    assert app(lab, store(reader)) == "f"
    writer = allow(lab, "import")
    for invalid in (store(writer, 0), store(writer, body=None), store(writer, body=b""),
                    store(writer, acquired="infinity"), store(writer, acquired="9999-12-31"),
                    store(writer, acquired="2020-01-04T08:59:59+09:00"),
                    store(writer, source=GA, medium="ga4"), store(writer, prop="other"),
                    store(writer, medium="ga4"), store(writer, start=END), store(writer, end=START)):
        assert app(lab, invalid) == "f"
    assert app(lab, store(writer), rollback=True) == "t"
    assert app(lab, read(reader)) == "[]"
    assert app(lab, store(writer)) == "t"
    assert app(lab, read(writer)) == "[]"
    assert app(lab, read(reader, cutoff=f"'{ACQUIRED}'")) == "[]"
    first, = json.loads(app(lab, read(reader)))
    assert first[:7] == [SEARCH, "search_console", "example", START, END, 1, ACQUIRED[:-1]]
    assert first[8] == FIRST.hex()
    # 予測側は読み取った出典と版を対で保持する。時刻だけからの再推定はしない。
    selected = {"source": first[0], "revision": first[5]}
    assert app(lab, read(reader, cutoff="clock_timestamp()+interval '1 day'")) == "[]"
    assert app(lab, store(writer, body=FIXED)) == "f"
    assert app(lab, store(writer, 2, FIXED, acquired=CORRECTED)) == "t"
    assert app(lab, store(writer, acquired=CORRECTED)) == "t"
    cutoff = f"'{first[7]}'"
    assert json.loads(app(lab, read(reader, cutoff=cutoff))) == [first]
    assert app(lab, read(reader, cutoff=cutoff, revision=2)) == "[]"
    assert json.loads(app(lab, read(reader, **selected))) == [first]
    latest, = json.loads(app(lab, read(reader)))
    assert latest[:7] == first[:5] + [2, CORRECTED[:-1]]
    assert latest[8] == FIXED.hex()
    # 同じ締切で、最大の版を探す操作と実際に採用した入力の再読は別の結果になる。
    after = f"'{latest[7]}'"
    assert json.loads(app(lab, read(reader, cutoff=after))) == [latest]
    assert json.loads(app(lab, read(reader, cutoff=after, **selected))) == [first]
    lab.sql(revoke(reader))
    assert app(lab, read(reader, cutoff=after, **selected)) == "[]"
    reader = allow(lab, "read")
    assert lab.sql("""SELECT count(*) FROM strait_lab.file_report_versions v
        JOIN strait_lab.file_report_sources s USING(source_id) WHERE v.retain_until=s.retain_until""") == "2"
    print("PASS: 出典・期間、取消し、同版衝突、コミット記録の締切、採用版の再読と撤回、旧版再送と取得時刻、保有上限")
    return reader, writer


def boundaries(lab, reader, writer):
    for table in ("file_report_sources", "file_report_grants", "file_report_versions"):
        app(lab, f"SELECT count(*) FROM strait_lab.{table}", reject="42501")
        app(lab, f"DELETE FROM strait_lab.{table}", reject="42501")
    app(lab, f"SELECT * FROM strait_lab.lock_file_report('{SEARCH}',{reader},'read')", reject="42501")
    for sql in ("UPDATE strait_lab.file_report_sources SET property_id='other'",
                "UPDATE strait_lab.file_report_grants SET operation='read'",
                "UPDATE strait_lab.file_report_versions SET retain_until=clock_timestamp()+interval '1 year'"):
        lab.sql(sql, "-v", "VERBOSITY=sqlstate", reject="55000")
    for scope in ({"authorize": False}, {"business": OTHER}, {"work": OTHER_WORK}, {"actor": ANOTHER},
                  {"entry": "mcp", "actor": MCP}, {"operation": "save_draft"}, {"purpose": "sales"}):
        assert app(lab, read(reader), **scope) == "[]"
        assert app(lab, store(writer), **scope) == "f"
    # 所有側が誤って別事業の閲覧許可に同じ出典を結び付けても通さない。
    other_grant = GRANT.replace(BUSINESS, OTHER)
    assert app(lab, read(allow(lab, "read", grant=other_grant)), business=OTHER) == "[]"
    assert app(lab, store(allow(lab, "import", grant=other_grant)), business=OTHER) == "f"
    assert app(lab, read(reader, source=GA)) == "[]"
    assert app(lab, store(allow(lab, "import", EXPIRED), source=EXPIRED)) == "f"
    print("PASS: 直接操作と上書きの拒否、主体・事業・入口・仕事・操作・出典の分離")


def renewal(lab, reader, writer):
    lab.sql(revoke(reader))
    assert app(lab, read(reader)) == "[]"
    assert app(lab, store(writer)) == "t"
    lab.sql(revoke(writer))
    assert app(lab, store(writer)) == "f"
    expired = allow(lab, "read", expires="-1 second")
    assert app(lab, read(expired)) == "[]"
    lab.sql(revoke(expired))
    new_reader = allow(lab, "read")
    assert app(lab, read(reader)) == "[]"
    assert app(lab, read(new_reader)) != "[]"
    expired = allow(lab, "import", expires="-1 second")
    assert app(lab, store(expired)) == "f"
    lab.sql(revoke(expired))
    new_writer = allow(lab, "import")
    assert app(lab, store(writer)) == "f"
    assert app(lab, store(new_writer)) == "t"
    lab.sql(f"DELETE FROM strait.work_grants WHERE grant_id=({GRANT})")
    assert app(lab, read(new_reader)) == "[]"
    assert app(lab, store(new_writer)) == "f"
    lab.sql(f"""INSERT INTO strait.work_grants VALUES
        ('{WEB}','{BUSINESS}','acquisition','{WORK}','web','read_work')""")
    reader, writer = allow(lab, "read"), allow(lab, "import")
    assert app(lab, read(new_reader)) == "[]"
    assert app(lab, store(new_writer)) == "f"
    assert app(lab, read(reader)) != "[]"
    assert app(lab, store(writer)) == "t"
    print("PASS: 取込と閲覧の独立した撤回、操作期限、仕事の許可再発行と旧番号の拒否")
    return reader, writer


def concurrent(lab, reader, writer):
    env = {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}
    with patch.dict(os.environ, env, clear=True), connection() as owner, connection() as app1, connection() as app2:
        for client in (app1, app2):
            client.expect("SET SESSION AUTHORIZATION strait_local; SELECT session_user", "strait_local")
            client.expect(f"{TX} {access()}", "t")
        third = store(writer, 3, FIXED, acquired=CORRECTED)
        app1.expect(third, "t")
        app1.expect(read(reader), "[]")
        app1.expect(read(reader, revision=3), "[]")
        owner.send("SELECT clock_timestamp()")
        during_save = f"'{owner.receive()}'"
        app2.send(third)
        app1.wait_for_blocked(app2)
        app1.expect("COMMIT; SELECT 1", "1")
        assert app2.receive() == "t"
        app2.send(read(reader))
        replay, = json.loads(app2.receive())
        assert replay[5] == 3
        app1.expect(f"{TX} {access()}", "t")
        app1.send(read(reader, cutoff=during_save))
        app2.wait_for_blocked(app1)
        app2.expect("COMMIT; SELECT 1", "1")
        waiting, = json.loads(app1.receive())
        assert waiting[5] == 2
        assert lab.sql(f"""SELECT pg_xact_commit_timestamp(stored_by::xid) = '{replay[7]}'
            FROM strait_lab.file_report_versions WHERE source_id='{SEARCH}' AND revision=3""") == "t"
        app1.expect("COMMIT; SELECT 1", "1")
        older, = json.loads(app(lab, read(reader, cutoff=during_save)))
        assert older[5] == 2
        assert app(lab, read(reader, cutoff=during_save, revision=3)) == "[]"
        assert json.loads(app(lab, read(reader, cutoff=f"'{replay[7]}'"))) == [replay]

        app2.expect(f"{TX} {access()}", "t")
        app2.expect(third, "t")
        owner.send(revoke(writer) + " RETURNING 1")
        app2.wait_for_blocked(owner)
        app2.expect("COMMIT; SELECT 1", "1")
        assert owner.receive() == "1"
        assert app(lab, third) == "f"

        replacement = allow(lab, "import")
        owner.expect("BEGIN; " + revoke(replacement) + " RETURNING 1", "1")
        app1.expect(f"{TX} {access()}", "t")
        app1.send(store(replacement, 4, FIRST))
        owner.wait_for_blocked(app1)
        owner.expect("COMMIT; SELECT 1", "1")
        assert app1.receive() == "f"
        app1.expect("COMMIT; SELECT 1", "1")
        assert lab.sql(f"""SELECT count(*) FROM strait_lab.file_report_versions
            WHERE source_id='{SEARCH}' AND revision=4""") == "0"

        owner.expect("BEGIN; " + revoke(reader) + " RETURNING 1", "1")
        app1.expect(f"{TX} {access()}", "t")
        app1.send(read(reader))
        owner.wait_for_blocked(app1)
        owner.expect("COMMIT; SELECT 1", "1")
        assert app1.receive() == "[]"
        app1.expect("COMMIT; SELECT 1", "1")
    print("PASS: 保存中の時点と確定時刻、同時再送、保存と撤回の両順序、読取の待機")


def retention(lab):
    # GA4 の次版だけ保有期限を短くする。閲覧と取込の許可は別の出典で同時に失効させる。
    first = allow(lab, "import", GA)
    assert app(lab, store(first, source=GA, medium="ga4")) == "t"
    lab.sql(revoke(first))
    env = {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}
    with (patch.dict(os.environ, env, clear=True), connection() as owner,
          connection() as client, connection() as importer):
        # 期限の設定前に接続を完了し、2つの待機確認（各5秒）より期限を長く取る。
        begin = TX.replace("10s", "30s")
        owner.expect("SET statement_timeout='30s'; SELECT 1", "1")
        for session in (client, importer):
            session.expect("SET SESSION AUTHORIZATION strait_local; SELECT session_user", "strait_local")
            session.expect(f"{begin} {access()}", "t")
        owner.send(f"""INSERT INTO strait_lab.file_report_grants
            (grant_id,source_id,operation,expires_at,version_retain_until)
            VALUES (({GRANT}),'{GA}','import',clock_timestamp()+interval '1 day',
                    clock_timestamp()+interval '8 seconds') RETURNING permission_id""")
        writer = int(owner.receive())
        client.expect(store(writer, 2, FIXED, source=GA, medium="ga4"), "t")
        client.expect(f"COMMIT; {begin} {access()}", "t")
        owner.send(f"""WITH issued AS (
            INSERT INTO strait_lab.file_report_grants
                (grant_id,source_id,operation,expires_at,version_retain_until)
            VALUES (({GRANT}),'{GA}','read',statement_timestamp()+interval '13 seconds',NULL),
                   (({GRANT}),'{SEARCH}','import',statement_timestamp()+interval '13 seconds',
                    statement_timestamp()+interval '1 day')
            RETURNING operation,permission_id
        ) SELECT json_object_agg(operation,permission_id) FROM issued""")
        issued = json.loads(owner.receive())
        reader, permit = issued["read"], issued["import"]
        owner.expect(f"""BEGIN; SELECT count(*) FROM (
            SELECT 1 FROM strait_lab.file_report_sources
            WHERE source_id IN ('{GA}','{SEARCH}') FOR UPDATE
        ) locked""", "2")
        client.send(read(reader, source=GA, revision=1))
        importer.send(store(permit, 4, FIRST))
        owner.wait_for_blocked(client)
        owner.wait_for_blocked(importer)
        grants = f"FROM strait_lab.file_report_grants WHERE permission_id IN ({reader},{permit})"
        owner.expect(f"SELECT count(*)=2 AND min(expires_at) > clock_timestamp() {grants}", "t")
        owner.expect(f"SELECT pg_sleep_until(max(expires_at)) {grants}", "")
        owner.expect(f"SELECT max(expires_at) <= clock_timestamp() AND "
                     f"max(version_retain_until) > clock_timestamp() {grants}", "t")
        owner.expect("COMMIT; SELECT 1", "1")
        assert client.receive() == "[]"
        assert importer.receive() == "f"
        client.expect("COMMIT; SELECT 1", "1")
        importer.expect("COMMIT; SELECT 1", "1")
        owner.expect(f"""SELECT count(*) FROM strait_lab.file_report_versions
            WHERE source_id='{SEARCH}' AND revision=4""", "0")
    lab.sql(revoke(reader) + "; " + revoke(writer) + "; " + revoke(permit))
    reader, writer = allow(lab, "read", GA), allow(lab, "import", GA)
    assert app(lab, read(reader, source=GA)) == "[]"
    assert app(lab, read(reader, source=GA, revision=2)) == "[]"
    assert app(lab, store(writer, 2, FIXED, source=GA, medium="ga4")) == "f"
    first, = json.loads(app(lab, read(reader, source=GA, revision=1)))
    assert first[0:2] == [GA, "ga4"] and first[5] == 1 and first[8] == FIRST.hex()
    print("PASS: 取込・閲覧の両方で待機中に操作期限が到来、再発行後も失効した最新版の再送・参照と旧版への自動切替を拒否")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    with empty_cluster(".", track_commits=True) as instance:
        prepare(instance)
        read_id, write_id = versions(instance)
        boundaries(instance, read_id, write_id)
        read_id, write_id = renewal(instance, read_id, write_id)
        concurrent(instance, read_id, write_id)
        retention(instance)
        assert instance.sql("SELECT count(*) FROM strait_lab.file_report_versions") == "5"
        assert instance.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
        print("PASS: 2出典の計5版、外部依頼0件")
