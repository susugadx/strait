"""架空の施策に対する観測の受付と履歴を DB の実行ロールで検査する。"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from subprocess import CalledProcessError

from action_store import ACCEPT, DEFER, PERFORMED, REJECT, history as action_history, query
from action_store import allow as allow_action
from action_store import record as record_action
from folio import configure, save
from lab import OTHER, SCOPE, laboratory, uid
from sales import CONFLICT, result

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp"))
from client import McpClient


START = PERFORMED
END = "2025-02-03T10:00:00+09:00"
UNKNOWN = {"finality": "", "value": ""}
ZERO_ID = "00000000-0000-0000-0000-000000000000"


def allow(lab, purpose, *, business=SCOPE["business_id"], work=SCOPE["work_id"]):
    lab.sql("""
        INSERT INTO strait_lab.outcome_grants(grant_id)
        SELECT grant_id FROM strait.work_grants
        WHERE purpose=:'purpose' AND entry='web' AND operation='read_work'
          AND business_id=:'business' AND work_id=:'work' AND actor_id=:'actor'
    """, "-v", "purpose=" + purpose, "-v", "business=" + business,
            "-v", "work=" + work, "-v", "actor=" + uid(26))


def may_record(lab, purpose, **options):
    return query(lab, purpose, "SELECT strait_lab.may_record_outcome()", **options) == "t"


def record(lab, purpose, fields, **options):
    return query(lab, purpose, """
        SELECT strait_lab.record_outcome(:'request',:'implementation',:'outcome',:'expected',:'metric',
                 NULLIF(:'start','')::timestamptz,NULLIF(:'end','')::timestamptz,:'zone',:'status',
                 NULLIF(:'finality',''),NULLIF(:'value','')::bigint,NULLIF(:'note',''))
    """, fields, **options)


def history(lab, purpose, **options):
    return json.loads(query(lab, purpose, """
        SELECT coalesce(jsonb_agg(to_jsonb(e) ORDER BY event_id),'[]') FROM strait_lab.outcome_events e
    """, **options))


def current(lab, purpose, outcome):
    return json.loads(query(lab, purpose, """
        SELECT jsonb_build_array(revision,observation_status,finality,value)
        FROM strait.current_outcomes WHERE outcome_id=:'outcome'
    """, {"outcome": outcome}))


def save_actions(lab, purpose):
    scope = configure(lab, purpose)
    request = save(scope)
    with lab.http():
        draft = result(lab.post("work", request))
        allow_action(lab, purpose)
        assert not may_record(lab, purpose)
        action = {**ACCEPT, "artifact_id": draft["artifact_id"], "revision": draft["revision"],
                  "action": uid(610), "request": uid(600), "note": "架空の案内を見直した"}
        assert record_action(lab, purpose, action)
        for index, disposition in enumerate((DEFER, REJECT), start=1):
            assert record_action(lab, purpose, {**action, **disposition, "action": uid(610 + index),
                                                "request": uid(600 + index)})
        assert history(lab, purpose) == [] and lab.sql("SELECT count(*) FROM strait.outcomes") == "0"
        assert lab.sql("SELECT count(*) FROM strait.work_runs WHERE is_measurement") == "0"
        target = {"mode": "revise", "artifact_id": draft["artifact_id"], "revision": 1}
        revised = result(lab.post("work", {**request, "target": target, "request_id": uid(501),
                                        "draft": {**request["draft"], "body": "架空の改訂"}}))
        assert revised["revision"] == 2

    latest = {**action, "action": uid(613), "request": uid(603), "revision": 2}
    assert record_action(lab, purpose, latest)
    first, deferred, rejected, second = action_history(lab, purpose)
    assert first["revision"] == 1 and second["revision"] == 2
    assert first["disposition"] == second["disposition"] == "accepted"
    assert first["implementation_id"] and second["implementation_id"] != first["implementation_id"]
    assert deferred["implementation_id"] is None and rejected["implementation_id"] is None
    print(f"PASS: {purpose} 原稿・報告を改訂しても旧版の施策を識別し、実施・保留・見送りから観測を作らない")
    return action, first["implementation_id"], second["implementation_id"]


def invalid_inputs(lab, purpose, first, action):
    assert not record(lab, purpose, first)
    allow(lab, purpose)
    assert may_record(lab, purpose)
    for change in ({"implementation": uid(699)}, {"implementation": action["action"]},
                   {"request": ZERO_ID}, {"outcome": ZERO_ID},
                   {"metric": "unknown"}, {"note": ""}, {"note": " \n\t　"}, {"note": "語"*2001},
                   {"start": ""}, {"end": ""}, {"start": "2025-02-01T09:59:59+09:00"},
                   {"start": END}, {"end": "2999-01-01T00:00:00Z"},
                   {"start": "-infinity"}, {"end": "infinity"},
                   {"start": "0001-01-01T00:00:00+09:00"}, {"end": "9999-12-31T23:59:59-01:00"},
                   {"zone": "-00:00"}, {"zone": "+14:01"}, {"status": "unknown"},
                   {"finality": ""}, {"finality": "unknown"}, {"value": ""},
                   {"value": -1}, {"value": 2147483648},
                   {"status": "missing", "finality": ""}, {"status": "failed", "value": ""}):
        assert not record(lab, purpose, {**first, **change}), change
    assert record(lab, purpose, {**first, "value": 2147483647, "note": "語"*2000}, rollback=True)
    assert history(lab, purpose) == []
    assert lab.sql("SELECT count(*) FROM strait.work_runs WHERE is_measurement") == "0"
    print(f"PASS: {purpose} 対象・半開期間・値・状態・メモの不正を拒否し、上限の受理と取消しを確認")


def compete(lab, purpose, candidates):
    def attempt(fields):
        try:
            return record(lab, purpose, fields)
        except CalledProcessError as error:
            assert error.returncode == 3 and error.stderr.split()[-1] == "P0001", error.stderr
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(attempt, candidates))
    assert sum(bool(reply) for reply in replies) == 1 and replies.count(None) == 1
    loser = replies.index(None)
    record(lab, purpose, candidates[loser], reject="P0001")
    return replies[1 - loser], candidates[1 - loser]


def progression(lab, purpose, first, other_implementation, action):
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(lambda _: record(lab, purpose, first), range(4)))
    initial = receipts[0]
    assert initial and receipts == [initial] * 4
    assert current(lab, purpose, first["outcome"]) == [1, "observed", "provisional", 6]
    record(lab, purpose, {**first, "value": 7}, reject="P0001")
    for used in (action["request"], uid(500)):
        record(lab, purpose, {**first, "request": used}, reject="P0001")
    record_action(lab, purpose, {**action, "request": first["request"]}, reject="P0001")
    with lab.http():
        assert lab.post("work", {**save({**SCOPE, "purpose": purpose}),
                                 "request_id": first["request"]}) == CONFLICT
    # 施策追記の許可がなくなっても、観測の許可は独立して有効。
    lab.sql("DELETE FROM strait_lab.action_grants")

    second = {**first, "request": uid(701), "expected": 1, "finality": "final", "value": 8}
    for change in ({"expected": 0}, {"expected": 2}, {"implementation": other_implementation},
                   {"metric": "receptions" if first["metric"] == "visits" else "visits"},
                   {"start": "2025-02-02T10:00:00+09:00"}, {"end": "2025-02-04T10:00:00+09:00"},
                   {"zone": "+08:00"}):
        record(lab, purpose, {**second, **change}, reject="P0001")
    revised = record(lab, purpose, second)
    assert revised and current(lab, purpose, first["outcome"]) == [2, "observed", "final", 8]

    third = {**second, "request": uid(702), "expected": 2, "value": 5}
    third_receipt, third = compete(lab, purpose, [third, {**third, "request": uid(703), "note": "別の確認メモ"}])
    assert current(lab, purpose, first["outcome"]) == [3, "observed", "final", 5]
    missing = {**third, **UNKNOWN, "request": uid(704), "expected": 3, "status": "missing"}
    fourth = record(lab, purpose, missing)
    assert fourth and current(lab, purpose, first["outcome"]) == [4, "missing", None, None]
    for request, receipt in ((first, initial), (second, revised), (third, third_receipt), (missing, fourth)):
        assert record(lab, purpose, request) == receipt
    assert current(lab, purpose, first["outcome"]) == [4, "missing", None, None]
    assert [event["event_id"] for event in history(lab, purpose)] == list(map(int, (
        initial, revised, third_receipt, fourth)))
    print(f"PASS: {purpose} 同時再送4件で1件、訂正競合は一方のみ、6→8→5→欠測と旧受付の再送")

    zero = {**first, "request": uid(705), "outcome": uid(751), "value": 0,
            "metric": "receptions" if first["metric"] == "visits" else "visits"}
    gap = {**first, **UNKNOWN, "request": uid(706), "outcome": uid(752), "status": "not_collected",
           "start": END, "end": "2025-02-05T10:00:00+09:00"}
    assert record(lab, purpose, zero) and record(lab, purpose, gap)
    assert current(lab, purpose, zero["outcome"]) == [1, "observed", "provisional", 0]
    assert current(lab, purpose, gap["outcome"]) == [1, "not_collected", None, None]
    assert record(lab, purpose, {**gap, "request": uid(707), "expected": 1, "status": "failed"})
    assert current(lab, purpose, gap["outcome"]) == [2, "failed", None, None]
    return zero


def check_sources(lab, purpose, implementation):
    rows = history(lab, purpose)
    assert rows == history(lab, purpose, entry="mcp")
    scope = {**SCOPE, "purpose": purpose}
    assert all(row["implementation_id"] == implementation
               and all(row[key] == value for key, value in scope.items()) for row in rows)
    data = json.loads(query(lab, purpose, """
        SELECT jsonb_agg(jsonb_build_array(e.event_id,s.content) ORDER BY e.event_id)
        FROM strait_lab.outcome_events e
        JOIN strait.work_runs r ON (r.business_id,r.purpose,r.work_id,r.run_id)
                                = (e.business_id,e.purpose,e.work_id,e.measurement_run_id)
        JOIN strait.run_sources l ON (l.business_id,l.purpose,l.work_id,l.run_id)
                                  = (r.business_id,r.purpose,r.work_id,r.run_id)
        JOIN strait.source_revisions s ON (s.business_id,s.purpose,s.source_id,s.revision)
                                       = (l.business_id,l.purpose,l.source_id,l.source_revision)
        WHERE r.is_measurement AND r.input->>'kind'='manual_outcome'
          AND (l.source_id,l.source_revision)=(e.source_id,e.source_revision)
    """))
    assert len(rows) == len(data) == len({row["source_id"] for row in rows})
    assert len(rows) == len({row["measurement_run_id"] for row in rows})
    fields = ("implementation_id", "outcome_id", "revision", "metric", "unit",
              "observation_status", "finality", "value", "note", "time_zone")
    for row, (event_id, content) in zip(rows, data):
        assert event_id == row["event_id"]
        assert row["source_revision"] == 1 and row["unit"] == "count"
        assert row["kind"] == ("other" if purpose == "acquisition" else "supported_business_result")
        assert content["kind"] == "manual_outcome" and content["outcome_kind"] == row["kind"]
        assert all(content[key] == row[key] for key in fields), row["revision"]
        for key in ("period_start", "period_end"):
            assert datetime.fromisoformat(content[key]) == datetime.fromisoformat(row[key])
        assert datetime.fromisoformat(row["period_end"]) <= datetime.fromisoformat(row["observed_at"])
    print(f"PASS: {purpose} 同じ仕事を Web/MCP の実行ロールで読戻し、各版の測定実行と出典を確認")


def permissions(lab, purpose, zero):
    rows = history(lab, purpose)
    assert not may_record(lab, purpose, entry="mcp") and not record(lab, purpose, zero, entry="mcp")
    assert not may_record(lab, purpose, operation="save_draft")
    assert not record(lab, purpose, zero, operation="save_draft")
    assert history(lab, purpose, operation="save_draft") == []
    assert not record(lab, "sales", zero) and history(lab, "sales") == []
    sibling = "client_operations" if purpose == "acquisition" else "acquisition"
    configure(lab, sibling)
    allow(lab, sibling)
    assert may_record(lab, sibling) and history(lab, sibling) == []
    assert not record(lab, sibling, {**zero, "request": uid(708)})
    for options in ({"business": OTHER}, {"work": uid(99)}):
        alternate = {"business": SCOPE["business_id"], "work": SCOPE["work_id"], **options}
        lab.sql("""
            INSERT INTO strait.works (business_id,purpose,work_id,objective)
            VALUES (:'business',:'purpose',:'work','架空の別仕事');
            INSERT INTO strait.work_grants (actor_id,business_id,purpose,work_id,entry,operation)
            VALUES (:'actor',:'business',:'purpose',:'work','web','read_work')
        """, "-v", "actor=" + uid(26), "-v", "purpose=" + purpose,
                "-v", "business=" + alternate["business"], "-v", "work=" + alternate["work"])
        allow(lab, purpose, **alternate)
        assert may_record(lab, purpose, **alternate)
        assert not record(lab, purpose, {**zero, "request": uid(708)}, **alternate)
        assert history(lab, purpose, **alternate) == []
    query(lab, purpose, "INSERT INTO strait_lab.outcome_grants(grant_id) VALUES (1)", reject="42501")
    lab.sql("DELETE FROM strait_lab.outcome_grants")
    assert not may_record(lab, purpose) and not record(lab, purpose, zero)
    assert history(lab, purpose) == rows
    allow(lab, purpose)
    record(lab, purpose, zero, reject="P0001")
    fresh = {**zero, "request": uid(708), "expected": 1, "finality": "final"}
    assert record(lab, purpose, fresh)
    rows = history(lab, purpose)
    lab.sql("""
        DELETE FROM strait.work_grants WHERE purpose=:'purpose' AND entry='web' AND operation='read_work'
    """, "-v", "purpose=" + purpose)
    assert not may_record(lab, purpose) and not record(lab, purpose, fresh)
    assert history(lab, purpose) == [] and history(lab, purpose, entry="mcp") == rows
    lab.sql("""
        INSERT INTO strait.work_grants (actor_id,business_id,purpose,work_id,entry,operation)
        VALUES (:'actor',:'business',:'purpose',:'work','web','read_work')
    """, "-v", "actor=" + uid(26), "-v", "business=" + SCOPE["business_id"],
            "-v", "purpose=" + purpose, "-v", "work=" + SCOPE["work_id"])
    assert history(lab, purpose) == rows and not record(lab, purpose, fresh)
    allow(lab, purpose)
    record(lab, purpose, fresh, reject="P0001")
    assert record(lab, purpose, {**fresh, "request": uid(709), "expected": 2, "value": 1})
    print(f"PASS: {purpose} 入口・事業・仕事・目的を分離し、観測許可と閲覧許可の撤回・再発行を確認")


def offset_boundary(lab):
    purpose = "client_operations"
    scope = configure(lab, purpose)
    read = {"operation": "read_work", "scope": scope}
    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        draft = result(lab.post("work", save(scope)))
        allow_action(lab, purpose)
        allow(lab, purpose)
        action = {**ACCEPT, "artifact_id": draft["artifact_id"], "revision": 1, "action": uid(610),
                  "request": uid(600), "note": "架空の施策", "performed": "0001-01-01T00:00:00Z"}
        assert record_action(lab, purpose, action)
        implementation = action_history(lab, purpose)[0]["implementation_id"]
        attempt = {"request": uid(700), "implementation": implementation, "outcome": uid(750), "expected": 0,
                   "metric": "receptions", "start": "0001-01-01T13:59:59.999999Z", "end": "0001-01-01T15:00:00Z",
                   "zone": "-14:00", "status": "observed", "finality": "final", "value": 1, "note": "架空の受付"}
        assert not record(lab, purpose, attempt)
        assert history(lab, purpose) == []
        assert result(lab.post("work", read))["outcomes"] == result(client.read_work(scope))["outcomes"] == []
        assert record(lab, purpose, {**attempt, "start": "0001-01-01T14:00:00Z"})
        outcomes = result(lab.post("work", read))["outcomes"]
        assert outcomes == result(client.read_work(scope))["outcomes"]
        event, = outcomes
        assert event["period"] == {"start_at": "0001-01-01T00:00:00-14:00", "end_at": "0001-01-01T01:00:00-14:00",
                                   "time_zone": "-14:00"}
    print("PASS: 指定時差で年の下限を外れる観測を拒否し、下限ちょうどの観測を HTTP と MCP で再読")


def workflow(lab, purpose):
    action, implementation, newer = save_actions(lab, purpose)
    first = {"request": uid(700), "implementation": implementation, "outcome": uid(750), "expected": 0,
             "metric": "visits" if purpose == "acquisition" else "receptions",
             "start": START, "end": END, "zone": "+09:00", "status": "observed",
             "finality": "provisional", "value": 6, "note": "架空の集計を目視で確認"}
    invalid_inputs(lab, purpose, first, action)
    zero = progression(lab, purpose, first, newer, action)
    permissions(lab, purpose, zero)
    assert current(lab, purpose, first["outcome"]) == [4, "missing", None, None]
    check_sources(lab, purpose, implementation)
    for table, count in (("strait.decisions", 4), ("strait.implementations", 2), ("strait.outcomes", 9),
                         ("strait_jobs.outbox", 0), ("strait_lab.contact_events", 0)):
        assert lab.sql(f"SELECT count(*) FROM {table}") == str(count), table
    assert lab.sql("SELECT count(*) FROM strait.work_runs WHERE is_measurement") == "9"
    print(f"PASS: {purpose} 判断4件・実施2件・観測9版、外部依頼・営業接触は0件")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    for work_purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as instance:
            workflow(instance, work_purpose)
    with laboratory(sys.argv[1]) as instance:
        offset_boundary(instance)
