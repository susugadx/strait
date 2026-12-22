"""追加調査の受付と照会を、隔離したブラウザーと実ワーカーで確認する。"""
import os
from pathlib import Path
from subprocess import PIPE, Popen
import sys
from uuid import UUID

from browser_steps import expect

# このファイルと同名の受付試験を、補助関数の参照元として優先する。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from lab import SCOPE, laboratory, packet, uid
from research import RESEARCH
from resume import revoke, state
from demo import prepare_research, process_research


def change_period(lab, base, day):
    changed = packet(True)
    changed.update(run_id=uid(base), recorded_at=f"2026-12-{day + 16:02d}T02:00:00Z")
    changed["input"]["request_id"] = uid(base + 1)
    changed["input"]["period"]["start_at"] = f"2026-12-{day:02d}T00:00:00+09:00"
    for number, candidate in enumerate(changed["candidates"], base + 2):
        candidate["candidate_id"] = uid(number)
    lab.ingest(changed)
    return changed["run_id"]


def exercise(lab):
    prepare_research(lab)

    env = {key: os.environ[key] for key in ("PATH", "STRAIT_PLAYWRIGHT", "STRAIT_CHROMIUM") if key in os.environ}
    with lab.http(), Popen(["node", str(Path(__file__).with_name("research.mjs"))],
                           env=env, stdin=PIPE, stdout=PIPE, text=True) as browser:
        try:
            expect(browser, "open", {"origin": lab.url, "token": lab.token, "scope": SCOPE})
            expect(browser, "response-lost")
            run_id = lab.sql("SELECT run_id FROM strait_jobs.outbox")
            assert UUID(run_id).int and state(lab, run_id) == "pending|0|||"
            corrected = packet(True)
            lab.ingest(corrected)
            expect(browser, "retry", run_id)

            expect(browser, "pending")
            assert lab.sql("SELECT run_id FROM strait_jobs.outbox") == run_id
            assert state(lab, run_id) == "pending|0|||"
            def comparison(receipt):
                return lab.sql("SELECT comparison_run_id FROM strait_lab.research_inputs WHERE run_id=:'id'",
                               "-v", "id=" + receipt)

            assert comparison(run_id) == packet()["run_id"]
            assert not process_research(lab, run_id + "x")
            assert state(lab, run_id) == "pending|0|||"
            assert process_research(lab, run_id)
            assert not process_research(lab, run_id)
            assert state(lab, run_id) == "done|1|1|2|2"
            expect(browser, "processed")

            expect(browser, "not-delivered")
            assert lab.sql("SELECT run_id FROM strait_jobs.outbox") == run_id
            expect(browser, "accepted")
            fresh = lab.sql("SELECT run_id FROM strait_jobs.outbox WHERE run_id<>:'id'", "-v", "id=" + run_id)
            assert UUID(fresh).int and comparison(fresh) == corrected["run_id"]
            assert state(lab, fresh) == "pending|0|||"
            expect(browser, "fresh", fresh)

            # 初回未達では旧条件での再送が拒否される。終了確認だけで依頼を増やさない。
            expect(browser, "undelivered-before-change")
            changed = change_period(lab, 51, 2)
            expect(browser, "changed")
            expect(browser, "abandoned")
            assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "2"
            expect(browser, "create")

            # 確定後の応答だけを失った場合は、次の期間変更をまたいでも元の受付に戻る。
            expect(browser, "lost-before-change")
            third = lab.sql("SELECT run_id FROM strait_jobs.outbox WHERE run_id NOT IN (:'old',:'fresh')",
                            "-v", "old=" + run_id, "-v", "fresh=" + fresh)
            assert UUID(third).int and comparison(third) == changed
            change_period(lab, 61, 3)
            expect(browser, "resume", third)
            expect(browser, "confirmed")
            revoke(lab, "web", RESEARCH)
            expect(browser, "revoked")
            assert browser.wait(timeout=20) == 0
            assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "3"
            assert comparison(third) == changed and state(lab, third) == "pending|0|||"
            assert state(lab, fresh) == "pending|0|||"
            assert lab.sql("SELECT run_id FROM strait_lab.research_results") == run_id
            assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "0"
        finally:
            if browser.poll() is None:
                browser.kill()

    print("PASS: 375 px の営業画面で追加調査を再送して受付1件、処理前は件数なし、再読込後に候補2件・出典版2件")
    print("PASS: 資料訂正前の受付は当時の比較を維持。別依頼の確認・取消では送らず、初回未達から再送して訂正後の比較で1件追加")
    print("PASS: 同じ仕事の画面内更新後に受付 ID を維持。期間変更後の再試行終了で追加0件、確定後の再送は旧条件を維持")
    print("PASS: 追加調査の許可撤回後は件数を消して営業を再読取、接触記録・外部通信なし")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as lab:
        exercise(lab)
