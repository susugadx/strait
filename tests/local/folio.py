"""集客と顧客報告を、許可を分けた実際の HTTP と隔離 DB で往復する。"""
import json
import sys

from lab import SCOPE, OTHER, fixture, laboratory, uid
from sales import CONFLICT, DENIED, result, same_time


def _load(lab, scope, revision, after):
    values = {"purpose": scope["purpose"], "business": scope["business_id"], "work": scope["work_id"],
              "web": uid(26), "mcp": uid(27), "revision": str(revision),
              "before": json.dumps(fixture("report/before")), "after": json.dumps(after)}
    args = [part for key, value in values.items() for part in ("-v", f"{key}={value}")]
    lab.sql("", *args, "-f", "db/fixtures/folio.sql")


def configure(lab, purpose, after="after"):
    scope = {**SCOPE, "purpose": purpose}
    lab.scope["STRAIT_PURPOSE"] = purpose
    lab.mcp_env["STRAIT_PURPOSE"] = purpose
    _load(lab, scope, 1, fixture("report/" + after))
    return scope


def correct(lab, scope, after="corrected"):
    _load(lab, scope, 2, fixture("report/" + after))


def save(scope):
    draft = fixture("acquisition/article" if scope["purpose"] == "acquisition" else "report/draft")
    return {"operation": "save_draft", "scope": scope, "request_id": uid(500),
            "target": {"mode": "create"}, "draft": draft}


def workflow(lab, purpose):
    scope = configure(lab, purpose)
    read = {"operation": "read_work", "scope": scope}
    request = save(scope)
    invalid = {"status": "error", "code": "invalid_input"}
    article = purpose == "acquisition"
    with lab.http():
        assert lab.post("context", {}) == {"scope": scope}
        assert lab.post("work", {**read, "scope": SCOPE}) == DENIED
        assert lab.post("contact", {"operation": "list_contacts", "scope": scope}) == DENIED
        assert lab.post("work", {**read, "scope": {**scope, "business_id": OTHER}}) == DENIED
        before = result(lab.post("work", read))
        assert before["drafts"] == []
        raw = json.dumps(request).replace('"body":', '"body":"other","body":')
        assert lab.post("work", raw.encode()) == invalid
        assert lab.post("work", {**request, "draft": {**request["draft"], "loss": 5}}) == invalid
        missing = save(scope)
        if article:
            missing["draft"]["source_versions"][0]["revision"] = 2
        else:
            missing["draft"]["after"]["revision"] = 2
        assert lab.post("work", missing) == DENIED
        saved = same_time(lab, "work", request)
        assert saved["revision"] == 1
        assert lab.post("work", {**request, "draft": {**request["draft"], "body": "別要求"}}) == CONFLICT
        original = result(lab.post("work", read))["drafts"][0]
        assert original["draft"] == request["draft"]
        assert original["cited_sources"] == [s["evidence"] for s in before["sources"]]
        assert original["cited_content"] == [s["content"] for s in before["sources"]]
        assert original["comparison"] == before["comparison"]
        target = {"mode": "revise", "artifact_id": saved["artifact_id"], "revision": 1}
        if article:
            for index, kind in enumerate(("social", "site")):
                body = fixture("acquisition/" + kind)
                child = {**request, "draft": body, "request_id": uid(501 + index)}
                assert lab.post("work", child) == DENIED
                body["article"]["artifact_id"] = saved["artifact_id"]
                result(lab.post("work", child))
        else:
            assert original["comparison"]["assessment"] == "both_decreased_cause_unknown"
            assert original["cited_content"][1]["receptions"]["value"] == "4"
            reversed_draft = {**request["draft"], "after": request["draft"]["before"],
                              "before": request["draft"]["after"]}
            assert lab.post("work", {**request, "draft": reversed_draft, "request_id": uid(503)}) == invalid
        print(f"PASS: {purpose} 資料と業務の照合・4件の同時保存で1版・別要求を拒否")

    correct(lab, scope)
    with lab.http():
        current = result(lab.post("work", read))
        assert original in current["drafts"]
        assert current["sources"][-1]["evidence"]["source"]["revision"] == 2
        revised = save(scope)
        revised.update(target=target, request_id=uid(504))
        revised["draft"]["body"] = "確認して改訂した原稿"
        if article:
            revised["draft"]["source_versions"][0]["revision"] = 2
        else:
            assert current["sources"][-1]["content"]["receptions"]["value"] == "5"
            revised["draft"]["after"]["revision"] = 2
        second = same_time(lab, "work", revised)
        assert second["revision"] == 2 and second["artifact_id"] == saved["artifact_id"]
        assert lab.post("work", {**revised, "request_id": uid(505)}) == CONFLICT
        assert result(lab.post("work", request)) == saved
        updated = result(lab.post("work", read))["drafts"]
        assert original in updated and len(updated) == (4 if article else 2)
        assert next(x for x in updated if x["revision"] == 2)["draft"] == revised["draft"]
        if article:
            children = [d["draft"] for d in updated if "article" in d["draft"]]
            assert len(children) == 2
            assert all(c["article"] == {"artifact_id": saved["artifact_id"], "revision": 1} for c in children)
        print(f"PASS: {purpose} 再接続・改訂・訂正後の旧出典と初版の再送")

        lab.sql("DELETE FROM strait.work_grants WHERE entry='web' AND operation='save_draft'")
        assert lab.post("work", request) == DENIED
        assert result(lab.post("work", read))["drafts"] == updated
        lab.sql("DELETE FROM strait.work_grants WHERE entry='web'")
        assert lab.post("context", {}) == lab.post("work", read) == lab.post("work", revised) == DENIED
        assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == str(len(updated))
        for table in ("strait.implementations", "strait.outcomes", "strait_jobs.outbox", "strait_lab.contact_events"):
            assert lab.sql(f"SELECT count(*) FROM {table}") == "0"
        print(f"PASS: {purpose} 撤回の前後・架空の実施や送信なし")


def first_draft(lab):
    scope = configure(lab, "acquisition")
    correct(lab, scope)
    read = {"operation": "read_work", "scope": scope}
    with lab.http():
        work = result(lab.post("work", read))
        assert not work["drafts"]
        new, = work["sources"]
        old, = work["previous_sources"]
        assert new["evidence"]["source"] == {**old["evidence"]["source"], "revision": 2}
        assert old["evidence"]["source"]["revision"] == 1
        for index, notes in enumerate(([old], [old, new], [new, old])):
            request = save(scope)
            request["request_id"] = uid(580 + index)
            request["draft"]["source_versions"] = [n["evidence"]["source"] for n in notes]
            saved = result(lab.post("work", request))
            versions = result(lab.post("work", read))["drafts"]
            draft, = [d for d in versions if d["artifact_id"] == saved["artifact_id"]]
            assert draft["cited_content"] == [n["content"] for n in notes]
            assert draft["cited_sources"] == [n["evidence"] for n in notes]
        print("PASS: 初稿前に訂正した相談メモを旧版だけ・新旧両順で選んで保存")


def add_observation(lab, scope, first):
    # 観測引用を含む既存履歴を模擬する。この入口の保存操作は実施記録を作らない。
    lab.sql("""
        SET search_path=pg_catalog,strait,pg_temp;
        INSERT INTO decisions (business_id,purpose,work_id,decision_id,artifact_id,artifact_revision,disposition,reason)
        VALUES (:'b',:'purpose',:'w',:'id',:'a',1,'accepted','架空例');
        INSERT INTO implementations VALUES (:'b',:'purpose',:'w',:'id',:'id',now(),'架空の旧記録');
        INSERT INTO outcomes (business_id,purpose,work_id,outcome_id,implementation_id,kind,metric,unit,
                              observation_status,period_start,period_end,time_zone)
        VALUES (:'b',:'purpose',:'w',:'id',:'id','other','受付','件','missing',
                '2026-12-01T00:00:00Z','2026-12-08T00:00:00Z','+00:00');
        INSERT INTO artifact_outcomes VALUES (:'b',:'purpose',:'w',:'a',1,:'id',1);
    """, "-v", "purpose=" + scope["purpose"], "-v", "b=" + scope["business_id"], "-v", "w=" + scope["work_id"],
            "-v", "id=" + uid(560), "-v", "a=" + first["artifact_id"])


def history_checks(lab):
    scope = configure(lab, "acquisition")
    read = {"operation": "read_work", "scope": scope}
    request = save(scope)
    with lab.http():
        first = result(lab.post("work", request))
        correct(lab, scope)
        refs = request["draft"]["source_versions"]
        both = {**request, "request_id": uid(550),
                "draft": {**request["draft"], "source_versions": [{**refs[0], "revision": 2}, *refs]}}
        combined = lab.post("work", both)
        assert combined["status"] == "ok"
        drafts = result(lab.post("work", read))["drafts"]
        saved = next(d for d in drafts if d["artifact_id"] == result(combined)["artifact_id"])
        assert [e["source"] for e in saved["cited_sources"]] == both["draft"]["source_versions"]
        assert saved["cited_content"][0] != saved["cited_content"][1]
        assert result(lab.post("work", both)) == result(combined)

        add_observation(lab, scope, first)
        assert lab.post("work", read) == lab.post("work", request) == DENIED
        print("PASS: 訂正前後のメモを指定順に引用・未対応の観測引用は読取と再送を拒否")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にしてください")
    with laboratory(sys.argv[1]) as instance:
        first_draft(instance)
    with laboratory(sys.argv[1]) as instance:
        history_checks(instance)
    for purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as instance:
            workflow(instance, purpose)
    for name, decision in (("steady_receptions", "check_measurement"), ("unavailable", "pending"),
                            ("zero", "both_decreased_cause_unknown"), ("unchanged", "unchanged")):
        with laboratory(sys.argv[1]) as instance:
            scope = configure(instance, "client_operations", name)
            with instance.http():
                data = result(instance.post("work", {"operation": "read_work", "scope": scope}))
                assert data["comparison"]["assessment"] == decision
                assert data["sources"][-1]["content"] == fixture("report/" + name)
    print("PASS: 同一期間の受付不変・未取得・ゼロ・双方不変を区別")
