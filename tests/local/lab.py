"""架空例専用の隔離クラスタと HTTP 入口。リポジトリのルートから実行する。"""
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from secrets import token_hex
from subprocess import PIPE, CalledProcessError, Popen, TimeoutExpired, run
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from pipe_lines import read_line

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "db/tests"))
try:
    from access_concurrency import psql_dialog
finally:
    sys.path.pop(0)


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


class ComparisonDenied(Exception):
    """閲覧許可や登録条件を確認できなかった。"""


class Lab:
    def __init__(self, directory, binaries, *, windows=None):
        self.path = Path(binaries).resolve()
        self.directory = Path(directory)
        self.data = self.directory / "cluster"
        self.windows = windows
        if windows is None:
            if os.name == "nt":
                raise RuntimeError("Windows では専用の一時クラスタが必要です")
            self.pg = {"PATH": os.environ["PATH"], "PGHOST": str(directory), "PGPORT": "5432",
                       "PGDATABASE": "strait_lab", "PGUSER": "strait_lab_owner",
                       "PGCLIENTENCODING": "UTF8", "LC_ALL": "C"}
            connection = {"STRAIT_SOCKET": str(directory)}
        else:
            if self.directory != windows.directory:
                raise RuntimeError("別の一時クラスタは使用できません")
            self.pg = windows.client()
            connection = windows.application()
        self.scope = {**connection, "STRAIT_BUSINESS_ID": SCOPE["business_id"],
                      "STRAIT_WORK_ID": SCOPE["work_id"]}
        self.mcp_env = {**self.scope, "STRAIT_MCP_ACTOR": uid(27)}

    def clone(self):
        """同じ隔離 DB に、別の業務目的を指定できる新しい入口を作る。"""
        return Lab(self.directory, self.path, windows=self.windows)

    def psql_session(self, *variables):
        """ロックを保持しながら別の接続と待ち合わせる管理用 psql。"""
        if self.windows is not None:
            if self.data != self.windows.data or self.pg != self.windows.client():
                raise RuntimeError("一時クラスタの接続先が変わりました")
            return self.windows.session(psql_dialog, *variables)
        options = [arg for value in variables for arg in ("-v", value)]
        return psql_dialog(["psql", "-XwqAt", "-v", "ON_ERROR_STOP=1", *options], self.pg)

    def sql(self, command, *args, reject=False):
        if self.windows is not None:
            return self.windows.sql(command, *args, reject=reject)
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
        # 競合した資料の有無や内容、SQL とその引数を端末に出さない。
        options = () if reject else ("-v", "VERBOSITY=sqlstate")
        try:
            status = self.sql("", *options, "-v", "packet=" + validated.stdout.strip(), "-v", "web=" + uid(26),
                              "-f", "db/fixtures/import.sql", reject=reject)
        except CalledProcessError as error:
            if error.returncode == 3 and (error.stderr or "").strip().endswith(("P0001", "23505", "23503")):
                raise ComparisonDenied("比較の登録条件を確認できません。資料と許可を再確認してください。") from None
            raise RuntimeError("比較の登録に失敗しました。") from None
        if status == "denied":
            raise ComparisonDenied("閲覧許可を確認できないため、比較の登録を中止しました。")

    def prepare(self, before_sales, *, seed_sales=True):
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
        if seed_sales:
            self.ingest(packet())

    @contextmanager
    def http(self):
        self.token = token_hex(32)
        env = {**self.scope, "STRAIT_WEB_ACTOR": uid(26), "STRAIT_WEB_TOKEN": self.token}
        with Popen([self.path / "strait-local"], env=env, stdout=PIPE, text=True) as proc:
            try:
                self.url = read_line(proc.stdout, 15, "HTTP 起動待ち")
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
def empty_cluster(binaries, *, track_commits=False):
    if os.name == "nt":
        from windows_cluster import windows_cluster

        with windows_cluster(track_commits) as cluster:
            yield Lab(cluster.directory, binaries, windows=cluster)
        return
    with TemporaryDirectory(prefix="strait-local-", dir="/tmp") as directory:
        lab = Lab(directory, binaries)
        data = directory + "/cluster"
        run(["initdb", "-D", data, "-U", lab.pg["PGUSER"], "--locale=C", "--encoding=UTF8", "--auth-local=trust",
             "--auth-host=reject"], env=lab.pg, check=True, stdout=PIPE)
        ctl = ["pg_ctl", "-D", data, "-w"]
        tracking = " -c track_commit_timestamp=on" if track_commits else ""
        run([*ctl, "-o", f"-h '' -k {directory} -p 5432{tracking}", "-l", directory + "/postgres.log",
             "start"], env=lab.pg, check=True)
        try:
            run(["createdb", "strait_lab"], env=lab.pg, check=True)
            yield lab
        finally:
            run([*ctl, "-m", "fast", "stop"], env=lab.pg, check=True)


@contextmanager
def laboratory(binaries, before_sales=None, *, seed_sales=True, track_commits=False):
    with empty_cluster(binaries, track_commits=track_commits) as lab:
        lab.prepare(before_sales, seed_sales=seed_sales)
        yield lab
