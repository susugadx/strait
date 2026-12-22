"""ファイル取込の実績を隔離 DB・実 HTTP・375 px の Chromium で照合する。"""
from pathlib import Path
from subprocess import PIPE, Popen
import sys

from browser_steps import expect

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from file_read import setup_reports
from file_reports import GRANT, revoke
from folio import save
from lab import laboratory


def exercise(lab):
    scope, search_read_id = setup_reports(lab)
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
                    "draft": draft, "draft_body": request["draft"]["body"],
                })
                expect(browser, "before-extra-revoke")
                lab.sql(revoke(search_read_id))
                work = lab.post("work", {"operation": "read_work", "scope": scope})
                assert work["status"] == "ok"
                drafts = work["result"]["drafts"]
                revised, = [item for item in drafts if item["artifact_id"] == draft["artifact_id"]
                            and item["revision"] == draft["revision"] + 1]
                references = request["draft"]["source_versions"]
                assert revised["draft"]["source_versions"] == references
                assert [item["source"] for item in revised["cited_sources"]] == references
                expect(browser, "extra-revoked")
                expect(browser, "before-work-revoke")
                lab.sql(f"DELETE FROM strait.work_grants WHERE grant_id=({GRANT})")
                expect(browser, "work-revoked")
                assert browser.wait(timeout=20) == 0
            finally:
                if browser.poll() is None:
                    browser.kill()
    print("PASS: 375 px の Chromium と実 HTTP で最新版・指定版、総計と明細、実測ゼロ・欠測・行なし、"
          "媒体切替後の遅延応答、再読・原稿改訂後の選択、追加許可・仕事閲覧の撤回を確認")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1], track_commits=True) as lab:
        exercise(lab)
