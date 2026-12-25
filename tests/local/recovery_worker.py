"""3業務の復元演習で、Web の追加調査を同じ受付から再開する。"""
from lab import packet, uid
from receipt import expect_receipt, observe, read, snapshot
from research import RESEARCH, REQUEST, check_inputs, lose_reply, permit
from resume import STEPS, attempt, grant_worker, state
from sales import CONFLICT, DENIED, result
from worker import accept, completed, rejected, worker, worker_env


PENDING = {**REQUEST, "request_id": uid(800)}


def prepare(lab, finish):
    lab.scope["STRAIT_PURPOSE"] = "sales"
    for name in ("research", "resume", "receipt"):
        lab.sql("", "-f", f"db/fixtures/{name}.sql")
    web_grant = int(permit(lab, RESEARCH))
    for operation in STEPS:
        grant_worker(lab, operation)
    with lab.http():
        # 応答本文を読まなかった依頼。実行 ID は照合用に DB から控える。
        pending = lose_reply(lab, PENDING)
    check_inputs(lab, pending, PENDING, packet(True))
    unknown = accept(lab, 801)
    assert attempt(lab, unknown) == "1"
    finish(lab, unknown, "unknown")
    done = accept(lab, 802)
    completed(lab, done)
    assert len({pending, unknown, done}) == 3
    assert state(lab, unknown) == "unknown|1|||"
    assert state(lab, done) == "done|1|1|2|2"
    assert lab.sql("SELECT count(*) FROM strait_lab.research_results") == "1"
    return web_grant, (pending, unknown, done), snapshot(lab)


def _refused(lab, run_id):
    assert rejected(worker(lab, worker_env(lab, run_id))) == b"Strait worker failed.\n"


def _restore_worker_grant(lab, last_work):
    grant_worker(lab, RESEARCH)
    issued = lab.sql("""
        SELECT grant_id FROM strait.work_grants
        WHERE entry='worker' AND operation='request_research';
    """)
    assert int(issued) > last_work


def _replay(lab, pending):
    response = result(lab.post("work", PENDING))
    assert response["request_id"] == PENDING["request_id"] and response["run_id"] == pending
    return response["run_id"]


def resume(lab, runs, before, last_work):
    pending, unknown, done = runs
    assert snapshot(lab) == before
    with lab.http(), observe(lab):
        run_id = _replay(lab, pending)
        expect_receipt(lab, run_id, "pending")
        _refused(lab, run_id)
        assert state(lab, run_id) == "pending|0|||"
    _restore_worker_grant(lab, last_work)
    check_inputs(lab, run_id, PENDING, packet(True))
    completed(lab, run_id)
    with lab.http(), observe(lab):
        _replay(lab, pending)
        for job in runs:
            _refused(lab, job)
        expect_receipt(lab, unknown, "unknown")
        assert state(lab, unknown) == "unknown|1|||"
        for job in (pending, done):
            expect_receipt(lab, job, "done", candidate_count=2, source_count=2)
            assert state(lab, job) == "done|1|1|2|2"
    assert lab.sql("SELECT count(*) FROM strait_lab.research_results") == "2"


def revoked_web(lab, runs, before, last_work):
    pending, unknown, done = runs
    assert snapshot(lab) == before
    # Web の撤回だけで拒否されるように、ワーカーの許可を先に戻す。
    _restore_worker_grant(lab, last_work)
    with lab.http(), observe(lab):
        assert lab.post("work", PENDING) == DENIED
        assert read(lab, pending) == DENIED
        _refused(lab, pending)
        assert int(permit(lab, RESEARCH)) > last_work
        assert lab.post("work", PENDING) == CONFLICT
        for job in runs:
            assert read(lab, job) == DENIED
        _refused(lab, pending)
    fresh = accept(lab, 803)
    assert fresh not in runs
    completed(lab, fresh)
    with lab.http(), observe(lab):
        expect_receipt(lab, fresh, "done", candidate_count=2, source_count=2)
        assert read(lab, pending) == DENIED
    assert state(lab, pending) == "pending|0|||"
    assert state(lab, unknown) == "unknown|1|||"
    assert state(lab, done) == state(lab, fresh) == "done|1|1|2|2"
    assert lab.sql("SELECT count(*) FROM strait_jobs.outbox") == "7"
    assert lab.sql("SELECT count(*) FROM strait_lab.research_inputs") == "4"
    assert lab.sql("SELECT count(*) FROM strait_lab.research_results") == "2"
