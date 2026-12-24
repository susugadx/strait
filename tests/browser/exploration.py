"""隔離したブラウザーで事業案の比較を始め、後日結果を記録し、訂正前の資料をたどる。"""
from copy import deepcopy
from pathlib import Path
from subprocess import PIPE, Popen
from time import monotonic
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from exploration import add_source, check_revisions, prepare, records, save, saved, scope_args, web_grant
from exploration_recovery import backup, current_permissions, prepare_recovery, restore
from lab import empty_cluster, uid
from sales import DENIED, result
from browser_steps import expect


def read_at(lab, scope, revision):
    latest = result(lab.post("work", {"operation": "read_work", "scope": scope}))
    assert latest["scope"] == scope and latest["revision"] == revision
    check_revisions(lab, *range(1, revision + 1))
    assert lab.sql("SELECT count(*) FROM strait_lab.exploration_receipts") == str(revision)
    return latest["record"]


def add_observations(lab, scope, record, sample):
    # 画面で作った案に、許諾のある架空の観測と訂正を HTTP から追記する。
    target, = [item for item in record["options"] if item["proposal"] == sample["options"][0]["proposal"]]
    sample_id = sample["options"][0]["option"]["option_id"]
    first, corrected = [item for item in sample["options"]
                        if item["option"]["option_id"] == sample_id and item["option"]["revision"] > 1]
    before = first["complaints"]["source_versions"][0]
    sources = [s for s in sample["sources"] if s["evidence"]["source"]["source_id"] == before["source_id"]]
    assert [s["evidence"]["source"]["revision"] for s in sources] == [1, 2]
    for source in sources:
        add_source(lab, scope, source)
    changed = deepcopy(record)
    changed["sources"].extend(sources)
    for item in (first, corrected):
        next_option = deepcopy(item)
        next_option["option"]["option_id"] = target["option"]["option_id"]
        changed["options"].append(next_option)
    # 見送り判断のある案にも新版を追加し、判断時の案と最新の案を区別する。
    decision, = record["results"]
    prior, = [item for item in record["options"] if item["option"] == decision["option"]]
    assert prior["option"]["option_id"] != target["option"]["option_id"]
    revised = deepcopy(prior)
    revised["option"]["revision"] += 1
    revised["proposal"] = "返却場所を近所の窓口に変更して、再度希望を聞く。"
    rental, = [item for item in sample["options"] if item["option"]["option_id"] != sample_id
               and item["option"]["revision"] == 2]
    for field in ("estimated_cost", "expected_gross_profit", "estimated_work_time", "recurring_burden"):
        revised[field] = deepcopy(rental[field])
    # 初月の調達費用がゼロでも、貸出しの粗利とは別に扱う。
    revised["estimated_cost"].update(value="0", basis="初月の備品は在庫を使い、追加の調達はしない。")
    changed["options"].append(revised)
    # 同じ案・版・判断種別・期日でも、観測と引用元の版は異なる。
    judgments = []
    for index, (day, observed, reason) in enumerate((
        ("04", "架空の練習室予約は平日に2件あった。", "平日は予約枠を増やして比べる。"),
        ("07", "架空の練習室予約は休日に0件だった。", "休日は受付方法を変えて比べる。"),
    )):
        judgments.append({
            "result_id": uid(0x761 + index), "option": target["option"],
            "period": {"start_at": f"2027-01-{day}T09:00:00+09:00",
                       "end_at": f"2027-01-{day}T17:00:00+09:00", "time_zone": "+09:00"},
            "decision": "change", "observed": observed, "reason": reason,
            "decided_at": "2027-01-09T10:00:00+09:00", "reevaluate_at": "2027-03-10T10:00:00+09:00",
            "source_versions": [sources[index]["evidence"]["source"]],
        })
    changed["results"].extend(judgments)
    update = save(changed, 0x721)
    assert lab.post("work", update) == saved(update, 3)
    assert read_at(lab, scope, 3) == changed
    return {"option": target["option"], "source": before, "region": sources[0]["region"],
            "revised": revised["proposal"], "judgments": judgments,
            "previous": first["complaints"]["detail"], "latest": corrected["complaints"]["detail"]}


def receipt_history(lab):
    return lab.sql("""
        SELECT jsonb_agg(to_jsonb(r) ORDER BY revision,request_id)
        FROM strait_lab.exploration_receipts r WHERE revision <= 5
    """)


def revisit_restored(binaries, archive, states, original, receipts, details):
    scope = original["scope"]
    for access, grants in states:
        start = monotonic()
        with restore(binaries, archive, grants, scope, expected_sources=2) as lab:
            assert receipt_history(lab) == receipts
            with lab.http():
                if access == "denied":
                    assert lab.post("work", {"operation": "read_work", "scope": scope}) == DENIED
                else:
                    assert read_at(lab, scope, 5) == original
                script = Path(__file__).with_suffix(".mjs")
                with Popen(["node", str(script)], stdin=PIPE, stdout=PIPE, text=True) as browser:
                    try:
                        expect(browser, "open", {"origin": lab.url, "token": lab.token,
                                                "restored": {**details, "access": access}})
                        assert browser.wait(timeout=45) == 0
                    finally:
                        if browser.poll() is None:
                            browser.kill()
                if access == "write":
                    updated = read_at(lab, scope, 6)
                    appended = updated["results"][-1]
                    assert updated == {**original, "results": [*original["results"], appended]}
                    assert appended["option"] == {"option_id": details["rental"], "revision": 1}
                    assert appended["decision"] == "continue" and appended["observed"] == "再確認で希望者が2名いた。"
                elif access == "read":
                    assert read_at(lab, scope, 5) == original
                else:
                    assert lab.post("work", {"operation": "read_work", "scope": scope}) == DENIED
            count = 6 if access == "write" else 5
            check_revisions(lab, *range(1, count + 1))
            assert receipt_history(lab) == receipts
            assert lab.sql("SELECT count(*) FROM strait_lab.exploration_receipts") == str(count)
            assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
            print(f"PASS: 探索の画面復元（{access}） {count}版・{count}受付 {monotonic()-start:.3f} 秒")


def exercise(lab):
    initial, _, corrected = records()
    scope = initial["scope"]
    prepare(lab, scope)
    prepare_recovery(lab)
    for permission in ("read_work", "save_draft"):
        web_grant(lab, scope, permission)
    script = Path(__file__).with_suffix(".mjs")
    with lab.http(), Popen(["node", str(script)], stdin=PIPE, stdout=PIPE, text=True) as browser:
        try:
            expect(browser, "open", {"origin": lab.url, "token": lab.token, "scope": scope,
                                     "question": initial["question"], "options": initial["options"]})
            expect(browser, "retried")
            planned = read_at(lab, scope, 1)
            assert planned["question"] == initial["question"]
            assert not planned["results"] and not planned["sources"]
            assert len(planned["options"]) == 2
            assert len({o["option"]["option_id"] for o in planned["options"]}) == 2
            for sample in initial["options"]:
                option, = [o for o in planned["options"] if o["proposal"] == sample["proposal"]]
                assert option["complaints"] == option["willingness_to_pay"] == {"state": "unchecked"}
                assert option["name"] == sample["name"] and option["test_plan"] == sample["test_plan"]
                assert option["demand_hypothesis"] == sample["demand_hypothesis"]
                assert option["estimated_cost"] is None and option["expected_gross_profit"] is None

            expect(browser, "resume", planned)
            expect(browser, "decided")
            with_result = read_at(lab, scope, 2)
            assert with_result["options"] == planned["options"]
            option, = [o for o in planned["options"] if o["proposal"] == initial["options"][1]["proposal"]]
            decision, = with_result["results"]
            assert decision["option"] == option["option"] and decision["decision"] == "decline"
            assert decision["observed"] == "架空の5名のうち希望は0件だった。"
            assert decision["reason"] == "返却対応が負担で、希望者もいなかった。"
            assert decision["reevaluate_at"] == "2027-01-15T10:00:00+09:00"
            history = add_observations(lab, scope, with_result, corrected)
            assert lab.sql("""
                DELETE FROM strait.work_grants
                WHERE actor_id=:'actor' AND business_id=:'business' AND work_id=:'work'
                  AND purpose='exploration' AND entry='web' AND operation='save_draft'
                RETURNING 1
            """, *scope_args(scope)) == "1"
            expect(browser, "corrected", history)
            expect(browser, "read-only")
            latest = read_at(lab, scope, 3)
            web_grant(lab, scope, "save_draft")
            expect(browser, "restored")
            expect(browser, "confirmed")
            assert read_at(lab, scope, 3) == latest
            expect(browser, "history")
            revised = read_at(lab, scope, 4)
            old, = [row for row in latest["options"] if row["option"]["revision"] == 3]
            period = {"start_at": "2027-01-01T00:00:00+09:00", "end_at": "2027-02-01T00:00:00+09:00",
                      "time_zone": "+09:00"}

            def amount(value, unit):
                return {"value": value, "unit": unit, "period": period, "basis": "架空の予約 2 件を想定"}

            estimate = {**old, "option": {**old["option"], "revision": 4},
                        "estimated_cost": amount("0", "円"), "expected_gross_profit": amount("-351.25", "円"),
                        "estimated_work_time": amount("2.50", "時間"), "recurring_burden": "月末に在庫確認"}
            assert revised == {**latest, "options": [*latest["options"], estimate]}
            expect(browser, "rechecked")
            reviewed = read_at(lab, scope, 5)
            added = reviewed["results"][-1]
            assert revised["results"] == [decision, *history["judgments"]]
            assert reviewed == {**revised, "results": [*revised["results"], added]}
            assert added["result_id"] != decision["result_id"]
            assert added["option"] == option["option"] and added["decision"] == "change"
            assert added["observed"] == "当初の返却方法では希望が1件だった。"
            assert added["reason"] == "受け渡しの方法を変えて次回試す。"
            assert added["decided_at"] == "2027-01-15T10:00:00+09:00"
            assert added["reevaluate_at"] == "2027-02-01T09:00:00+09:00"
            # 競合試験の前に復元用の第5版を固定する。
            archive = backup(lab)
            receipts = receipt_history(lab)
            states = [("write", current_permissions(lab))]
            expect(browser, "backup-ready")
            expect(browser, "tab-conflict")
            first_saved = read_at(lab, scope, 6)
            morning = first_saved["results"][-1]
            assert first_saved == {**reviewed, "results": [*reviewed["results"], morning]}
            assert morning["option"] == option["option"] and morning["decision"] == "continue"
            assert morning["observed"] == "午前の受け渡しを希望した人が3名いた。"
            expect(browser, "conflict-checked")

            expect(browser, "tabs-rechecked")
            both_saved = read_at(lab, scope, 7)
            evening = both_saved["results"][-1]
            assert both_saved == {**first_saved, "results": [*first_saved["results"], evening]}
            assert evening["option"] == option["option"] and evening["decision"] == "change"
            assert evening["observed"] == "夕方の受け渡しを希望した人が1名いた。"
            assert receipt_history(lab) == receipts

            assert lab.sql("UPDATE strait_lab.exploration_grants SET may_save=false WHERE revision=1 RETURNING 1") == "1"
            states.append(("read", current_permissions(lab)))
            assert lab.sql("UPDATE strait_lab.exploration_grants SET may_read=false WHERE revision=1 RETURNING 1") == "1"
            states.append(("denied", current_permissions(lab)))
            expect(browser, "revoked")
            assert browser.wait(timeout=20) == 0
            check_revisions(lab, *range(1, 8))
            for table in ("strait.companies", "strait.business_sites", "strait_jobs.outbox"):
                assert lab.sql(f"SELECT count(*) FROM {table}") == "0", table
        finally:
            if browser.poll() is None:
                browser.kill()

    print("PASS: 未登録から同名二案を作成。保存応答の消失と再送で1版・1受付、再開後に見送り理由と再評価日を記録")
    print("PASS: 保存だけの撤回後も両案と旧版を閲覧。許可を戻すと元の受付を確認でき、保存版と受付の増加は0件")
    print("PASS: 費用ゼロ、見込みの赤字、工数と未試算を同時表示。見直し欄から当時の案と見送り理由を再読")
    print("PASS: 同じ案・版・期日の2判断を375 pxで区別。先頭・末尾に移動し観測、理由、別々の出典版を照合")
    print("PASS: 試算の入力不備は送らず、再送後も1版だけ追加。別案・過去の出典と判断を維持")
    print("PASS: 同名案と最新版に判断を移さず、比較中の旧版に再評価を追記。再送でも5版5受付、判断は元の1件と追加1件")
    print("PASS: 同じ案の同じ版を開いた2タブで、古い画面の追記は競合し6版6受付を維持。再読後に追記し先の要求を再送して7版7受付")
    print("PASS: 375 px で当時と訂正後の観測を選択。旧出典の閲覧撤回で表示を終了し、外部依頼は0件")
    details = {"question": planned["question"], "history": history, "room": history["option"]["option_id"],
               "rental": option["option"]["option_id"]}
    return archive, states, reviewed, receipts, details


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with empty_cluster(sys.argv[1]) as instance:
        recovery = exercise(instance)
    revisit_restored(sys.argv[1], *recovery)
