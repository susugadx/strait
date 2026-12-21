"""ブラウザーの保存、専用 MCP の再開、結果追記を順に実行する。"""
from pathlib import Path
from subprocess import Popen, PIPE
from select import select
import sys
import json

sys.path.extend(str(Path(__file__).resolve().parents[1] / name) for name in ("local", "mcp"))
from lab import SCOPE, OTHER, laboratory, packet, fixture, uid
from client import McpClient


def expect(browser, event, reply=None):
    if not select([browser.stdout], [], [], 45)[0] or browser.stdout.readline().strip() != event:
        raise RuntimeError("ブラウザー試験中断 " + event)
    print(json.dumps(reply), file=browser.stdin, flush=True)


def exercise(lab):
    with Popen(["node", str(Path(__file__).with_name("sales.mjs"))],
               stdin=PIPE, stdout=PIPE, text=True) as browser:
        try:
            with lab.http():
                expect(browser, "open", {"origin": lab.url, "token": lab.token})
                if not select([browser.stdout], [], [], 45)[0]:
                    raise TimeoutError("条件変更待ち")
                # 利用者が手入力していない項目だけ、新しい仕事の条件へ追従する。
                revised = packet()
                revised.update(run_id=uid(70), recorded_at="2026-12-16T04:00:00Z")
                revised["input"]["request_id"] = uid(71)
                revised["input"]["target"]["industry"] = "自転車整備"
                for i, row in enumerate(revised["candidates"]):
                    row.update(candidate_id=uid(72 + i), industry="自転車整備")
                lab.ingest(revised)
                expect(browser, "retarget")
                expect(browser, "resume")
                first = lab.post("work", fixture("read_work.request"))["result"]
                saved, = first["drafts"]
                assert saved["revision"] == 1
                assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "0"
            print("PASS: PCで比較し無送信保存、応答喪失後の再試行でも1件")
            lab.ingest(packet(True))
            with McpClient([str(lab.path / "strait-mcp")], env=lab.mcp_env) as client:
                client.initialize()
                current = client.read_work(SCOPE)["result"]
                assert current["drafts"] == [saved]
                assert current["candidates"][0]["name"] == current["candidates"][1]["name"]
                assert current["candidates"][2]["candidate_id"] == saved["draft"]["candidate_id"]
                denied = {"status": "error", "code": "denied"}
                assert client.read_work({**SCOPE, "business_id": OTHER}) == denied
                print("PASS: 専用MCPが同名訂正後も同じ提案と当時の出典を復元")
                with lab.http():
                    expect(browser, "open", {"origin": lab.url, "token": lab.token})
                    assert lab.post("work", fixture("read_work.request"))["result"] == current
                    lab.sql("DELETE FROM strait.work_grants WHERE entry='mcp'")
                    assert client.read_work(SCOPE) == denied
                    expect(browser, "open", {"origin": lab.url, "token": lab.token})
                    if not select([browser.stdout], [], [], 45)[0]:
                        raise TimeoutError("書込許可の撤回待ち")
                    updated = lab.post("work", fixture("read_work.request"))["result"]
                    assert sorted(d["revision"] for d in updated["drafts"]) == [1, 1, 1, 2]
                    assert len({d["artifact_id"] for d in updated["drafts"]}) == 3
                    assert saved in updated["drafts"]
                    lab.sql("DELETE FROM strait.work_grants WHERE entry='web' AND operation='save_draft'")
                    expect(browser, "read-only")
                    if not select([browser.stdout], [], [], 45)[0]:
                        raise TimeoutError("接触結果の確認待ち")
                    assert lab.post("work", fixture("read_work.request"))["result"] == updated
                    lab.sql("DELETE FROM strait.work_grants WHERE entry='web'")
                    expect(browser, "revoke")
                    assert browser.wait(timeout=20) == 0
                    assert lab.sql("SELECT string_agg(kind,',' ORDER BY event_id) FROM "
                                   "strait_lab.contact_events") == "contacted,no_reply,no_reply,replied,replied,lost"
                    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "0"
                print("PASS: 狭幅で接触・無返信・失注を記録、再読込・両入口の失効・外部リクエストなし")
        finally:
            if browser.poll() is None:
                browser.kill()


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as lab:
        exercise(lab)
