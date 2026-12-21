"""保存版の施策を、隔離 Web と専用 MCP を通して確認する。"""
from datetime import datetime
from pathlib import Path
from subprocess import PIPE, Popen
import sys

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / name) for name in ("local", "mcp")]
from actions import allow_actions, defer, receipt
from browser_steps import expect
from client import McpClient
from folio import _load, configure, correct, save
from lab import fixture, laboratory, uid

DENIED = {"status": "error", "code": "denied"}


def read_work(lab, scope):
    response = lab.post("work", {"operation": "read_work", "scope": scope})
    assert response["status"] == "ok"
    return response["result"]


def prepare_versions(lab, scope):
    request = save(scope)
    original = lab.post("work", request)["result"]
    assert original["revision"] == 1
    correct(lab, scope)
    source = read_work(lab, scope)["sources"][-1]["evidence"]["source"]
    assert source["revision"] == 2
    request["draft"]["body"] = "訂正した資料を元に第2版を保存した。"
    if scope["purpose"] == "acquisition":
        request["draft"]["source_versions"] = [source]
    else:
        request["draft"]["after"] = source
    artifact_id = original["artifact_id"]
    request.update(request_id=uid(510), target={"mode": "revise", "artifact_id": artifact_id, "revision": 1})
    revised = lab.post("work", request)["result"]
    assert revised["artifact_id"] == artifact_id and revised["revision"] == 2
    drafts = read_work(lab, scope)["drafts"]
    assert len(drafts) == 2
    assert {draft["cited_sources"][-1]["source"]["revision"] for draft in drafts} == {1, 2}
    return artifact_id, drafts


def check_history(lab, client, scope, drafts, *, can_record):
    web = read_work(lab, scope)
    assert web["can_record_action"] is can_record
    assert web["drafts"] == drafts
    mcp = client.read_work(scope)
    assert mcp == {"status": "ok", "result": {**web, "can_record_action": False}}
    return web["actions"]


def check_counts(lab, events, implementations):
    counts = lab.sql("""
        SELECT (SELECT count(*) FROM strait_lab.action_receipts),
               (SELECT count(*) FROM strait.decisions),
               (SELECT count(*) FROM strait.implementations),
               (SELECT count(*) FROM strait.outcomes),
               (SELECT count(*) FROM strait_jobs.outbox);
    """)
    assert tuple(map(int, counts.split("|"))) == (events, events, implementations, 0, 0)


def exercise(lab, purpose):
    scope = configure(lab, purpose)
    allow_actions(lab, scope)
    with lab.http(), McpClient([str(lab.path / "strait-mcp")], env=lab.mcp_env) as client:
        artifact_id, drafts = prepare_versions(lab, scope)
        client.initialize()
        assert "record_action" not in {tool["name"] for tool in client.list_tools()}
        assert check_history(lab, client, scope, drafts, can_record=True) == []
        with Popen(["node", str(Path(__file__).with_name("actions.mjs"))],
                   stdin=PIPE, stdout=PIPE, text=True) as browser:
            try:
                expect(browser, "open", {"origin": lab.url, "token": lab.token,
                                         "scope": scope, "artifact_id": artifact_id})
                expect(browser, "response-lost")
                deferred, = check_history(lab, client, scope, drafts, can_record=True)
                assert (deferred["artifact_id"], deferred["revision"], deferred["disposition"]) == (
                    artifact_id, 2, "deferred")
                assert deferred["implementation_id"] is None and deferred["performed_at"] is None
                assert datetime.fromisoformat(deferred["review_at"]) <= datetime.fromisoformat(deferred["recorded_at"])
                # 次の操作は DB と MCP を照合した後に許可する。
                check_counts(lab, 1, 0)
                expect(browser, "retry")

                expect(browser, "retried")
                assert check_history(lab, client, scope, drafts, can_record=True) == [deferred]
                check_counts(lab, 1, 0)
                expect(browser, "record-decisions")

                expect(browser, "decisions-saved")
                previous = drafts[-1]
                assert previous["revision"] == 2
                drafts.append({**previous, "revision": 3,
                               "draft": {**previous["draft"], "body": "確認した上で改訂する本文。"}})
                events = check_history(lab, client, scope, drafts, can_record=True)
                first, implemented, rejected = events
                assert first == deferred
                assert (implemented["artifact_id"], implemented["revision"], implemented["disposition"]) == (
                    artifact_id, 2, "accepted")
                assert implemented["action_id"] == deferred["action_id"]
                assert implemented["implementation_id"]
                performed_at = datetime.fromisoformat(implemented["performed_at"])
                assert performed_at <= datetime.fromisoformat(implemented["recorded_at"])
                assert performed_at < datetime.fromisoformat(implemented["review_at"])
                assert (rejected["artifact_id"], rejected["revision"], rejected["disposition"]) == (
                    artifact_id, 3, "rejected")
                assert rejected["action_id"] != deferred["action_id"]
                assert rejected["implementation_id"] is rejected["performed_at"] is rejected["review_at"] is None
                check_counts(lab, 3, 1)

                lab.sql("DELETE FROM strait_lab.action_grants;")
                expect(browser, "revoke-append")
                expect(browser, "append-revoked")
                assert check_history(lab, client, scope, drafts, can_record=False) == events
                check_counts(lab, 3, 1)

                lab.sql("DELETE FROM strait.work_grants WHERE business_id=:'business' "
                        "AND purpose=:'purpose' AND work_id=:'work' AND entry IN ('web','mcp');",
                        "-v", "business=" + scope["business_id"], "-v", "purpose=" + purpose,
                        "-v", "work=" + scope["work_id"])
                assert client.read_work(scope) == DENIED
                expect(browser, "revoke-read")
                expect(browser, "read-revoked")
                assert browser.wait(timeout=20) == 0
                check_counts(lab, 3, 1)
            finally:
                if browser.poll() is None:
                    browser.kill()

    print(f"PASS: {purpose} の施策を Web で手動記録・応答喪失と再送・版ごとの履歴・MCP・撤回・外部操作なし")


def changed_report(lab, *, competing):
    scope = configure(lab, "client_operations")
    allow_actions(lab, scope)
    with lab.http(), Popen(["node", str(Path(__file__).with_name("actions.mjs"))],
                           stdin=PIPE, stdout=PIPE, text=True) as browser:
        try:
            saved = lab.post("work", save(scope))["result"]
            pending = defer(saved)
            assert lab.post("action", pending) == {"status": "ok", "result": receipt(pending)}
            expect(browser, "open", {"origin": lab.url, "token": lab.token, "scope": scope,
                                     "artifact_id": saved["artifact_id"], "pending": pending,
                                     "competing": competing})
            expect(browser, "report-ready")
            if competing:
                other = {**pending, "request_id": uid(796), "disposition": "rejected",
                         "note": "別の画面で見送った。", "review_at": None}
                assert lab.post("action", other) == {"status": "ok", "result": receipt(other)}
            else:
                _load(lab, scope, 2, {**fixture("report/corrected"), "event_definition": "別のイベント"})
            expect(browser, "changed")
            expect(browser, "confirmed")
            assert browser.wait(timeout=20) == 0
            check_counts(lab, 2 if competing else 1, 0)
            assert lab.sql("SELECT DISTINCT action_id FROM strait_lab.action_receipts") == pending["action_id"]
            if competing:
                assert [a["note"] for a in read_work(lab, scope)["actions"]] == [pending["note"], other["note"]]
        finally:
            if browser.poll() is None:
                browser.kill()
    if competing:
        print("PASS: 別の画面で確定後は手元の判断・メモ・日時を閲覧だけに限定し、追記しない")
    else:
        print("PASS: 画面表示後の定義変更で施策の追記を拒否、再取得失敗時は古い報告と履歴を非表示")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    for purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as lab:
            exercise(lab, purpose)
    for competing in (False, True):
        with laboratory(sys.argv[1]) as lab:
            changed_report(lab, competing=competing)
