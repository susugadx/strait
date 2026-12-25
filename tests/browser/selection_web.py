"""使い捨ての営業の仕事で、最新の比較と当時の未完了分を開く。"""
import argparse
import os
from pathlib import Path
from subprocess import PIPE, Popen
import sys

from browser_steps import expect

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from lab import laboratory
import selection as example


def replace_comparison(lab, matching):
    # 当初の2件目の資料を撤回。3件目と同じ出典の新版を次の比較に含める。
    source = matching[1]["sources"][0]
    example.source_grant(lab, source["source_id"], source["revision"], revoke=True)
    latest = [example.candidate(3000 + i, [(4000 + i, 1)] if i else [(2002, 2)]) for i in range(101)]
    latest[0].update(
        checked_at="2026-12-22T00:01:00Z",
        proposal_basis='<img src="/架空資料"> https://selection.example.invalid/',
        unverified=["受付時間", "連絡方法"],
    )
    example.insert_comparison(lab, latest, example.NEW_RUN, "2026-12-22T00:00:00Z")
    example.grant_sources(lab, latest)
    return latest


def interact(lab, matching):
    print("架空例専用です。一時リンクは本人のブラウザーだけで開き、保存・共有しないでください。")
    print(lab.url + "/#token=" + lab.token)
    print("地域に「架空市」、業種に「架空業種」を入力し、先頭2件の「根拠を見る」を試してください。")
    print("先頭3件を固定して1件目を完了し、条件 ID と一括 ID を控えてください。")
    if input("2件目の資料を撤回し、比較を更新するには 1、終了するには Enter を押してください。") == "1":
        replace_comparison(lab, matching)
        input("別タブで最新の先頭と未完了分の根拠・日時を見比べてください。終了するには Enter を押してください。")


def exercise(lab, matching):
    env = {key: os.environ[key] for key in ("PATH", "STRAIT_PLAYWRIGHT", "STRAIT_CHROMIUM") if key in os.environ}
    with Popen(["node", str(Path(__file__).with_name("selection.mjs"))],
               env=env, stdin=PIPE, stdout=PIPE, text=True) as browser:
        try:
            expect(browser, "open", {"origin": lab.url, "token": lab.token,
                                     "chosen": example.expected(matching[:3], example.OLD_RUN)})
            expect(browser, "finished")
            assert lab.sql("""
                SELECT (SELECT count(*) FROM strait_lab.selection_views),
                       (SELECT count(*) FROM strait_lab.selection_batches),
                       count(*),count(*) FILTER (WHERE finished) FROM strait_lab.selection_items
            """) == "1|1|3|1"
            assert lab.sql("SELECT candidate_id FROM strait_lab.selection_items WHERE finished") == matching[0]["candidate_id"]
            latest = replace_comparison(lab, matching)
            expect(browser, "changed", example.expected(latest[:1], example.NEW_RUN)[0])
            expect(browser, "resumed")
            source = matching[1]["sources"][0]
            example.source_grant(lab, source["source_id"], source["revision"])
            expect(browser, "reissued")
            expect(browser, "revoke")
            example.work_grant(lab, example.RESEARCH, revoke=True)
            expect(browser, "revoked")
            assert browser.wait(timeout=20) == 0
            assert lab.sql("""
                SELECT (SELECT count(*) FROM strait_jobs.outbox),
                       (SELECT count(*) FROM strait_lab.research_inputs),
                       (SELECT count(*) FROM strait_lab.contact_events),
                       (SELECT count(*) FROM strait_lab.selection_items WHERE finished)
            """) == "0|0|0|1"
        finally:
            if browser.poll() is None:
                browser.kill()
    print("PASS: 営業候補100件から3件固定、保存・固定の再送、完了応答消失後は再照会だけ")
    print("PASS: 375 px の別タブで比較更新後101件と当時の未完了1件、旧応答・許可の撤回・再発行を確認")
    print("PASS: 最新版と未完了の旧版の根拠・未確認事項・日時を DB と HTTP から表示し、版違いの応答を模擬")


def run_selection(binaries, *, demo=False):
    if demo:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise SystemExit("一時キーを扱うので本人の対話端末で実行してください。")
        if not all((Path("web/dist") / name).is_file() for name in ("index.html", "assets/app.js", "assets/app.css")):
            raise SystemExit("先に web/ で npm run build を実行してください。")
    elif not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(binaries, seed_sales=False) as lab:
        for fixture in ("research", "selection"):
            lab.sql("", "-f", f"db/fixtures/{fixture}.sql")
        matching, excluded, _, _ = example.prepare(lab)
        example.grant_sources(lab, matching + excluded)
        lab.scope.update(STRAIT_WORK_ID=example.WORK, STRAIT_WEB_SELECTION_DEMO="1")
        with lab.http():
            if demo:
                interact(lab, matching)
            else:
                exercise(lab, matching)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries")
    parser.add_argument("--demo", action="store_true", help="本人の対話端末で試す")
    options = parser.parse_args()
    run_selection(options.binaries, demo=options.demo)
