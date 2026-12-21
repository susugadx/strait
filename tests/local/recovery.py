"""同一ホストの使い捨て DB 間で、架空の仕事を復元する。"""
import json
from pathlib import Path
from subprocess import CalledProcessError, PIPE, run
import sys
from time import monotonic

from action_store import PERFORMED, allow, record
from actions import check_event, defer, receipt
from folio import configure, correct, save
from lab import OTHER, SCOPE, empty_cluster, fixture, laboratory, packet, uid
from sales import CONFLICT, DENIED, LIST, SAVE, result

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp"))
from client import McpClient


REISSUED = uid(701)


def read_mcp(lab, scope, actor):
    env = {**lab.mcp_env, "STRAIT_PURPOSE": scope["purpose"], "STRAIT_MCP_ACTOR": actor}
    with McpClient([lab.path / "strait-mcp"], env=env) as client:
        client.initialize()
        return client.read_work(scope)


def prepare_actions(lab, scope, draft):
    allow(lab, scope["purpose"])
    # 同じ主体の営業・予約・保存および別目的の施策と要求 ID を分ける。
    base = {"acquisition": 740, "client_operations": 750}[scope["purpose"]]
    pending = {**defer({**draft, "scope": scope}), "request_id": uid(base), "action_id": uid(base + 1)}
    done = {**pending, "request_id": uid(base + 2), "disposition": "accepted",
            "note": "手動で説明を追記した。", "performed_at": PERFORMED}
    for action in (pending, done):
        assert result(lab.post("action", action)) == receipt(action)
    return pending, done


def action_receipts(lab):
    return json.loads(lab.sql("""
        SELECT jsonb_agg(r ORDER BY event_id) FROM strait_lab.action_receipts r;
    """))


def check_replay_ids(lab, actions, receipts):
    # HTTP は内部の受付番号を返さない。履歴が進んだ後も DB の戻り値を照合する。
    for action in actions:
        original, = [r for r in receipts if r["request_id"] == action["request_id"]]
        replay = record(lab, action["scope"]["purpose"], {
            "request": action["request_id"], "action": action["action_id"],
            "artifact_id": action["artifact_id"], "revision": action["revision"],
            "choice": action["disposition"], "note": action["note"],
            "performed": action["performed_at"] or "", "review": action["review_at"] or "",
        })
        assert replay == str(original["event_id"])


def prepare_work(lab, request):
    scope = request["scope"]
    read = {"operation": "read_work", "scope": scope}
    with lab.http():
        # 保存の応答を捨てる。再送には初回要求だけを使う。
        lab.post("work", request)
        original, = lab.post("work", read)["result"]["drafts"]
        assert original["revision"] == 1 and original["draft"] == request["draft"]
        assert original["cited_sources"][-1]["source"]["revision"] == 1
        actions = ()
        if scope == SCOPE:
            lab.ingest(packet(True))
        else:
            actions = prepare_actions(lab, scope, original)
            correct(lab, scope)
        snapshot = lab.post("work", read)
        work = snapshot["result"]
        assert work["drafts"] == [original]
        if scope == SCOPE:
            latest, same_name, previous = work["candidates"]
            assert latest["name"] == same_name["name"] and not previous["in_comparison"]
            assert latest["evidence"][0]["source"]["revision"] == 2
            assert previous["evidence"] == original["cited_sources"]
        else:
            assert work["can_record_action"] is True
            for event, action in zip(work["actions"], actions, strict=True):
                check_event(event, action)
            assert work["sources"][-1]["evidence"]["source"]["revision"] == 2
            if scope["purpose"] == "client_operations":
                assert original["cited_content"][-1]["receptions"]["value"] == "4"
                assert work["sources"][-1]["content"]["receptions"]["value"] == "5"
        return request, snapshot, actions


def recording(snapshot, allowed):
    return {**snapshot, "result": {**snapshot["result"], "can_record_action": allowed}}


def check_work(lab, request, snapshot, actions):
    scope = request["scope"]
    purpose = scope["purpose"]
    read = {"operation": "read_work", "scope": scope}
    lab.scope["STRAIT_PURPOSE"] = purpose
    web = recording(snapshot, purpose == "acquisition") if actions else snapshot
    mcp = recording(snapshot, False) if actions else snapshot
    assert read_mcp(lab, scope, uid(27)) == mcp
    assert read_mcp(lab, scope, uid(702)) == DENIED
    with lab.http():
        assert lab.post("work", read) == web
        assert lab.post("work", {**read, "scope": {**scope, "business_id": OTHER}}) == DENIED
        field = "proposal" if scope == SCOPE else "body"
        changed = {**request, "draft": {**request["draft"], field: "別の文案"}}
        retry = lab.post("work", request)
        if purpose == "client_operations":
            assert retry == lab.post("work", changed) == DENIED
            assert lab.post("work", {**request, "request_id": uid(703)}) == DENIED
        else:
            draft, = snapshot["result"]["drafts"]
            assert retry["result"]["artifact_id"] == draft["artifact_id"]
            assert retry["result"]["revision"] == 1
            assert lab.post("work", changed) == CONFLICT
        for action in actions:
            replay = lab.post("action", action)
            if purpose == "acquisition":
                assert result(replay) == receipt(action)
                assert lab.post("action", {**action, "note": "別内容"}) == CONFLICT
            else:
                assert replay == DENIED
        assert lab.post("work", read) == web


def resume_actions(lab, snapshot, actions, current, base):
    pending, done = actions
    scope = pending["scope"]
    lab.scope["STRAIT_PURPOSE"] = scope["purpose"]
    read = {"operation": "read_work", "scope": scope}
    new = {**done, "request_id": uid(base), "action_id": uid(base + 1), "note": "手動で案内を見直した。"}
    before = action_receipts(lab)
    with lab.http():
        if scope["purpose"] == "client_operations":
            assert lab.post("action", new) == DENIED
            assert lab.post("work", read) == recording(snapshot, False)
            assert action_receipts(lab) == before
            allow(lab, scope["purpose"])
            grant, permission = report_permission(lab)
            assert any(row["grant_id"] == grant for row in current["action"])
            assert permission > current["last_action"]
            for old in actions:
                assert lab.post("action", old) == CONFLICT
        assert lab.post("work", read) == snapshot
        for _ in range(2):
            assert result(lab.post("action", new)) == receipt(new)
        updated = lab.post("work", read)
        events = result(updated)["actions"]
        assert events[:-1] == result(snapshot)["actions"]
        check_event(events[-1], new)
    after = action_receipts(lab)
    assert after[:-1] == before and after[-1]["request_id"] == new["request_id"]
    check_replay_ids(lab, [new], after)
    assert read_mcp(lab, scope, uid(27)) == recording(updated, False)


def prepare_jobs(lab):
    jobs = {}
    for index, state in enumerate(("pending", "unknown", "done")):
        request = {**fixture("request_research.request"), "request_id": uid(710 + index)}
        job = lab.sql("SELECT strait_jobs.submit_research(:'actor', :'req'::jsonb);",
                      "-v", "actor=" + uid(26), "-v", "req=" + json.dumps(request))
        jobs[state] = job
        if state != "pending":
            assert claim(lab, job) == "1"
            finish(lab, job, state)
    return jobs


KEY = "ROW(actor_id,business_id,purpose,work_id,run_id)::strait_jobs.job_key"


def claim(lab, job):
    return lab.sql(f"SELECT strait_jobs.claim({KEY}, 60) FROM strait_jobs.outbox WHERE run_id=:'id';",
                   "-v", "id=" + job)


def finish(lab, job, state):
    assert lab.sql(f"SELECT strait_jobs.finish({KEY}, 1, :'state') FROM strait_jobs.outbox WHERE run_id=:'id';",
                   "-v", "id=" + job, "-v", "state=" + state) == "t"


def check_jobs(lab, jobs):
    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "3"
    for state, job in jobs.items():
        assert lab.sql("SELECT state FROM strait_jobs.outbox WHERE run_id=:'id';", "-v", "id=" + job) == state
        if state == "pending":
            assert claim(lab, job) == "1"
            finish(lab, job, "done")
        assert claim(lab, job) == ""
        assert lab.sql("SELECT state FROM strait_jobs.outbox WHERE run_id=:'id';",
                       "-v", "id=" + job) == ("unknown" if state == "unknown" else "done")


def grant_reader(lab):
    return lab.sql("""
        INSERT INTO strait.work_grants (actor_id,business_id,purpose,work_id,entry,operation)
        VALUES (:'actor',:'business','sales',:'work','mcp','read_work') RETURNING grant_id;
    """, "-v", "actor=" + REISSUED, "-v", "business=" + SCOPE["business_id"], "-v", "work=" + SCOPE["work_id"])


def report_permission(lab):
    return json.loads(lab.sql("""
        SELECT jsonb_build_array(grant_id, permission_id)
        FROM strait_lab.action_grants JOIN strait.work_grants USING (grant_id)
        WHERE purpose='client_operations';
    """))


def after_dump(lab, sales, previous_grant):
    lab.scope["STRAIT_PURPOSE"] = "sales"
    draft, = sales["result"]["drafts"]
    contact = {"operation": "record_contact", "scope": SCOPE, "kind": "contacted",
               "request_id": uid(720), "artifact_id": draft["artifact_id"],
               "revision": 1, "note": "無送信の架空例"}
    with lab.http():
        assert len(lab.post("contact", contact)["result"]["events"]) == 1
    grant, permission = report_permission(lab)
    lab.sql("""
        DELETE FROM strait.work_grants WHERE actor_id=:'actor'
           OR (purpose='client_operations' AND operation='save_draft');
        DELETE FROM strait_lab.record_grants;
        DELETE FROM strait_lab.action_grants WHERE grant_id=:'grant';
    """, "-v", "actor=" + REISSUED, "-v", "grant=" + str(grant))
    allow(lab, "client_operations")
    same_grant, reissued = report_permission(lab)
    assert same_grant == grant and reissued > permission
    assert grant_reader(lab) != previous_grant
    assert read_mcp(lab, SCOPE, REISSUED) == sales
    # 別の閲覧者に両方の許可を発行して取り消し、現行の最大番号と採番上限を分ける。
    lab.sql("""
        WITH reader AS (
            INSERT INTO strait.work_grants (actor_id,business_id,purpose,work_id,entry,operation)
            SELECT :'actor',business_id,purpose,work_id,entry,operation
            FROM strait.work_grants WHERE grant_id=:'grant'
            RETURNING grant_id
        )
        INSERT INTO strait_lab.action_grants SELECT grant_id FROM reader;
        DELETE FROM strait.work_grants WHERE actor_id=:'actor';
    """, "-v", "actor=" + uid(702), "-v", "grant=" + str(grant))
    # 演習中はここで更新を止め、現行の発行番号と許可範囲をダンプの外で保持する。
    current = json.loads(lab.sql("""
        SELECT jsonb_build_object(
            'work', (SELECT jsonb_agg(g) FROM strait.work_grants g),
            'record', (SELECT coalesce(jsonb_agg(grant_id),'[]') FROM strait_lab.record_grants),
            'action', (SELECT jsonb_agg(a) FROM strait_lab.action_grants a),
            'last_work', (SELECT last_value FROM strait.work_grants_grant_id_seq),
            'last_action', (SELECT last_value FROM strait_lab.action_grants_permission_id_seq));
    """))
    assert max(row["grant_id"] for row in current["work"]) < current["last_work"]
    assert max(row["permission_id"] for row in current["action"]) < current["last_action"]
    return contact, current


def reconcile(lab, current):
    if not current or not all(isinstance(current.get(key), list) for key in ("work", "record", "action")):
        return False
    if not all(type(current.get(key)) is int and current[key] > 0 for key in ("last_work", "last_action")):
        return False
    # 完全一致する行だけ残す。ダンプ後の新しい許可をここから発行しない。
    lab.sql("""
        BEGIN;
        DELETE FROM strait.work_grants g
          WHERE NOT EXISTS (SELECT FROM jsonb_array_elements(:'current'::jsonb->'work') a
                            WHERE a.value = to_jsonb(g));
        DELETE FROM strait_lab.record_grants r
          WHERE NOT EXISTS (SELECT FROM jsonb_array_elements(:'current'::jsonb->'record') a
                            WHERE a.value = to_jsonb(r.grant_id));
        DELETE FROM strait_lab.action_grants g
          WHERE NOT EXISTS (SELECT FROM jsonb_array_elements(:'current'::jsonb->'action') a
                            WHERE a.value = to_jsonb(g));
        -- 撤回済みの発行番号も含めて、両方の採番を進めてから利用を再開する。
        SELECT setval('strait.work_grants_grant_id_seq',
                      greatest(last_value, :'last_work'::bigint)) FROM strait.work_grants_grant_id_seq;
        SELECT setval('strait_lab.action_grants_permission_id_seq',
                      greatest(last_value, :'last_action'::bigint)) FROM strait_lab.action_grants_permission_id_seq;
        GRANT strait_app TO strait_local;
        ALTER ROLE strait_local LOGIN;
        COMMIT;
    """, "-v", "current=" + json.dumps(current), "-v", "last_work=" + str(current["last_work"]),
            "-v", "last_action=" + str(current["last_action"]))
    return True


def connection(lab):
    assert lab.sql("SELECT current_setting('server_version_num')::int / 10000 = 16 "
                   "AND inet_server_addr() IS NULL AND current_database()='strait_lab' "
                   "AND current_user='strait_lab_owner' AND current_setting('data_directory')=:'path';",
                   "-v", "path=" + lab.pg["PGHOST"] + "/cluster") == "t"
    return ["-w", "-h", lab.pg["PGHOST"], "-p", lab.pg["PGPORT"], "-U", lab.pg["PGUSER"],
            "-d", lab.pg["PGDATABASE"]]


def restore(lab, archive, current):
    command = ["pg_restore", *connection(lab), "--single-transaction"]
    lab.sql("CREATE ROLE strait_app NOLOGIN NOINHERIT; CREATE ROLE strait_local NOLOGIN NOINHERIT;")
    broken = run(command, env=lab.pg, input=archive[:4], stdout=PIPE, stderr=PIPE)
    assert broken.returncode != 0 and lab.sql("SELECT to_regnamespace('strait') IS NULL") == "t"
    run(command, env=lab.pg, input=archive, check=True, stdout=PIPE, stderr=PIPE)
    assert lab.sql("SELECT count(*) FROM strait_lab.record_grants") == "1"
    assert lab.sql("SELECT count(*) FROM strait_lab.action_grants") == "2"
    assert not reconcile(lab, None)
    for missing in ("action", "last_work", "last_action"):
        assert not reconcile(lab, {**current, missing: None})
    assert lab.sql("SELECT rolcanlogin FROM pg_roles WHERE rolname='strait_local'") == "f"
    assert reconcile(lab, current)
    assert lab.sql("SELECT count(*) FROM strait_lab.record_grants") == "0"
    assert lab.sql("SELECT count(*) FROM strait_lab.action_grants") == "1"
    assert lab.sql("SELECT last_value FROM strait.work_grants_grant_id_seq") == str(current["last_work"])
    assert lab.sql("SELECT last_value FROM strait_lab.action_grants_permission_id_seq") == str(current["last_action"])
    print("PASS: 復元不能な入力を拒否、現行許可の照合までログイン不可")


def exercise(binaries):
    with laboratory(binaries) as source:
        dump = ["pg_dump", *connection(source), "--format=custom"]
        sales_case = prepare_work(source, SAVE)

        def publication(purpose, request_id):
            request = save(configure(source, purpose))
            request["request_id"] = uid(request_id)
            return prepare_work(source, request)

        article = publication("acquisition", 730)
        report = publication("client_operations", 731)
        receipts = action_receipts(source)
        assert len(receipts) == 4
        jobs = prepare_jobs(source)
        previous = grant_reader(source)
        sales = sales_case[1]
        assert read_mcp(source, SCOPE, REISSUED) == sales
        point = source.sql("SELECT clock_timestamp() AT TIME ZONE 'UTC'")
        archive = run(dump, env=source.pg, check=True, stdout=PIPE, stderr=PIPE).stdout
        contact, current = after_dump(source, sales, previous)

    start = monotonic()
    with empty_cluster(binaries) as target:
        restore(target, archive, current)
        assert read_mcp(target, SCOPE, REISSUED) == DENIED
        with target.http():
            assert target.post("contact", LIST)["result"]["events"] == []
            assert target.post("contact", contact) == DENIED
        for case in (sales_case, article, report):
            check_work(target, *case)
        assert target.sql("SELECT count(*) FROM strait.artifact_revisions") == "3"
        assert target.sql("SELECT count(*) FROM strait.draft_receipts") == "3"
        assert target.sql("SELECT count(*) FROM strait_lab.contact_events") == "0"
        print("PASS: 3業務の HTTP と MCP、訂正前の引用、同一・変更再送、撤回と再許可を照合")
        check_replay_ids(target, article[2], receipts)
        assert action_receipts(target) == receipts
        assert target.sql("SELECT count(*) FROM strait.decisions") == "4"
        assert target.sql("SELECT count(*) FROM strait.implementations") == "2"
        resume_actions(target, article[1], article[2], current, 770)
        resume_actions(target, report[1], report[2], current, 760)
        assert target.sql("SELECT count(*) FROM strait.decisions") == "6"
        assert target.sql("SELECT count(*) FROM strait.implementations") == "4"
        print("PASS: 施策の判断・実施・受付を保持、追記許可の再発行後は新規要求だけ確定")
        assert int(grant_reader(target)) > current["last_work"]
        assert read_mcp(target, SCOPE, REISSUED) == sales
        check_jobs(target, jobs)
        print("PASS: 未処理だけを回収し、結果不明と完了は再予約なし")
        print(f"復元点（更新停止中の取得開始） {point} UTC / {len(archive)} bytes / 復元と照合 {monotonic()-start:.3f} 秒")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    try:
        exercise(sys.argv[1])
    except CalledProcessError as error:
        raise SystemExit(f"{error.cmd[0]} 終了値 {error.returncode}") from None
