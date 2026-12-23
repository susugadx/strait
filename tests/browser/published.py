"""実 HTTP の明細取込と、顧客報告の保留・再表示を Chromium で確認する。"""

from pathlib import Path
from subprocess import PIPE, Popen
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from browser_steps import expect
from intake import COST, RECEPTIONS, receipt, request, row
from lab import fixture, laboratory
from published import check_publication, enable_publication, prepare, read_report, McpClient
from sales import result
from unit_cost import NOT_ACQUIRED, calculated, measured


def exercise(lab):
    read = prepare(lab)
    scope = read["scope"]
    enable_publication(lab)
    report = fixture("report/draft")
    fields = {name: report[name] for name in ("body", "uncertainties", "next_steps")}
    fields["body"] = "確定した後期の費用と実受付件数を報告します。"

    confirmed = row(RECEPTIONS, 1, "件", "8")
    initial = request(scope, 0x921, "both", row(COST, 1, "円", "12000"), confirmed)
    conflict = request(scope, 0x922, "receptions", row(RECEPTIONS, 1, "件", "99"))
    recover = request(scope, 0x923, "receptions", confirmed)
    correction = request(scope, 0x924, "receptions", row(RECEPTIONS, 2, "件", "5"))
    cost = measured(12000)
    script = Path(__file__).with_suffix(".mjs")

    with (lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client,
          Popen(["node", str(script)], stdin=PIPE, stdout=PIPE, encoding="utf-8") as browser):
        try:
            client.initialize()
            assert lab.post("intake", initial) == receipt(initial, 1, ["first", "first"])
            work = read_report(lab, client, read)
            final = check_publication(work, 2, 1, 1, cost, measured(8), calculated(1500))
            after = work["sources"][1]["evidence"]["source"]
            expect(browser, "open", {"origin": lab.url, "token": lab.token, "scope": scope,
                                     "before": report["before"], "fields": fields})
            expect(browser, "saved")
            saved, = read_report(lab, client, read)["drafts"]
            version = {key: saved[key] for key in ("artifact_id", "revision")}
            assert version["revision"] == 1
            assert saved["draft"] == {**report, **fields, "after": after}
            assert saved["unit_cost"] == final

            assert lab.post("intake", conflict) == receipt(conflict, 2, ["conflict"], [RECEPTIONS])
            expect(browser, "waiting", {"version": version, "original": {**final, "after": after}})
            expect(browser, "waiting-checked")
            assert lab.post("intake", recover) == receipt(recover, 3, ["replay"])
            expect(browser, "restored")

            expect(browser, "restored-checked")
            assert lab.post("intake", correction) == receipt(correction, 4, ["updated"])
            work = read_report(lab, client, read)
            latest = check_publication(work, 3, 1, 2, cost, measured(5), calculated(2400))
            expect(browser, "corrected", {**latest, "after": work["sources"][1]["evidence"]["source"]})
            expect(browser, "edited-latest")
            again = request(scope, 0x925, "receptions", row(RECEPTIONS, 2, "件", "99"))
            assert lab.post("intake", again) == receipt(again, 5, ["conflict"], [RECEPTIONS])
            expect(browser, "again")
            expect(browser, "original-checked")
            resume = request(scope, 0x926, "receptions", row(RECEPTIONS, 2, "件", "5"))
            assert lab.post("intake", resume) == receipt(resume, 6, ["replay"])
            expect(browser, "again-restored")
            for revision, value, state in (
                (3, measured(0), "zero_receptions"), (4, NOT_ACQUIRED, "not_acquired"),
            ):
                expect(browser, "before-" + state)
                detail = {**row(RECEPTIONS, revision, "件", "0"), "observation": value}
                update = request(scope, 0x924 + revision, "receptions", detail)
                assert lab.post("intake", update) == receipt(update, revision + 4, ["updated"])
                work = read_report(lab, client, read)
                check_publication(work, revision + 1, 1, revision, cost, value, {"state": state})
                assert work["sources"][1]["content"]["events"] == {"state": "measured", "value": "10"}
                expect(browser, state)
            expect(browser, "before-revoke")
            assert read_report(lab, client, read)["drafts"] == [saved]
            lab.sql("DELETE FROM strait.work_grants WHERE purpose='client_operations' "
                    "AND entry='web' AND operation='read_work'")
            expect(browser, "revoke-read")
            assert browser.wait(timeout=45) == 0
            assert result(client.read_work(scope))["drafts"] == [saved]
        finally:
            if browser.poll() is None:
                browser.kill()

    print("PASS: 375 px の Chromium で取込、報告保存、保留と再訪、正規行による復帰、訂正を確認")
    print("PASS: 件数の照合で実受付8件と訂正後の5件、実測0件と未取得、イベント10件を区別し追加保存なし")
    print("PASS: 保存版と訂正後の単価 CSV 3件の全40列を照合し、保留中も新規入力と改訂中の引用を保持")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as instance:
        exercise(instance)
