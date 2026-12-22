"""隔離 DB と実 HTTP で営業候補の CSV をブラウザーから保存する。"""
import csv
from io import StringIO
import json
from pathlib import Path
from subprocess import PIPE, Popen
import sys

from browser_steps import expect

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from lab import OTHER, SCOPE, fixture, laboratory, packet, uid


HEADER = (
    "事業ID", "目的", "仕事ID", "候補ID", "会社名", "地域", "業種", "確認日時",
    "提案の根拠", "未確認点", "出典ID", "出典版", "所在", "取得日時", "公開日時",
    "利用条件", "開始日時（以上）", "終了日時（未満）", "UTCオフセット",
)
DENIED = {"status": "error", "code": "denied"}


def expected_csv(scope, candidates):
    """実 HTTP の比較候補から、出典ごとの CSV を標準ライブラリで組み立てる。"""
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(HEADER)
    for candidate in candidates:
        for evidence in candidate["evidence"]:
            period = evidence["period"] or {}
            writer.writerow((
                scope["business_id"], scope["purpose"], scope["work_id"], candidate["candidate_id"],
                candidate["name"], candidate["region"], candidate["industry"], candidate["checked_at"],
                candidate["proposal_basis"],
                json.dumps(candidate["unverified"], ensure_ascii=False, separators=(",", ":")),
                evidence["source"]["source_id"], evidence["source"]["revision"], evidence["locator"],
                evidence["acquired_at"], evidence["published_at"], evidence["usage_terms"],
                period.get("start_at"), period.get("end_at"),
                "UTC" + period["time_zone"] if period else None,
            ))
    return output.getvalue()


def read(lab, scope=SCOPE):
    return lab.post("work", {"operation": "read_work", "scope": scope})


def active_pair(lab, ids):
    result = read(lab)["result"]
    assert result["scope"] == SCOPE
    candidates = [item for item in result["candidates"] if item["in_comparison"]]
    assert [item["candidate_id"] for item in candidates] == ids
    return result, candidates


def revoke_read(lab):
    removed = lab.sql("""
        WITH revoked AS (
            DELETE FROM strait.work_grants
            WHERE business_id=:'business' AND purpose='sales' AND work_id=:'work'
              AND actor_id=:'actor' AND entry='web' AND operation='read_work'
            RETURNING 1
        )
        SELECT count(*) FROM revoked;
    """, "-v", "business=" + SCOPE["business_id"], "-v", "work=" + SCOPE["work_id"],
        "-v", "actor=" + uid(26))
    assert removed == "1" and read(lab) == DENIED


def exercise(lab):
    with lab.http():
        assert read(lab, {**SCOPE, "business_id": OTHER}) == DENIED
        assert lab.post("work", fixture("save_draft.request"))["status"] == "ok"
        first_ids = [uid(11), uid(12)]
        initial, first_pair = active_pair(lab, first_ids)
        saved, = initial["drafts"]
        assert saved["draft"]["candidate_id"] == first_ids[0]

        # 画面で見える接触メモも、候補を比較する資料には含めない。
        note = "架空の接触メモ・木曜の打合せ"
        contact = {
            "operation": "record_contact", "scope": SCOPE, "request_id": uid(52),
            "artifact_id": saved["artifact_id"], "revision": saved["revision"],
            "kind": "contacted", "note": note,
        }
        event, = lab.post("contact", contact)["result"]["events"]
        assert event["note"] == note
        history = "SELECT to_jsonb(e)::text FROM strait_lab.contact_events AS e"
        original = lab.sql(history)
        assert json.loads(original)["note"] == note

        script = Path(__file__).with_name("candidate_export.mjs")
        with Popen(["node", str(script)], stdin=PIPE, stdout=PIPE, text=True, encoding="utf-8") as browser:
            try:
                expect(browser, "open", {
                    "origin": lab.url, "token": lab.token, "scope": SCOPE, "ids": first_ids,
                    "all": expected_csv(SCOPE, first_pair), "first": expected_csv(SCOPE, first_pair[:1]),
                    "saved": saved, "note": note,
                })
                expect(browser, "initial-checked")

                revised = packet(True)
                revised["candidates"][1]["region"] = "架空町"
                lab.ingest(revised)
                latest_ids = [uid(43), uid(44)]
                latest, latest_pair = active_pair(lab, latest_ids)
                assert latest["drafts"] == [saved]
                assert latest_pair[0]["name"] == latest_pair[1]["name"]
                assert latest_pair[0]["evidence"][0]["source"]["revision"] == 2
                archive, = [item for item in latest["candidates"] if not item["in_comparison"]]
                assert archive["candidate_id"] == first_ids[0] and archive["evidence"] == saved["cited_sources"]
                expect(browser, "corrected", {
                    "ids": latest_ids, "region": latest_pair[1]["region"],
                    "csv": [expected_csv(SCOPE, [candidate]) for candidate in latest_pair],
                    "all": expected_csv(SCOPE, latest_pair),
                })
                expect(browser, "ready-to-revoke")
                assert read(lab)["result"] == latest
                revoke_read(lab)
                expect(browser, "revoked")
                assert browser.wait(timeout=20) == 0
            finally:
                if browser.poll() is None:
                    browser.kill()

        assert lab.sql("SELECT count(*) FROM strait.artifact_revisions") == "1"
        assert lab.sql(history) == original
        assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
    print("PASS: 実 Chromium 375 px・隔離 DB・実 HTTP で営業候補 CSV 4件とプレビューに接触メモが含まれず、履歴が変わらないことを照合し、"
          "訂正前の候補、読取中の選択変更、閲覧撤回で出力0件を確認。")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as lab:
        exercise(lab)
