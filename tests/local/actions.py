"""実際の HTTP で手動の判断を保存し、同じ仕事の履歴に戻る。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import sys
from uuid import UUID

from action_store import DEFER, PERFORMED, REVIEW, allow, query, record
from folio import _load, add_observation, configure, save
from lab import OTHER, SCOPE, fixture, laboratory, uid
from sales import CONFLICT, DENIED, result, same_time


INVALID = {"status": "error", "code": "invalid_input"}


def allow_actions(lab, scope):
    assert scope == {**SCOPE, "purpose": scope["purpose"]}
    assert scope["purpose"] in ("acquisition", "client_operations")
    allow(lab, scope["purpose"])


def defer(saved):
    return {"operation": "record_action", "scope": saved["scope"], "request_id": uid(720),
            "artifact_id": saved["artifact_id"], "revision": saved["revision"], "action_id": uid(730),
            "disposition": "deferred", "note": "説明を見直す前に、担当者へ確認する。",
            "performed_at": None, "review_at": REVIEW}


def receipt(request):
    return {key: request[key] for key in ("operation", "scope", "request_id", "artifact_id", "revision", "action_id")}


def check_event(event, request):
    keys = {"artifact_id", "revision", "action_id", "disposition", "note"}
    assert set(event) == keys | {"recorded_at", "implementation_id", "performed_at", "review_at"}
    assert all(event[k] == request[k] for k in keys)
    assert datetime.fromisoformat(event["recorded_at"]).tzinfo is not None
    for key in ("performed_at", "review_at"):
        if request[key] is None:
            assert event[key] is None
        else:
            assert datetime.fromisoformat(event[key]) == datetime.fromisoformat(request[key])
    if request["disposition"] == "accepted":
        assert UUID(event["implementation_id"]).int
    else:
        assert event["implementation_id"] is None


def rejected_inputs(lab, pending):
    scope = pending["scope"]
    assert lab.post("action", pending, 403, Authorization="") == DENIED
    assert lab.post("action", json.dumps(pending).encode().ljust(65537), 413) == INVALID
    assert lab.post("work", pending) == lab.post("contact", pending) == INVALID
    for alternative in (SCOPE, {**scope, "business_id": OTHER}, {**scope, "work_id": uid(999)}):
        assert lab.post("action", {**pending, "scope": alternative}) == DENIED
    for field in pending:
        assert lab.post("action", {k: v for k, v in pending.items() if k != field}) == INVALID
    for key in ("note", "purpose", "review_at"):
        duplicate = json.dumps(pending).replace(f'"{key}":', f'"{key}":"hidden","{key}":')
        assert lab.post("action", duplicate.encode()) == INVALID
    for change in ({"scope": list(scope.values())}, {"operation": "save_draft"}, {"revision": 0},
                   {"action_id": str(UUID(int=0))}, {"actor_id": uid(26)}, {"entry": "web"},
                   {"token": "fictional-private-value"}, {"note": " \t　"}, {"note": "a\0b"},
                   {"note": "語" * 2001}, {"disposition": "publish"}, {"review_at": "2025-03-01"},
                   {"review_at": "2025-03-01T00:00:00.0000001Z"}, {"review_at": "infinity"},
                   {"review_at": "0001-01-01T00:00:00+09:00"}, {"review_at": "9999-12-31T23:59:59-01:00"}):
        assert lab.post("action", {**pending, **change}) == INVALID
    for change in ({"artifact_id": uid(888)}, {"revision": 2}, {"review_at": None},
                   {"disposition": "rejected"}, {"disposition": "accepted"},
                   {"disposition": "accepted", "performed_at": REVIEW}):
        assert lab.post("action", {**pending, **change}) == DENIED


def correction(lab, changed):
    scope = configure(lab, "client_operations")
    allow_actions(lab, scope)
    read = {"operation": "read_work", "scope": scope}
    with lab.http():
        pending = defer(result(lab.post("work", save(scope))))
        assert result(lab.post("action", pending)) == receipt(pending)
        next_action = {**pending, "request_id": uid(749), "action_id": uid(750)}
        after = fixture("report/corrected")
        if changed:
            after["event_definition"] = "別のイベント"
        _load(lab, scope, 2, after)
        if changed:
            assert lab.post("work", read) == INVALID
            assert lab.post("action", next_action) == INVALID
            assert lab.post("action", pending) == INVALID
            assert lab.sql("SELECT count(*) FROM strait_lab.action_receipts") == "1"
            print("PASS: 最新資料の比較不能時は追記と再送を止める")
            return
        assert result(lab.post("action", next_action)) == receipt(next_action)
        assert result(lab.post("action", pending)) == receipt(pending)
        assert len(result(lab.post("work", read))["actions"]) == 2
        print("PASS: 同じ定義での訂正は旧版への追記と再送が可能")


def unsupported_history(lab, purpose):
    scope = configure(lab, purpose)
    allow_actions(lab, scope)
    with lab.http():
        saved = result(lab.post("work", save(scope)))
        pending = defer(saved)
        fields = {**DEFER, "artifact_id": saved["artifact_id"], "revision": 1, "action": pending["action_id"],
                  "request": pending["request_id"], "note": pending["note"]}
        assert result(lab.post("action", pending)) == receipt(pending)
        assert record(lab, purpose, fields)
        add_observation(lab, scope, saved)
        for request, action in ((pending["request_id"], pending["action_id"]), (uid(745), uid(746))):
            assert lab.post("action", {**pending, "request_id": request, "action_id": action}) == DENIED
            assert not record(lab, purpose, {**fields, "request": request, "action": action})
        assert lab.sql("SELECT count(*) FROM strait_lab.action_receipts") == "1"
        print(f"PASS: {purpose} 観測版を含む履歴は HTTP と DB の両方で再送と追加記録を拒否")


def workflow(lab, purpose):
    scope = configure(lab, purpose)
    read = {"operation": "read_work", "scope": scope}
    with lab.http():
        saved = result(lab.post("work", save(scope)))
        pending = defer(saved)
        initial = result(lab.post("work", read))
        assert initial["can_record_action"] is False and initial["actions"] == []
        assert lab.post("action", pending) == DENIED
        allow_actions(lab, scope)
        check = "SELECT strait_lab.may_record_action()"
        assert query(lab, purpose, check) == "t"
        assert query(lab, purpose, check, entry="mcp") == query(lab, purpose, check, operation="save_draft") == "f"
        assert query(lab, purpose, check, business=OTHER) == query(lab, "sales", check) == "f"
        rejected_inputs(lab, pending)
        assert result(lab.post("work", read)) == {**initial, "can_record_action": True}
        assert same_time(lab, "action", pending) == receipt(pending)
        assert lab.post("action", {**pending, "note": "別内容"}) == CONFLICT
        assert lab.post("action", {**pending, "revision": 2}) == CONFLICT
        assert lab.post("action", {**pending, "artifact_id": uid(888)}) == CONFLICT
        assert lab.post("action", {**pending, "request_id": saved["request_id"]}) == CONFLICT
        first, = result(lab.post("work", read))["actions"]
        check_event(first, pending)
        print(f"PASS: {purpose} 追記許可と閲覧の分離、入力・範囲・再利用の拒否、4要求で保留1件")

    with lab.http():
        assert result(lab.post("action", pending)) == receipt(pending)
        edit = save(scope)
        edit.update(request_id=uid(721), target={"mode": "revise", "artifact_id": saved["artifact_id"], "revision": 1})
        edit["draft"]["body"] = "説明を改訂した原稿"
        assert result(lab.post("work", edit))["revision"] == 2
        done = {**pending, "request_id": uid(722), "disposition": "accepted",
                "note": "手動で説明を追加した。", "performed_at": PERFORMED}
        assert lab.post("action", {**done, "revision": 2}) == CONFLICT
        assert same_time(lab, "action", done) == receipt(done)
        assert result(lab.post("action", pending)) == receipt(pending)
        assert result(lab.post("action", {**done, "performed_at": "2025-02-01T01:00:00Z"})) == receipt(done)
        again, second = result(lab.post("work", read))["actions"]
        assert again == first
        check_event(second, done)

        skipped = {**pending, "action_id": uid(731), "request_id": uid(723), "revision": 2,
                   "disposition": "rejected", "note": "語" * 2000, "review_at": None}
        rival = {**skipped, "request_id": uid(724)}
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda body: lab.post("action", body), (skipped, rival)))
        assert replies.count(CONFLICT) == 1
        winner = (skipped, rival)[1 - replies.index(CONFLICT)]
        assert result(next(r for r in replies if r != CONFLICT)) == receipt(winner)
        history = result(lab.post("work", read))["actions"]
        assert history[:-1] == [first, second]
        check_event(history[-1], winner)
        print(f"PASS: {purpose} 再起動と改訂後も旧版に実施1件、同じ施策への別要求が競合し見送り1件")

        lab.sql("DELETE FROM strait_lab.action_grants")
        assert lab.post("action", done) == DENIED
        assert lab.post("action", {**done, "revision": 99}) == DENIED
        current = result(lab.post("work", read))
        assert current["actions"] == history and current["can_record_action"] is False
        allow_actions(lab, scope)
        assert lab.post("action", done) == CONFLICT
        lab.sql("DELETE FROM strait.work_grants WHERE entry='web' AND operation='read_work'")
        assert lab.post("work", read) == lab.post("action", pending) == DENIED
        assert lab.sql("SELECT count(*) FROM strait_lab.action_grants") == "0"
        for table, count in (("strait.decisions", 3), ("strait.implementations", 1),
                             ("strait.outcomes", 0), ("strait_jobs.outbox", 0), ("strait_lab.contact_events", 0)):
            assert lab.sql(f"SELECT count(*) FROM {table}") == str(count)
        print(f"PASS: {purpose} 追記の撤回と再発行、閲覧撤回、観測・外部依頼・接触なし")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    for purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as instance:
            workflow(instance, purpose)
        with laboratory(sys.argv[1]) as instance:
            unsupported_history(instance, purpose)
    for changed in (True, False):
        with laboratory(sys.argv[1]) as instance:
            correction(instance, changed)
