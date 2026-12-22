"""営業の保存版の出力を隔離 DB・実 HTTP・実 Chromium で照合する。"""
from datetime import datetime, timezone
from pathlib import Path
from subprocess import PIPE, Popen
import sys

from publications import assert_revisions, expect, read_work
from lab import SCOPE, fixture, laboratory, packet, uid


DENIED = {"status": "error", "code": "denied"}
PROPOSAL = """架空の青店へ、電話受付の案内を提案する。

# 提案本文の中の見出し
``````
<strong data-fixture="plain-text">架空の注記</strong>
![架空の画像](urn:strait-fixture:offer)"""
OUTREACH = "架空の青店様、電話受付についてお話を伺えますか。\n\nご都合をお聞かせください。  \n"
CONTACT_NOTE = "出力に含めない架空の接触記録"
UNSAVED = {
    "proposal": "出力に含めない編集中の提案",
    "outreach": "出力に含めない編集中の連絡文",
    "note": "出力に含めない編集中の接触メモ",
}


def save_version(lab, candidate, proposal, outreach, request_id, previous=None):
    request = fixture("save_draft.request")
    draft = {**request["draft"], "candidate_id": candidate["candidate_id"],
             "proposal": proposal, "outreach": outreach,
             "source_versions": [item["source"] for item in candidate["evidence"]]}
    target = {"mode": "revise", **previous} if previous else {"mode": "create"}
    response = lab.post("work", {**request, "draft": draft, "target": target, "request_id": uid(request_id)})
    assert response["status"] == "ok"
    return {key: response["result"][key] for key in ("artifact_id", "revision")}


def expected_offer(candidate, version, proposal, outreach):
    # 期待値は読取結果から丸ごと転記せず、選択した取込資料と保存要求から組み立てる。
    # HTTP の根拠日時は UTC の RFC 3339 で返る。
    evidence = [{**item, "acquired_at": datetime.fromisoformat(item["acquired_at"])
                 .astimezone(timezone.utc).isoformat().replace("+00:00", "Z")}
                for item in candidate["evidence"]]
    return {**version, "candidate_id": candidate["candidate_id"], "name": candidate["name"],
            "evidence": evidence, "proposal": proposal, "outreach": outreach}


def revoke_read(lab):
    assert lab.sql("""
        WITH revoked AS (
            DELETE FROM strait.work_grants
            WHERE business_id=:'business' AND purpose='sales' AND work_id=:'work'
              AND entry='web' AND operation='read_work'
            RETURNING 1
        )
        SELECT count(*) FROM revoked;
    """, "-v", "business=" + SCOPE["business_id"], "-v", "work=" + SCOPE["work_id"]) == "1"
    assert lab.post("work", fixture("read_work.request")) == DENIED


def exercise(lab):
    first = packet()
    blue, green = first["candidates"]
    with lab.http(), Popen(["node", str(Path(__file__).with_suffix(".mjs"))],
                           stdin=PIPE, stdout=PIPE, text=True, encoding="utf-8") as browser:
        try:
            assert read_work(lab, SCOPE)["drafts"] == []
            expect(browser, "open", {
                "origin": lab.url, "token": lab.token, "scope": SCOPE, "unsaved": UNSAVED,
                "candidates": first["candidates"], "period": first["input"]["period"], "note": CONTACT_NOTE,
            })
            expect(browser, "before-save")
            version = save_version(lab, blue, PROPOSAL, OUTREACH, 520)
            assert version["revision"] == 1
            result = lab.post("contact", {"operation": "record_contact", "scope": SCOPE, **version,
                                         "kind": "contacted", "note": CONTACT_NOTE, "request_id": uid(521)})
            assert result["status"] == "ok"
            original = expected_offer(blue, version, PROPOSAL, OUTREACH)
            baseline, = read_work(lab, SCOPE)["drafts"]
            assert baseline["draft"]["outreach"] == OUTREACH
            expect(browser, "saved", original)

            expect(browser, "before-correction")
            correction = packet(True)
            correction["input"]["period"] = {
                "start_at": "2026-12-02T00:00:00+09:00", "end_at": "2027-01-02T00:00:00+09:00", "time_zone": "+09:00",
            }
            lab.ingest(correction)
            current_blue, current_green = correction["candidates"]
            assert current_blue["name"] == current_green["name"] == blue["name"] != green["name"]
            revised_proposal = "保存時の相手への架空の改訂提案"
            revised_outreach = "改訂した初回連絡文です。"
            revised = save_version(lab, blue, revised_proposal, revised_outreach, 522, version)
            assert revised == {**version, "revision": 2}
            current_proposal = "訂正後の同名の相手への別提案"
            current_outreach = "訂正後の相談窓口についてご案内します。"
            current = save_version(lab, current_blue, current_proposal, current_outreach, 523)
            assert current["artifact_id"] != version["artifact_id"] and current["revision"] == 1
            work = read_work(lab, SCOPE)
            assert baseline in work["drafts"] and work["period"] == correction["input"]["period"]
            assert {item["candidate_id"] for item in work["candidates"] if item["in_comparison"]} == {
                current_blue["candidate_id"], current_green["candidate_id"],
            }
            expect(browser, "corrected", {
                "revised": expected_offer(blue, revised, revised_proposal, revised_outreach),
                "current": expected_offer(current_blue, current, current_proposal, current_outreach),
                "candidates": correction["candidates"], "period": correction["input"]["period"],
            })

            expect(browser, "ready-to-revoke")
            revoke_read(lab)
            expect(browser, "revoked")
            assert browser.wait(timeout=20) == 0
        finally:
            if browser.poll() is None:
                browser.kill()
        assert_revisions(lab, SCOPE, 3)
        assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "1"
        assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
    print("PASS: 実 HTTP・隔離 DB・375 px Chromium で、保存前の候補切替で出力なし、"
          "訂正・同名化・改訂の前後で提案 Markdown の実ダウンロード2件と保存時の内容を照合。")
    print("PASS: 連絡文の本文だけをコピー2件（書込口は模擬）。照合中の版切替と閲覧撤回で出力0件、"
          "追加の下書き・接触記録・外部通信・外部ジョブ0件。")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as lab:
        exercise(lab)
