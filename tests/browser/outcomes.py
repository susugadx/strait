"""実施した施策の手動観測をブラウザーと専用 MCP で確認する。"""
from pathlib import Path
from subprocess import PIPE, Popen
import sys

# 同名の HTTP 試験をこのブラウザー試験より先に解決する。
sys.path[:0] = [str(Path(__file__).resolve().parents[1] / name) for name in ("local", "mcp")]
from actions import defer, receipt as action_receipt
from browser_steps import expect
from client import McpClient
from folio import configure
from lab import laboratory, uid
from outcome_store import allow
from outcomes import check_event_fields, correction, observation, read_both, save_implementation
from sales import DENIED, result


def prepare_implementations(lab, scope, read):
    implementation, initial = save_implementation(lab, scope)
    _, original = initial["actions"]
    assert original["revision"] == 1 and original["implementation_id"] == implementation
    # 改訂版にも別の実施を用意し、観測先の取り違えを検出する。
    revised = {
        **defer({"scope": scope, "artifact_id": original["artifact_id"], "revision": 2}),
        "request_id": uid(723), "action_id": uid(731), "disposition": "accepted",
        "note": "改訂版に記した架空の施策を実施した。", "performed_at": original["performed_at"],
    }
    assert result(lab.post("action", revised)) == action_receipt(revised)
    work = result(lab.post("work", read))
    other = work["actions"][-1]
    assert other["action_id"] == revised["action_id"] and other["revision"] == 2
    assert other["implementation_id"] and other["implementation_id"] != implementation
    return original, other, work


def check_counts(lab, revisions):
    counts = lab.sql("""
        SELECT (SELECT count(*) FROM strait.outcomes),
               (SELECT count(*) FROM strait_lab.outcome_receipts),
               (SELECT count(*) FROM strait.work_runs WHERE is_measurement),
               (SELECT count(*) FROM strait_jobs.outbox);
    """)
    assert tuple(map(int, counts.split("|"))) == (revisions, revisions, revisions, 0)


def exercise(lab, purpose):
    scope = configure(lab, purpose)
    read = {"operation": "read_work", "scope": scope}
    with lab.http(), McpClient([str(lab.path / "strait-mcp")], env=lab.mcp_env) as client:
        client.initialize()
        assert "record_outcome" not in {tool["name"] for tool in client.list_tools()}
        original, other, initial = prepare_implementations(lab, scope, read)
        assert read_both(lab, client, read) == initial
        allow(lab, purpose)
        allowed = {**initial, "can_record_outcome": True}
        assert read_both(lab, client, read) == allowed
        check_counts(lab, 0)
        first = observation(scope, original["implementation_id"])
        if purpose == "client_operations":
            first["period"] = {"start_at": "2025-02-01T10:00:15.000001-05:00",
                               "end_at": "2025-02-01T10:00:59.999999-05:00", "time_zone": "-05:00"}
        second = correction(first)
        browser_input = {
            "origin": lab.url, "token": lab.token, "original": original, "other": other,
            "first": {key: val for key, val in first.items() if key not in ("request_id", "outcome_id")},
            "corrected_note": second["note"],
        }
        with Popen(["node", str(Path(__file__).with_name("outcomes.mjs"))],
                   stdin=PIPE, stdout=PIPE, text=True) as browser:
            try:
                expect(browser, "open", browser_input)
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
