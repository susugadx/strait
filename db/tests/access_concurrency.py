"""使い捨てクラスタで、保存と撤回のどちらが先でも許諾が一貫することを調べる。"""

import os
import re
import subprocess
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Thread
from uuid import uuid4


def test_environment(source=None):
    # 接続サービスや別の hostaddr、既存の起動オプションを子に引き継がない。
    allowed = {"PGHOST", "PGPORT", "PGUSER", "PGDATABASE", "PGPASSWORD", "PGPASSFILE"}
    if source is None:
        source = os.environ
    env = {k: v for k, v in source.items() if not k.upper().startswith("PG") or k in allowed}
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


class _Reply:
    """psql の一行は長い JSON も含む。期限と改行で完了を判定する。"""

    def __init__(self, stream):
        self.line = None
        self.reader = Thread(target=self._read, args=(stream,), daemon=True)

    def _read(self, stream):
        try:
            line = stream.readline()
        except (OSError, ValueError):
            return
        if line.endswith("\n"):
            self.line = line.strip()
            self.finished = time.monotonic()

    def wait(self, timeout):
        deadline = time.monotonic() + timeout
        self.reader.start()
        self.reader.join(max(0, deadline - time.monotonic()))
        if self.reader.is_alive() or self.line is None or self.finished > deadline:
            raise RuntimeError("incomplete or late psql reply")
        return self.line


class _Dialog:
    def __init__(self, process):
        self._process = process
        self.stdin = process.stdin
        self._output = process.stdout
        self._pending = None

    def close(self):
        if self._output is not None:
            self._output = None
            with suppress(OSError):
                self.stdin.close()

    def send(self, text):
        if self._output is None:
            raise RuntimeError("psql session closed")
        try:
            print(text, file=self.stdin, flush=True)
        except (OSError, ValueError):
            self.close()
            raise RuntimeError("psql input failed") from None

    def receive(self, timeout=None):
        if self._output is None:
            raise RuntimeError("psql session closed")
        self._pending = _Reply(self._output)
        try:
            line = self._pending.wait(15 if timeout is None else timeout)
        except (OSError, RuntimeError, ValueError):
            # 期限後に続きが届いても再読・再送は許可しない。
            self.close()
            raise RuntimeError("psql reply unavailable") from None
        self._pending = None
        return line

    def wait(self, timeout):
        return self._process.wait(timeout=timeout)

    def finish(self):
        self.close()
        try:
            self.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        # 子がパイプを閉じてから、保留中の読取を回収する。
        if self._pending is not None and self._pending.reader.is_alive():
            self._pending.reader.join()


@contextmanager
def psql_dialog(argv, env):
    try:
        child = subprocess.Popen(
            argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        raise RuntimeError("could not open psql session") from None
    with child:
        dialog = _Dialog(child)
        try:
            yield dialog
        finally:
            dialog.finish()


class Connection:
    def __init__(self, dialog):
        self._dialog = dialog
        self.send("SET statement_timeout = '15s'; SELECT pg_backend_pid()")
        pid = self.receive()
        if not re.fullmatch(r"[1-9][0-9]*", pid):
            raise RuntimeError("unexpected backend pid")
        self.pid = int(pid)

    def send(self, sql):
        self._dialog.send(sql + ";")

    def receive(self, timeout=None):
        return self._dialog.receive(timeout)

    def expect(self, sql, expected):
        self.send(sql)
        if self.receive() != expected:
            raise RuntimeError("unexpected authorization or write result")

    def wait_for_blocked(self, other):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.send(f"SELECT pg_backend_pid() = ANY(pg_blocking_pids({other.pid}))")
            if self.receive(max(0, deadline - time.monotonic())) == "t":
                return
            time.sleep(0.02)
        raise RuntimeError("the second operation did not wait for the first")


@contextmanager
def connection(lab=None):
    cluster = Path(os.environ["PGDATA"]) if lab is None else lab.data
    if not cluster.is_absolute() or not (cluster / "PG_VERSION").is_file():
        raise RuntimeError("specify the disposable cluster directory")
    if lab is not None and lab.windows is not None:
        # Windows は業務の SQL や PID 取得の前に、このセッションで接続先を照合する。
        with lab.psql_session() as dialog:
            yield Connection(dialog)
        return
    env = test_environment(None if lab is None else lab.pg)
    with psql_dialog(["psql", "-X", "-qAtw", "-v", "ON_ERROR_STOP=1"], env) as dialog:
        client = Connection(dialog)
        client.send("SHOW data_directory")
        if not cluster.samefile(client.receive()):
            raise RuntimeError("unexpected cluster")
        client.expect("SELECT current_database()", env["PGDATABASE"])
        yield client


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
