"""架空例専用の隔離クラスタと HTTP 入口。リポジトリのルートから実行する。"""
import json
import os
from contextlib import contextmanager
from pathlib import Path
from secrets import token_hex
from select import select
from subprocess import PIPE, Popen, TimeoutExpired, run
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


def fixture(name):
    path = Path("crates/strait-contract/tests/fixtures") / (name + ".json")
    return json.loads(path.read_text(encoding="utf-8"))


def uid(n):
    return f"00000000-0000-4000-8000-{n:012x}"


SCOPE = fixture("read_work.request")["scope"]
OTHER = uid(22)


def packet(correction=False):
    data = {
        "run_id": uid(40), "recorded_at": "2026-12-16T02:00:00Z",
        "input": fixture("request_research.request"),
        "candidates": fixture("read_work.response")["result"]["candidates"],
    }
    if correction:
        data.update(run_id=uid(41), recorded_at="2026-12-17T02:00:00Z")
        data["input"]["request_id"] = uid(42)
        blue, green = data["candidates"]
        blue.update(candidate_id=uid(43), proposal_basis="訂正後の案内には窓口予約の記載がある。",
                    checked_at="2026-12-17T01:30:00Z")
        blue["evidence"][0]["source"]["revision"] = 2
        blue["evidence"][0]["acquired_at"] = "2026-12-17T01:00:00Z"
        green.update(candidate_id=uid(44), name=blue["name"])
    return data


class Lab:
    def __init__(self, directory, binaries):
        self.path = Path(binaries).resolve()
        self.pg = {"PATH": os.environ["PATH"], "PGHOST": directory, "PGPORT": "5432",
                   "PGDATABASE": "strait_lab", "PGUSER": "strait_lab_owner",
                   "PGCLIENTENCODING": "UTF8", "LC_ALL": "C"}
        self.scope = {"STRAIT_SOCKET": directory, "STRAIT_BUSINESS_ID": SCOPE["business_id"],
                      "STRAIT_WORK_ID": SCOPE["work_id"]}
        self.mcp_env = {**self.scope, "STRAIT_MCP_ACTOR": uid(27)}

    def sql(self, command, *args, reject=False):
        result = run(["psql", "-XwqAt", "-v", "ON_ERROR_STOP=1", *args], env=self.pg,
                     input=command, encoding="utf-8", stdout=PIPE, stderr=PIPE if reject or "VERBOSITY=sqlstate" in args else None,
                     check=not reject)
        if reject and (result.returncode != 3 or reject not in result.stderr):
            raise RuntimeError("期待した理由で取込が拒否されなかった")
        return result.stdout.strip()

    def ingest(self, data, reject=False):
        validated = run([self.path / "strait-local", "--check-fixture"], env={},
                        input=json.dumps(data), encoding="utf-8", stdout=PIPE, stderr=PIPE)
        if validated.returncode:
            if reject == "invalid fixture" and 'invalid fixture' in validated.stderr:
                return
            raise ValueError("読取条件を満たさない取込")
        self.sql("", "-v", "packet=" + validated.stdout.strip(), "-f", "db/fixtures/import.sql",
                 reject=reject)

    def prepare(self, before_sales):
        for migration in sorted(Path("db/migrations").glob("*.sql")):
            if migration.name == "0005_sales.sql":
                self.sql("", "-v", "business=" + SCOPE["business_id"], "-v", "other=" + OTHER,
                         "-v", "work=" + SCOPE["work_id"], "-v", "web=" + uid(26),
                         "-v", "mcp=" + self.mcp_env["STRAIT_MCP_ACTOR"], "-f", "db/fixtures/setup.sql")
                if before_sales:
                    before_sales(self)
            self.sql("", "-f", str(migration))
        self.sql("", "-f", "db/fixtures/contacts.sql")
        self.sql("", "-f", "db/fixtures/actions.sql")
        self.sql("", "-f", "db/fixtures/outcomes.sql")
        self.sql("INSERT INTO strait_lab.record_grants SELECT grant_id FROM strait.work_grants "
                 "WHERE actor_id=:'web' AND entry='web' AND operation='read_work';", "-v", "web=" + uid(26))
        self.ingest(packet())

    @contextmanager
    def http(self):
        self.token = token_hex(32)
        env = {**self.scope, "STRAIT_WEB_ACTOR": uid(26), "STRAIT_WEB_TOKEN": self.token}
        with Popen([self.path / "strait-local"], env=env, stdout=PIPE, text=True) as proc:
            try:
                if not select([proc.stdout], [], [], 15)[0]:
                    raise TimeoutError("HTTP 起動待ち")
                self.url = proc.stdout.readline().strip()
                if not self.url.startswith("http://127.0.0.1:"):
                    raise RuntimeError("ローカル入口が起動しなかった")
                yield self
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except TimeoutExpired:
                    proc.kill()

    def post(self, path, body, status=200, **headers):
        base = {"Content-Type": "application/json", "Authorization": "Bearer " + self.token}
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        req = Request(self.url + "/api/" + path, data, {**base, **headers})
        try:
            result = build_opener(ProxyHandler({})).open(req, timeout=16)
        except HTTPError as exc:
            result = exc
        with result:
            if result.status != status or result.headers.get("cache-control") != "no-store":
                raise RuntimeError(f"応答の検査に失敗 {path} {result.status}")
            return json.load(result)


@contextmanager
def empty_cluster(binaries):
    with TemporaryDirectory(prefix="strait-local-", dir="/tmp") as directory:
        lab = Lab(directory, binaries)
        data = directory + "/cluster"
        run(["initdb", "-D", data, "-U", lab.pg["PGUSER"], "--locale=C", "--encoding=UTF8", "--auth-local=trust",
             "--auth-host=reject"], env=lab.pg, check=True, stdout=PIPE)
        ctl = ["pg_ctl", "-D", data, "-w"]
        run([*ctl, "-o", f"-h '' -k {directory} -p 5432", "-l", directory + "/postgres.log",
             "start"], env=lab.pg, check=True)
        try:
            run(["createdb", "strait_lab"], env=lab.pg, check=True)
            yield lab
        finally:
            run([*ctl, "-m", "fast", "stop"], env=lab.pg, check=True)


@contextmanager
def laboratory(binaries, before_sales=None):
    with empty_cluster(binaries) as lab:
        lab.prepare(before_sales)
        yield lab
