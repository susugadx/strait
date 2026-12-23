"""事業未定からの探索を、架空の出典と隔離 DB に接続した Web で往復する。"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from exploration_recovery import backup, current_permissions, prepare_recovery, restore
from lab import OTHER, empty_cluster, fixture, uid
from sales import CONFLICT, DENIED, same_time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests/mcp"), str(ROOT / "db/tests")]
from access_concurrency import connection
from smoke import McpClient, expect_rpc_error


WEB = uid(26)
OTHER_WORK = uid(0x83)
INVALID = {"status": "error", "code": "invalid_input"}
SAVE_TERMS = "架空の例として閲覧と探索保存を許可。"


def records():
    sample = fixture("exploration/record")
    initial = {**sample, "options": deepcopy(sample["options"][::2]), "sources": [], "results": []}
    for option in initial["options"]:
        option["complaints"] = {"state": "unchecked"}
        option["willingness_to_pay"] = {"state": "unchecked"}
        option["source_versions"] = []

    # 元の架空資料は閲覧のみ。ここでは探索への保存も許可された別の架空資料を使う。
    old, correction, rental = sample["sources"]
    for source, name in ((old, "practice-test"), (correction, "practice-test"), (rental, "rental-test")):
        source["evidence"].update(locator=f"https://notes.example.invalid/{name}", usage_terms=SAVE_TERMS)

    completed = deepcopy(initial)
    options_with_evidence = deepcopy(sample["options"][::2])
    for option in options_with_evidence:
        option["option"]["revision"] = 2
    completed["options"].extend(options_with_evidence)
    completed["sources"].extend((old, rental))
    changed, declined = sample["results"]
    changed["source_versions"] = [old["evidence"]["source"]]
    declined["option"]["revision"] = 2
    completed["results"].extend((changed, declined))

    revised = deepcopy(completed)
    corrected_option = sample["options"][1]
    corrected_option["option"]["revision"] = 3
    revised["options"].append(corrected_option)
    revised["sources"].append(correction)
    return initial, completed, revised


def scope_args(scope):
    return ("-v", "actor=" + WEB, "-v", "business=" + scope["business_id"],
            "-v", "work=" + scope["work_id"])


def prepare(lab, scope):
    for migration in sorted(Path("db/migrations").glob("*.sql")):
        lab.sql("", "-f", str(migration))
    lab.sql("", "-f", "db/fixtures/contacts.sql")
    lab.sql("", "-f", "db/fixtures/exploration.sql")
    lab.sql("""
        INSERT INTO strait.businesses (business_id,name)
        VALUES (:'business','架空の利用範囲'),(:'other','架空の別事業');
        INSERT INTO strait.works (business_id,purpose,work_id,objective) VALUES
            (:'business','exploration',:'work','事業案の比較'),
            (:'business','exploration',:'other_work','別の仕事'),
            (:'other','exploration',:'work','別の事業'),
            (:'business','sales',:'work','別業務');
        INSERT INTO strait.work_grants (actor_id,business_id,purpose,work_id,entry,operation) VALUES
            (:'actor',:'business','sales',:'work','web','read_work'),
            (:'actor',:'business','exploration',:'work','mcp','read_work');
    """, *scope_args(scope), "-v", "other=" + OTHER, "-v", "other_work=" + OTHER_WORK)
    lab.scope.update(STRAIT_PURPOSE="exploration", STRAIT_BUSINESS_ID=scope["business_id"],
                     STRAIT_WORK_ID=scope["work_id"])


def web_grant(lab, scope, operation):
    lab.sql("""
        INSERT INTO strait.work_grants (actor_id,business_id,purpose,work_id,entry,operation)
        VALUES (:'actor',:'business','exploration',:'work','web',:'operation')
    """, *scope_args(scope), "-v", "operation=" + operation)


def add_source(lab, scope, source):
    ref = source["evidence"]["source"]
    lab.sql("""
        BEGIN;
        INSERT INTO strait_lab.exploration_sources (business_id,work_id,source_id,revision,source)
        VALUES (:'business',:'work',:'source_id',:'revision',:'source'::jsonb);
        INSERT INTO strait_lab.exploration_grants
            (actor_id,business_id,work_id,source_id,revision,may_read,may_save)
        VALUES (:'actor',:'business',:'work',:'source_id',:'revision',true,true);
        COMMIT;
    """, *scope_args(scope), "-v", "source_id=" + ref["source_id"],
            "-v", f"revision={ref['revision']}", "-v", "source=" + json.dumps(source))


def check_read(lab, read, revision=None, record=None):
    assert lab.post("work", read) == {"status": "ok", "result": {
        **read, "revision": revision, "record": record,
    }}


def save(record, number):
    return {"operation": "save_draft", "scope": record["scope"], "request_id": uid(number), "record": record}


def saved(request, revision):
    return {"status": "ok", "result": {
        "operation": request["operation"], "scope": request["scope"],
        "request_id": request["request_id"], "revision": revision,
    }}


def discard_response_body(lab, request):
    # 確定後の応答ヘッダーを確認し、受付本文を読まずに接続を閉じる。
    body = json.dumps(request).encode("utf-8")
    with closing(HTTPConnection("127.0.0.1", urlsplit(lab.url).port, timeout=16)) as connection:
        connection.request("POST", "/api/work", body, {
            "Content-Type": "application/json",
            "Authorization": "Bearer " + lab.token,
        })
        with connection.getresponse() as response:
            assert response.status == 200 and response.getheader("cache-control") == "no-store"


def check_revisions(lab, *revisions):
    assert lab.sql("SELECT revision FROM strait_lab.exploration_snapshots ORDER BY revision") == (
        "\n".join(map(str, revisions))
    )


def check_receipt(lab, request, revision):
    assert lab.sql("""
        SELECT revision FROM strait_lab.exploration_receipts WHERE request_id=:'request'
    """, "-v", "request=" + request["request_id"]) == str(revision)


def start(lab, read, first):
    scope = read["scope"]
    record = first["record"]
    with lab.http():
        assert lab.post("context", {}) == lab.post("work", read) == lab.post("work", first) == DENIED
        web_grant(lab, scope, "read_work")
        assert lab.post("context", {}) == {"scope": scope}
        assert lab.post("context", {}, 403, Authorization="") == DENIED
        check_read(lab, read)
        assert lab.post("work", first) == DENIED
        check_revisions(lab)
        web_grant(lab, scope, "save_draft")
        for other in ({**scope, "business_id": OTHER}, {**scope, "work_id": OTHER_WORK}):
            assert lab.post("work", {**read, "scope": other}) == DENIED
            assert lab.post("work", {**first, "scope": other, "record": {**record, "scope": other}}) == DENIED
            assert lab.post("work", {**first, "record": {**record, "scope": other}}) == DENIED
        bad_record = {**record, "options": record["options"][:1]}
        assert lab.post("work", {**first, "record": bad_record}) == INVALID
        assert same_time(lab, "work", first) == saved(first, 1)["result"]
        check_revisions(lab, 1)
        check_receipt(lab, first, 1)
        check_read(lab, read, 1, record)
    print("PASS: Web の閲覧・保存を分離し、未確認の2案と試験計画を同時4要求で1版だけ保存")


def complete_experiment(lab, read, first, experiment):
    scope = read["scope"]
    record = experiment["record"]
    with lab.http():
        check_read(lab, read, 1, first["record"])
        assert lab.post("work", experiment) == DENIED
        check_revisions(lab, 1)
        for source in record["sources"]:
            add_source(lab, scope, source)
        # もう一案の資料はこの判断より後に取得している。受付を消費しない。
        late = deepcopy(experiment)
        late["record"]["results"][0]["source_versions"].append(record["sources"][1]["evidence"]["source"])
        assert lab.post("work", late) == INVALID
        check_revisions(lab, 1)
        assert lab.sql("""
            SELECT count(*) FROM strait_lab.exploration_receipts WHERE request_id=:'request'
        """, "-v", "request=" + experiment["request_id"]) == "0"
        discard_response_body(lab, experiment)
        check_revisions(lab, 1, 2)
        check_receipt(lab, experiment, 2)
    print("PASS: 出典登録後の計画結果・変更と見送りを、応答本文の消失時にも1版・1受付に確定")


def revisit(lab, read, first, experiment, correction):
    scope = read["scope"]
    record = correction["record"]
    earlier = experiment["record"]
    add_source(lab, scope, record["sources"][-1])
    with lab.http():
        assert lab.post("context", {}) == {"scope": scope}
        check_read(lab, read, 2, earlier)
        assert lab.post("work", experiment) == saved(experiment, 2)
        assert lab.post("work", correction) == saved(correction, 3)
        for key, stamp in (("decided_at", "2026-12-03T01:00:00Z"),
                           ("reevaluate_at", "2026-12-21T01:00:00Z")):
            replay = deepcopy(experiment)
            replay["record"]["results"][0][key] = stamp
            assert lab.post("work", replay) == CONFLICT
        check_read(lab, read, 3, record)
        for request, revision in ((first, 1), (experiment, 2)):
            assert lab.post("work", request) == saved(request, revision)
            assert lab.post("work", {**request, "request_id": uid(0x609 + revision)}) == CONFLICT

        reordered = {**record, **{key: record[key][::-1] for key in ("options", "sources", "results")}}
        assert lab.post("work", {**correction, "record": reordered}) == CONFLICT
        no_change = save(reordered, 0x60c)
        assert lab.post("work", no_change) == saved(no_change, 3)
        assert lab.post("work", {**no_change, "record": record}) == CONFLICT
        check_receipt(lab, no_change, 3)
        assert lab.post("work", save({**record, "question": "別の問い"}, 0x60d)) == CONFLICT

        other_request = save(record, 0x60e)
        # 別業務で既に使った ID は、共通の受付キーに記録されている。
        lab.sql("""
            INSERT INTO strait_jobs.request_keys (business_id,actor_id,request_id,operation)
            VALUES (:'business',:'actor',:'request','save_draft')
        """, *scope_args(scope), "-v", "request=" + other_request["request_id"])
        assert lab.post("work", other_request) == CONFLICT
        check_revisions(lab, 1, 2, 3)
        check_read(lab, read, 3, record)
    print("PASS: 再起動後の旧出典・試験計画・見送り理由と再評価日時、元の再送と古い履歴の衝突を確認")


def check_other_entry(lab, scope, first):
    # 閲覧の DB 許可が存在しても、探索は専用 MCP では扱わない。
    env = {**lab.scope, "STRAIT_MCP_ACTOR": WEB}
    with McpClient([lab.path / "strait-mcp"], env=env) as client:
        client.initialize()
        assert [tool["name"] for tool in client.list_tools()] == ["read_work"]
        assert client.read_work(scope) == DENIED
        args = {key: value for key, value in first.items() if key != "operation"}
        expect_rpc_error(client.request("tools/call", {"name": "save_draft", "arguments": args}), -32602)
    check_revisions(lab, 1)
    with patch.dict(lab.scope, STRAIT_PURPOSE="sales"), lab.http():
        assert lab.post("context", {}) == {"scope": {**scope, "purpose": "sales"}}
        for request in (first, save(first["record"], 0x640)):
            assert lab.post("work", request) == INVALID
    check_revisions(lab, 1)
    check_receipt(lab, first, 1)
    assert lab.sql("SELECT count(*) FROM strait_lab.exploration_receipts") == "1"
    print("PASS: 専用 MCP と営業 Web に探索の保存を開放せず、探索の受付も不変")


def save_during_revocation(lab, fresh):
    env = {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}
    with patch.dict(os.environ, env, clear=True), connection() as owner, ThreadPoolExecutor(1) as pool:
        # 訂正を登録済みの資料だけ、旧版の保存許可を外して未確定のまま保持する。
        owner.expect("""
            BEGIN;
            UPDATE strait_lab.exploration_grants p SET may_save=false
            WHERE p.revision=1 AND EXISTS (
                SELECT FROM strait_lab.exploration_sources s
                WHERE (s.business_id,s.work_id,s.source_id,s.revision)=(p.business_id,p.work_id,p.source_id,2)
            ) RETURNING 1
        """, "1")
        pending = pool.submit(lab.post, "work", fresh)
        try:
            deadline = time.monotonic() + 5
            while True:
                owner.send("""
                    DO $snapshot$ BEGIN PERFORM pg_stat_clear_snapshot(); END $snapshot$;
                    SELECT EXISTS (SELECT FROM pg_stat_activity
                        WHERE usename='strait_local' AND datname=current_database()
                        AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))
                """)
                if owner.receive() == "t":
                    break
                if pending.done() or time.monotonic() >= deadline:
                    raise RuntimeError("保存が出典の許可更新を待ちませんでした")
                time.sleep(0.02)
        finally:
            owner.expect("COMMIT; SELECT 1", "1")
        assert pending.result(timeout=16) == DENIED
    print("PASS: 旧出典の保存許可を撤回中に届いた HTTP 保存は、確定を待ってから拒否")


def check_revocation(lab, read, experiment, correction):
    scope = read["scope"]
    record = correction["record"]
    old = record["sources"][0]["evidence"]["source"]
    fresh = save(record, 0x60f)
    original = current_permissions(lab)

    def grant_change(readable, writable):
        lab.sql("""
            UPDATE strait_lab.exploration_grants
            SET may_read=:'readable'::boolean, may_save=:'writable'::boolean
            WHERE actor_id=:'actor' AND business_id=:'business' AND work_id=:'work'
                AND source_id=:'source' AND revision=1
        """, *scope_args(scope), "-v", "source=" + old["source_id"],
                "-v", "readable=" + readable, "-v", "writable=" + writable)

    with lab.http():
        check_read(lab, read, 3, record)
        save_during_revocation(lab, fresh)
        read_only = current_permissions(lab)
        restricted = backup(lab)
        check_read(lab, read, 3, record)
        assert lab.post("work", experiment) == lab.post("work", fresh) == DENIED
        grant_change("false", "false")
        revoked = current_permissions(lab)
        assert lab.post("work", read) == lab.post("work", experiment) == lab.post("work", fresh) == DENIED
        grant_change("true", "true")
        assert current_permissions(lab) == original
        check_read(lab, read, 3, record)

        lab.sql("""
            DELETE FROM strait.work_grants
            WHERE purpose='exploration' AND entry='web' AND operation='save_draft'
                AND business_id=:'business' AND work_id=:'work' AND actor_id=:'actor'
        """, *scope_args(scope))
        check_read(lab, read, 3, record)
        assert lab.post("work", correction) == lab.post("work", fresh) == DENIED
        lab.sql("""
            DELETE FROM strait.work_grants
            WHERE purpose='exploration' AND entry='web'
                AND business_id=:'business' AND work_id=:'work' AND actor_id=:'actor'
        """, *scope_args(scope))
        assert lab.post("context", {}) == lab.post("work", read) == lab.post("work", correction) == DENIED
        check_revisions(lab, 1, 2, 3)
        assert lab.sql("""
            SELECT count(*) FROM strait_lab.exploration_receipts WHERE request_id=:'request'
        """, "-v", "request=" + fresh["request_id"]) == "0"
    print("PASS: 旧出典の保存・閲覧と Web の保存・閲覧の撤回を確認、拒否された要求の受付は0件")
    return original, read_only, revoked, current_permissions(lab), restricted


def concurrent_results(lab, read, record):
    requests = []
    for index in range(2):
        candidate = deepcopy(record)
        declined = candidate["results"][1]
        assert declined["decision"] == "decline"
        period = {"start_at": "2027-01-16T09:00:00+09:00", "end_at": "2027-01-18T09:00:00+09:00",
                  "time_zone": "+09:00"}
        assert declined["reevaluate_at"] < period["start_at"]
        result = {**declined, "result_id": uid(0x620 + index), "period": period,
                  "observed": f"見送り後の架空試験で貸し出しを希望したのは{index + 2}人。",
                  "source_versions": [], "decision": "change", "reason": "希望者が現れたため保守費用を見直す。",
                  "decided_at": "2027-01-18T10:00:00+09:00", "reevaluate_at": "2027-02-18T10:00:00+09:00"}
        candidate["results"].append(result)
        requests.append(save(candidate, 0x630 + index))

    env = {**lab.pg, "PGDATA": lab.pg["PGHOST"] + "/cluster"}
    with lab.http(), patch.dict(os.environ, env, clear=True), connection() as owner, ThreadPoolExecutor(2) as pool:
        owner.expect("""
            BEGIN;
            SELECT 1 FROM strait.works w WHERE w.purpose='exploration'
                AND EXISTS (SELECT FROM strait_lab.exploration_snapshots s
                    WHERE (s.business_id,s.work_id)=(w.business_id,w.work_id))
                FOR NO KEY UPDATE
        """, "1")
        pending = [pool.submit(lab.post, "work", request) for request in requests]
        try:
            deadline = time.monotonic() + 5
            while True:
                owner.send("""
                    DO $snapshot$ BEGIN PERFORM pg_stat_clear_snapshot(); END $snapshot$;
                    SELECT count(*)=2 AND bool_or(pg_backend_pid()=ANY(pg_blocking_pids(pid)))
                    FROM pg_stat_activity WHERE usename='strait_local' AND datname=current_database()
                        AND cardinality(pg_blocking_pids(pid))>0
                """)
                if owner.receive() == "t":
                    break
                if any(item.done() for item in pending) or time.monotonic() >= deadline:
                    raise RuntimeError("2件が同じ仕事への追記を待ちませんでした")
                time.sleep(0.02)
        finally:
            owner.expect("COMMIT; SELECT 1", "1")
        replies = [item.result(timeout=16) for item in pending]
        assert replies.count(CONFLICT) == 1, replies
        winner = requests[1 - replies.index(CONFLICT)]
        assert replies[requests.index(winner)] == saved(winner, 4)
        for request, expected in zip(requests, replies):
            assert lab.post("work", request) == expected
        check_read(lab, read, 4, winner["record"])
        check_receipt(lab, winner, 4)
    check_revisions(lab, 1, 2, 3, 4)
    assert lab.sql("SELECT count(*) FROM strait_lab.exploration_receipts") == "5"
    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
    print("PASS: 同じ版からの異なる追記は1件だけ確定し、再送しても保存版・受付は増えない")


def check_restore(binaries, archive, states, read, experiment, correction):
    original, read_only, revoked, denied_work, restricted = states
    changed = deepcopy(original)
    row = changed["exploration"][0]
    changed_source = json.loads(row["document"])
    changed_source["region"] = "架空の別の地域"
    row["document"] = json.dumps(changed_source, ensure_ascii=False)
    cases = (
        ("許可を維持", archive, original, True, True),
        ("旧出典は閲覧のみ", archive, read_only, True, False),
        ("保存を再許可しても復元時の閲覧のみ", restricted, original, True, False),
        ("旧出典の閲覧も撤回", archive, revoked, False, False),
        ("仕事の許可を撤回", archive, denied_work, False, False),
        ("出典の許可なし", archive, {**original, "exploration": []}, False, False),
        ("同一版で原本が不一致", archive, changed, False, False),
    )
    for label, image, current, readable, writable in cases:
        start_time = time.monotonic()
        with restore(binaries, image, current, read["scope"]) as lab:
            with lab.http():
                if readable:
                    check_read(lab, read, 3, correction["record"])
                else:
                    assert lab.post("work", read) == DENIED
                for request, version in ((experiment, 2), (correction, 3)):
                    expected = saved(request, version) if writable else DENIED
                    assert lab.post("work", request) == expected
                    check_receipt(lab, request, version)
                if not writable:
                    assert lab.post("work", save(correction["record"], 0x60f)) == DENIED
            check_revisions(lab, 1, 2, 3)
            assert lab.sql("SELECT count(*) FROM strait_lab.exploration_receipts") == "4"
            assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
            print(f"PASS: 探索の復元・照合（{label}） {time.monotonic()-start_time:.3f} 秒")
            if writable:
                concurrent_results(lab, read, correction["record"])


def workflow(lab):
    initial, completed, revised = records()
    scope = initial["scope"]
    prepare(lab, scope)
    read = {"operation": "read_work", "scope": scope}
    first, experiment, correction = (save(record, 0x601 + index)
                                     for index, record in enumerate((initial, completed, revised)))
    start(lab, read, first)
    check_other_entry(lab, scope, first)
    complete_experiment(lab, read, first, experiment)
    revisit(lab, read, first, experiment, correction)
    prepare_recovery(lab)
    archive = backup(lab)
    states = check_revocation(lab, read, experiment, correction)
    for table in ("strait.companies", "strait.business_companies", "strait.business_sites",
                  "strait.artifact_revisions", "strait.implementations", "strait.outcomes",
                  "strait_jobs.outbox", "strait_lab.contact_events"):
        assert lab.sql(f"SELECT count(*) FROM {table}") == "0", table
    print("PASS: 会社・サイト登録と他業務への保存、実施、観測、外部依頼、接触は0件")
    return archive, states, read, experiment, correction


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    with empty_cluster(sys.argv[1]) as instance:
        recovery_case = workflow(instance)
    check_restore(sys.argv[1], *recovery_case)
