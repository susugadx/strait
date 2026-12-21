"""顧客報告の単価と出典を、隔離した実ブラウザーと専用 MCP から確認する。"""
from pathlib import Path
from subprocess import PIPE, Popen
import sys

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / name) for name in ("local", "mcp")]
from client import McpClient
from folio import configure, save
from lab import fixture, laboratory
from sales import DENIED, result
from unit_cost import NOT_ACQUIRED, add_run, calculated, check_unit_cost, measured, read_both
from browser_steps import expect


def exercise(lab):
    scope = configure(lab, "client_operations")
    read = {"operation": "read_work", "scope": scope}
    script = Path(__file__).with_name("unit-cost.mjs")
    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client, \
            Popen(["node", str(script)], stdin=PIPE, stdout=PIPE, text=True) as browser:
        try:
            client.initialize()
            result(lab.post("work", save(scope)))
            legacy_work = read_both(lab, client, read)
            legacy, = legacy_work["drafts"]
            assert "unit_cost" not in legacy_work and "unit_cost" not in legacy
            draft = fixture("report/draft")
            fields = {name: draft[name] for name in ("body", "uncertainties", "next_steps")}
            fields["body"] = "確定した後期の費用と実受付件数を報告します。"
            expect(browser, "open", {"origin": lab.url, "token": lab.token,
                                     "legacy": legacy["artifact_id"], "fields": fields})

            expect(browser, "legacy-checked")
            cost = measured(12000)
            six, eight, five = measured(6, "provisional"), measured(8), measured(5)
            add_run(lab, scope, 2, 1, 1, cost=cost, receptions=six)
            provisional = check_unit_cost(read_both(lab, client, read), 2, 1, 1,
                                          cost, six, calculated(2000, "provisional"))
            expect(browser, "provisional", provisional)

            expect(browser, "provisional-checked")
            add_run(lab, scope, 3, 1, 2, receptions=eight)
            current = read_both(lab, client, read)
            final = check_unit_cost(current, 3, 1, 2, cost, eight, calculated(1500))
            expect(browser, "final", final)
            expect(browser, "saved")
            legacy_again, saved = sorted(read_both(lab, client, read)["drafts"],
                                         key=lambda item: "unit_cost" in item)
            assert legacy_again == legacy
            assert saved["revision"] == 1 and saved["unit_cost"] == final
            assert all(saved["draft"][name] == text for name, text in fields.items())
            assert saved["cited_sources"] == [source["evidence"] for source in current["sources"]]

            add_run(lab, scope, 4, 1, 3, receptions=five)
            work = read_both(lab, client, read)
            corrected = check_unit_cost(work, 4, 1, 3, cost, five, calculated(2400))
            assert len(work["drafts"]) == 2 and saved in work["drafts"] and legacy in work["drafts"]
            expect(browser, "corrected", {"saved": saved["artifact_id"], "latest": corrected})

            expect(browser, "corrected-checked")
            new_cost = measured(13001)
            add_run(lab, scope, 5, 2, 3, cost=new_cost)
            remainder = check_unit_cost(read_both(lab, client, read), 5, 2, 3,
                                        new_cost, five, calculated(2600, remainder=1))
            expect(browser, "remainder", remainder)
            expect(browser, "remainder-checked")
            for revision, reception, state in (
                (6, measured(0), "zero_receptions"), (7, NOT_ACQUIRED, "not_acquired"),
            ):
                add_run(lab, scope, revision, 2, revision - 2, receptions=reception)
                unavailable = check_unit_cost(read_both(lab, client, read), revision, 2, revision - 2,
                                              new_cost, reception, {"state": state})
                expect(browser, state, unavailable)
                expect(browser, f"{state}-checked")

            lab.sql("DELETE FROM strait.work_grants WHERE purpose='client_operations' AND entry IN ('web','mcp')")
            assert client.read_work(scope) == lab.post("work", read) == DENIED
            expect(browser, "revoked")
            assert browser.wait(timeout=20) == 0
            assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "2"
            assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
        finally:
            if browser.poll() is None:
                browser.kill()

    print("PASS: 375 px の Web と専用 MCP で、旧形式・単価と出典の保存版・訂正・算出不可・許諾撤回を確認")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as instance:
        exercise(instance)
