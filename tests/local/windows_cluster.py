"""信頼する本人の Windows で、架空例だけを動かす使い捨て PostgreSQL 16.15。"""
import ctypes
import os
import re
import shutil
import socket
import stat
import subprocess
from contextlib import contextmanager
from pathlib import Path
from secrets import token_hex
from tempfile import mkdtemp


HOST = "127.0.0.1"
OWNER = "strait_lab_owner"
APP = "strait_local"
DATABASE = "strait_lab"
TOOLS = ("postgres", "initdb", "pg_ctl", "psql")


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def system_directory():
    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
    require(0 < length < len(buffer), "Windows のシステムディレクトリが不明です")
    return Path(buffer.value)


def binaries():
    # Windows のプロセス探索がカレントディレクトリを優先しないようにする。
    for part in os.environ["PATH"].split(os.pathsep):
        folder = Path(part.strip('"'))
        if folder.is_absolute() and not folder.drive.startswith("\\\\") and (folder / "psql.exe").is_file():
            return folder.resolve(strict=True)
    raise RuntimeError("PATH に PostgreSQL 16.15 の bin が必要です")


def private_env(system, folder, directory):
    return {"SystemRoot": str(system.parent), "COMSPEC": str(system / "cmd.exe"),
            "PATH": os.pathsep.join((str(folder), str(system))), "LC_ALL": "C",
            "TMP": str(directory), "TEMP": str(directory)}


def execute(argv, env, *, body="", timeout=60):
    # CalledProcessError、TimeoutExpired、復号エラーにコマンドや入出力を添付しない。
    try:
        return subprocess.run(argv, input=body.encode("utf-8"), env=env, capture_output=True,
                              timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise RuntimeError("一時クラスタの処理が終了したことを確認できません") from None


# mkdtemp の保護を維持し、本人所有の新規ルートの DACL だけを変更する。
# 所有者の再設定は行わず、本人の SID だけが空ファイルに継承された段階で再読する。
CHECK_PRIVATE = r"""
$ErrorActionPreference = 'Stop'
$root = $env:LAB_PRIVATE
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User
$kind = [Security.Principal.SecurityIdentifier]
if ($env:LAB_INIT -eq 'yes') {
    $item = Get-Item -LiteralPath $root -Force
    if (!$item.PSIsContainer -or $item.FullName -ine $root -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'directory' }
    $before = Get-Acl -LiteralPath $root
    if ($before.GetOwner($kind) -ne $me) { throw 'owner' }
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    $rule = [Security.AccessControl.FileSystemAccessRule]::new(
        $me, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow')
    $acl.AddAccessRule($rule)
    [IO.Directory]::SetAccessControl($root, $acl)
    foreach ($name in 'initial', 'owner.pass', 'local.pass') {
        [IO.File]::Open([IO.Path]::Combine($root, $name), 'CreateNew', 'Write', 'None').Dispose()
    }
}
$names = @('', 'initial', 'owner.pass', 'local.pass')
if ($env:LAB_LOG -eq 'yes') { $names += 'postgres.log' }
foreach ($name in $names) {
    $file = [IO.Path]::Combine($root, $name)
    $item = Get-Item -LiteralPath $file -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'link' }
    $acl = Get-Acl -LiteralPath $file
    $rules = @($acl.GetAccessRules($true,$true,$kind))
    if ($acl.GetOwner($kind) -ne $me -or $rules.Count -ne 1 -or
        $rules[0].IdentityReference -ne $me -or $rules[0].AccessControlType -ne 'Allow' -or
        $rules[0].FileSystemRights -ne 'FullControl') { throw 'acl' }
    if (!$name -and (!$acl.AreAccessRulesProtected -or [int]$rules[0].InheritanceFlags -ne 3)) { throw 'root' }
}
if ($env:LAB_PROCESS) {
    $server = Get-Process -Id ([int]$env:LAB_PROCESS)
    $start = ([DateTimeOffset]$server.StartTime).ToUnixTimeSeconds()
    if ($server.Path -ine $env:LAB_EXECUTABLE -or
        [Math]::Abs($start - [long]$env:LAB_START) -gt 10) { throw 'identity' }
}
'verified'
"""


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        probe.bind((HOST, 0))
        port = probe.getsockname()[1]
        require(1024 <= port <= 65535, "一時ポートを確保できません")
        return str(port)


def config(port, name, track_commits):
    require(re.fullmatch("[1-9][0-9]{3,4}", port) and 1024 <= int(port) <= 65535
            and re.fullmatch("[a-f0-9]{32}", name), "一時クラスタの識別子が不正です")
    return f"""listen_addresses = '{HOST}'
unix_socket_directories = ''
port = {port}
cluster_name = '{name}'
track_commit_timestamp = {'on' if track_commits else 'off'}
password_encryption = 'scram-sha-256'
log_statement = 'none'
log_min_error_statement = panic
log_error_verbosity = terse
log_parameter_max_length = 0
log_parameter_max_length_on_error = 0
"""


def authorization():
    return "".join(f"host {db} {role} {HOST}/32 scram-sha-256\n"
                   for db, role in (("postgres", OWNER), (DATABASE, OWNER), (DATABASE, APP)))


def protected_login(password):
    require(re.fullmatch("[0-9a-f]{64}", password), "業務用の資格が不正です")
    # psql 16 の拡張問い合わせで渡す。動的な DDL はこの取引中だけログを抑え、
    # SQL 本文・結果・端末の履歴に値を残さない。
    return f"""
        SET LOCAL log_min_messages = panic;
        SELECT set_config('strait.disposable', $1, true) IS NOT NULL \\bind '{password}' \\g
        DO $$ BEGIN
            EXECUTE format('ALTER ROLE strait_local LOGIN PASSWORD %L',
                           current_setting('strait.disposable'));
        END $$;
    """


def query_variable(value):
    """psql の -v を UTF-8 で渡す。引用符や改行をメタコマンドに解釈させない。"""
    name, assigned, text = value.partition("=")
    require(re.fullmatch("[a-z_][a-z_0-9]*", name) and "\0" not in text, "試験変数が不正です")
    if not assigned:
        return f"\\unset {name}\n"
    encoded = text.encode("utf-8").hex()
    return f"""SELECT convert_from(decode($1,'hex'),'UTF8') AS "{name}" \\bind '{encoded}' \\gset
"""


class _LogProblem(RuntimeError):
    """検査した内容を含めず、検出と未確認を区別する。"""

    def __init__(self, detected):
        self.reason = "DB ログへの資格混入を検出しました。" if detected else "DB ログの資格検査が未確認です。"
        super().__init__(self.reason)


def ensure_private_log(log, secrets):
    if log is not None and any(value and value in log for value in secrets):
        raise _LogProblem(True)
    if log is None or not all(secrets):
        raise _LogProblem(False)


def read_checked_file(file):
    # 実体・所有を確認した後の内容読取だけが対象。空のログと読取不能を区別する。
    try:
        return file.read_bytes()
    except OSError:
        return None


def local_file(path):
    info = path.lstat()
    require(not (info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            and stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "一時ファイルの実体が不明です")
    return path


def identity(folder):
    info = folder.lstat()
    require(stat.S_ISDIR(info.st_mode) and not (info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            and info.st_ino and folder.resolve(strict=True) == folder, "一時フォルダーの実体が不明です")
    return info.st_dev, info.st_ino


INITIALIZATION_FAILED = "一時クラスタの初期化・起動に失敗しました。"
CLEANUP_UNCONFIRMED = "一時クラスタの終了・片付けが未確認です。本人の一時領域を確認してください"


class WindowsCluster:
    def __init__(self, directory, system, folder):
        self.directory = directory
        self.data = directory / "cluster"
        self.root_id = identity(directory)
        self.system, self.folder = system, folder
        self.env = private_env(system, folder, directory)
        self.starting = False
        self.server = None
        self.closed = False
        self.log_problem = ""

    def verify_access(self, *, create=False, process=None, log=False):
        require(identity(self.directory) == self.root_id, "クラスタの親が入れ替わりました")
        ps = self.system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        env = {**self.env, "LAB_PRIVATE": str(self.directory)}
        if create:
            env["LAB_INIT"] = "yes"
        if log:
            env["LAB_LOG"] = "yes"
        if process:
            env.update(LAB_EXECUTABLE=str(self.folder / "postgres.exe"),
                       LAB_PROCESS=process[0], LAB_START=process[1])
        result = execute([ps, "-NoProfile", "-NonInteractive", "-Command", CHECK_PRIVATE], env, timeout=20)
        require(result.returncode == 0 and result.stdout.strip() == b"verified", "本人専用の ACL またはプロセスが不明です")
        require(identity(self.directory) == self.root_id, "確認中にクラスタの親が入れ替わりました")

    def tool(self, name):
        return local_file(self.folder / (name + ".exe"))

    def versions(self, names):
        for name in names:
            result = execute([self.tool(name), "--version"], self.env, timeout=10)
            require(not result.returncode and result.stdout.strip().endswith(b" (PostgreSQL) 16.15"),
                    "同一の PostgreSQL 16.15 が必要です")

    def initialize(self, track_commits):
        # postmaster.pid のパス表現は DB の文字コード指定だけでは決まらない。
        require(str(self.data).isascii(), "本人専用の一時先を ASCII 文字だけのパスに指定してください")
        self.verify_access(create=True)
        self.versions(TOOLS)
        self.port, self.name = free_port(), token_hex(16)
        owner = token_hex(32)
        self.password = token_hex(32)
        require(self.password != owner, "資格の発行に失敗しました")

        def write(name, text):
            file = local_file(self.directory / name)
            require(not file.stat().st_size, "資格ファイルは新規に作成してください")
            file.write_bytes(text.encode("ascii"))

        write("initial", owner + "\n")
        write("owner.pass", "".join(f"{HOST}:{self.port}:{db}:{OWNER}:{owner}\n"
                                    for db in ("postgres", DATABASE)))
        write("local.pass", f"{HOST}:{self.port}:{DATABASE}:{APP}:{self.password}\n")
        result = execute([self.tool("initdb"), "-D", self.data, "-U", OWNER, "--locale=C", "--encoding=UTF8",
                          "--auth=scram-sha-256", "--pwfile=" + str(self.directory / "initial")], self.env)
        require(not result.returncode, "隔離 DB を初期化できません")
        self.data_id = identity(self.data)
        local_file(self.data / "pg_hba.conf").write_bytes(authorization().encode("ascii"))
        with local_file(self.data / "postgresql.conf").open("ab") as stream:
            stream.write(b"\n" + config(self.port, self.name, track_commits).encode("ascii"))
        self.verify_access()
        self.start()
        self.server = self.process()
        self.verify_access(process=self.server)
        self.sql("CREATE DATABASE strait_lab;", bootstrap=True)
        self.sql("SELECT 1;")

    def start(self):
        # 版確認後に実行先が変わっていたら、未起動のまま回収する。
        try:
            argv = [self.tool("pg_ctl"), "-D", self.data, "-l", self.directory / "postgres.log", "-w", "start"]
        except Exception:
            raise RuntimeError("起動用の pg_ctl を確認できません") from None

        # postgres にパイプを継承させず、診断は本人専用のログだけに残す。
        self.starting = True
        try:
            child = subprocess.Popen(argv, env=self.env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as exc:
            # Popen は生成後のハンドル処理でも失敗し得る。実行先なし・アクセス拒否・
            # 形式不正・昇格要求で起動を拒否されたときだけ未起動に戻す。
            if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (2, 3, 5, 193, 740):
                self.starting = False
            raise RuntimeError("起動用の pg_ctl を実行できません") from None

        try:
            with child:
                try:
                    code = child.wait(timeout=80)
                except BaseException:
                    # 旧 run と同様、この管理子だけを終了し、with を抜けるときに回収する。
                    child.kill()
                    raise
        except Exception:
            raise RuntimeError("起動用の pg_ctl の終了を確認できません") from None
        require(not code, "隔離 DB が起動しません")

    def control(self, *args):
        return execute([self.tool("pg_ctl"), "-D", self.data, *args], self.env, timeout=80)

    def process(self):
        require(not self.closed and self.starting and identity(self.directory) == self.root_id
                and identity(self.data) == self.data_id, "クラスタの実体が変わりました")
        lines = local_file(self.data / "postmaster.pid").read_text(encoding="utf-8").splitlines()
        require(len(lines) >= 4 and re.fullmatch("[1-9][0-9]*", lines[0]) and lines[2].isdigit()
                and Path(lines[1]) == self.data and lines[3] == self.port, "起動情報が一致しません")
        return lines[0], lines[2]

    def client(self, *, bootstrap=False, app=False):
        require(self.process() == self.server and not (bootstrap and app), "一時クラスタが一致しません")
        password_file = local_file(self.directory / ("local.pass" if app else "owner.pass"))
        return {**self.env, "PGHOST": HOST, "PGPORT": self.port, "PGUSER": APP if app else OWNER,
                "PGDATABASE": "postgres" if bootstrap else DATABASE, "PGPASSFILE": str(password_file),
                "PGREQUIREAUTH": "scram-sha-256", "PGSSLMODE": "disable", "PGGSSENCMODE": "disable",
                "PGCONNECT_TIMEOUT": "5", "PGCLIENTENCODING": "UTF8", "PSQL_HISTORY": "NUL"}

    def application(self):
        # 業務子の TCP 接続に必要な SystemRoot だけをシステム API の結果から渡す。
        return {"SystemRoot": str(self.system.parent), "STRAIT_LAB_PORT": self.port,
                "STRAIT_LAB_PASSWORD": self.password, "STRAIT_LAB_CLUSTER": self.name}

    def check_sql(self, *, bootstrap=False, app=False):
        # 別のセッションで調べた結果に依存せず、実際に SQL を実行する接続で検証する。
        # data_directory の照会は管理者だけに限定する。
        location = ""
        if not app:
            encoded = self.data.as_posix().encode("utf-8").hex()
            location = f"""AND replace(current_setting('data_directory'),chr(92),'/')
                           = convert_from(decode('{encoded}','hex'),'UTF8')"""
        return f"""
            SELECT (current_setting('server_version_num') = '160015'
                AND current_setting('cluster_name') = '{self.name}'
                AND inet_server_addr() = inet '{HOST}' AND inet_server_port() = {self.port}
                AND current_database() = '{"postgres" if bootstrap else DATABASE}'
                AND session_user = '{APP if app else OWNER}' AND current_user = '{APP if app else OWNER}'
                AND abs(extract(epoch from pg_postmaster_start_time()) - {self.server[1]}) < 10
                {location}) IS TRUE AS lab_verified \\gset
            \\if :lab_verified
            \\else
                SELECT 1/0;
            \\endif
        """

    @contextmanager
    def session(self, psql_dialog, *variables):
        """同じ psql の照合に成功してから、変数と試験用 SQL の入力を許す。"""
        setup = "".join(query_variable(value) for value in variables)
        try:
            env = self.client()
            argv = [self.tool("psql"), "-XwqAt", "-v", "ON_ERROR_STOP=1"]
        except (OSError, subprocess.SubprocessError, ValueError):
            raise RuntimeError("一時クラスタの対話接続を開けません") from None
        with psql_dialog(argv, env) as session:
            # ON_ERROR_STOP により照合失敗時は合図の SELECT に到達しない。
            try:
                session.send(self.check_sql() + "SELECT 'lab_verified';")
                require(session.receive(10) == "lab_verified", "一時クラスタの照合に失敗しました")
                if setup:
                    session.send(setup)
            except (OSError, RuntimeError, ValueError):
                raise RuntimeError("一時クラスタの対話接続を確認できません") from None
            yield session

    def sql(self, command, *args, reject=False, bootstrap=False):
        app, file, variables, options = False, None, [], []
        require(len(args) % 2 == 0, "psql の引数が不正です")
        for key, value in zip(args[::2], args[1::2]):
            if key == "-U" and value == APP:
                app = True
            elif key == "-f" and not file and not command:
                file = Path(value)
                require(file.parts[:2] in (("db", "fixtures"), ("db", "migrations"))
                        and ".." not in file.parts and file.suffix == ".sql", "試験 SQL の対象外です")
            elif key == "-v" and value == "VERBOSITY=sqlstate":
                options.extend((key, value))
            elif key == "-v":
                variables.append(query_variable(value))
            else:
                raise ValueError("一時クラスタの接続先は指定できません")
        env = self.client(app=app, bootstrap=bootstrap)
        argv = [self.tool("psql"), "-XwqAt", "-v", "ON_ERROR_STOP=1", *options, "-f", "-"]
        if file:
            argv.extend(("-f", file))
        body = self.check_sql(app=app, bootstrap=bootstrap) + "".join(variables) + command
        result = execute(argv, env, body=body)
        if reject:
            require(result.returncode == 3 and reject.encode() in result.stderr, "期待した理由で拒否されませんでした")
        elif result.returncode:
            # 比較の登録側が区別する SQLSTATE だけ残す。値・文・引数・出力は返さない。
            state = re.search(rb"\b(P0001|23505|23503)\s*$", result.stderr)
            raise subprocess.CalledProcessError(result.returncode, ["psql"],
                                                stderr=state[1].decode() if state else "")
        if file == Path("db/fixtures/contacts.sql") and not result.returncode:
            # 準備方法によらず、初期ロールの作成が確定してからパスワードを発行する。
            self.sql("BEGIN;\n" + protected_login(self.password) + "COMMIT;")
        # バイト列で回収した psql の行末を、Lab.sql のテキスト読取と揃える。
        return result.stdout.decode("utf-8").replace("\r\n", "\n").strip()

    def archive_prefix(self, name):
        tools = ("pg_dump", "pg_restore")
        self.versions(tools)
        checked = {}
        for tool in tools:
            path = self.tool(tool)
            require(path.is_absolute() and Path(shutil.which(tool + ".exe") or "") == path
                    and not Path(tool + ".exe").exists(), "復元用ツールの場所が異なります")
            checked[tool] = path
        self.sql("SELECT 1;")
        # pg_restore は -d なしでは SQL 出力モードになる。接続資格は環境だけで渡す。
        return [checked[name], "-w", "-d", DATABASE]

    def check_stopped_log(self):
        self.verify_access(log=True)
        initial = local_file(self.directory / "initial")
        local_file(self.directory / "owner.pass")
        local_file(self.directory / "local.pass")
        log = local_file(self.directory / "postgres.log")
        owner = (read_checked_file(initial) or b"").strip()
        try:
            ensure_private_log(read_checked_file(log), (owner, self.password.encode("ascii")))
        except _LogProblem as issue:
            self.log_problem = issue.reason

    def close_report(self):
        status = "一時クラスタを回収しました。" if self.closed else CLEANUP_UNCONFIRMED
        return self.log_problem + status

    def close(self):
        require(not self.closed and identity(self.directory) == self.root_id, "一時クラスタを保留します")
        if self.starting:
            current = self.process()
            require(self.server is None or self.server == current, "別のプロセスのため停止しません")
            self.verify_access(process=current)
            require(self.control("status").returncode == 0 and self.process() == current, "終了対象が不明です")
            stopped = self.control("-m", "fast", "-w", "stop")
            require(not stopped.returncode and self.control("status").returncode == 3
                    and not (self.data / "postmaster.pid").exists(), "終了未確認のため一時クラスタを残します")
            self.check_stopped_log()
        # 内容検査の不合格だけでは回収を妨げない。削除直前にも対象を再確認する。
        try:
            require(identity(self.directory) == self.root_id, "一時フォルダーの変更を検出しました")
            if hasattr(self, "data_id"):
                require(identity(self.data) == self.data_id, "一時クラスタの変更を検出しました")
            shutil.rmtree(self.directory)
        except (OSError, RuntimeError, ValueError):
            raise RuntimeError(self.close_report()) from None
        self.closed = True
        if self.log_problem:
            raise RuntimeError(self.close_report())


@contextmanager
def windows_cluster(track_commits=False):
    system, folder = system_directory(), binaries()
    try:
        directory = mkdtemp(prefix="strait-local-")
    except Exception:
        raise RuntimeError("一時クラスタ用のフォルダーを作成できませんでした。") from None
    try:
        cluster = WindowsCluster(Path(directory), system, folder)
    except Exception:
        # 作成後も実体を確定できるまでは、パスから対象を推定して削除しない。
        raise RuntimeError(INITIALIZATION_FAILED + CLEANUP_UNCONFIRMED) from None
    initialized = False
    try:
        cluster.initialize(track_commits)
        initialized = True
        yield cluster
    finally:
        try:
            cluster.close()
        except (OSError, RuntimeError, ValueError):
            message = cluster.close_report()
            if not initialized:
                message = INITIALIZATION_FAILED + message
            raise RuntimeError(message) from None
