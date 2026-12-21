"""使い捨てクラスタで、保存と撤回のどちらが先でも許諾が一貫することを調べる。"""

import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


def test_environment():
    # 接続サービスや別の hostaddr、既存の起動オプションを子に引き継がない。
    allowed = {"PGHOST", "PGPORT", "PGUSER", "PGDATABASE", "PGPASSWORD", "PGPASSFILE"}
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG") or k in allowed}
    host = env.get("PGHOST", "")
    if host != "127.0.0.1" and not (
        os.name == "posix" and host.startswith("/") and "," not in host and Path(host).is_dir()
    ):
        raise RuntimeError("use the local test server")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", env.get("PGDATABASE", "")):
        raise RuntimeError("specify one test database name")
    if not re.fullmatch(r"[0-9]{1,5}", env.get("PGPORT", "")):
        raise RuntimeError("specify one local test port")
    env.update(PGCONNECT_TIMEOUT="5", PGCLIENTENCODING="UTF8")
    return env


class Connection:
    def __init__(self, process):
        self.process = process
        self.send("SET statement_timeout = '15s'; SELECT pg_backend_pid()")
        self.pid = int(self.receive())

    def send(self, sql):
        self.process.stdin.write(sql + ";\n")
        self.process.stdin.flush()

    def receive(self):
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("psql exited before responding")
        return line.strip()

    def expect(self, sql, expected):
        self.send(sql)
        if self.receive() != expected:
            raise RuntimeError("unexpected authorization or write result")

    def wait_for_blocked(self, other):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.send(f"SELECT pg_backend_pid() = ANY(pg_blocking_pids({other.pid}))")
            if self.receive() == "t":
                return
            time.sleep(0.02)
        raise RuntimeError("the second operation did not wait for the first")


@contextmanager
def connection():
    cluster = Path(os.environ["PGDATA"])
    if not cluster.is_absolute() or not (cluster / "PG_VERSION").is_file():
        raise RuntimeError("specify the disposable cluster directory")
    with subprocess.Popen(
        ["psql", "-X", "-qAtw", "-v", "ON_ERROR_STOP=1"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
        env=test_environment(),
    ) as process:
        try:
            client = Connection(process)
            client.send("SHOW data_directory")
            if not cluster.samefile(client.receive()):
                raise RuntimeError("unexpected cluster")
            client.expect("SELECT current_database()", os.environ["PGDATABASE"])
            yield client
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def run():
    business, work, actor, draft = (uuid4() for _ in range(4))
    scope = f"'{business}', 'sales', '{work}'"
    grant = (
        "INSERT INTO strait.work_grants "
        "(actor_id,business_id,purpose,work_id,entry,operation) "
        f"VALUES ('{actor}',{scope},'web','save_draft')"
    )
    check = (
        "BEGIN ISOLATION LEVEL READ COMMITTED; SET LOCAL ROLE strait_app; "
        f"SELECT strait.begin_access('{actor}',{scope},'web','save_draft')"
    )
    revoke = f"DELETE FROM strait.work_grants WHERE actor_id='{actor}' AND work_id='{work}'"
    with connection() as owner, connection() as service:
        owner.expect("SELECT count(*) FROM strait.businesses", "0")
        owner.expect(
            f"BEGIN; INSERT INTO strait.businesses VALUES ('{business}', 'Fixture'); "
            f"INSERT INTO strait.works (business_id,purpose,work_id,objective) VALUES ({scope},'Test'); "
            f"{grant}; COMMIT; SELECT 1", "1",
        )
        service.expect(check, "t")
        owner.send(f"{revoke} RETURNING 1")
        service.wait_for_blocked(owner)
        service.expect(f"INSERT INTO strait.artifacts VALUES ({scope},'{draft}','proposal'); COMMIT; SELECT 1", "1")
        if owner.receive() != "1":
            raise RuntimeError("grant was not revoked")
        owner.expect(f"SELECT count(*) FROM strait.artifacts WHERE artifact_id='{draft}'", "1")
        service.expect(check, "f")
        service.expect("COMMIT; SELECT 1", "1")
        print("PASS: save commits before revocation and cannot resume")

        owner.expect(f"{grant}; BEGIN; {revoke} RETURNING 1", "1")
        service.send(check)
        owner.wait_for_blocked(service)
        owner.expect("COMMIT; SELECT 1", "1")
        if service.receive() != "f":
            raise RuntimeError("access after revocation")
        service.expect(f"SELECT strait.has_access({scope}, 'save_draft')", "f")
        service.expect("COMMIT; SELECT 1", "1")
        owner.expect(f"SELECT count(*) FROM strait.artifacts WHERE business_id='{business}'", "1")
        print("PASS: authorization waits for revocation and is denied")


if __name__ == "__main__":
    run()
