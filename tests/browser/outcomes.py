"""実施した施策の手動観測をブラウザーと専用 MCP で確認する。"""
from pathlib import Path
from subprocess import PIPE, Popen
import sys

# 同名の HTTP 試験をこのブラウザー試験より先に解決する。
sys.path[:0] = [str(Path(__file__).resolve().parents[1] / name) for name in ("local", "mcp")]
from actions import allow_actions, check_event, defer, receipt as action_receipt
from browser_steps import expect
from client import McpClient
from folio import configure, correct
from lab import fixture, laboratory, uid
from outcome_store import allow
from outcomes import check_event_fields, correction, observation, read_both, save_implementation
from sales import DENIED, result


REPORT = {
    "fields": {
        "body": "フォーム送信イベントは20件から10件へ減少した。",
        "uncertainties": "実受付は未取得のため、実際の増減は未確認。",
        "next_steps": "受付台帳を確認してから、フォームの案内を見直す。",
    },
    "deferred_note": "受付台帳の確認まで対応を保留した。",
    "deferred_review_at": "2026-12-17T10:00:00Z",
    "implemented_note": "台帳を確認し、架空の案内文を手動で変更した。",
    "performed_at": "2026-12-18T10:00:00Z",
    "review_at": "2026-12-19T16:00:00Z",
}
REVISED_REPORT_FIELDS = {
    "body": "フォーム送信イベントは10件、受付台帳の実受付は0件と確認した。",
    "uncertainties": "件数が減った原因は未確定。",
    "next_steps": "計測経路と受付台帳の集計条件を点検する。",
}


def prepare_client_report(lab, client, read, browser):
    expect(browser, "report-saved")
    work = read_both(lab, client, read)
    draft, = work["drafts"]
    assert draft["revision"] == 1
    expected = {**fixture("report/draft"), **REPORT["fields"]}
    assert draft["draft"] == expected
    assert [item["source"] for item in draft["cited_sources"]] == [expected["before"], expected["after"]]
    assert draft["cited_content"] == [fixture("report/before"), fixture("report/unavailable")]
    assert work["comparison"] == {"events": "decreased", "receptions": "unknown", "assessment": "pending"}
    assert work["actions"] == work["outcomes"] == []
    version = {"artifact_id": draft["artifact_id"], "revision": draft["revision"]}
    expect(browser, "record-hold", version)

    expect(browser, "report-deferred")
    held = read_both(lab, client, read)
    pending, = held["actions"]
    request = {**version, "action_id": pending["action_id"], "disposition": "deferred",
               "note": REPORT["deferred_note"], "performed_at": None, "review_at": REPORT["deferred_review_at"]}
    check_event(pending, request)
    assert held == {**work, "actions": [pending]}
    expect(browser, "record-implementation", pending["action_id"])

    expect(browser, "report-implemented")
    performed = read_both(lab, client, read)
    previous, original = performed["actions"]
    assert previous == pending
    check_event(original, {**request, "disposition": "accepted", "note": REPORT["implemented_note"],
                           "performed_at": REPORT["performed_at"], "review_at": REPORT["review_at"]})
    assert performed == {**work, "actions": [pending, original]}

    # 台帳を訂正し、Web で同じ報告を改訂して観測先の取り違えを検出する。
    correct(lab, read["scope"], "zero")
    latest = read_both(lab, client, read)
    assert latest["sources"][-1]["content"] == fixture("report/zero")
    assert latest["comparison"] == {
        "events": "decreased", "receptions": "decreased", "assessment": "both_decreased_cause_unknown",
    }
    assert latest["drafts"] == [draft]
    assert latest["actions"] == performed["actions"] and latest["outcomes"] == []
    revised = {**expected, **REVISED_REPORT_FIELDS, "after": {**expected["after"], "revision": 2}}
    assert latest["sources"][-1]["evidence"]["source"] == revised["after"]
    expect(browser, "revise-report", REVISED_REPORT_FIELDS)
    expect(browser, "report-revised")

    stored = read_both(lab, client, read)
    _, new = stored["drafts"]
    assert new["artifact_id"] == version["artifact_id"] and new["revision"] == 2
    assert new["draft"] == revised and new["comparison"] == latest["comparison"]
    assert new["cited_sources"] == [item["evidence"] for item in latest["sources"]]
    assert new["cited_content"] == [fixture("report/before"), fixture("report/zero")]
    assert stored == {**latest, "drafts": [draft, new]}
    return original


def prepare_other_implementation(lab, scope, read, original):
    # 改訂版にも別の実施を用意し、観測先の取り違えを検出する。
    revised = {
        **defer({"scope": scope, "artifact_id": original["artifact_id"], "revision": 2}),
        "request_id": uid(723), "action_id": uid(731), "disposition": "accepted",
        "note": "改訂版に記した架空の施策を実施した。",
        "performed_at": original["performed_at"], "review_at": original["review_at"],
    }
    assert result(lab.post("action", revised)) == action_receipt(revised)
    work = result(lab.post("work", read))
    other = work["actions"][-1]
    assert other["action_id"] == revised["action_id"] and other["revision"] == 2
    assert other["implementation_id"] and other["implementation_id"] != original["implementation_id"]
    return other, work


def check_counts(lab, revisions):
    counts = lab.sql("""
        SELECT (SELECT count(*) FROM strait.outcomes),
               (SELECT count(*) FROM strait_lab.outcome_receipts),
               (SELECT count(*) FROM strait.work_runs WHERE is_measurement),
               (SELECT count(*) FROM strait_jobs.outbox);
    """)
    assert tuple(map(int, counts.split("|"))) == (revisions, revisions, revisions, 0)


def exercise(lab, purpose):
    client_report = purpose == "client_operations"
    scope = configure(lab, purpose, "unavailable" if client_report else "after")
    read = {"operation": "read_work", "scope": scope}
    if client_report:
        allow_actions(lab, scope)
    with lab.http(), McpClient([str(lab.path / "strait-mcp")], env=lab.mcp_env) as client:
        client.initialize()
        assert "record_outcome" not in {tool["name"] for tool in client.list_tools()}
        with Popen(["node", str(Path(__file__).with_name("outcomes.mjs"))],
                   stdin=PIPE, stdout=PIPE, text=True) as browser:
            try:
                if not client_report:
                    implementation, work = save_implementation(lab, scope)
                    _, original = work["actions"]
                    assert original["revision"] == 1 and original["implementation_id"] == implementation
                expect(browser, "open", {"origin": lab.url, "token": lab.token,
                                         "report": REPORT if client_report else None})
                if client_report:
                    original = prepare_client_report(lab, client, read, browser)
                other, initial = prepare_other_implementation(lab, scope, read, original)
                assert read_both(lab, client, read) == initial
                allow(lab, purpose)
                allowed = {**initial, "can_record_outcome": True}
                assert read_both(lab, client, read) == allowed
                check_counts(lab, 0)
                first = observation(scope, original["implementation_id"])
                if client_report:
                    first["period"] = {"start_at": "2026-12-19T10:00:15.000001-05:00",
                                       "end_at": "2026-12-19T10:00:59.999999-05:00", "time_zone": "-05:00"}
                second = correction(first)
                expect(browser, "measure", {
                    "original": original, "other": other,
                    "first": {key: val for key, val in first.items() if key not in ("request_id", "outcome_id")},
                    "corrected_note": second["note"],
                })
                expect(browser, "response-lost")
                saved, = read_both(lab, client, read)["outcomes"]
                check_event_fields(saved, {**first, "outcome_id": saved["outcome_id"]}, 1)
                check_counts(lab, 1)
                expect(browser, "retry")

                expect(browser, "retried")
                assert read_both(lab, client, read) == {**allowed, "outcomes": [saved]}
                check_counts(lab, 1)
                # 別の観測として同じ内容を登録してから、元の観測だけを訂正する。
                parallel = {**first, "request_id": uid(743), "outcome_id": uid(753)}
                assert result(lab.post("outcome", parallel))["revision"] == 1
                expect(browser, "correct", parallel["outcome_id"])

                expect(browser, "future-rejected")
                check_counts(lab, 3)
                expect(browser, "corrected")
                after = read_both(lab, client, read)
                unchanged, independent, corrected = after["outcomes"]
                check_event_fields(independent, parallel, 1)
                assert unchanged == saved
                check_event_fields(corrected, {**second, "outcome_id": saved["outcome_id"]}, 2)
                assert corrected["source_id"] != saved["source_id"]
                assert corrected["measurement_run_id"] != saved["measurement_run_id"]
                assert after == {**allowed, "outcomes": [saved, independent, corrected]}
                check_counts(lab, 3)

                lab.sql("DELETE FROM strait_lab.outcome_grants;")
                expect(browser, "revoke-append")
                expect(browser, "append-revoked")
                assert read_both(lab, client, read) == {**after, "can_record_outcome": False}
                check_counts(lab, 3)

                lab.sql("DELETE FROM strait.work_grants WHERE business_id=:'business' "
                        "AND purpose=:'purpose' AND work_id=:'work' AND entry IN ('web','mcp');",
                        "-v", "business=" + scope["business_id"], "-v", "purpose=" + purpose,
                        "-v", "work=" + scope["work_id"])
                assert lab.post("work", read) == client.read_work(scope) == DENIED
                expect(browser, "revoke-read")
                expect(browser, "read-revoked")
                assert browser.wait(timeout=20) == 0
                check_counts(lab, 3)
            finally:
                if browser.poll() is None:
                    browser.kill()

    print(f"PASS: {purpose} の手動観測を Web で記録・再送・訂正し、MCP と版・撤回を照合")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    for purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as lab:
            exercise(lab, purpose)
