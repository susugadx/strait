"""Web の実プロセスを隔離 DB に接続する。送信や外部の認証は行わない。"""
from concurrent.futures import ThreadPoolExecutor
import json
from subprocess import PIPE, Popen
import time
import sys

from lab import OTHER, SCOPE, fixture, laboratory, packet, uid


READ = fixture("read_work.request")
SAVE = fixture("save_draft.request")
LIST = {"operation": "list_contacts", "scope": SCOPE}
DENIED = {"status": "error", "code": "denied"}
CONFLICT = {"status": "error", "code": "conflict"}


def result(response):
    assert response["status"] == "ok", response
    return response["result"]


def same_time(lab, path, body):
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(lambda _: lab.post(path, body), range(4)))
    assert all(reply == replies[0] for reply in replies)
    return result(replies[0])


def test_sales(lab):
    assert lab.sql("SELECT count(*) FROM strait.companies") == "0"
    lab.ingest(packet())
    assert lab.sql("SELECT count(*) FROM strait.work_runs") == "1"
    changed = packet()
    changed["candidates"][0]["name"] = "別の名前"
    lab.ingest(changed, "fixture conflict")
    print("PASS: 未登録から同一資料を再取込、競合時は元のまま")

    with lab.http():
        assert lab.post("context", {}) == {"scope": SCOPE}
        assert lab.post("context", b"{}".ljust(65536)) == {"scope": SCOPE}
        large = json.dumps(SAVE).encode().ljust(65537)
        assert lab.post("work", large, 403, Authorization="") == DENIED
        for path in ("context", "work", "contact"):
            assert lab.post(path, large, 413) == {"status": "error", "code": "invalid_input"}
        assert lab.post("context", b" { }\n") == {"scope": SCOPE}
        for bad in (b'{"extra":0}', b"[]", b"{}{}"):
            assert lab.post("context", bad)["code"] == "invalid_input"
        for override in ({"Authorization": ""}, {"Host": "other.invalid"}, {"Origin": "https://other.invalid"},
                         {"Content-Type": "text/plain"}):
            assert lab.post("work", SAVE, 403, **override) == DENIED
        assert lab.post("work", {**READ, "entry": "web"})["code"] == "invalid_input"
        assert lab.post("work", fixture("request_research.request")) == DENIED
        before = result(lab.post("work", READ))
        blue, green = before["candidates"]
        assert blue["name"] == "架空の青店" and green["name"] == "架空の緑店"
        assert before["drafts"] == [] and before["metrics"] == []
        wrong = {**SAVE["draft"], "candidate_id": green["candidate_id"]}
        assert lab.post("work", {**SAVE, "draft": wrong}) == DENIED
        print("PASS: 入口・認可・引用先の検査と2社比較")
        saved = same_time(lab, "work", SAVE)
        assert saved["revision"] == 1
        assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "1"
        assert result(lab.post("contact", LIST)) == {"events": []}
        assert lab.post("work", {**SAVE, "draft": wrong}) == CONFLICT
        print("PASS: 同時保存が1版、連絡記録は0件、違う依頼へのキー流用を拒否")

    # Web を終了。訂正前と同じ出典版を書き換える要求は全体を取り消す。
    changed = packet(True)
    changed["candidates"][1]["proposal_basis"] = "版を更新していない変更"
    lab.ingest(changed, "source revision conflict")
    incomplete = packet(True)
    del incomplete["input"]["period"]
    lab.ingest(incomplete, "invalid fixture")
    invalid = packet(True)
    invalid["candidates"][0]["unverified"] = [" "]
    lab.ingest(invalid, "invalid fixture")
    assert lab.sql("SELECT count(*) FROM strait.work_runs") == "1"
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lab.ingest, [packet(True)] * 4))
    assert lab.sql("SELECT count(*) FROM strait.work_runs") == "2"
    with lab.http():
        after = result(lab.post("work", READ))
        first, second, original = after["candidates"]
        assert first["name"] == second["name"] and first["candidate_id"] != second["candidate_id"]
        assert first["evidence"][0]["source"]["revision"] == 2
        assert original == {**blue, "in_comparison": False}
        # 旧画面から保存済みの宛先へ新規作成はできない。確定済みの再送と改訂は可能。
        assert lab.post("work", {**SAVE, "request_id": uid(94)}) == CONFLICT
        assert result(lab.post("work", READ)) == after
        draft, = after["drafts"]
        assert draft["draft"] == SAVE["draft"] and draft["cited_sources"] == blue["evidence"]
        assert result(lab.post("work", SAVE)) == saved
        print("PASS: 再起動と訂正・同名の後も保存時の宛先と出典版が一致")

        version = {"artifact_id": saved["artifact_id"], "revision": 1}
        update = {**SAVE, "request_id": uid(50), "target": {"mode": "revise", **version},
                  "draft": {**SAVE["draft"], "proposal": "文案の改訂"}}
        assert same_time(lab, "work", update)["revision"] == 2
        assert lab.post("work", {**update, "request_id": uid(51)}) == CONFLICT
        assert result(lab.post("work", SAVE)) == saved
        print("PASS: 改訂の同時再送・古い基点の拒否と初版の再送")

        contact = {"operation": "record_contact", "scope": SCOPE, **version, "kind": "contacted",
                   "note": "架空の接触記録", "request_id": uid(52)}
        assert lab.post("contact", {**contact, "request_id": SAVE["request_id"]}) == CONFLICT
        assert lab.post("contact", {**contact, "request_id": SAVE["request_id"], "revision": 99}) == CONFLICT
        for kind in ["no_reply", "lost", "replied"]:
            assert lab.post("contact", {**contact, "kind": kind}) == CONFLICT
        assert lab.post("contact", {**contact, "note": "あ" * 2001})["code"] == "invalid_input"
        assert lab.post("contact", {**contact, "actor_id": uid(26)})["code"] == "invalid_input"
        events = same_time(lab, "contact", contact)["events"]
        assert len(events) == 1 and events[0]["kind"] == "contacted"
        assert lab.post("work", {**SAVE, "request_id": uid(52)}) == CONFLICT
        reused = {**SAVE, "request_id": uid(52), "draft": wrong}
        assert lab.post("work", reused) == CONFLICT
        assert lab.post("contact", {**contact, "note": "変更"}) == CONFLICT
        assert lab.post("contact", {**contact, "request_id": uid(53)}) == CONFLICT
        for i, kind in enumerate(["no_reply", "replied", "lost"]):
            result(lab.post("contact", {**contact, "kind": kind, "request_id": uid(54+i)}))
        assert lab.post("contact", {**contact, "kind": "replied", "request_id": uid(57)}) == CONFLICT
        events = result(lab.post("contact", contact))["events"]
        assert [e["kind"] for e in events] == ["contacted", "no_reply", "replied", "lost"]
        assert all(e["revision"] == 1 and e["artifact_id"] == version["artifact_id"] for e in events)
        print("PASS: 未送信・接触・無返信・返信・失注を版別に記録、操作間競合と再送を検査")

        for path, body in [("work", READ), ("work", SAVE), ("contact", contact), ("contact", LIST)]:
            for field, val in [("business_id", OTHER), ("work_id", uid(58))]:
                assert lab.post(path, {**body, "scope": {**SCOPE, field: val}}) == DENIED
        # 撤回前の発行番号を保存し、同じ主体へ新しい閲覧許可だけを作る。
        old = lab.sql("SELECT grant_id FROM strait_lab.record_grants")
        lab.sql("DELETE FROM strait.work_grants WHERE entry='web' AND operation='read_work'")
        assert lab.sql("SELECT count(*) FROM strait_lab.record_grants") == "0"
        assert lab.post("contact", LIST) == DENIED and lab.post("work", SAVE) == DENIED
        new = lab.sql("INSERT INTO strait.work_grants (actor_id,business_id,purpose,work_id,entry,operation) "
                      "SELECT actor_id,business_id,purpose,work_id,entry,'read_work' FROM strait.work_grants "
                      "WHERE entry='web' AND operation='save_draft' RETURNING grant_id")
        assert old and new and old != new
        assert lab.post("contact", contact) == DENIED
        assert lab.post("contact", {**contact, "revision": 2, "request_id": uid(59)}) == DENIED
        assert result(lab.post("contact", LIST))["events"] == events
        lab.sql("DELETE FROM strait.work_grants WHERE operation='save_draft'")
        assert lab.post("work", reused) == DENIED
        assert lab.post("work", SAVE) == DENIED and lab.post("work", READ)["status"] == "ok"
        lab.sql("DELETE FROM strait.work_grants WHERE entry='web'")
        for path, body in [("context", {}), ("work", READ), ("work", SAVE),
                           ("contact", contact), ("contact", LIST)]:
            assert lab.post(path, body) == DENIED
        assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "4"
        assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "2"
        assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
        print("PASS: 別事業と許可撤回後は閲覧・追記なし、外部ジョブ0件")


def test_upgrade(binaries):
    # 0004 までの受付を残したまま 0005 を適用する。ジョブ実行はしない。
    request = {**fixture("request_research.request"), "request_id": uid(60)}
    def submit(lab):
        return lab.sql("SELECT strait_jobs.submit_research(:'actor', :'payload'::jsonb);",
                       "-v", "actor=" + uid(26), "-v", "payload=" + json.dumps(request))

    initial = []
    with laboratory(binaries, lambda db: initial.append(submit(db))) as lab, lab.http():
        assert initial[0] and submit(lab) == initial[0]
        assert lab.post("work", {**SAVE, "request_id": request["request_id"]}) == CONFLICT
        assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "0"
        assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "1"
        assert result(lab.post("work", SAVE))["revision"] == 1
        print("PASS: 0004 の受付を 0005 へ引き継ぎ、再送と別操作を区別")
        test_shared_source(lab)


def test_shared_source(lab):
    shared = packet(True)
    for candidate in shared["candidates"]:
        candidate.update(evidence=packet()["candidates"][0]["evidence"],
                         proposal_basis=packet()["candidates"][0]["proposal_basis"])
    lab.ingest(shared)
    assert lab.sql("SELECT count(*) FROM strait.run_sources WHERE run_id=:'run'",
                   "-v", "run=" + shared["run_id"]) == "1"
    # 同じ出典を使った別実行で旧候補の提案を保存。読取後の認可で他接続を待機させる。
    with Popen(["psql", "-XwqAt", "-v", "ON_ERROR_STOP=1", "-v", "run=" + shared["run_id"],
                "-v", "actor=" + uid(26), "-v", "req=" + uid(65)],
               env=lab.pg, text=True, stdin=PIPE, stdout=PIPE) as owner:
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                print("BEGIN; SELECT grant_id FROM strait.work_grants "
                      "WHERE operation='save_draft' FOR UPDATE;", file=owner.stdin, flush=True)
                assert owner.stdout.readline().strip().isdigit()
                wrong = {**SAVE["draft"], "candidate_id": uid(999)}
                waiting = pool.submit(lab.post, "work", {**SAVE, "request_id": uid(65), "draft": wrong})
                for _ in range(60):
                    if lab.sql("SELECT count(*) FROM pg_stat_activity WHERE usename='strait_local' "
                               "AND wait_event_type='Lock' AND query LIKE 'SELECT strait.begin_access%'") == "1":
                        break
                    time.sleep(.02)
                else:
                    raise RuntimeError("保存許可待ちを確認できなかった")
                print("""
                    INSERT INTO strait.artifact_revisions
                        (business_id,purpose,work_id,artifact_id,revision,run_id,content)
                        SELECT business_id,purpose,work_id,artifact_id,2,:'run',content
                        FROM strait.artifact_revisions WHERE revision=1;
                    INSERT INTO strait.artifact_sources
                        SELECT business_id,purpose,work_id,artifact_id,2,:'run',source_id,source_revision
                        FROM strait.artifact_sources WHERE artifact_revision=1;
                    INSERT INTO strait.draft_receipts
                        SELECT business_id,:'actor',:'req',purpose,work_id,artifact_id,2
                        FROM strait.artifact_revisions WHERE revision=2;
                    COMMIT;
                """, file=owner.stdin, flush=True)
            finally:
                owner.stdin.close()
            assert owner.wait(timeout=8) == 0
            assert waiting.result() == CONFLICT
    current = result(lab.post("work", READ))
    first, second = current["drafts"]
    assert first["draft"] == second["draft"] == SAVE["draft"]
    assert first["cited_sources"] == second["cited_sources"]
    assert len([c for c in current["candidates"] if c["in_comparison"]]) == 2
    print("PASS: 共通出典と別実行での保存、読取直後に確定した要求の再照合")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as instance:
        test_sales(instance)
    test_upgrade(sys.argv[1])
