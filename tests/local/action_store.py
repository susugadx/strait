"""架空の原稿・報告を HTTP で保存し、施策の記録は DB の実行ロールで検査する。"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from folio import configure, save
from lab import OTHER, SCOPE, laboratory, uid
from sales import CONFLICT, result

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "db/tests"))
from access_concurrency import connection


PERFORMED = "2025-02-01T10:00:00+09:00"
REVIEW = "2025-02-08T10:00:00+09:00"
DEFER = {"choice": "deferred", "performed": "", "review": REVIEW}
ACCEPT = {"choice": "accepted", "performed": PERFORMED, "review": REVIEW}
REJECT = {"choice": "rejected", "performed": "", "review": ""}
CHECK_DUE = "SELECT strait_lab.record_due_actions()"


def allow(lab, purpose, *, work=SCOPE["work_id"]):
    lab.sql("""
        INSERT INTO strait_lab.action_grants(grant_id)
        SELECT grant_id FROM strait.work_grants
        WHERE purpose=:'purpose' AND entry='web' AND operation='read_work'
          AND business_id=:'business' AND work_id=:'work' AND actor_id=:'actor'
    """, "-v", "purpose=" + purpose, "-v", "business=" + SCOPE["business_id"],
            "-v", "work=" + work, "-v", "actor=" + uid(26))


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


def reminder_rows(lab, purpose, **options):
    return json.loads(query(lab, purpose, """
        SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY event_id),'[]')
        FROM strait_lab.current_action_reminders r
    """, **options))


def concurrent_reminders(lab, purpose, first_sql, expected):
    before = reminder_rows(lab, purpose)
    env = {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}
    begin = f"""BEGIN; SET LOCAL ROLE strait_app;
        SELECT strait.begin_access('{uid(26)}','{SCOPE["business_id"]}','{purpose}',
                                   '{SCOPE["work_id"]}','web','read_work')"""
    with patch.dict(os.environ, env, clear=True), connection() as first, connection() as second:
        for client in (first, second):
            client.expect("SET SESSION AUTHORIZATION strait_local; SELECT session_user", "strait_local")
            client.expect(begin, "t")
        first.expect(first_sql, expected)
        second.send(CHECK_DUE)
        first.wait_for_blocked(second)
        assert reminder_rows(lab, purpose) == before
        first.expect("COMMIT; SELECT 1", "1")
        assert second.receive() == "0"
        second.expect("COMMIT; SELECT 1", "1")


def reject_in_other_work(lab, purpose, action):
    # 同じ資料を使う別の仕事で、元の保留より後に同じ施策 ID を見送る。
    scope = {**SCOPE, "purpose": purpose, "work_id": uid(99)}
    lab.sql("""
        INSERT INTO strait.works (business_id,purpose,work_id,objective)
            VALUES (:'business',:'purpose',:'other','架空の別の仕事');
        INSERT INTO strait.work_grants VALUES
            (:'web',:'business',:'purpose',:'other','web','read_work'),
            (:'web',:'business',:'purpose',:'other','web','save_draft');
        INSERT INTO strait.work_runs (business_id,purpose,work_id,run_id,request_id,recorded_at,input)
            SELECT business_id,purpose,:'other',run_id,gen_random_uuid(),recorded_at,input
            FROM strait.work_runs
            WHERE (business_id,purpose,work_id)=(:'business',:'purpose',:'work')
              AND input->>'kind'='editorial_sources';
        INSERT INTO strait.run_sources
            SELECT s.business_id,s.purpose,:'other',s.run_id,s.source_id,s.source_revision
            FROM strait.run_sources s JOIN strait.work_runs r USING (business_id,purpose,work_id,run_id)
            WHERE (s.business_id,s.purpose,s.work_id)=(:'business',:'purpose',:'work')
              AND r.input->>'kind'='editorial_sources'
    """, "-v", "web=" + uid(26), "-v", "business=" + SCOPE["business_id"], "-v", "purpose=" + purpose,
            "-v", "work=" + SCOPE["work_id"], "-v", "other=" + scope["work_id"])
    allow(lab, purpose, work=scope["work_id"])
    with patch.dict(lab.scope, STRAIT_WORK_ID=scope["work_id"]), lab.http():
        draft = result(lab.post("work", {**save(scope), "request_id": uid(640)}))
    fields = {**REJECT, "action": action, "artifact_id": draft["artifact_id"], "revision": draft["revision"],
              "request": uid(641), "note": "別の仕事で見送り"}
    assert record(lab, purpose, fields, work=scope["work_id"])


def effect_rows(lab, purpose, **options):
    return json.loads(query(lab, purpose, """
        SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY event_id),'[]')
        FROM strait_lab.due_effect_reviews r
    """, **options))


def expected_effect(event, *, uncollected=0, failed=0, missing=0, provisional=0, final=0):
    fields = ("business_id", "purpose", "work_id", "action_id", "event_id", "artifact_id", "revision",
              "implementation_id", "performed_at", "review_at")
    return {**{key: event[key] for key in fields},
            "outcome_count": uncollected + failed + missing + provisional + final,
            "not_collected_count": uncollected, "failed_count": failed, "missing_count": missing,
            "provisional_count": provisional, "final_count": final}


def effect_reviews(lab, purpose, future):
    # 結果受付の試験もこのモジュールの施策受付を使う。準備後にその入力手順を再利用する。
    import outcome_store as outcomes

    first, second = [e for e in history(lab, purpose) if e["disposition"] == "accepted"]
    assert (first["revision"], second["revision"]) == (1, 2)
    assert record(lab, purpose, {**future, **ACCEPT, "review": future["review"],
                                 "request": uid(650), "action": uid(651)})
    assert effect_rows(lab, purpose) == [expected_effect(first), expected_effect(second)]

    # 別の仕事に同じ施策 ID・説明と同じ観測 ID を使う。こちらの確定結果は混ぜない。
    other = uid(99)
    rejected, = history(lab, purpose, work=other)
    assert record(lab, purpose, {**ACCEPT, "action": first["action_id"], "note": first["note"],
                                 "artifact_id": rejected["artifact_id"], "revision": rejected["revision"],
                                 "request": uid(652)}, work=other)
    other_event = history(lab, purpose, work=other)[-1]
    outcomes.allow(lab, purpose, work=other)
    outcomes.allow(lab, purpose)
    zero = {"request": uid(700), "implementation": other_event["implementation_id"], "outcome": uid(750),
            "expected": 0, "metric": "receptions", "start": PERFORMED, "end": outcomes.END, "zone": "+09:00",
            "status": "observed", "finality": "final", "value": 0, "note": "受付台帳を確認"}
    assert outcomes.record(lab, purpose, zero, work=other)
    assert effect_rows(lab, purpose, work=other) == [expected_effect(other_event, final=1)]

    failed = {**zero, **outcomes.UNKNOWN, "request": uid(701), "implementation": first["implementation_id"],
              "status": "failed", "note": "集計に失敗"}
    receipt = outcomes.record(lab, purpose, failed)
    assert receipt
    assert effect_rows(lab, purpose) == [expected_effect(first, failed=1), expected_effect(second)]
    corrected = {**zero, "request": uid(702), "implementation": first["implementation_id"], "expected": 1}
    assert outcomes.record(lab, purpose, corrected)
    assert outcomes.record(lab, purpose, failed) == receipt
    assert effect_rows(lab, purpose) == [expected_effect(first, final=1), expected_effect(second)]
    assert outcomes.record(lab, purpose, {**failed, "request": uid(703), "outcome": uid(751),
                                         "status": "not_collected", "note": "確認前"})
    assert outcomes.record(lab, purpose, {**zero, "request": uid(704), "outcome": uid(752),
                                         "implementation": second["implementation_id"], "finality": "provisional"})
    assert effect_rows(lab, purpose) == [expected_effect(first, uncollected=1, final=1),
                                         expected_effect(second, provisional=1)]
    assert outcomes.record(lab, purpose, {**failed, "request": uid(705), "expected": 2,
                                         "status": "missing", "note": "台帳の欠落を確認"})
    expected = [expected_effect(first, uncollected=1, missing=1), expected_effect(second, provisional=1)]
    before = outcomes.history(lab, purpose)
    lab.sql("DELETE FROM strait_lab.outcome_grants")
    assert effect_rows(lab, purpose) == effect_rows(lab, purpose, entry="mcp") == expected
    assert effect_rows(lab, purpose, work=other) == [expected_effect(other_event, final=1)]
    assert outcomes.history(lab, purpose) == before
    assert query(lab, purpose, "SELECT count(*) FROM strait_lab.action_reminders") == "2"
    print(f"PASS: {purpose} 効果確認の期日、別仕事と保存版、未記録・取得失敗・確定ゼロ・未取得・暫定・欠測、訂正と再読")
    return expected


def reminder_access(lab, purpose, rows, effects):
    count = "SELECT count(*) FROM strait_lab.action_reminders"
    for options in ({"business": OTHER}, {"operation": "save_draft"}, {"params": {"actor": uid(900)}}):
        assert query(lab, purpose, CHECK_DUE, **options) == ""
        assert query(lab, purpose, count, **options) == "0"
        assert reminder_rows(lab, purpose, **options) == []
        assert effect_rows(lab, purpose, **options) == []
    assert query(lab, "sales", CHECK_DUE) == ""
    assert reminder_rows(lab, "sales") == []
    assert effect_rows(lab, "sales") == []
    for sql in ("INSERT INTO strait_lab.action_reminders VALUES (1,now())",
                "UPDATE strait_lab.action_reminders SET checked_at=now()",
                "DELETE FROM strait_lab.action_reminders"):
        query(lab, purpose, sql, reject="42501")

    lab.sql("DELETE FROM strait_lab.action_grants")
    assert query(lab, purpose, CHECK_DUE) == ""
    assert reminder_rows(lab, purpose) == rows
    assert effect_rows(lab, purpose) == effects
    allow(lab, purpose)
    assert query(lab, purpose, CHECK_DUE, rollback=True) == "1"
    lab.sql("DELETE FROM strait.work_grants WHERE entry='web' AND operation='read_work' AND purpose=:'purpose'",
            "-v", "purpose=" + purpose)
    assert query(lab, purpose, CHECK_DUE) == ""
    assert query(lab, purpose, count) == "0" and reminder_rows(lab, purpose) == []
    assert reminder_rows(lab, purpose, entry="mcp") == rows
    assert effect_rows(lab, purpose) == [] and effect_rows(lab, purpose, entry="mcp") == effects
    lab.sql("""
        INSERT INTO strait.work_grants VALUES
            (:'web',:'business',:'purpose',:'work','web','read_work'),
            (:'web',:'business',:'purpose',:'other','web','read_work')
    """, "-v", "web=" + uid(26), "-v", "business=" + SCOPE["business_id"], "-v", "purpose=" + purpose,
            "-v", "work=" + SCOPE["work_id"], "-v", "other=" + uid(99))
    allow(lab, purpose, work=uid(99))
    assert reminder_rows(lab, purpose) == rows and query(lab, purpose, CHECK_DUE) == ""
    assert effect_rows(lab, purpose) == effects
    assert query(lab, purpose, CHECK_DUE, work=uid(99)) == "0"
    assert query(lab, purpose, count, work=uid(99)) == "0"
    assert reminder_rows(lab, purpose, work=uid(99)) == []
    allow(lab, purpose)
    assert query(lab, purpose, CHECK_DUE, rollback=True) == "1"
    assert reminder_rows(lab, purpose) == rows
    lab.sql("DELETE FROM strait.work_grants WHERE entry='mcp' AND purpose=:'purpose'", "-v", "purpose=" + purpose)
    assert reminder_rows(lab, purpose, entry="mcp") == []
    assert effect_rows(lab, purpose, entry="mcp") == []
    assert query(lab, purpose, count, entry="mcp") == "0"


def reminders(lab, purpose, pending):
    lab.sql("", "-f", "db/fixtures/action_reminders.sql")
    future = {**pending, "action": uid(622), "request": uid(612), "review": "2999-01-01T00:00:00Z"}
    assert record(lab, purpose, future)
    assert query(lab, purpose, CHECK_DUE) == "0"
    due = [{**pending, "action": uid(620 + i), "request": uid(610 + i), "note": note}
           for i, note in enumerate(("確認先の回答待ち", "見積もりの再確認待ち"))]
    ids = [int(record(lab, purpose, fields)) for fields in due]
    events = {e["event_id"]: e for e in history(lab, purpose)}
    reject_in_other_work(lab, purpose, due[0]["action"])
    assert query(lab, purpose, CHECK_DUE, entry="mcp") == ""
    assert query(lab, purpose, CHECK_DUE, rollback=True) == "2"
    assert reminder_rows(lab, purpose) == []
    concurrent_reminders(lab, purpose, CHECK_DUE, "2")
    # 確定の応答を参照せず、再試行と新しい接続から元の2件を確認する。
    assert query(lab, purpose, CHECK_DUE) == "0"
    rows = reminder_rows(lab, purpose, entry="mcp")
    assert [r["event_id"] for r in rows] == ids
    assert [r["action_id"] for r in rows] == [d["action"] for d in due]
    assert [r["note"] for r in rows] == [d["note"] for d in due]
    assert [r["recorded_at"] for r in rows] == [events[i]["recorded_at"] for i in ids]
    assert all(r["artifact_id"] == pending["artifact_id"] and r["revision"] == 1 for r in rows)
    assert query(lab, purpose, """
        SELECT count(*) FROM strait_lab.current_action_reminders
        WHERE review_at=:'review' AND checked_at>=review_at
    """, {"review": REVIEW}) == "2"
    assert record(lab, purpose, due[0]) == str(ids[0])
    record(lab, purpose, {**due[0], "request": uid(642), "note": "再保留"}, reject="P0001")
    assert reminder_rows(lab, purpose) == reminder_rows(lab, purpose, entry="mcp") == rows
    # 3件目は期日到来済みで未記録。許可が戻っても元の2件は重複しない。
    assert record(lab, purpose, {**pending, "action": uid(623), "request": uid(613)})
    effects = effect_reviews(lab, purpose, future)
    lab.sql("", "-v", "VERBOSITY=sqlstate", "-f", "db/fixtures/action_reminders.sql", reject="P0001")
    reminder_access(lab, purpose, rows, effects)
    # 先に見送りの追記が始まった場合、待機前の保留を記録しない。
    concurrent_reminders(lab, purpose, f"""
        SELECT strait_lab.record_action('{uid(632)}',artifact_id,revision,action_id,
            'rejected','保留を終了',NULL,NULL) IS NOT NULL
        FROM strait_lab.deferred_actions WHERE action_id='{uid(623)}'
    """, "t")
    assert reminder_rows(lab, purpose) == rows
    assert record(lab, purpose, {**due[0], **ACCEPT, "request": uid(630)})
    assert reminder_rows(lab, purpose) == rows[1:]
    assert effect_rows(lab, purpose) == [*effects, expected_effect(history(lab, purpose)[-1])]
    assert record(lab, purpose, {**due[1], **REJECT, "request": uid(631)})
    assert query(lab, purpose, CHECK_DUE) == "0" and reminder_rows(lab, purpose) == []
    assert json.loads(query(lab, purpose, """
        SELECT json_agg(event_id ORDER BY event_id) FROM strait_lab.action_reminders
    """)) == ids
    print(f"PASS: {purpose} 保留理由と判断日時、別仕事の同一施策 ID、期日、同時照合、取消しと再開、別入口の再読、撤回と再発行、終端後の履歴")


def workflow(lab, purpose):
    assert lab.sql("""
        SELECT to_regclass('strait_lab.action_events') IS NOT NULL
           AND to_regclass('strait_lab.outcome_events') IS NOT NULL
           AND to_regclass('strait_lab.action_reminders') IS NULL
    """) == "t"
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
    reminders(lab, purpose, pending)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    for purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as instance:
            workflow(instance, purpose)
