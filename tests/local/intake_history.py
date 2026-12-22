"""架空の12日分の明細を、隔離 DB と実際の HTTP 入口で取り込み直す。"""
import json
import os
import sys
from subprocess import PIPE, run
from unittest.mock import patch

from folio import configure
from intake import COST, INVALID, UNAVAILABLE, discard_response_body, grant_intake, json_bytes, receipt, request, row
from intake_store import ANOTHER_WEB, TX, WEB, access, allow, begin, commit, connection
from lab import OTHER, empty_cluster, laboratory, uid
from publication_store import GRANT
from recovery import connection as archive_connection, permissions, reconcile
from sales import CONFLICT, DENIED, result


SOURCES = tuple(uid(0x710 + index) for index in range(12))
FIRST_ACQUIRED = "2026-12-15T01:00:00Z"
CORRECTION_TIME = "2026-12-17T20:00:00+09:00"
CORRECTION_ACQUIRED = "2026-12-17T11:00:00Z"


def history_grant(lab, scope):
    assert lab.sql("""
        INSERT INTO strait_lab.intake_grants(grant_id, history_only)
        SELECT grant_id, true FROM strait.work_grants
        WHERE business_id=:'business' AND purpose='client_operations' AND work_id=:'work'
            AND actor_id=:'actor' AND entry='web' AND operation='read_work'
        RETURNING history_only
    """, "-v", "business=" + scope["business_id"], "-v", "work=" + scope["work_id"],
        "-v", "actor=" + uid(26)) == "t"


def revoke_intake(lab):
    # このスクリプト専用の隔離 DB では、一つの仕事にだけ取込を許可する。
    lab.sql("DELETE FROM strait_lab.intake_grants")


def read_history(scope):
    return {"operation": "read_history", "scope": scope}


def check_history(lab, scope, generation, details, held=()):
    periods = []
    for index, source in enumerate(SOURCES):
        period = {
            "source_id": source,
            "period": {
                "start_at": f"2026-11-{index + 1:02d}T00:00:00+09:00",
                "end_at": f"2026-11-{index + 2:02d}T00:00:00+09:00",
                "time_zone": "+09:00",
            },
            "state": "empty",
        }
        if index in held:
            period["state"] = "held"
        elif index < len(details):
            period.update(state="available", detail=details[index])
        periods.append(period)
    assert lab.post("intake", read_history(scope)) == {
        "status": "ok",
        "result": {**read_history(scope), "generation": str(generation), "periods": periods},
    }


def detail(entry, acquired_at):
    return {"revision": entry["revision"], "acquired_at": acquired_at,
            "observation": entry["observation"]}


def check_receipts(lab, generation):
    assert lab.sql("""
        SELECT (SELECT count(*) FROM strait_lab.intake_receipts), generation
        FROM strait_lab.intake_checkpoints
    """) == f"{generation}|{generation}"


def check_initial(lab, scope, first, initial_days, legacy):
    with lab.http():
        grant_intake(lab, scope)
        assert lab.post("intake", read_history(scope)) == DENIED
        assert lab.post("intake", first) == DENIED
        revoke_intake(lab)
        history_grant(lab, scope)

        check_history(lab, scope, 0, [])
        assert lab.post("intake", legacy) == DENIED
        for expected in ([SOURCES[0], SOURCES[0]], [OTHER], [SOURCES[1], SOURCES[0]]):
            assert lab.post("intake", {**first, "expected": expected}) == INVALID

        # 確定後の応答本文を受け取らず、次の HTTP プロセスから同じ要求を再送する。
        discard_response_body(lab, json_bytes(first))
        check_receipts(lab, 1)
        check_history(lab, scope, 1, initial_days)
    print("PASS: 取込用途と出典を照合し、最初の6日を1件の受付として確定")


def interrupt(lab, scope, first, following, initial_days):
    dump = ["pg_dump", *archive_connection(lab), "--format=custom"]
    archive = run(dump, env=lab.pg, check=True, stdout=PIPE, stderr=PIPE).stdout
    # この隔離 DB でのみ、受付を書いた後のチェックポイント更新を拒否させる。
    lab.sql("ALTER TABLE strait_lab.intake_checkpoints ADD CHECK (generation = 1)")
    with lab.http():
        assert lab.post("intake", json_bytes(first)) == receipt(first, 1, ["first"] * 6)
        assert lab.post("intake", following) == UNAVAILABLE
        check_receipts(lab, 1)
        check_history(lab, scope, 1, initial_days)
    print("PASS: 後半の確定失敗で受付も取り消され、前半6日だけが残る")
    return archive


def restore(lab, scope, archive, current):
    command = ["pg_restore", *archive_connection(lab), "--single-transaction"]
    lab.sql("CREATE ROLE strait_app NOLOGIN NOINHERIT; CREATE ROLE strait_local NOLOGIN NOINHERIT;")
    run(command, env=lab.pg, input=archive, check=True, stdout=PIPE, stderr=PIPE)
    assert lab.sql("SELECT rolcanlogin FROM pg_roles WHERE rolname='strait_local'") == "f"
    assert permissions(lab) == current
    grant, = current["intake"]
    assert grant["history_only"] is True
    assert reconcile(lab, current)
    lab.scope["STRAIT_PURPOSE"] = scope["purpose"]


def check_corrections(lab, scope, following, details, first):
    changed = {**row(SOURCES[0], 2, "件", "42"), "acquired_at": CORRECTION_TIME}
    correction = request(scope, 0x713, [SOURCES[0]], changed)
    previous = {**first, "request_id": uid(0x714)}
    original_receipt = receipt(first, 1, ["first"] * 6)

    with lab.http():
        assert lab.post("intake", json_bytes(first)) == original_receipt
        check_receipts(lab, 1)
        check_history(lab, scope, 1, details[:6])
        assert lab.post("intake", following) == receipt(following, 2, ["first"] * 6)
        check_history(lab, scope, 2, details)
        assert lab.post("intake", correction) == receipt(correction, 3, ["updated"])
        details[0] = detail(changed, CORRECTION_ACQUIRED)
        assert lab.post("intake", previous) == receipt(previous, 4, ["replay"] * 6)
        check_history(lab, scope, 4, details)
        check_receipts(lab, 4)
    print("PASS: 別クラスタへの復元後も受付を二重に作らず残り6日を追加し、旧版の再取込でも訂正を保持")


def check_holds_and_revocation(lab, scope, details, first, legacy):
    revised_columns = {**row(SOURCES[6], 2, "件", "70"), "acquired_at": CORRECTION_TIME}
    revised_unit = {**row(SOURCES[7], 2, "件", "80"), "acquired_at": CORRECTION_TIME}
    renamed = dict(revised_columns)
    renamed["count"] = renamed.pop("observation")
    wrong_unit = {**revised_unit, "unit": "千件"}
    sources = list(SOURCES[6:8])
    damaged = request(scope, 0x715, sources, renamed, wrong_unit)
    fixed = request(scope, 0x716, sources, revised_columns, revised_unit)
    fresh = {**fixed, "request_id": uid(0x717)}

    with lab.http():
        assert lab.post("intake", damaged) == receipt(damaged, 5, ["invalid", "wrong_unit"], sources)
        # 保留が生じる前の受付は再取得できる。現在の保留と受付世代は動かさない。
        assert lab.post("intake", json_bytes(first)) == receipt(first, 1, ["first"] * 6)
        check_history(lab, scope, 5, details, held=(6, 7))
        assert lab.post("intake", fixed) == receipt(fixed, 6, ["updated", "updated"])
        details[6:8] = [detail(entry, CORRECTION_ACQUIRED) for entry in (revised_columns, revised_unit)]
        check_history(lab, scope, 6, details)

        other = {**scope, "business_id": OTHER}
        assert lab.post("intake", read_history(other)) == DENIED
        assert lab.post("intake", request(other, 0x716, sources, revised_columns, revised_unit)) == DENIED
        assert lab.post("intake", request(other, 0x717, sources, revised_columns, revised_unit)) == DENIED

        revoke_intake(lab)
        assert lab.post("intake", read_history(scope)) == DENIED
        assert lab.post("intake", fixed) == lab.post("intake", fresh) == DENIED
        grant_intake(lab, scope)
        assert lab.post("intake", read_history(scope)) == DENIED
        assert lab.post("intake", fresh) == lab.post("intake", legacy) == DENIED
        revoke_intake(lab)
        history_grant(lab, scope)
        assert lab.post("intake", fixed) == CONFLICT
        check_history(lab, scope, 6, details)
        check_receipts(lab, 6)
        assert lab.post("intake", fresh) == receipt(fresh, 7, ["replay", "replay"])
        check_history(lab, scope, 7, details)
        check_receipts(lab, 7)
    print("PASS: 列名と単位が変わった2日だけを保留して復旧し、別事業・撤回・用途の変更を拒否。受付7件")


def check_publication_denied(lab, scope, details):
    lab.sql("", "-f", "db/fixtures/publication.sql")
    read = {"operation": "read_work", "scope": scope}
    revised = {**row(SOURCES[2], 2, "件", "52"), "acquired_at": CORRECTION_TIME}
    incoming = request(scope, 0x719, [SOURCES[2]], revised)
    with lab.http():
        original = result(lab.post("work", read))
        assert original["sources"][-1]["evidence"]["source"]["revision"] == 1
        lab.sql(GRANT, "-v", "VERBOSITY=sqlstate", reject="23503")
        assert lab.sql("SELECT count(*) FROM strait_lab.publication_grants") == "0"
        assert lab.post("intake", incoming) == receipt(incoming, 8, ["updated"])
        details[2] = detail(revised, CORRECTION_ACQUIRED)
        check_history(lab, scope, 8, details)
        check_receipts(lab, 8)
        assert result(lab.post("work", read)) == original
    assert lab.sql("SELECT count(*) FROM strait_lab.publication_pending") == "0"
    print("PASS: 履歴用の発行許可は23503で拒否し、履歴の訂正後も既存報告を保持")


def check_parallel_grants(lab, scope):
    business = scope["business_id"]
    env = {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}
    with patch.dict(os.environ, env, clear=True), connection() as first, connection() as second:
        for client in (first, second):
            client.expect("SET SESSION AUTHORIZATION strait_local; SELECT session_user", "strait_local")

        for case, end in enumerate(("COMMIT", "ROLLBACK")):
            work = uid(0x760 + case)
            leader = uid(0x730 + 2 * case)
            follower = uid(0x731 + 2 * case)
            lab.sql("""
                INSERT INTO strait.works (business_id,purpose,work_id,objective)
                VALUES (:'business','client_operations',:'work','架空の同時取込');
                INSERT INTO strait.work_grants(actor_id,business_id,purpose,work_id,entry,operation)
                VALUES (:'web',:'business','client_operations',:'work','web','read_work'),
                       (:'other_web',:'business','client_operations',:'work','web','read_work');
            """, "-v", "business=" + business, "-v", "work=" + work,
                "-v", "web=" + WEB, "-v", "other_web=" + ANOTHER_WEB)
            history_grant(lab, {**scope, "work_id": work})
            assert allow(lab, business, work, actor=ANOTHER_WEB).isdigit()

            first.expect(f"{TX} {access(actor=WEB, business=business, work=work)}", "t")
            second.expect(f"{TX} {access(actor=ANOTHER_WEB, business=business, work=work)}", "t")
            first.send(begin(leader))
            assert json.loads(first.receive()) == [[0, None, None]]
            second.send(begin(follower))
            first.wait_for_blocked(second)
            first.expect(commit(leader, 0, b"\x31"), "1")
            first.expect(f"{end}; SELECT 1", "1")

            waiting = json.loads(second.receive())
            if end == "COMMIT":
                assert waiting == []
                second.expect(commit(follower, 0, b"\x32"), "null")
                expected = f"{WEB}|{leader}|t|1|31"
            else:
                assert waiting == [[0, None, None]]
                second.expect(commit(follower, 0, b"\x32"), "1")
                expected = f"{ANOTHER_WEB}|{follower}|f|1|32"
            second.expect("COMMIT; SELECT 1", "1")
            assert lab.sql("""
                SELECT r.actor_id,r.request_id,r.history_only,r.generation,encode(c.checkpoint,'hex')
                FROM strait_lab.intake_receipts r LEFT JOIN strait_lab.intake_checkpoints c
                    USING (business_id,purpose,work_id,generation)
                WHERE r.business_id=:'business' AND r.purpose='client_operations' AND r.work_id=:'work'
            """, "-v", "business=" + business, "-v", "work=" + work) == expected
    print("PASS: 別主体の異なる用途は待機後に先行確定なら拒否し、先行取消なら初回を受領")


def exercise(binaries):
    days = [row(source, 1, "件", str(value)) for value, source in enumerate(SOURCES)]
    # 1日の値は実測ゼロ、2日は欠測として受領する。未取込の日とは異なる。
    days[1]["observation"] = {"state": "missing"}
    details = [detail(entry, FIRST_ACQUIRED) for entry in days]
    with laboratory(binaries, seed_sales=False) as source:
        scope = configure(source, "client_operations")
        source.sql("", "-f", "db/fixtures/intake.sql")
        first = request(scope, 0x711, list(SOURCES[:6]), *days[:6])
        following = request(scope, 0x712, list(SOURCES[6:]), *days[6:])
        legacy = request(scope, 0x718, "cost", row(COST, 1, "円", "12000"))
        check_initial(source, scope, first, details[:6], legacy)
        archive = interrupt(source, scope, first, following, details[:6])
        current = permissions(source)

    with empty_cluster(binaries) as target:
        restore(target, scope, archive, current)
        check_corrections(target, scope, following, details, first)
        check_holds_and_revocation(target, scope, details, first, legacy)
        check_publication_denied(target, scope, details)
        check_parallel_grants(target, scope)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    exercise(sys.argv[1])
