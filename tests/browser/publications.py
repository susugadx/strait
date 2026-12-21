"""自社集客と顧客運用を、隔離した Web と専用 MCP から試す。"""
from pathlib import Path
from subprocess import Popen, PIPE
import sys

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / name) for name in ("local", "mcp")]
from lab import laboratory
from folio import configure, correct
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


def exercise(lab, purpose):
    scope = configure(lab, purpose)
    with Popen(["node", str(Path(__file__).with_name("publications.mjs"))],
               stdin=PIPE, stdout=PIPE, text=True) as browser:
        try:
            with lab.http():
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

                lab.sql("DELETE FROM strait.work_grants WHERE business_id=:'business' "
                        "AND purpose=:'purpose' AND work_id=:'work' AND entry IN ('web','mcp');",
                        "-v", "business=" + scope["business_id"], "-v", "purpose=" + purpose,
                        "-v", "work=" + scope["work_id"])
                assert client.read_work(scope) == {"status": "error", "code": "denied"}
                expect(browser, "revoked")
                assert browser.wait(timeout=20) == 0
                assert_revisions(lab, scope, count)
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
