"""隔離 DB に対する顧客運用の明細取込を、実際の HTTP 入口から試す。"""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
import sys
from urllib.parse import urlsplit

from folio import configure, save
from intake_store import app, commit
from lab import OTHER, laboratory, uid
from sales import CONFLICT, DENIED, result


COST = uid(0x304)
RECEPTIONS = uid(0x305)
REJECTED_VALUE = "314159265358"
INVALID = {"status": "error", "code": "invalid_input"}
UNAVAILABLE = {"status": "error", "code": "unavailable"}


def row(source, revision, unit, value, finality="final"):
    return {
        "source_id": source,
        "revision": revision,
        "acquired_at": "2026-12-15T10:00:00+09:00",
        "unit": unit,
        "observation": {"state": "measured", "value": value, "finality": finality},
    }


def request(scope, number, expected, *rows):
    return {
        "operation": "import_details",
        "scope": scope,
        "request_id": uid(number),
        "expected": expected,
        "file": {"scope": scope, "rows": list(rows)},
    }


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def receipt(body, generation, rows, held=()):
    return {
        "status": "ok",
        "result": {
            "operation": "import_details",
            "scope": body["scope"],
            "request_id": body["request_id"],
            "generation": str(generation),
            "rows": rows,
            "absent": [],
            "held": list(held),
        },
    }


def grant_intake(lab, scope):
    lab.sql("""
        INSERT INTO strait_lab.intake_grants(grant_id)
        SELECT grant_id FROM strait.work_grants
        WHERE business_id=:'business' AND purpose='client_operations' AND work_id=:'work'
            AND actor_id=:'actor' AND entry='web' AND operation='read_work'
    """, "-v", "business=" + scope["business_id"], "-v", "work=" + scope["work_id"],
        "-v", "actor=" + uid(26))


def discard_response_body(lab, body):
    # 確定後に届くヘッダーだけを確認し、呼出側は受付の本文を受け取らずに再送する。
    with closing(HTTPConnection("127.0.0.1", urlsplit(lab.url).port, timeout=16)) as connection:
        connection.request("POST", "/api/intake", body, {
            "Content-Type": "application/json",
            "Authorization": "Bearer " + lab.token,
        })
        with connection.getresponse() as response:
            assert response.status == 200 and response.getheader("cache-control") == "no-store"


def check_history_excludes(lab, value):
    assert lab.sql("""
        SELECT NOT EXISTS (
            SELECT FROM strait_lab.intake_checkpoints
            WHERE position(decode(:'value','hex') IN checkpoint) > 0
        ) AND NOT EXISTS (
            SELECT FROM strait_lab.intake_receipts
            WHERE position(decode(:'value','hex') IN convert_to(response::text,'UTF8')) > 0
        )
    """, "-v", "value=" + value.hex()) == "t"


def check_other_scope(lab, body):
    scope = body["scope"]
    for other in ({**scope, "business_id": OTHER}, {**scope, "work_id": uid(999)}):
        assert lab.post("intake", {**body, "scope": other}) == DENIED
        assert lab.post("intake", {**body, "file": {**body["file"], "scope": other}}) == DENIED


def receive_and_retry(lab, scope):
    read = {"operation": "read_work", "scope": scope}
    report = save(scope)
    cost = row(COST, 1, "円", "12000")
    provisional = row(RECEPTIONS, 1, "件", "6", "provisional")
    confirmed = row(RECEPTIONS, 2, "件", "8")
    first = request(scope, 0x401, "both", cost, provisional)
    confirmation = request(scope, 0x402, "receptions", confirmed)
    wire = json_bytes(confirmation)
    confirmed_receipt = receipt(confirmation, 2, ["updated"])

    with lab.http():
        assert lab.post("intake", first, 403, Authorization="") == DENIED
        assert result(lab.post("work", read))["scope"] == scope
        assert lab.post("intake", first) == DENIED
        lab.sql("", "-f", "db/fixtures/intake.sql")
        assert lab.post("intake", first) == DENIED
        print("PASS: 閲覧できる仕事でも取込機能の導入前と導入後の未許可はどちらも拒否")
        saved = result(lab.post("work", report))
        assert saved["revision"] == 1
        original_work = result(lab.post("work", read))

        grant_intake(lab, scope)
        assert lab.post("intake", json_bytes(first).ljust(65537), 413) == INVALID
        check_other_scope(lab, first)
        assert lab.post("intake", {**first, "request_id": report["request_id"]}) == CONFLICT
        assert lab.post("intake", first) == receipt(first, 1, ["first", "first"])
        check_other_scope(lab, first)
        assert lab.post("intake", first) == receipt(first, 1, ["first", "first"])
        assert lab.post("work", {**report, "request_id": first["request_id"]}) == CONFLICT
        print("PASS: HTTP 入口の認可と本文の上限・仕事の照合・下書き保存と要求 ID の競合")

        discard_response_body(lab, wire)
        assert lab.sql("SELECT count(*) FROM strait_lab.intake_receipts") == "2"
        assert lab.post("intake", wire) == confirmed_receipt
        assert lab.post("intake", wire + b"\n") == CONFLICT
        different = row(RECEPTIONS, 2, "件", REJECTED_VALUE)
        conflicting = request(scope, 0x403, "receptions", different)
        changed = {**conflicting, "request_id": confirmation["request_id"]}
        assert lab.post("intake", json_bytes(changed)) == CONFLICT
        assert lab.post("intake", conflicting) == receipt(conflicting, 3, ["conflict"], [RECEPTIONS])
        print("PASS: 応答本文を破棄した確定を1件だけ再取得し、変更された本文を拒否")

    with lab.http():
        assert lab.post("intake", wire) == confirmed_receipt
        # 受付を対象に含めない次の要求で、保存済みの保留が残ったことを確認する。
        cost_only = request(scope, 0x404, "cost", cost)
        assert lab.post("intake", cost_only) == receipt(cost_only, 4, ["replay"], [RECEPTIONS])
        reimport = {**confirmation, "request_id": uid(0x405)}
        assert lab.post("intake", reimport) == receipt(reimport, 5, ["replay"])
        assert result(lab.post("work", read)) == original_work
    print("PASS: 再起動後の旧応答の再送で保留が残り、新しい要求で保留を解除")
    return original_work


def check_raw_rows(lab, scope):
    revised_cost = row(COST, 2, "円", "12500")
    corrected = row(RECEPTIONS, 3, "件", "5")
    both = request(scope, 0x406, "both", revised_cost, corrected)
    wire = json_bytes(both)
    repeated_key = f'"value": "{REJECTED_VALUE}", "value": "5"'.encode("ascii")
    duplicate = wire.replace(b'"value": "5"', repeated_key)
    assert duplicate != wire

    with lab.http():
        assert lab.post("intake", duplicate) == receipt(both, 6, ["updated", "invalid"], [RECEPTIONS])
        check_history_excludes(lab, REJECTED_VALUE.encode("ascii"))
        check_history_excludes(lab, duplicate)
        corrected_request = request(scope, 0x407, "receptions", corrected)
        accepted = receipt(corrected_request, 7, ["updated"])
        assert lab.post("intake", corrected_request) == accepted
    print("PASS: 重複キーの行だけが保留され、受付履歴に原文や拒否値を含まない")
    return corrected_request, accepted


def check_recovery_and_revocation(lab, scope, previous, accepted, original_work):
    checkpoint = lab.sql("SELECT encode(checkpoint, 'hex') FROM strait_lab.intake_checkpoints")
    # この試験専用 DB のチェックポイントを壊し、同じ版のバックアップで戻す。
    lab.sql("UPDATE strait_lab.intake_checkpoints SET checkpoint = decode('00','hex')")
    retry = request(scope, 0x408, "receptions", *previous["file"]["rows"])
    with lab.http():
        check_other_scope(lab, retry)
        check_other_scope(lab, previous)
        print("PASS: 要求や明細の仕事が異なれば、受付履歴や復元の可否によらず拒否")
        assert lab.post("intake", retry) == UNAVAILABLE
        assert lab.post("intake", previous) == accepted
        assert lab.sql("SELECT generation FROM strait_lab.intake_checkpoints") == "7"
        assert lab.sql("SELECT count(*) FROM strait_lab.intake_receipts") == "7"
        lab.sql("UPDATE strait_lab.intake_checkpoints SET checkpoint = decode(:'saved','hex')",
                "-v", "saved=" + checkpoint)
        assert lab.post("intake", retry) == receipt(retry, 8, ["replay"])
        print("PASS: 復元に失敗した新規受付を作らず、状態が戻れば同じ要求を受領")

        lab.sql("DELETE FROM strait_lab.intake_grants")
        fresh = {**retry, "request_id": uid(0x409)}
        assert lab.post("intake", retry) == lab.post("intake", fresh) == DENIED
        read = {"operation": "read_work", "scope": scope}
        assert result(lab.post("work", read)) == original_work
        grant_intake(lab, scope)
        assert lab.post("intake", retry) == CONFLICT
        assert lab.post("intake", fresh) == receipt(fresh, 9, ["replay"])
        lab.sql("DELETE FROM strait.work_grants WHERE purpose='client_operations' "
                "AND entry='web' AND operation='read_work'")
        assert lab.post("intake", fresh) == DENIED
        assert lab.post("intake", {**fresh, "request_id": uid(0x40A)}) == DENIED
        assert lab.post("work", read) == DENIED

    assert lab.sql("SELECT count(*) FROM strait_lab.intake_receipts") == "9"
    assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "1"
    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
    print("PASS: 撤回前の受付を再発行後も拒否・受付9件・既存報告1版・外部依頼なし")


def check_acquisition_time(lab):
    scope = configure(lab, "client_operations")
    lab.sql("", "-f", "db/fixtures/intake.sql")
    grant_intake(lab, scope)
    read = {"operation": "read_work", "scope": scope}
    count = row(RECEPTIONS, 1, "件", "8")
    early = {**count, "acquired_at": "0001-01-01T00:00:00+09:00"}
    late = {**count, "acquired_at": "9999-12-31T23:59:59-01:00"}
    first = request(scope, 0x411, "both", row(COST, 1, "円", "12000"), early)
    second = request(scope, 0x412, "receptions", late)
    fixed = request(scope, 0x413, "receptions", count)
    with lab.http():
        original = result(lab.post("work", read))
        for _ in range(2):
            assert lab.post("intake", first) == receipt(first, 1, ["first", "invalid"], [RECEPTIONS])
        assert lab.post("intake", second) == receipt(second, 2, ["invalid"], [RECEPTIONS])
        assert lab.post("intake", fixed) == receipt(fixed, 3, ["first"])
        assert result(lab.post("work", read)) == original
        assert lab.sql("SELECT count(*) FROM strait_lab.intake_receipts") == "3"
    print("PASS: UTC変換後の年が範囲外の受付だけを保留し、時刻修正後に初回受領。既存報告に変更なし")


def check_rejected_replay(lab, body, generation, checkpoint, wrong):
    wire = json_bytes(body)
    fingerprint = sha256(b"strait:local:client-operations:december:v1\0" + wire).digest()
    sql = commit(body["request_id"], generation - 1, checkpoint, wrong, fingerprint)
    assert app(lab, sql) == str(generation)
    assert lab.post("intake", wire) == UNAVAILABLE


def check_mismatched_response(lab):
    scope = configure(lab, "client_operations")
    lab.sql("", "-f", "db/fixtures/intake.sql")
    grant_intake(lab, scope)
    first = request(scope, 0x431, "both", row(COST, 1, "円", "12000"), row(RECEPTIONS, 1, "件", "6"))
    with lab.http():
        expected = receipt(first, 1, ["first", "first"])
        assert lab.post("intake", first) == expected
        # 履歴の書き換えは行わず、保存側が誤った応答を登録した例を別々の要求で作る。
        checkpoint = bytes.fromhex(lab.sql("SELECT encode(checkpoint, 'hex') FROM strait_lab.intake_checkpoints"))
        malformed = [
            {"operation": "save_draft"},
            {"scope": {**scope, "work_id": uid(999)}},
            {"request_id": uid(998)},
            {"extra": "unexpected"},
            {"rows": ["first", "other"]},
            {"rows": ["first"]},
            {"generation": "0"},
            {"held": [COST, COST]},
            {"absent": [RECEPTIONS, COST]},
            {"absent": [COST]},
            {"absent": [COST], "held": [COST]},
            {"held": [uid(997)]},
            {"absent": [uid(996)]},
        ]
        for generation, change in enumerate(malformed, start=2):
            body = {**first, "request_id": uid(0x430 + generation)}
            wrong = receipt(body, generation, ["replay", "replay"])
            wrong["result"].update(change)
            check_rejected_replay(lab, body, generation, checkpoint, wrong)
        assert lab.post("intake", first) == expected
        assert lab.sql("SELECT count(*) FROM strait_lab.intake_receipts") == str(len(malformed) + 1)
        assert lab.sql("SELECT generation FROM strait_lab.intake_checkpoints") == str(len(malformed) + 1)
    print("PASS: 保存した応答の仕事・要求・形式の誤りを再送時に拒否し、正常な旧応答を保持")


def check_missing_source(lab):
    scope = configure(lab, "client_operations")
    lab.sql("", "-f", "db/fixtures/intake.sql")
    grant_intake(lab, scope)
    first = request(scope, 0x451, "both", row(COST, 1, "円", "12000"))
    expected = receipt(first, 1, ["first"], [RECEPTIONS])
    expected["result"]["absent"] = [RECEPTIONS]
    with lab.http():
        assert lab.post("intake", first) == lab.post("intake", first) == expected
        checkpoint = bytes.fromhex(lab.sql("SELECT encode(checkpoint, 'hex') FROM strait_lab.intake_checkpoints"))
        for generation, changes in enumerate(({"held": []}, {"absent": []}), start=2):
            body = {**first, "request_id": uid(0x450 + generation)}
            wrong = receipt(body, generation, ["replay"], [RECEPTIONS])
            wrong["result"].update({"absent": [RECEPTIONS], **changes})
            check_rejected_replay(lab, body, generation, checkpoint, wrong)
        assert lab.post("intake", first) == expected
    print("PASS: 欠落した出典は欠落・保留の両方に含む応答だけを再送")


def check_connection_and_state(lab):
    scope = configure(lab, "client_operations")
    lab.sql("", "-f", "db/fixtures/intake.sql")
    grant_intake(lab, scope)
    read = {"operation": "read_work", "scope": scope}
    first = request(scope, 0x421, "both", row(COST, 1, "円", "12000"), row(RECEPTIONS, 1, "件", "6"))
    with lab.http():
        for index, level in enumerate(("serializable", "repeatable read"), start=1):
            # この演習専用の接続ロールで、DB 側の既定値が異なる場合を試す。
            lab.sql("ALTER ROLE strait_local SET default_transaction_isolation = :'level'",
                    "-v", "level=" + level)
            assert result(lab.post("work", read))["scope"] == scope
            body = {**first, "request_id": uid(0x420 + index)}
            expected = receipt(body, index, ["first" if index == 1 else "replay"] * 2)
            assert lab.post("intake", body) == lab.post("intake", body) == expected
        print("PASS: 接続ロールの既定値によらず閲覧と新規の取込、再送が可能")
        lab.sql("DELETE FROM strait_lab.intake_checkpoints")
        assert lab.post("intake", {**first, "request_id": uid(0x423)}) == UNAVAILABLE
        assert lab.post("intake", first) == receipt(first, 1, ["first", "first"])
        assert lab.sql("SELECT count(*) FROM strait_lab.intake_receipts") == "2"
        assert lab.sql("SELECT count(*) FROM strait_lab.intake_checkpoints") == "0"
        print("PASS: 保存状態の欠落時は新規要求を復旧待ちとし、元の応答だけ再取得")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    with laboratory(sys.argv[1]) as lab:
        scope = configure(lab, "client_operations")
        original = receive_and_retry(lab, scope)
        previous, response = check_raw_rows(lab, scope)
        check_recovery_and_revocation(lab, scope, previous, response, original)
    with laboratory(sys.argv[1]) as lab:
        check_acquisition_time(lab)
    with laboratory(sys.argv[1]) as lab:
        check_connection_and_state(lab)
    with laboratory(sys.argv[1]) as lab:
        check_mismatched_response(lab)
    with laboratory(sys.argv[1]) as lab:
        check_missing_source(lab)
