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
from outcome_store import allow as allow_outcome
from outcomes import check_event_fields, correction, observation, receipt as outcome_receipt
import intake_recovery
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
        outcome = None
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
            assert work["can_record_outcome"] is False and work["outcomes"] == []
            allow_outcome(lab, scope["purpose"])
            base = 780 if scope["purpose"] == "acquisition" else 790
            outcome = {**observation(scope, work["actions"][-1]["implementation_id"]),
                       "request_id": uid(base), "outcome_id": uid(base + 1)}
            assert lab.post("outcome", outcome) == outcome_receipt(outcome, 1)
            with_outcome = lab.post("work", read)
            saved, = result(with_outcome)["outcomes"]
            check_event_fields(saved, outcome, 1)
            assert result(with_outcome) == {**work, "outcomes": [saved], "can_record_outcome": True}
            snapshot = with_outcome
        return request, snapshot, actions, outcome


def recording(snapshot, *, actions, outcomes):
    return {**snapshot, "result": {**result(snapshot),
                                  "can_record_action": actions, "can_record_outcome": outcomes}}


def check_work(lab, request, snapshot, actions, outcome):
    scope = request["scope"]
    purpose = scope["purpose"]
    article = purpose == "acquisition"
    read = {"operation": "read_work", "scope": scope}
    lab.scope["STRAIT_PURPOSE"] = purpose
    if actions:
        web = recording(snapshot, actions=article, outcomes=article)
        mcp = recording(snapshot, actions=False, outcomes=False)
    else:
        web = mcp = snapshot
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
            if article:
                assert result(replay) == receipt(action)
                assert lab.post("action", {**action, "note": "別内容"}) == CONFLICT
            else:
                assert replay == DENIED
        if outcome is not None and article:
            assert lab.post("outcome", outcome) == outcome_receipt(outcome, 1)
            assert lab.post("outcome", {**outcome, "note": "別内容"}) == CONFLICT
        assert lab.post("work", read) == web


def resume_actions(lab, snapshot, actions, current, base):
    pending, done = actions
    scope = pending["scope"]
    lab.scope["STRAIT_PURPOSE"] = scope["purpose"]
    read = {"operation": "read_work", "scope": scope}
    new = {**done, "request_id": uid(base), "action_id": uid(base + 1), "note": "手動で案内を見直した。"}
    before = action_receipts(lab)
    outcome_allowed = scope["purpose"] == "acquisition"
    with lab.http():
        if scope["purpose"] == "client_operations":
            assert lab.post("action", new) == DENIED
            assert lab.post("work", read) == recording(snapshot, actions=False, outcomes=False)
            assert action_receipts(lab) == before
            allow(lab, scope["purpose"])
            grant, permission = report_permission(lab)
            assert any(row["grant_id"] == grant for row in current["action"])
            assert permission > current["last_action"]
            for old in actions:
                assert lab.post("action", old) == CONFLICT
        before_work = recording(snapshot, actions=True, outcomes=outcome_allowed)
        assert lab.post("work", read) == before_work
        for _ in range(2):
            assert result(lab.post("action", new)) == receipt(new)
        updated = lab.post("work", read)
        events = result(updated)["actions"]
        assert events[:-1] == result(snapshot)["actions"]
        check_event(events[-1], new)
        assert result(updated) == {**result(before_work), "actions": events}
    after = action_receipts(lab)
    assert after[:-1] == before and after[-1]["request_id"] == new["request_id"]
    check_replay_ids(lab, [new], after)
    assert read_mcp(lab, scope, uid(27)) == recording(updated, actions=False, outcomes=False)


def outcome_receipts(lab):
    return json.loads(lab.sql("""
        SELECT jsonb_agg(r ORDER BY event_id) FROM strait_lab.outcome_receipts r;
    """))


def resume_outcomes(lab, snapshot, first, current, receipts):
    scope = first["scope"]
    lab.scope["STRAIT_PURPOSE"] = scope["purpose"]
    read = {"operation": "read_work", "scope": scope}
    second = {**correction(first), "request_id": uid(792)}
    with lab.http():
        before = lab.post("work", read)
        assert result(before)["outcomes"] == result(snapshot)["outcomes"]
        assert result(before)["can_record_outcome"] is False
        assert lab.post("outcome", first) == lab.post("outcome", second) == DENIED
        assert lab.post("work", read) == before
        assert outcome_receipts(lab) == receipts

        allow_outcome(lab, scope["purpose"])
        grant, permission = report_outcome_permission(lab)
        assert any(row["grant_id"] == grant for row in current["outcome"])
        assert permission > current["last_outcome"]
        assert lab.post("outcome", first) == CONFLICT
        for _ in range(2):
            assert lab.post("outcome", second) == outcome_receipt(second, 2)
        updated = lab.post("work", read)
        old, new = result(updated)["outcomes"]
        assert [old] == result(before)["outcomes"]
        check_event_fields(new, second, 2)
        assert result(updated) == {**result(before), "can_record_outcome": True, "outcomes": [old, new]}
    after = outcome_receipts(lab)
    assert after[:-1] == receipts and after[-1]["request_id"] == second["request_id"]
    assert (after[-1]["grant_id"], after[-1]["permission_id"]) == (grant, permission)
    assert read_mcp(lab, scope, uid(27)) == recording(updated, actions=False, outcomes=False)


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
    # SQL 単独の3件には Web の受付資料がない。実行 ID も照合して取り違えを防ぐ。
    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "6"
    assert lab.sql("""
        SELECT o.run_id FROM strait_jobs.outbox o
        LEFT JOIN strait_lab.research_inputs i USING (run_id)
        WHERE i.run_id IS NULL ORDER BY o.run_id;
    """).splitlines() == sorted(jobs.values())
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


def report_outcome_permission(lab):
    return json.loads(lab.sql("""
        SELECT jsonb_build_array(grant_id, permission_id)
        FROM strait_lab.outcome_grants JOIN strait.work_grants USING (grant_id)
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
    outcome_grant, outcome_permission = report_outcome_permission(lab)
    assert outcome_grant == grant
    lab.sql("""
        DELETE FROM strait.work_grants WHERE actor_id=:'actor'
           OR (purpose='client_operations' AND operation='save_draft');
        DELETE FROM strait_lab.record_grants;
        DELETE FROM strait_lab.action_grants WHERE grant_id=:'grant';
        DELETE FROM strait_lab.outcome_grants WHERE grant_id=:'grant';
    """, "-v", "actor=" + REISSUED, "-v", "grant=" + str(grant))
    allow(lab, "client_operations")
    same_grant, reissued = report_permission(lab)
    assert same_grant == grant and reissued > permission
    allow_outcome(lab, "client_operations")
    same_grant, reissued_outcome = report_outcome_permission(lab)
    assert same_grant == grant and reissued_outcome > outcome_permission
    assert grant_reader(lab) != previous_grant
    assert read_mcp(lab, SCOPE, REISSUED) == sales
    # 別の閲覧者への許可を発行して取り消し、現行の最大番号と採番上限を分ける。
    lab.sql("""
        WITH reader AS (
            INSERT INTO strait.work_grants (actor_id,business_id,purpose,work_id,entry,operation)
            SELECT :'actor',business_id,purpose,work_id,entry,operation
            FROM strait.work_grants WHERE grant_id=:'grant'
            RETURNING grant_id
        ), writer AS (
            INSERT INTO strait_lab.action_grants (grant_id) SELECT grant_id FROM reader
            RETURNING grant_id
        )
        INSERT INTO strait_lab.outcome_grants (grant_id) SELECT grant_id FROM writer;
        DELETE FROM strait.work_grants WHERE actor_id=:'actor';
    """, "-v", "actor=" + uid(702), "-v", "grant=" + str(grant))
    # 演習中はここで更新を止め、現行の発行番号と許可範囲をダンプの外で保持する。
    current = permissions(lab)
    assert all(row["grant_id"] < current["last_work"] for row in current["work"])
    for kind in ("action", "outcome", "intake"):
        assert all(row["permission_id"] < current["last_" + kind] for row in current[kind])
    return contact, current


def permissions(lab):
    # 取得済みで許可がない一覧は空。未取得や欠落は照合時に拒否する。
    return json.loads(lab.sql("""
        SELECT jsonb_build_object(
            'work', (SELECT coalesce(jsonb_agg(g ORDER BY grant_id), '[]') FROM strait.work_grants g),
            'record', (SELECT coalesce(jsonb_agg(grant_id ORDER BY grant_id), '[]') FROM strait_lab.record_grants),
            'action', (SELECT coalesce(jsonb_agg(g ORDER BY grant_id), '[]') FROM strait_lab.action_grants g),
            'outcome', (SELECT coalesce(jsonb_agg(g ORDER BY grant_id), '[]') FROM strait_lab.outcome_grants g),
            'intake', (SELECT coalesce(jsonb_agg(g ORDER BY grant_id), '[]') FROM strait_lab.intake_grants g),
            'last_intake', (SELECT last_value FROM strait_lab.intake_grants_permission_id_seq),
            'last_work', (SELECT last_value FROM strait.work_grants_grant_id_seq),
            'last_action', (SELECT last_value FROM strait_lab.action_grants_permission_id_seq),
            'last_outcome', (SELECT last_value FROM strait_lab.outcome_grants_permission_id_seq));
    """))


def reconcile(lab, current):
    if not current or not all(isinstance(current.get(key), list) for key in ("work", "record", "action", "outcome", "intake")):
        return False
    if not all(type(current.get(key)) is int and current[key] > 0
               for key in ("last_work", "last_action", "last_outcome", "last_intake")):
        return False
    # 照合とログイン有効化は同じ取引。旧クラスタの資格は復元しない。
    login = "ALTER ROLE strait_local LOGIN;"
    if lab.windows is not None:
        from windows_cluster import protected_login

        login = protected_login(lab.windows.password)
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
        DELETE FROM strait_lab.outcome_grants g
          WHERE NOT EXISTS (SELECT FROM jsonb_array_elements(:'current'::jsonb->'outcome') a
                            WHERE a.value = to_jsonb(g));
        DELETE FROM strait_lab.intake_grants g
          WHERE NOT EXISTS (SELECT FROM jsonb_array_elements(:'current'::jsonb->'intake') a
                            WHERE a.value = to_jsonb(g));
        -- 撤回済みの発行番号も含めて、採番を進めてから利用を再開する。
        SELECT setval('strait.work_grants_grant_id_seq',
                      greatest(last_value, :'last_work'::bigint)) FROM strait.work_grants_grant_id_seq;
        SELECT setval('strait_lab.action_grants_permission_id_seq',
                      greatest(last_value, :'last_action'::bigint)) FROM strait_lab.action_grants_permission_id_seq;
        SELECT setval('strait_lab.outcome_grants_permission_id_seq',
                      greatest(last_value, :'last_outcome'::bigint)) FROM strait_lab.outcome_grants_permission_id_seq;
        SELECT setval('strait_lab.intake_grants_permission_id_seq',
                      greatest(last_value, :'last_intake'::bigint)) FROM strait_lab.intake_grants_permission_id_seq;
        GRANT strait_app TO strait_local;
    """ + login + """
        COMMIT;
    """, "-v", "current=" + json.dumps(current), "-v", "last_work=" + str(current["last_work"]),
            "-v", "last_action=" + str(current["last_action"]), "-v", "last_outcome=" + str(current["last_outcome"]),
            "-v", "last_intake=" + str(current["last_intake"]))
    return True


def archive_command(lab, name):
    flags = {"pg_dump": "--format=custom", "pg_restore": "--single-transaction"}
    if name not in flags:
        raise ValueError("復旧用ツールの対象外です")
    if lab.windows is not None:
        if lab.pg != lab.windows.client():
            raise RuntimeError("復旧対象の管理用接続が変わりました")
        prefix = lab.windows.archive_prefix(name)
    else:
        assert lab.sql("SELECT current_setting('server_version_num')::int / 10000 = 16 "
                       "AND inet_server_addr() IS NULL AND current_database()='strait_lab' "
                       "AND current_user='strait_lab_owner' AND current_setting('data_directory')=:'path';",
                       "-v", "path=" + str(lab.data)) == "t"
        prefix = [name, "-w", "-h", lab.pg["PGHOST"], "-p", lab.pg["PGPORT"], "-U", lab.pg["PGUSER"],
                  "-d", lab.pg["PGDATABASE"]]
    return [*prefix, flags[name]]


def restore(lab, archive, current):
    command = archive_command(lab, "pg_restore")
    lab.sql("CREATE ROLE strait_app NOLOGIN NOINHERIT; CREATE ROLE strait_local NOLOGIN NOINHERIT;")
    broken = run(command, env=lab.pg, input=archive[:4], stdout=PIPE, stderr=PIPE)
    assert broken.returncode != 0 and lab.sql("SELECT to_regnamespace('strait') IS NULL") == "t"
    run(command, env=lab.pg, input=archive, check=True, stdout=PIPE, stderr=PIPE)
    assert lab.sql("SELECT count(*) FROM strait_lab.record_grants") == "1"
    assert lab.sql("SELECT count(*) FROM strait_lab.action_grants") == "2"
    assert lab.sql("SELECT count(*) FROM strait_lab.outcome_grants") == "2"
    assert lab.sql("SELECT count(*) FROM strait_lab.intake_grants") == "1"
    assert not reconcile(lab, None)
    for missing in ("work", "record", "action", "outcome", "intake", "last_intake", "last_work", "last_action", "last_outcome"):
        assert not reconcile(lab, {**current, missing: None})
    assert lab.sql("SELECT rolcanlogin FROM pg_roles WHERE rolname='strait_local'") == "f"
    assert reconcile(lab, current)
    assert lab.sql("SELECT count(*) FROM strait_lab.record_grants") == "0"
    assert lab.sql("SELECT count(*) FROM strait_lab.action_grants") == "1"
    assert lab.sql("SELECT count(*) FROM strait_lab.outcome_grants") == "1"
    assert lab.sql("SELECT last_value FROM strait.work_grants_grant_id_seq") == str(current["last_work"])
    assert lab.sql("SELECT last_value FROM strait_lab.action_grants_permission_id_seq") == str(current["last_action"])
    assert lab.sql("SELECT last_value FROM strait_lab.outcome_grants_permission_id_seq") == str(current["last_outcome"])
    assert lab.sql("SELECT count(*) FROM strait_lab.intake_grants") == "0"
    assert lab.sql("SELECT last_value FROM strait_lab.intake_grants_permission_id_seq") == str(current["last_intake"])


def exercise(binaries):
    # 共通の復元関数だけを利用する他の演習にはワーカー試験を読み込まない。
    import recovery_worker
    from research import RESEARCH
    from resume import revoke

    with laboratory(binaries) as source:
        dump = archive_command(source, "pg_dump")
        sales_case = prepare_work(source, SAVE)

        def publication(purpose, request_id):
            request = save(configure(source, purpose))
            request["request_id"] = uid(request_id)
            return prepare_work(source, request)

        article = publication("acquisition", 730)
        report = publication("client_operations", 731)
        intake = intake_recovery.prepare(source, report[0]["scope"])
        receipts = action_receipts(source)
        assert len(receipts) == 4
        observations = outcome_receipts(source)
        assert len(observations) == 2
        jobs = prepare_jobs(source)
        web_grant, runs, before = recovery_worker.prepare(source, finish)
        previous = grant_reader(source)
        sales = sales_case[1]
        assert read_mcp(source, SCOPE, REISSUED) == sales
        point = source.sql("SELECT clock_timestamp() AT TIME ZONE 'UTC'")
        archive = run(dump, env=source.pg, check=True, stdout=PIPE, stderr=PIPE).stdout
        intake_recovery.reissue(source, intake)
        revoke(source, "worker", RESEARCH)
        contact, current = after_dump(source, sales, previous)
        assert len(current["intake"]) == 1
        assert any(row["grant_id"] == web_grant for row in current["work"])
        revoke(source, "web", RESEARCH)
        source.sql("DELETE FROM strait_lab.intake_grants")
        revoked = permissions(source)
        remaining = [row for row in current["work"] if row["grant_id"] != web_grant]
        assert revoked == {**current, "work": remaining, "intake": []}

    # 後の時点では Web の追加調査と明細取込も撤回済み。復元先ごとに独立に再発行する。
    start = monotonic()
    with empty_cluster(binaries) as target:
        restore(target, archive, revoked)
        recovery_worker.revoked_web(target, runs, before, revoked["last_work"])
        print("PASS: Web の追加調査を撤回し、再発行後も旧受付を拒否、新規1件だけを確定")
        intake_recovery.resume(target, intake, revoked["last_intake"])
        print("PASS: 取込許可の全件撤回を反映し、採番上限を保って再開")

    with empty_cluster(binaries) as target:
        restore(target, archive, current)
        print("PASS: 復元不能な入力を拒否、現行許可の照合までログイン不可")
        recovery_worker.resume(target, runs, before, current["last_work"])
        print("PASS: HTTP 再送とワーカー再許可で未処理1件だけを確定、再起動・結果不明・完了の再実行なし")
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
        assert outcome_receipts(target) == observations
        assert target.sql("SELECT count(*) FROM strait.outcomes") == "2"
        resume_outcomes(target, report[1], report[3], current, observations)
        assert target.sql("SELECT count(*) FROM strait.outcomes") == "3"
        print("PASS: 観測の受付と履歴を保持、追記許可の再発行後は新しい訂正だけ確定")
        intake_recovery.resume(target, intake, current["last_intake"])
        print("PASS: 明細の受付2件を保持し、許可の再発行後に保留を維持・解除した新規2件だけを確定")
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
