"""自社集客と顧客運用を、隔離した Web と専用 MCP から試す。"""
from datetime import datetime, timezone
from pathlib import Path
from subprocess import Popen, PIPE
import sys

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / name) for name in ("local", "mcp")]
from actions import PERFORMED, REVIEW, allow_actions, check_event
from folio import configure, correct
from lab import laboratory
from outcome_store import allow as allow_outcomes
from outcomes import check_event_fields, correction, observation, read_both
from client import McpClient
from browser_steps import expect


def read_work(lab, scope):
    response = lab.post("work", {"operation": "read_work", "scope": scope})
    assert response["status"] == "ok"
    return response["result"]


def open_browser(browser, lab, scope, **details):
    expect(browser, "open", {"origin": lab.url, "token": lab.token,
                             "purpose": scope["purpose"], **details})


def assert_revisions(lab, scope, expected):
    count = lab.sql("SELECT count(*) FROM strait.artifact_revisions "
                    "WHERE business_id=:'business' AND purpose=:'purpose' AND work_id=:'work';",
                    "-v", "business=" + scope["business_id"], "-v", "purpose=" + scope["purpose"],
                    "-v", "work=" + scope["work_id"])
    assert int(count) == expected


def check_saved(work, original, latest):
    assert original in work["drafts"]
    revised, = [draft for draft in work["drafts"] if draft["revision"] == 2]
    assert revised["artifact_id"] == original["artifact_id"]
    assert revised["draft"]["body"] != original["draft"]["body"]
    if work["scope"]["purpose"] == "acquisition":
        assert len(work["drafts"]) == 4
        assert revised["cited_sources"] == [latest["evidence"], *original["cited_sources"]]
        assert revised["cited_content"] == [latest["content"], *original["cited_content"]]
        article = {"artifact_id": original["artifact_id"], "revision": 1}
        derived = [draft for draft in work["drafts"] if draft["draft"]["kind"] in ("social", "site")]
        assert sorted(draft["draft"]["kind"] for draft in derived) == ["site", "social"]
        assert len({draft["artifact_id"] for draft in work["drafts"]}) == 3
        for draft in derived:
            assert draft["revision"] == 1 and draft["draft"]["article"] == article
            assert draft["cited_sources"] == original["cited_sources"]
            assert draft["cited_content"] == original["cited_content"]
    else:
        assert len(work["drafts"]) == 2
        assert revised["cited_sources"][-1] == latest["evidence"]
        assert revised["cited_content"][-1] == latest["content"]
        assert original["cited_content"][-1]["receptions"]["value"] == "4"
        assert revised["cited_content"][-1]["receptions"]["value"] == "5"
        assert revised["comparison"]["assessment"] == "both_decreased_cause_unknown"


def assert_publication_counts(lab, implementations, outcomes):
    counts = lab.sql("""
        SELECT (SELECT count(*) FROM strait.implementations),
               (SELECT count(*) FROM strait_lab.action_receipts),
               (SELECT count(*) FROM strait.outcomes),
               (SELECT count(*) FROM strait_lab.outcome_receipts),
               (SELECT count(*) FROM strait.work_runs WHERE is_measurement),
               (SELECT count(*) FROM strait_jobs.outbox),
               (SELECT count(*) FROM strait_lab.contact_events);
    """)
    assert tuple(map(int, counts.split("|"))) == (implementations, implementations, outcomes, outcomes, outcomes, 0, 0)


def enter_publication(browser, step, saved, note):
    target = {key: saved[key] for key in ("artifact_id", "revision")}
    action = {
        **target, "disposition": "accepted", "note": note,
        "performed_at": PERFORMED, "review_at": REVIEW,
    }
    expect(browser, step, {
        **target, "note": note,
        **{key: datetime.fromisoformat(action[key]).astimezone(timezone.utc).isoformat(timespec="minutes")[:16]
           for key in ("performed_at", "review_at")},
    })
    return action


def record_social_publication(lab, browser, client, work):
    scope = work["scope"]
    read = {"operation": "read_work", "scope": scope}
    social, = (draft for draft in work["drafts"] if draft["draft"]["kind"] == "social")
    revised, = (draft for draft in work["drafts"]
                if draft["draft"]["kind"] == "article" and draft["revision"] == 2)
    allow_actions(lab, scope)
    allow_outcomes(lab, scope["purpose"])
    action = enter_publication(browser, "record-social-action", social,
                               "架空のSNS原稿を手動で公開したという記録。")
    expect(browser, "social-action-recorded")
    implemented = read_both(lab, client, read)
    event, = implemented["actions"]
    check_event(event, {**action, "action_id": event["action_id"]})
    assert implemented["drafts"] == work["drafts"] and implemented["outcomes"] == []
    assert_publication_counts(lab, 1, 0)

    other_action = enter_publication(browser, "record-revised-article", revised,
                                     "改訂版の記事を手動で差し替えたという架空の記録。")
    expect(browser, "revised-article-recorded")
    with_other = read_both(lab, client, read)
    original, other = with_other["actions"]
    assert original == event
    check_event(other, {**other_action, "action_id": other["action_id"]})
    assert other["action_id"] != event["action_id"]
    assert other["implementation_id"] != event["implementation_id"]
    assert with_other == {**implemented, "actions": [event, other]}
    assert_publication_counts(lab, 2, 0)

    first = observation(scope, event["implementation_id"])
    first["period"]["end_at"] = REVIEW
    second = correction(first)
    expect(browser, "observe-publication", {
        "action_id": event["action_id"], "implementation_id": event["implementation_id"],
        "other_action_id": other["action_id"], "period": first["period"],
        "pending_note": first["note"], "measured_note": second["note"],
    })
    expect(browser, "observation-recorded")
    before = read_both(lab, client, read)
    pending, = before["outcomes"]
    outcome_id = pending["outcome_id"]
    check_event_fields(pending, {**first, "outcome_id": outcome_id}, 1)
    assert before == {**with_other, "outcomes": [pending]}
    assert_publication_counts(lab, 2, 1)

    expect(browser, "correct-observation", pending)
    expect(browser, "observation-corrected")
    recorded = read_both(lab, client, read)
    unchanged, measured = recorded["outcomes"]
    assert unchanged == pending
    check_event_fields(measured, {**second, "outcome_id": outcome_id}, 2)
    for key in ("source_id", "measurement_run_id"):
        assert measured[key] != pending[key]
    assert recorded == {**before, "outcomes": [pending, measured]}
    assert_publication_counts(lab, 2, 2)
    expect(browser, "check-correction", measured)
    expect(browser, "outcomes-recorded")


def exercise(lab, purpose):
    scope = configure(lab, purpose)
    with Popen(["node", str(Path(__file__).with_name("publications.mjs"))],
               stdin=PIPE, stdout=PIPE, text=True) as browser:
        try:
            with lab.http():
                if purpose == "acquisition":
                    initial = read_work(lab, scope)
                    memo, = initial["sources"]
                    assert isinstance(memo["content"], str)
                    assert initial["drafts"] == initial["actions"] == initial["outcomes"] == []
                    assert_publication_counts(lab, 0, 0)
                open_browser(browser, lab, scope)
                expect(browser, "response-lost")
                assert_revisions(lab, scope, 1)
                expect(browser, "retry")
                expect(browser, "saved")
                first = read_work(lab, scope)
                original, = first["drafts"]
                assert original["revision"] == 1
                assert_revisions(lab, scope, 1)
                previous = first["sources"][-1]
                assert original["cited_sources"][-1] == previous["evidence"]
                assert original["cited_content"][-1] == previous["content"]

            correct(lab, scope)
            with McpClient([str(lab.path / "strait-mcp")], env=lab.mcp_env) as client, lab.http():
                client.initialize()
                current = client.read_work(scope)
                assert current["status"] == "ok"
                assert current["result"] == read_work(lab, scope)
                assert current["result"]["drafts"] == [original]
                latest = current["result"]["sources"][-1]
                old_source, new_source = (source["evidence"]["source"] for source in (previous, latest))
                assert new_source == {**old_source, "revision": old_source["revision"] + 1}
                assert latest["content"] != previous["content"]
                notes = ({"old_note": previous["content"], "new_note": latest["content"]}
                         if purpose == "acquisition" else {})
                open_browser(browser, lab, scope, original=original["artifact_id"],
                             old_source=old_source, new_source=new_source, **notes)

                expect(browser, "revised")
                current = client.read_work(scope)
                assert current["status"] == "ok"
                assert current["result"] == read_work(lab, scope)
                check_saved(current["result"], original, latest)
                count = len(current["result"]["drafts"])
                assert_revisions(lab, scope, count)
                if purpose == "acquisition":
                    record_social_publication(lab, browser, client, current["result"])

                lab.sql("DELETE FROM strait.work_grants WHERE business_id=:'business' "
                        "AND purpose=:'purpose' AND work_id=:'work' AND entry IN ('web','mcp');",
                        "-v", "business=" + scope["business_id"], "-v", "purpose=" + purpose,
                        "-v", "work=" + scope["work_id"])
                assert client.read_work(scope) == {"status": "error", "code": "denied"}
                expect(browser, "revoked")
                assert browser.wait(timeout=20) == 0
                assert_revisions(lab, scope, count)
                if purpose == "acquisition":
                    assert_publication_counts(lab, 2, 2)
                    print("PASS: SNS原稿と記事改訂版の手動実施記録・SNSの未取得と確定0件・Web/MCPの版別再取得")
                else:
                    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
        finally:
            if browser.poll() is None:
                browser.kill()

    print(f"PASS: {purpose} の Web 保存・応答喪失と再送・訂正と版・MCP 再取得・許諾撤回・外部操作なし")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    for purpose in ("acquisition", "client_operations"):
        with laboratory(sys.argv[1]) as lab:
            exercise(lab, purpose)
