"""追加調査の再送と予約が競合したときの結果を、別々の接続で照合する。"""

import json
from pathlib import Path
from uuid import UUID, uuid4

from access_concurrency import connection


def run():
    fixture = Path(__file__).resolve().parents[2] / "crates/strait-contract/tests/fixtures"
    request = json.loads((fixture / "request_research.request.json").read_text(encoding="utf-8"))
    business = UUID(request["scope"]["business_id"])
    work = UUID(request["scope"]["work_id"])
    actor = uuid4()
    scope = f"'{business}', 'sales', '{work}'"
    payload = json.dumps(request, ensure_ascii=False).replace("'", "''")
    submit = f"SELECT strait_jobs.submit_research('{actor}', '{payload}'::jsonb)"
    with connection() as first, connection() as retry:
        first.expect("SELECT count(*) FROM strait_jobs.outbox", "0")
        first.expect(
            f"BEGIN; INSERT INTO strait.businesses VALUES ('{business}', 'Fixture'); "
            f"INSERT INTO strait.works (business_id,purpose,work_id,objective) VALUES ({scope},'Test'); "
            "COMMIT; SELECT 1", "1",
        )
        first.send(f"BEGIN; {submit}")
        run_id = UUID(first.receive())
        retry.send(submit)
        first.wait_for_blocked(retry)
        first.expect("COMMIT; SELECT 1", "1")
        if retry.receive() != str(run_id):
            raise RuntimeError("retry returned a different run")
        retry.expect("SELECT count(*) FROM strait_jobs.outbox", "1")
        retry.expect(f"SELECT count(*) FROM strait.work_runs WHERE work_id = '{work}'", "1")
        print("PASS: concurrent retry returns one run and one pending job")

        key = f"ROW('{actor}',{scope},'{run_id}')::strait_jobs.job_key"
        claim = f"SELECT strait_jobs.claim({key}, 60)"
        first.expect(f"BEGIN; {claim}", "1")
        retry.send(f"{claim} IS NULL")
        first.wait_for_blocked(retry)
        first.expect("COMMIT; SELECT 1", "1")
        if retry.receive() != "t":
            raise RuntimeError("concurrent claim got a second lease")
        first.expect(f"SELECT strait_jobs.finish({key}, 1, 'done')", "t")
        print("PASS: only the first worker acquires the lease")


if __name__ == "__main__":
    run()
