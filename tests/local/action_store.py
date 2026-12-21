"""架空の原稿・報告を HTTP で保存し、施策の記録は DB の実行ロールで検査する。"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor

from folio import configure, save
from lab import OTHER, SCOPE, laboratory, uid
from sales import CONFLICT, result


PERFORMED = "2025-02-01T10:00:00+09:00"
REVIEW = "2025-02-08T10:00:00+09:00"
DEFER = {"choice": "deferred", "performed": "", "review": REVIEW}
ACCEPT = {"choice": "accepted", "performed": PERFORMED, "review": REVIEW}
REJECT = {"choice": "rejected", "performed": "", "review": ""}


def allow(lab, purpose):
    lab.sql("""
        INSERT INTO strait_lab.action_grants(grant_id)
        SELECT grant_id FROM strait.work_grants
        WHERE purpose=:'purpose' AND entry='web' AND operation='read_work'
          AND business_id=:'business' AND work_id=:'work' AND actor_id=:'actor'
    """, "-v", "purpose=" + purpose, "-v", "business=" + SCOPE["business_id"],
            "-v", "work=" + SCOPE["work_id"], "-v", "actor=" + uid(26))


def query(lab, purpose, sql, params=None, *, entry="web", operation="read_work",
          business=SCOPE["business_id"], work=SCOPE["work_id"], reject=False, rollback=False):
    values = {"actor": uid(27 if entry == "mcp" else 26), "purpose": purpose, "entry": entry,
              "business": business, "work": work, "operation": operation, **(params or {})}
    args = [part for key, value in values.items() for part in ("-v", f"{key}={value}")]
    tx = r"""
        BEGIN;
        SET LOCAL ROLE strait_app;
        SET LOCAL statement_timeout='5s';
        SELECT strait.begin_access(:'actor',:'business',:'purpose',:'work',:'entry',:'operation') AS allowed \gset
    """
    return lab.sql(tx + sql + ("; ROLLBACK;" if rollback else "; COMMIT;"),
                   "-U", "strait_local", "-v", "VERBOSITY=sqlstate", *args, reject=reject)


def record(lab, purpose, fields, **options):
    return query(lab, purpose, """
        SELECT strait_lab.record_action(:'request',:'artifact_id',:'revision',:'action',:'choice',:'note',
                 NULLIF(:'performed','')::timestamptz,NULLIF(:'review','')::timestamptz)
    """, fields, **options)


def history(lab, purpose, **options):
    return json.loads(query(lab, purpose, """
        SELECT coalesce(jsonb_agg(to_jsonb(e) ORDER BY event_id),'[]') FROM strait_lab.action_events e
    """, **options))


def invalid_inputs(lab, purpose, pending):
    zero = "00000000-0000-0000-0000-000000000000"
    for change in ({"action": zero}, {"request": zero}, {"artifact_id": uid(699)}, {"revision": 2},
                   {"note": " \n\t　"}, {"note": "語" * 2001}, {"choice": "unknown"},
                   {"review": ""}, {"review": "infinity"}, {"performed": PERFORMED},
                   {"review": "9999-12-31T23:59:59-01:00"}, {"review": "0001-01-01T00:00:00+09:00"},
                   {**ACCEPT, "performed": "0001-01-01T00:00:00+09:00"},
                   {**ACCEPT, "performed": ""}, {**ACCEPT, "review": ""}, {**ACCEPT, "review": PERFORMED},
                   {**ACCEPT, "performed": "-infinity"}, {**ACCEPT, "review": "infinity"},
                   {**ACCEPT, "performed": "2999-01-01", "review": "2999-01-02"},
                   {**REJECT, "performed": PERFORMED}, {**REJECT, "review": REVIEW}):
        assert not record(lab, purpose, {**pending, **change}), change
    assert history(lab, purpose) == []
    assert record(lab, purpose, {**pending, **ACCEPT, "performed": "0001-01-01T00:00:00Z",
                                  "review": "9999-12-31T23:59:59.999999Z"}, rollback=True)
    assert record(lab, purpose, pending, rollback=True)
    assert history(lab, purpose) == []
    print("PASS: 未保存版・空白・長文・状態と日時の不整合を拒否、途中取消しで履歴なし")


def progression(lab, purpose, pending):
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(lambda _: record(lab, purpose, pending), range(4)))
    first = replies[0]
    assert first and replies == [first] * 4
    record(lab, purpose, {**pending, "revision": 2}, reject="P0001")
    record(lab, purpose, {**pending, "artifact_id": uid(699)}, reject="P0001")
    for change in ({"note": "変更"}, {"review": PERFORMED}, {"action": uid(620)}, {"request": uid(500)},
                   {"request": uid(601)}):
        record(lab, purpose, {**pending, **change}, reject="P0001")

    with lab.http():
        request = save({**SCOPE, "purpose": purpose})
        assert lab.post("work", {**request, "request_id": pending["request"]}) == CONFLICT
        target = {"mode": "revise", "artifact_id": pending["artifact_id"], "revision": 1}
        request["draft"]["body"] = "架空の改訂"
        revised = result(lab.post("work", {**request, "target": target, "request_id": uid(550)}))
        assert revised["revision"] == 2

    done = {**pending, **ACCEPT, "request": uid(601), "note": "手順を見直して説明を追記した"}
    record(lab, purpose, {**done, "revision": 2}, reject="P0001")
    second = record(lab, purpose, done)
    assert second and second != first
    assert record(lab, purpose, pending) == first
    assert record(lab, purpose, {**done, "performed": "2025-02-01T01:00:00Z"}) == second
    record(lab, purpose, {**done, "performed": "2025-02-01T02:00:00Z"}, reject="P0001")
    record(lab, purpose, {**done, **REJECT, "request": uid(602)}, reject="P0001")

    before, after = history(lab, purpose)
    assert [before["event_id"], after["event_id"]] == [int(first), int(second)]
    assert before["disposition"] == "deferred" and before["implementation_id"] is None
    assert before["performed_at"] is None and before["note"] == pending["note"]
    assert after["disposition"] == "accepted" and after["note"] == done["note"]
    assert before["decision_id"] != after["decision_id"] and after["implementation_id"]
    assert before["action_id"] == after["action_id"] == pending["action"]
    assert before["artifact_id"] == after["artifact_id"] == pending["artifact_id"]
    assert before["revision"] == after["revision"] == 1 and before["review_at"] == after["review_at"]
    assert query(lab, purpose, """
        SELECT count(*) FROM strait.implementations i JOIN strait.decisions d
              USING (business_id,purpose,work_id,decision_id)
        WHERE i.implementation_id=:'implementation_id' AND i.decision_id=:'decision_id'
          AND i.description=d.reason AND d.reason=:'note' AND i.performed_at=:'performed'
          AND i.performed_at<=d.decided_at
    """, {**done, "decision_id": after["decision_id"], "implementation_id": after["implementation_id"]}) == "1"
    print("PASS: 同時4要求が1件、他操作と競合、改訂後も旧版で実施、進展後の再送は元の受付")

    another = {**pending, "request": uid(602), "action": uid(612)}
    assert record(lab, purpose, another)
    assert record(lab, purpose, {**another, **REJECT, "request": uid(603)})
    record(lab, purpose, {**another, **ACCEPT, "request": uid(604)}, reject="P0001")
    assert record(lab, purpose, {**done, "request": uid(604), "action": uid(614), "revision": 2})
    assert record(lab, purpose, {**pending, **REJECT, "request": uid(605), "action": uid(615), "note": "語"*2000})
    rows = history(lab, purpose)
    assert [row["disposition"] for row in rows[2:]] == ["deferred", "rejected", "accepted", "rejected"]
    assert rows[3]["review_at"] is None and rows[3]["implementation_id"] is None
    assert rows[4]["revision"] == 2 and rows[4]["implementation_id"] != after["implementation_id"]
    print("PASS: 同一版の別施策、保留から見送り、初回の実施・見送り、終端からの変更拒否")


def permissions(lab, purpose, pending):
    rows = history(lab, purpose)
    assert history(lab, purpose, entry="mcp") == rows
    assert not record(lab, purpose, pending, entry="mcp")
    for options in ({"operation": "save_draft"}, {"business": OTHER}, {"work": uid(99)}):
        assert not record(lab, purpose, pending, **options)
        assert history(lab, purpose, **options) == []
    assert not record(lab, "sales", pending)
    assert history(lab, "sales") == []
    for sql in ("SELECT request_id FROM strait_lab.action_receipts",
                "INSERT INTO strait_lab.action_grants(grant_id) VALUES (1)",
                "DELETE FROM strait_lab.action_receipts", "DELETE FROM strait.decisions",
                "DELETE FROM strait.implementations"):
        query(lab, purpose, sql, reject="42501")
    lab.sql("DELETE FROM strait_lab.action_grants")
    assert history(lab, purpose) == rows
    assert not record(lab, purpose, pending)
    assert not record(lab, purpose, {**pending, "revision": 99})
    allow(lab, purpose)
    record(lab, purpose, pending, reject="P0001")
    fresh = {**pending, "action": uid(616), "request": uid(606)}
    assert record(lab, purpose, fresh)
    lab.sql("""
        DELETE FROM strait.work_grants
        WHERE purpose=:'purpose' AND entry='web' AND operation='read_work'
    """, "-v", "purpose=" + purpose)
    assert not record(lab, purpose, fresh) and history(lab, purpose) == []
    assert len(history(lab, purpose, entry="mcp")) == len(rows)+1
    lab.sql("""
        INSERT INTO strait.work_grants (actor_id,business_id,purpose,work_id,entry,operation)
        VALUES (:'actor',:'business',:'purpose',:'work','web','read_work')
    """, "-v", "actor=" + uid(26), "-v", "business=" + SCOPE["business_id"],
            "-v", "purpose=" + purpose, "-v", "work=" + SCOPE["work_id"])
    assert len(history(lab, purpose)) == len(rows)+1 and not record(lab, purpose, fresh)
    allow(lab, purpose)
    record(lab, purpose, fresh, reject="P0001")
    assert record(lab, purpose, {**fresh, **REJECT, "request": uid(607)})
    print("PASS: 入口・事業・仕事・目的の分離、直接変更不可、追記だけの撤回と閲覧再発行")


def workflow(lab, purpose):
    if not lab.sql("SELECT to_regclass('strait_lab.action_events')"):
        lab.sql("", "-f", "db/fixtures/actions.sql")
    scope = configure(lab, purpose)
    with lab.http():
        draft = result(lab.post("work", save(scope)))
    pending = {**DEFER, "artifact_id": draft["artifact_id"], "revision": draft["revision"],
               "action": uid(610), "request": uid(600), "note": "確認が必要"}
    assert not record(lab, purpose, pending)
    allow(lab, purpose)
    invalid_inputs(lab, purpose, pending)
    progression(lab, purpose, pending)
    permissions(lab, purpose, pending)
    for table, count in (("strait.decisions", 8), ("strait.implementations", 2),
                         ("strait.outcomes", 0), ("strait_jobs.outbox", 0), ("strait_lab.contact_events", 0)):
        assert lab.sql(f"SELECT count(*) FROM {table}") == str(count), table
    print(f"PASS: {purpose} 判断8件・実施2件、観測・外部依頼・営業接触は0件")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    for purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as instance:
            workflow(instance, purpose)
