"""ファイル取込の実績を隔離 DB・実 HTTP・375 px の Chromium で照合する。"""
from pathlib import Path
from subprocess import PIPE, Popen
import sys
from unittest.mock import patch

from browser_steps import expect

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
import file_reports as db
from actions import allow_actions, check_event
from action_store import PERFORMED, REVIEW
from file_read import LONG_QUERY, encode, setup_reports
from file_reports import GRANT, revoke
from folio import save
from lab import laboratory, uid
from outcome_store import allow as allow_outcomes
from outcomes import check_event_fields, read_both
from client import McpClient

SEARCH_IMPRESSIONS = uid(907)
SEARCH_FIRST_AT, SEARCH_CORRECTED_AT = "2020-01-06T00:00:00Z", "2020-01-07T00:00:00Z"
IMPRESSIONS_FIRST = """Date,Clicks,Impressions
2020-01-01,2,9223372036854775807
2020-01-02,0,0
2020-01-03,1,2
"""
IMPRESSIONS_CORRECTED = """Date,Clicks,Impressions
2020-01-01,4,9223372036854775806
2020-01-02,0,1
2020-01-03,1,2
"""
SEARCH_TERMS_FIRST = f"""day,kind,detail,search_clicks
2020-01-01,total,,9223372036854775807
2020-01-01,detail,{LONG_QUERY},9223372036854775807
2020-01-02,total,,1
2020-01-02,detail,{LONG_QUERY[:-1]},0
2020-01-03,total,,0
"""
SEARCH_TERMS_CORRECTED = f"""day,kind,detail,search_clicks
2020-01-01,total,,0
2020-01-01,detail,{LONG_QUERY},0
2020-01-02,total,,1
2020-01-02,detail,{LONG_QUERY[:-1]},1
2020-01-03,total,,0
2020-01-03,detail,{LONG_QUERY},0
"""


GA4_FIRST = (
    "day,kind,detail,page_views\n2020-01-01,total,,12\n2020-01-02,total,,0\n"
    "2020-01-03,total,,9223372036854775807\n"
    + "".join(f"2020-01-01,detail,/page-{i},0\n" for i in range(21))
)
GA4_CORRECTED = """day,kind,detail,page_views
2020-01-01,total,,12
2020-01-01,detail,/page-2,1
2020-01-02,total,,0
2020-01-02,detail,/page-20,0
2020-01-03,total,,9223372036854775807
2020-01-03,detail,/page-2,
"""


def page_details(lab):
    source, end, acquired = uid(906), "2020-01-16", "2020-01-17T00:00:00Z"
    lab.sql(f"""
        INSERT INTO strait_lab.file_report_sources VALUES
            ('{source}','{db.WEB}','{db.BUSINESS}','acquisition','{db.WORK}','ga4',
             'example','{db.START}','{end}',clock_timestamp()+interval '7 days');
    """)
    rows = ["day,kind,detail,page_views"]
    for i in range(1, 17):
        day = f"2020-01-{i:02}"
        rows.append(f"{day},total,,12")
        rows.append(f"{day},detail,/news,{1 if i <= 8 else 0}")
        rows.append(f"{day},detail,/shops,{0 if i <= 8 else 1}")
        if i != 16:
            rows.append(f"{day},detail,/help,0")
    rows.extend(f"2020-01-01,detail,/guide/{i},0" for i in range(9))
    prior = ('day,kind,detail,page_views\n2020-01-02,detail,"/info,""JP""",2\n'
             '2020-01-03,total,,\n2020-01-04,total,,0\n')
    writer = db.allow(lab, "import", source)
    for version, csv, stamp, state in [
        (1, prior, acquired, "provisional"),
        (2, "\n".join(rows), "2020-01-18T00:00:00Z", "final"),
    ]:
        payload = encode(csv, source, "ga4", version, stamp, state, end=end)
        assert db.app(lab, db.store(writer, version, payload, source=source, medium="ga4",
                                    acquired=stamp, end=end)) == "t"
    lab.sql(revoke(writer))
    return f"{source}:{db.allow(lab, 'read', source)}"


def compare_periods(lab, scope):
    source, end, acquired = uid(905), "2020-01-05", "2020-01-06T00:00:00Z"
    lab.sql(f"""
        INSERT INTO strait_lab.file_report_sources VALUES
            ('{source}','{db.WEB}','{db.BUSINESS}','acquisition','{db.WORK}','search_console',
             'example','{db.START}','{end}',clock_timestamp()+interval '7 days');
    """)
    csv = ("Date,Clicks,Impressions\n2020-01-01,1,2\n2020-01-02,9,98\n"
           "2020-01-03,2001,4002\n2020-01-04,0,0\n2020-01-05,8,40\n")
    writer = db.allow(lab, "import", source)
    payload = encode(csv, source, "search_console", 1, acquired, "final", end=end)
    assert db.app(lab, db.store(writer, 1, payload, source=source, acquired=acquired, end=end)) == "t"
    lab.sql(revoke(writer))
    reader = db.allow(lab, "read", source)
    sources = {"STRAIT_FILE_SEARCH": f"{source}:{reader}", "STRAIT_FILE_VIEWS": page_details(lab)}
    with patch.dict(lab.scope, sources), lab.http():
        with Popen(["node", str(Path(__file__).with_name("file_comparison.mjs"))],
                   stdin=PIPE, stdout=PIPE, text=True, encoding="utf-8") as browser:
            try:
                expect(browser, "open", {"origin": lab.url, "token": lab.token, "scope": scope})
                expect(browser, "before-correction")
                writer = db.allow(lab, "import", source)
                later = "2020-01-07T00:00:00Z"
                payload = encode(csv.replace(",8,40", ",4,40"), source, "search_console", 2, later, "final", end=end)
                assert db.app(lab, db.store(writer, 2, payload, source=source, acquired=later, end=end)) == "t"
                lab.sql(revoke(writer))
                expect(browser, "corrected")
                expect(browser, "checked")
                lab.sql(revoke(reader))
                expect(browser, "revoked")
                assert browser.wait(timeout=20) == 0
            finally:
                if browser.poll() is None:
                    browser.kill()
    print("PASS: 検索実績を2期間で比較し、分母の違う日を合算したクリック率、根拠日と撤回後の非表示を確認")


def store_search_versions(lab, source, versions):
    writer = db.allow(lab, "import", source)
    for revision, csv, acquired in versions:
        payload = encode(csv, source, "search_console", revision, acquired, "final")
        assert db.app(lab, db.store(writer, revision, payload, source=source, acquired=acquired)) == "t"
    lab.sql(revoke(writer))


def compare_search_impressions(lab, scope):
    source = SEARCH_IMPRESSIONS
    lab.sql(f"""
        INSERT INTO strait_lab.file_report_sources VALUES
            ('{source}','{db.WEB}','{db.BUSINESS}','acquisition','{db.WORK}','search_console',
             'example','{db.START}','{db.END}',clock_timestamp()+interval '7 days');
    """)
    store_search_versions(lab, source, [(1, IMPRESSIONS_FIRST, SEARCH_FIRST_AT)])
    reader = db.allow(lab, "read", source)
    with patch.dict(lab.scope, {"STRAIT_FILE_SEARCH": f"{source}:{reader}"}), lab.http():
        with Popen(["node", str(Path(__file__).with_name("file_report.mjs"))],
                   stdin=PIPE, stdout=PIPE, text=True, encoding="utf-8") as browser:
            try:
                expect(browser, "open", {
                    "origin": lab.url, "token": lab.token, "scope": scope, "search_impressions": source,
                })
                expect(browser, "before-search-impressions-correction")
                store_search_versions(lab, source, [
                    (2, IMPRESSIONS_CORRECTED, SEARCH_CORRECTED_AT),
                    (1, IMPRESSIONS_FIRST, SEARCH_CORRECTED_AT),
                ])
                assert lab.sql(
                    f"SELECT count(*) FROM strait_lab.file_report_versions WHERE source_id='{source}'"
                ) == "2"
                expect(browser, "search-impressions-corrected")
                assert browser.wait(timeout=20) == 0
            finally:
                if browser.poll() is None:
                    browser.kill()
    lab.sql(revoke(reader))
    print("PASS: Search Console の確定2版を隔離 DB に取り込み、クリック数と検索表示回数の訂正差を実 HTTP と画面で照合")


def correct_ga4(lab):
    writer = db.allow(lab, "import", db.GA)
    # 訂正後に第1版を再取得しても、最初に保存した版と日時を保つ。
    for revision, csv in [(2, GA4_CORRECTED), (1, GA4_FIRST)]:
        payload = encode(csv, db.GA, "ga4", revision, db.CORRECTED, "final")
        assert db.app(lab, db.store(writer, revision, payload, source=db.GA, medium="ga4",
                                    acquired=db.CORRECTED)) == "t"
    lab.sql(revoke(writer))
    assert lab.sql(f"SELECT count(*) FROM strait_lab.file_report_versions WHERE source_id='{db.GA}'") == "2"


def confirm_revision_and_result(lab, read, original, revised, plan):
    with McpClient([str(lab.path / "strait-mcp")], env=lab.mcp_env) as client:
        client.initialize()
        work = read_both(lab, client, read)
    assert work["drafts"] == [original, revised]
    action, = work["actions"]
    check_event(action, {
        "artifact_id": revised["artifact_id"], "revision": revised["revision"],
        "action_id": action["action_id"], "disposition": "accepted", "note": plan["performed"],
        "performed_at": PERFORMED, "review_at": REVIEW,
    })
    observed, = work["outcomes"]
    check_event_fields(observed, {
        "scope": read["scope"], "implementation_id": action["implementation_id"],
        "outcome_id": observed["outcome_id"], "metric": "visits",
        "period": {"start_at": PERFORMED, "end_at": REVIEW, "time_zone": "+09:00"},
        "observation_status": "observed", "finality": "final", "value": 0, "note": plan["observation"],
    }, 1)
    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"


def exercise(lab):
    with patch("file_read.VIEWS", GA4_FIRST):
        scope, search_read_id = setup_reports(lab)
    compare_periods(lab, scope)
    compare_search_impressions(lab, scope)
    allow_actions(lab, scope)
    allow_outcomes(lab, scope["purpose"])
    read = {"operation": "read_work", "scope": scope}
    plan = {
        "theme": "予約変更の手順と所要時間",
        "rationale": "相談メモで質問のあった変更方法を先に案内する。検索需要は未確認。",
        "metric": "掲載後7日間の訪問件数を別に確認する。",
        "performed": "架空の記事の改訂版を掲載した記録。",
        "observation": "架空の訪問台帳を手動で確認。閲覧数とは別の指標。",
    }
    with lab.http():
        request = save(scope)
        response = lab.post("work", request)
        assert response["status"] == "ok"
        draft = {key: response["result"][key] for key in ("artifact_id", "revision")}
        with Popen(["node", str(Path(__file__).with_name("file_report.mjs"))],
                   stdin=PIPE, stdout=PIPE, text=True, encoding="utf-8") as browser:
            try:
                expect(browser, "open", {
                    "origin": lab.url, "token": lab.token, "scope": scope,
                    "draft": draft, "draft_body": request["draft"]["body"], "plan": plan,
                })
                expect(browser, "before-search-terms-first")
                store_search_versions(lab, db.SEARCH, [(3, SEARCH_TERMS_FIRST, SEARCH_FIRST_AT)])
                expect(browser, "search-terms-first")
                expect(browser, "before-search-terms-correction")
                store_search_versions(lab, db.SEARCH, [
                    (4, SEARCH_TERMS_CORRECTED, SEARCH_CORRECTED_AT),
                    (3, SEARCH_TERMS_FIRST, SEARCH_CORRECTED_AT),
                ])
                assert lab.sql(
                    f"SELECT count(*) FROM strait_lab.file_report_versions WHERE source_id='{db.SEARCH}'"
                ) == "4"
                expect(browser, "search-terms-corrected")
                expect(browser, "before-extra-revoke")
                lab.sql(revoke(search_read_id))
                work = lab.post("work", read)
                assert work["status"] == "ok"
                assert work["result"]["actions"] == work["result"]["outcomes"] == []
                original, revised = work["result"]["drafts"]
                assert original["draft"] == request["draft"]
                assert original["artifact_id"] == revised["artifact_id"] == draft["artifact_id"]
                assert original["revision"] == 1 and revised["revision"] == 2
                assert revised["draft"] == {
                    **request["draft"], "body": request["draft"]["body"] + "（確認中）",
                    **{key: plan[key] for key in ("theme", "rationale", "metric")},
                }
                references = request["draft"]["source_versions"]
                assert revised["draft"]["source_versions"] == references
                assert [item["source"] for item in revised["cited_sources"]] == references
                expect(browser, "extra-revoked")
                expect(browser, "before-ga4-correction")
                correct_ga4(lab)
                expect(browser, "ga4-corrected")
                expect(browser, "before-work-revoke")
                confirm_revision_and_result(lab, read, original, revised, plan)
                lab.sql(f"DELETE FROM strait.work_grants WHERE grant_id=({GRANT})")
                expect(browser, "work-revoked")
                assert browser.wait(timeout=20) == 0
            finally:
                if browser.poll() is None:
                    browser.kill()
    print("PASS: 実績の参照と原稿の引用を分け、改訂版の実施と手動の訪問0件を Web・専用 MCP で照合")
    print("PASS: Search Console の確定第3・4版と旧版再送後の日時、同名の検索語と実測0件を実 HTTP と画面で照合")
    print("PASS: GA4の第2版を隔離 DB に取り込み、旧版の再送後も初回の日時と両版のページ別明細を実 HTTP で照合")
    print("PASS: 375 px の Chromium と実 HTTP で最新版・指定版、総計と明細、実測ゼロ・欠測・行なし、"
          "媒体切替後の遅延応答、再読・原稿改訂後の選択、追加許可・仕事閲覧の撤回を確認")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1], track_commits=True) as lab:
        exercise(lab)
