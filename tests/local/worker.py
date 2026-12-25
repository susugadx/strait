"""架空営業の HTTP 受付を、別プロセスのワーカーで確定する。"""
import os
from pathlib import Path
from subprocess import run
import sys
from uuid import UUID

sys.path.insert(1, str(Path(__file__).resolve().parents[1] / "mcp"))
from client import McpClient
from lab import OTHER, SCOPE, fixture, laboratory, packet, uid
from research import READ_WORK, RESEARCH, REQUEST, SECOND, WEB, permit
from resume import STEPS, attempt, expire, grant_worker, revoke, state
from sales import result


def accept(lab, number):
    request = {**REQUEST, "request_id": uid(number)}
    with lab.http():
        receipt = result(lab.post("work", request))
        assert result(lab.post("work", request)) == receipt
    run_id = receipt["run_id"]
    assert UUID(run_id).int and state(lab, run_id) == "pending|0|||"
    return run_id


def worker_env(lab, run_id):
    return {**lab.scope, "STRAIT_WORKER_ACTOR": WEB, "STRAIT_PURPOSE": "sales", "STRAIT_RUN_ID": run_id}


def worker(lab, env, args=("--local-research",)):
    return run([lab.path / "strait-worker", *args], env=env, capture_output=True, timeout=15)


def completed(lab, run_id):
    proc = worker(lab, worker_env(lab, run_id))
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"done\n", b"")


def rejected(proc):
    assert proc.returncode == 1 and proc.stdout == b""
    assert proc.stderr.strip() and len(proc.stderr.splitlines()) == 1
    return proc.stderr


def test_worker_entry(lab):
    run_id = accept(lab, 110)
    env = worker_env(lab, run_id)
    rejected(worker(lab, env, ()))
    bad_id = "malformed-run-id"
    error = rejected(worker(lab, {**env, "STRAIT_RUN_ID": bad_id}))
    # 子プロセスの起動に必要な OS 変数は、業務用の必須設定から分ける。
    socket = ("STRAIT_SOCKET",)
    tcp = ("STRAIT_LAB_PORT", "STRAIT_LAB_PASSWORD", "STRAIT_LAB_CLUSTER")
    required, forbidden = (tcp, socket) if os.name == "nt" else (socket, tcp)
    private_values = (run_id, WEB, SECOND, OTHER, env["STRAIT_BUSINESS_ID"], env["STRAIT_WORK_ID"],
                      *(env[name] for name in required), lab.token, bad_id)
    assert all(value.encode() not in error for value in private_values)

    for name in forbidden:
        assert name not in env
        assert rejected(worker(lab, {**env, name: "invalid"})) == error, name
    for name in (*required, "STRAIT_BUSINESS_ID", "STRAIT_WORK_ID", "STRAIT_WORKER_ACTOR",
                 "STRAIT_PURPOSE", "STRAIT_RUN_ID"):
        missing = {key: value for key, value in env.items() if key != name}
        assert rejected(worker(lab, missing)) == error, name
    for name, value in (("STRAIT_WORKER_ACTOR", SECOND), ("STRAIT_BUSINESS_ID", OTHER),
                        ("STRAIT_PURPOSE", "acquisition"), ("STRAIT_RUN_ID", uid(999))):
        assert rejected(worker(lab, {**env, name: value})) == error, name
    assert rejected(worker(lab, env, ("--local-research", "extra"))) == error
    assert state(lab, run_id) == "pending|0|||"

    completed(lab, run_id)
    assert rejected(worker(lab, env)) == error
    assert state(lab, run_id) == "done|1|1|2|2"
    print("PASS: HTTP 再送と成功は1件、起動設定の欠落と誤り・完了済みの再起動は拒否")
    return error


def reopen(lab):
    with lab.http(), McpClient([lab.path / "strait-mcp"], env=lab.mcp_env) as client:
        client.initialize()
        work = result(lab.post("work", fixture("read_work.request")))
        assert result(client.read_work(SCOPE)) == work
        return work


def test_worker_resume(lab, error):
    save = fixture("save_draft.request")
    with lab.http():
        receipt = result(lab.post("work", save))
    initial = reopen(lab)
    original, = initial["drafts"]
    assert original["artifact_id"] == receipt["artifact_id"] and original["draft"] == save["draft"]
    assert original["cited_sources"]
    run_id = accept(lab, 111)
    # DB 試験の補助で、別プロセスが予約直後に停止した状態を用意する。
    assert attempt(lab, run_id) == "1"
    env = worker_env(lab, run_id)
    assert rejected(worker(lab, env)) == error
    assert state(lab, run_id) == "leased|1|||"

    corrected = packet(True)
    blue, green = corrected["candidates"]
    green.update(evidence=blue["evidence"], proposal_basis=blue["proposal_basis"])
    lab.ingest(corrected)
    interrupted = reopen(lab)
    assert interrupted["drafts"] == [original] and interrupted["candidates"] != initial["candidates"]
    revoke(lab, "worker", READ_WORK)
    expire(lab, run_id)
    assert rejected(worker(lab, env)) == error
    assert state(lab, run_id) == "leased|1|||"

    grant_worker(lab, READ_WORK)
    completed(lab, run_id)
    assert state(lab, run_id) == "done|2|2|2|2"
    fresh = accept(lab, 112)
    completed(lab, fresh)
    assert state(lab, fresh) == "done|1|1|2|1"
    assert reopen(lab) == interrupted
    assert lab.sql("SELECT count(*) FROM strait_lab.contact_events") == "0"
    print("PASS: 訂正と予約の再開後も初稿と引用は不変、HTTP・専用 MCP の再読取に実行情報の追加なし")
    print("PASS: 有効な予約と撤回中は処理せず、期限後の新世代は当時の2版、新規は訂正後の1版")


def test_worker_terminal_runs(lab, error):
    revoked = accept(lab, 113)
    revoke(lab, "web", RESEARCH)
    assert rejected(worker(lab, worker_env(lab, revoked))) == error
    permit(lab, RESEARCH)
    assert rejected(worker(lab, worker_env(lab, revoked))) == error
    assert state(lab, revoked) == "pending|0|||"

    unknown = accept(lab, 114)
    assert attempt(lab, unknown) == "1"
    assert lab.sql("""
        SELECT strait_jobs.finish(ROW(actor_id,business_id,purpose,work_id,run_id)::strait_jobs.job_key,
                                  generation,'unknown') FROM strait_jobs.outbox WHERE run_id=:'run';
    """, "-v", "run=" + unknown) == "t"
    assert rejected(worker(lab, worker_env(lab, unknown))) == error
    assert state(lab, unknown) == "unknown|1|||"
    assert lab.sql("SELECT count(*) FROM strait_lab.research_results") == "3"
    print("PASS: Web 許可の撤回と再発行後に旧受付を拒否、結果不明は回収せず確定は成功した3件のみ")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assert を有効にして実行してください")
    with laboratory(sys.argv[1]) as instance:
        instance.sql("", "-f", "db/fixtures/research.sql")
        instance.sql("", "-f", "db/fixtures/resume.sql")
        permit(instance, RESEARCH)
        for op in STEPS:
            grant_worker(instance, op)
        generic_error = test_worker_entry(instance)
        test_worker_resume(instance, generic_error)
        test_worker_terminal_runs(instance, generic_error)
