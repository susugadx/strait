"""実 DB や資格は作らず、Windows の ACL だけは実際の空ファイルで確かめる。"""
import re
import subprocess
import traceback
import unittest
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import exploration_recovery
import lab
import recovery
import windows_cluster as pg


APP_SECRET = "a1" * 32
ADMIN_SECRET = "b2" * 32


def response(code=0, out=b"", err=b""):
    return subprocess.CompletedProcess(["psql"], code, stdout=out, stderr=err)


@unittest.skipUnless(pg.os.name == "nt", "Windows の保護された一時ディレクトリだけが対象")
class PrivateDirectoryTests(unittest.TestCase):
    def test_disposable_directory_acl(self):
        # 実入口と同じ mkdtemp の初期 DACL を維持して起動する。
        system = pg.system_directory()
        directory = Path(pg.mkdtemp(prefix="strait-架空 (acl) "))
        cluster = pg.WindowsCluster(directory, system, system)
        try:
            cluster.verify_access(create=True)
            cluster.verify_access()
            self.assertEqual({p.name: pg.local_file(p).stat().st_size for p in directory.iterdir()},
                             {"initial": 0, "owner.pass": 0, "local.pass": 0})
        finally:
            cluster.close()
        self.assertFalse(directory.exists())


class ClusterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path("private")
        self.system = Path("windows/system32")
        self.folder = Path("pgsql/bin")
        self.mock(pg, "identity", return_value=(10, 20))
        self.mock(pg, "local_file", side_effect=lambda file: file)
        self.mock(pg, "free_port", return_value="54321")
        self.remove = self.mock(pg.shutil, "rmtree")
        self.run = self.mock(subprocess, "run", return_value=response())
        self.launch = self.mock(subprocess, "Popen")
        self.launch.return_value.wait.return_value = 0
        self.server = pg.WindowsCluster(self.root, self.system, self.folder)
        self.server.port = "54321"
        self.server.name = "f" * 32
        self.server.password = APP_SECRET
        self.server.starting = True
        self.server.server = ("2500", "1798155919")
        self.server.process = Mock(return_value=self.server.server)
        self.lab = lab.Lab(self.root, "bin", windows=self.server)

    def mock(self, target, name, **kwargs):
        p = patch.object(target, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def test_only_disposable_scram_endpoints(self):
        self.assertEqual(pg.authorization().splitlines(), [
            "host postgres strait_lab_owner 127.0.0.1/32 scram-sha-256",
            "host strait_lab strait_lab_owner 127.0.0.1/32 scram-sha-256",
            "host strait_lab strait_local 127.0.0.1/32 scram-sha-256",
        ])
        for port in ("1024", "65535"):
            conf = pg.config(port, self.server.name, True)
            self.assertIn("listen_addresses = '127.0.0.1'", conf)
            self.assertIn("track_commit_timestamp = on", conf)
            self.assertIn("log_parameter_max_length_on_error = 0", conf)
            self.assertIn("log_min_error_statement = panic", conf)
        for bad in ("0", "1023", "65536", "01024", "-1234", "1234\n"):
            with self.assertRaises(RuntimeError):
                pg.config(bad, self.server.name, False)
        with self.assertRaises(RuntimeError):
            pg.config("54321", self.server.name + "'", False)

    def test_management_and_business_are_separate(self):
        with patch.dict(pg.os.environ, {"PGHOSTADDR": "example", "PGPASSWORD": ADMIN_SECRET,
                                       "PGSERVICE": "other", "SECRET": ADMIN_SECRET,
                                       "SystemRoot": "untrusted", "STRAIT_SOCKET": "other"}):
            env = self.server.client()
            clone = self.lab.clone()
        self.assertEqual(env["PGREQUIREAUTH"], "scram-sha-256")
        self.assertEqual(env["PGSSLMODE"], "disable")
        self.assertEqual(env["PGGSSENCMODE"], "disable")
        self.assertEqual(env["PSQL_HISTORY"], "NUL")
        self.assertEqual(env["PGHOST"], "127.0.0.1")
        self.assertEqual(env["PGDATABASE"], "strait_lab")
        self.assertEqual(env["PGUSER"], "strait_lab_owner")
        self.assertFalse({"PGHOSTADDR", "PGPASSWORD", "PGSERVICE", "SECRET"} & env.keys())
        self.assertNotIn(ADMIN_SECRET, repr(env))
        self.assertNotIn(APP_SECRET, repr(env))
        self.assertEqual(clone.data, self.root / "cluster")
        self.assertEqual(clone.pg, env)
        self.assertIsNot(clone.scope, self.lab.scope)
        for values in (self.lab.scope, self.lab.mcp_env, clone.scope, clone.mcp_env):
            self.assertEqual(values["SystemRoot"], str(self.system.parent))
            self.assertEqual(set(values) & set(env), {"SystemRoot"})
            self.assertFalse({"SECRET", "PGHOSTADDR", "PGPASSWORD", "PGSERVICE", "STRAIT_SOCKET"} & values.keys())
            self.assertNotIn(ADMIN_SECRET, repr(values))
            self.assertEqual(values["STRAIT_LAB_CLUSTER"], self.server.name)
            self.assertEqual(values["STRAIT_LAB_PASSWORD"], APP_SECRET)
            self.assertEqual(values["STRAIT_LAB_PORT"], "54321")
        with self.assertRaises(RuntimeError):
            lab.Lab(Path("other"), "bin", windows=self.server)

    def test_unix_socket_and_fresh_scope(self):
        unix = SimpleNamespace(name="posix", environ={"PATH": "bin", "SystemRoot": "unused"})
        with patch.object(lab, "os", unix):
            instance = lab.Lab("/tmp/example", "bin")
            instance.scope["STRAIT_PURPOSE"] = "acquisition"
            clone = instance.clone()
        self.assertEqual(clone.pg["PGHOST"], str(instance.directory))
        self.assertEqual(clone.data, Path("/tmp/example/cluster"))
        self.assertEqual(clone.scope["STRAIT_SOCKET"], str(instance.directory))
        self.assertNotIn("STRAIT_PURPOSE", clone.scope)
        self.assertNotIn("STRAIT_LAB_PASSWORD", clone.scope)
        for values in (instance.scope, instance.mcp_env, clone.scope, clone.mcp_env):
            self.assertNotIn("SystemRoot", values)

    def test_acl_refusal_precedes_credentials_and_start(self):
        fresh = pg.WindowsCluster(self.root, self.system, self.folder)
        self.run.return_value = response(1, err=ADMIN_SECRET.encode())
        with patch.object(pg, "token_hex") as secret, self.assertRaises(RuntimeError) as error:
            fresh.initialize(False)
        secret.assert_not_called()
        self.assertFalse(fresh.starting)
        self.assertNotIn(ADMIN_SECRET, str(error.exception))
        command = self.run.call_args.args[0]
        self.assertEqual(command[0], self.system / "WindowsPowerShell/v1.0/powershell.exe")
        self.assertIn("-NoProfile", command)
        self.assertIn("SetAccessRuleProtection", command[-1])
        self.run.return_value = response(out=b"verified\r\n")
        fresh.verify_access(create=True)

    def test_non_ascii_cluster_rejected_before_credentials(self):
        self.root = Path("架空の一時先") / "strait-local-sample"
        cluster = self.prepared_cluster()
        self.use_context(cluster)
        self.run.return_value = response(1)
        pg.local_file.reset_mock()  # setUp の管理接続用ファイル参照は数えない。
        with self.assertRaises(RuntimeError) as caught, pg.windows_cluster():
            self.fail("非対応の一時先で起動した")
        pg.token_hex.assert_not_called()
        pg.local_file.assert_not_called()
        self.run.assert_not_called()
        self.assertIn("ASCII", str(caught.exception))
        self.assertNotIn("架空の一時先", str(caught.exception))
        self.remove.assert_called_once_with(self.root)

    def pid_file(self, directory):
        # 実際の process() で PID ファイルの復号と照合を行う。
        cluster = pg.WindowsCluster(self.root, self.system, self.folder)
        cluster.starting = True
        cluster.data_id = (10, 20)
        cluster.port = self.server.port
        cluster.server = self.server.server
        record = b"2500\r\n" + directory + b"\r\n1798155919\r\n54321\r\n"
        file = Mock()
        file.read_text.side_effect = lambda *, encoding: record.decode(encoding)
        pg.local_file.side_effect = lambda path: file
        return cluster

    def test_process_accepts_matching_ascii_data_directory(self):
        cluster = self.pid_file(self.server.data.as_posix().encode("ascii"))
        pg.local_file.reset_mock()
        self.assertEqual(cluster.process(), cluster.server)
        pg.local_file.assert_called_once_with(cluster.data / "postmaster.pid")

    def test_process_refuses_unreadable_or_other_directory(self):
        for directory in (b"private/other", b"private/\x82cluster"):
            with self.subTest(directory=directory):
                cluster = self.pid_file(directory)
                with self.assertRaises((RuntimeError, UnicodeDecodeError)):
                    cluster.close()
                self.assertFalse(cluster.closed)
                self.run.assert_not_called()
                self.remove.assert_not_called()

    def test_replaced_directory_fails_before_credentials(self):
        fresh = pg.WindowsCluster(self.root, self.system, self.folder)
        self.run.return_value = response(out=b"verified\r\n")
        pg.identity.side_effect = [fresh.root_id, (10, 21)]
        with patch.object(pg, "token_hex") as secret, self.assertRaises(RuntimeError):
            fresh.initialize(False)
        secret.assert_not_called()
        self.run.assert_called_once()

    def prepared_cluster(self):
        cluster = pg.WindowsCluster(self.root, self.system, self.folder)
        cluster.verify_access = Mock()
        cluster.versions = Mock()
        cluster.process = Mock(return_value=self.server.server)
        cluster.sql = Mock()
        private = MagicMock()
        private.stat.return_value.st_size = 0
        pg.local_file.side_effect = lambda file: file if file.suffix == ".exe" else private
        self.mock(pg, "token_hex", side_effect=[self.server.name, ADMIN_SECRET, APP_SECRET])
        return cluster

    def test_server_does_not_keep_startup_pipes_open(self):
        cluster = self.prepared_cluster()
        cluster.initialize(False)
        cluster.control("status")
        cluster.control("-m", "fast", "-w", "stop")
        init, status, stop = self.run.call_args_list
        self.launch.assert_called_once()
        start = self.launch.call_args
        self.assertIs(start.kwargs["env"], cluster.env)
        child = self.launch.return_value
        child.wait.assert_called_once_with(timeout=80)
        child.kill.assert_not_called()
        child.__exit__.assert_called_once()
        self.assertEqual(start.args[0], [self.folder / "pg_ctl.exe", "-D", cluster.data,
                                        "-l", self.root / "postgres.log", "-w", "start"])
        for stream in ("stdin", "stdout", "stderr"):
            self.assertEqual(start.kwargs.get(stream), subprocess.DEVNULL)
        self.assertFalse(start.kwargs.get("capture_output"))
        self.assertIsNone(start.kwargs.get("input"))
        for command in (init, status, stop):
            self.assertTrue(command.kwargs["capture_output"])
        self.assertEqual(cluster.server, self.server.server)
        cluster.verify_access.assert_called_with(process=cluster.server)

    def test_start_failure_does_not_create_database_or_discard_unknown_server(self):
        cluster = self.prepared_cluster()
        self.launch.return_value.stderr = ADMIN_SECRET.encode()
        self.launch.return_value.wait.return_value = 1
        with self.assertRaises(RuntimeError) as failure:
            cluster.initialize(False)
        self.assertNotIn(ADMIN_SECRET, str(failure.exception))
        cluster.sql.assert_not_called()
        cluster.process.side_effect = RuntimeError("起動情報が不明")
        with self.assertRaises(RuntimeError):
            cluster.close()
        self.run.assert_called_once()
        self.launch.assert_called_once()
        self.launch.return_value.wait.assert_called_once_with(timeout=80)
        self.remove.assert_not_called()

    def failed_start(self, cluster):
        cluster.process.side_effect = FileNotFoundError(APP_SECRET)
        with (
            patch.object(pg, "system_directory", return_value=self.system),
            patch.object(pg, "binaries", return_value=self.folder),
            patch.object(pg, "mkdtemp", return_value=str(self.root)),
            patch.object(pg, "WindowsCluster", return_value=cluster),
        ):
            try:
                with pg.windows_cluster():
                    self.fail("起動失敗したクラスタで接続した")
            except RuntimeError as exc:
                report = traceback.format_exc() + repr(vars(exc))
                self.assertNotIn(ADMIN_SECRET, report)
                self.assertNotIn(APP_SECRET, report)
                message = str(exc)
            else:
                self.fail("起動失敗が見落とされた")
        cluster.sql.assert_not_called()
        return message

    def test_start_rechecks_tool_before_launch(self):
        cluster = self.prepared_cluster()
        del cluster.versions  # 版確認に成功した後、起動直前だけ実行先を見失う。
        self.run.side_effect = [response(out=b"tool (PostgreSQL) 16.15") for _ in pg.TOOLS] + [response()]
        checked = cluster.tool

        def tool(name):
            if name == "pg_ctl" and self.run.call_count > len(pg.TOOLS):
                raise FileNotFoundError(ADMIN_SECRET)
            return checked(name)

        cluster.tool = tool
        self.assertIn("pg_ctl", self.failed_start(cluster))
        self.assertEqual(self.run.call_count, len(pg.TOOLS) + 1)
        self.launch.assert_not_called()
        cluster.process.assert_not_called()
        self.assertTrue(cluster.closed)
        self.remove.assert_called_once_with(self.root)

    def test_start_creation_rejection_cleans_known_cluster(self):
        for code in (2, 3, 5, 193, 740):
            with self.subTest(winerror=code):
                cluster = self.prepared_cluster()
                self.remove.reset_mock()
                self.launch.reset_mock()
                error = OSError(ADMIN_SECRET)
                error.winerror = code
                self.launch.side_effect = error
                self.assertIn("pg_ctl", self.failed_start(cluster))
                self.launch.assert_called_once()
                cluster.process.assert_not_called()
                self.assertFalse(cluster.starting)
                self.assertTrue(cluster.closed)
                self.remove.assert_called_once_with(self.root)

    def test_start_wait_failure_keeps_uncertain_cluster(self):
        refused = PermissionError(ADMIN_SECRET)
        refused.winerror = 5
        unknown = OSError(ADMIN_SECRET)
        unknown.winerror = 6  # 生成後のハンドル処理にも起こり得る。
        for creation, error in ((True, PermissionError(ADMIN_SECRET)), (True, unknown),
                                (False, refused), (False, subprocess.TimeoutExpired([APP_SECRET], 80))):
            with self.subTest(creation=creation, reason=type(error)):
                cluster = self.prepared_cluster()
                self.launch.reset_mock()
                self.launch.side_effect = error if creation else None
                child = self.launch.return_value
                child.wait.side_effect = None if creation else error
                self.assertIn("片付けが未確認", self.failed_start(cluster))
                self.launch.assert_called_once()
                if creation:
                    child.wait.assert_not_called()
                    child.kill.assert_not_called()
                else:
                    child.wait.assert_called_once_with(timeout=80)
                    child.kill.assert_called_once_with()
                    child.__exit__.assert_called_once()
                self.assertTrue(cluster.starting)
                cluster.process.assert_called_once_with()
                self.remove.assert_not_called()

    def test_start_refuses_cleanup_after_identity_change(self):
        cluster = self.prepared_cluster()

        def refuse(*args, **kwargs):
            pg.identity.side_effect = lambda path: (10, 21) if path == cluster.data else cluster.root_id
            error = PermissionError(ADMIN_SECRET)
            error.winerror = 5
            raise error

        self.launch.side_effect = refuse
        self.assertIn("片付けが未確認", self.failed_start(cluster))
        self.launch.assert_called_once()
        self.assertFalse(cluster.starting)
        cluster.process.assert_not_called()
        self.remove.assert_not_called()

    def use_context(self, cluster):
        self.mock(pg, "system_directory", return_value=self.system)
        self.mock(pg, "binaries", return_value=self.folder)
        self.mock(pg, "mkdtemp", return_value=str(self.root))
        self.mock(pg, "WindowsCluster", return_value=cluster)

    def creation_failure(self, creation_error=None):
        with (
            patch.object(pg, "system_directory", return_value=self.system),
            patch.object(pg, "binaries", return_value=self.folder),
            patch.object(pg, "mkdtemp", return_value="private-" + APP_SECRET, side_effect=creation_error) as make,
            patch.object(pg.WindowsCluster, "initialize") as initialize,
            patch.object(pg.WindowsCluster, "close") as close,
            patch.object(pg, "token_hex") as secret,
        ):
            try:
                with pg.windows_cluster():
                    self.fail("一時先の確定前に利用を開始した")
            except RuntimeError as exc:
                report = traceback.format_exc() + repr(vars(exc))
                self.assertNotIn(ADMIN_SECRET, report)
                self.assertNotIn(APP_SECRET, report)
                message = str(exc)
            else:
                self.fail("作成・構築時の失敗が見落とされた")
            make.assert_called_once()
            initialize.assert_not_called()
            close.assert_not_called()
            secret.assert_not_called()
            self.run.assert_not_called()
            self.remove.assert_not_called()
            return message

    def test_directory_creation_failure_is_distinct(self):
        message = self.creation_failure(PermissionError(ADMIN_SECRET))
        self.assertEqual(message, "一時クラスタ用のフォルダーを作成できませんでした。")

    def test_unconfirmed_directory_at_construction_is_not_removed(self):
        for name, error in (("Path", TypeError), ("identity", RuntimeError), ("private_env", OSError)):
            with self.subTest(stage=name), patch.object(pg, name, side_effect=error(ADMIN_SECRET)) as failed:
                message = self.creation_failure()
                failed.assert_called_once()
                self.assertEqual(message, "一時クラスタの初期化・起動に失敗しました。"
                                          "一時クラスタの終了・片付けが未確認です。本人の一時領域を確認してください")

    def test_context_reports_start_and_unconfirmed_cleanup(self):
        cluster = self.prepared_cluster()
        self.use_context(cluster)
        self.launch.return_value.stderr = ADMIN_SECRET.encode()
        self.launch.return_value.wait.return_value = 1
        cluster.process.side_effect = FileNotFoundError(APP_SECRET)
        try:
            with pg.windows_cluster():
                self.fail("起動に失敗したクラスタ")
        except RuntimeError as exc:
            self.assertEqual(str(exc), "一時クラスタの初期化・起動に失敗しました。"
                                       "一時クラスタの終了・片付けが未確認です。本人の一時領域を確認してください")
            report = traceback.format_exc() + repr(vars(exc))
            self.assertNotIn(ADMIN_SECRET, report)
            self.assertNotIn(APP_SECRET, report)
        else:
            self.fail("起動失敗が見落とされた")
        cluster.process.assert_called_once_with()
        cluster.sql.assert_not_called()
        self.run.assert_called_once()
        self.launch.assert_called_once()
        self.launch.return_value.wait.assert_called_once_with(timeout=80)
        self.remove.assert_not_called()

    def test_context_preserves_initialization_failure_after_cleanup(self):
        cluster = self.prepared_cluster()
        self.use_context(cluster)
        self.run.return_value = response(1, err=ADMIN_SECRET.encode())
        with self.assertRaises(RuntimeError) as caught, pg.windows_cluster():
            self.fail("初期化に失敗したクラスタ")
        self.assertEqual(str(caught.exception), "隔離 DB を初期化できません")
        self.remove.assert_called_once_with(self.root)

    def test_context_distinguishes_body_and_cleanup(self):
        self.use_context(self.server)
        self.server.initialize = Mock()
        self.server.close = Mock()
        with pg.windows_cluster() as cluster:
            self.assertIs(cluster, self.server)
        self.server.close.assert_called_once_with()
        with self.assertRaises(ValueError), pg.windows_cluster():
            raise ValueError("利用中")
        self.server.close.side_effect = OSError(ADMIN_SECRET)
        for body_error in (False, True):
            with self.subTest(body_error=body_error):
                with self.assertRaises(RuntimeError) as caught, pg.windows_cluster():
                    if body_error:
                        raise ValueError("利用中")
                self.assertEqual(str(caught.exception), "一時クラスタの終了・片付けが未確認です。本人の一時領域を確認してください")

    def test_identity_checked_on_same_connection(self):
        self.lab.sql("SELECT 2;")
        request = self.run.call_args.kwargs["input"].decode()
        for value in ("160015", "inet_server_addr()", "54321", "strait_lab_owner", "strait_lab",
                      self.server.name, "data_directory", "pg_postmaster_start_time()", "session_user",
                      "current_user", "current_database()", "inet_server_port()"):
            self.assertIn(value, request)
        self.assertLess(request.index("\\if :lab_verified"), request.index("SELECT 2;"))
        self.lab.sql("SELECT 1;", "-U", "strait_local")
        app = self.run.call_args.kwargs
        self.assertEqual(app["env"]["PGUSER"], "strait_local")
        self.assertNotEqual(app["env"]["PGPASSFILE"], self.lab.pg["PGPASSFILE"])
        self.assertNotIn(b"data_directory", app["input"])
        self.server.process.return_value = ("2501", "1798155919")
        with self.assertRaises(RuntimeError):
            self.lab.sql("SELECT 3;")
        self.assertEqual(self.run.call_count, 2)

    def test_sql_preserves_rows_and_fields_across_line_endings(self):
        for first, second in (("record_contact|4", "save_draft|2"),
                              ("record_contact|5", "save_draft|2"),
                              ("record_contact,4", "save_draft,2"),
                              ("save_draft|2", "record_contact|4"),
                              ("record_contact|4\n", "save_draft|2")):
            expected = first + "\n" + second
            for ending in ("\r\n", "\n"):
                with self.subTest(expected=expected, ending=ending):
                    output = (expected + "\n").replace("\n", ending)
                    self.run.return_value = response(out=output.encode("utf-8"))
                    self.assertEqual(self.lab.sql("SELECT operation, count(*) FROM strait_jobs.request_keys "
                                                  "GROUP BY operation ORDER BY operation"), expected)

    def test_variable_order_and_file(self):
        text = "架空の '引用' \\path \x60a\x60\n\\connect other\n:var=1"
        self.lab.sql("", "-v", "item=" + text, "-v", "empty=", "-v", "gone", "-f", "db/fixtures/setup.sql")
        command = self.run.call_args.args[0]
        self.assertEqual(command[-4:], ["-f", "-", "-f", Path("db/fixtures/setup.sql")])
        self.assertNotIn(text, repr(command))
        source = self.run.call_args.kwargs["input"].decode()
        self.assertNotIn("\\connect", source)
        values = re.findall(r"""AS "(\w+)" \\bind '([0-9a-f]*)' \\gset""", source)
        self.assertEqual([(k, bytes.fromhex(v).decode()) for k, v in values], [("item", text), ("empty", "")])
        self.assertIn("\\unset gone\n", source)
        for args in (("-h", "example"), ("-d", "postgres"), ("-U", "other"), ("-v", "bad name=abc"),
                     ("-f", "db/fixtures/../other.sql")):
            with self.assertRaises((ValueError, RuntimeError)):
                self.lab.sql("", *args)
        self.assertEqual(self.run.call_count, 1)

    def test_fixture_role_has_one_new_credential_after_success(self):
        self.lab.sql("", "-f", "db/fixtures/contacts.sql")
        first, second = self.run.call_args_list
        self.assertNotIn(APP_SECRET.encode(), first.kwargs["input"])
        self.assertNotIn(APP_SECRET, repr(second.args))
        self.assertNotIn(APP_SECRET, repr(second.kwargs["env"]))
        source = second.kwargs["input"].decode()
        self.assertIn("\\bind '" + APP_SECRET + "' \\g", source)
        self.assertIn("SET LOCAL log_min_messages = panic;", source)
        self.assertNotIn(APP_SECRET, source.split("DO $$")[1])
        self.run.return_value = response(3)
        with self.assertRaises(subprocess.CalledProcessError):
            self.lab.sql("", "-f", "db/fixtures/contacts.sql")
        self.assertEqual(self.run.call_count, 3)

    def test_errors_and_server_log(self):
        leak = (APP_SECRET + ADMIN_SECRET).encode()
        self.run.return_value = response(3, out=leak, err=leak + b"\nERROR: P0001\n")
        try:
            self.lab.sql("SELECT 1;", "-v", "VERBOSITY=sqlstate")
        except subprocess.CalledProcessError as exc:
            self.assertEqual(exc.stderr, "P0001")
            report = traceback.format_exc() + repr(vars(exc))
            self.assertNotIn(ADMIN_SECRET, report)
            self.assertNotIn(APP_SECRET, report)
        else:
            self.fail("失敗が見落とされた")
        self.run.side_effect = subprocess.TimeoutExpired([APP_SECRET], 5, output=leak)
        with self.assertRaises(RuntimeError) as caught:
            self.lab.sql("SELECT 2;")
        self.assertNotIn(APP_SECRET, str(caught.exception))
        protected = (APP_SECRET.encode(), ADMIN_SECRET.encode())
        pg.ensure_private_log(b"startup and shutdown", protected)
        for secret in protected:
            with self.assertRaises(RuntimeError) as caught:
                pg.ensure_private_log(b"ERROR: " + secret, protected)
            self.assertNotIn(secret.decode(), str(caught.exception))

    def test_reconcile_before_login_and_restore_target(self):
        current = dict(work=[], action=[], record=[], intake=[], outcome=[],
                       last_work=1, last_action=1, last_intake=1, last_outcome=1)
        self.assertFalse(recovery.reconcile(self.lab, None))
        self.assertFalse(recovery.reconcile(self.lab, {**current, "work": None}))
        self.run.assert_not_called()
        self.assertTrue(recovery.reconcile(self.lab, current))
        text = self.run.call_args.kwargs["input"].decode()
        self.assertLess(text.index("DELETE FROM strait.work_grants"), text.index("ALTER ROLE strait_local LOGIN"))
        self.assertLess(text.index("ALTER ROLE strait_local LOGIN"), text.index("COMMIT;"))
        self.assertNotIn(APP_SECRET, repr(self.run.call_args.args))
        self.server.folder = self.folder.absolute()
        with patch.object(self.server, "versions"), patch.object(pg.shutil, "which", side_effect=lambda x: self.server.folder / x):
            self.assertEqual(recovery.archive_command(self.lab, "pg_restore"),
                             [self.server.folder / "pg_restore.exe", "-w", "-d", "strait_lab", "--single-transaction"])
            self.lab.pg["PGHOST"] = "other"
            with self.assertRaises(RuntimeError):
                recovery.archive_command(self.lab, "pg_restore")

    def stopped_report(self, owner, log, *, init_error=None, untrusted=None):
        cluster = pg.WindowsCluster(self.root, self.system, self.folder)
        cluster.initialize = Mock(side_effect=init_error)
        cluster.starting = True
        cluster.process = Mock(return_value=self.server.server)
        cluster.password = APP_SECRET
        cluster.control = Mock(side_effect=[response(), response(), response(3)])
        # 実停止後の ACL 検査だけを不合格にもできる。
        self.run.side_effect = [response(out=b"verified"), response(1 if untrusted == "acl" else 0, b"verified")]
        with patch.object(pg, "system_directory", return_value=self.system), \
                patch.object(pg, "binaries", return_value=self.folder), \
                patch.object(pg, "mkdtemp", return_value=str(self.root)), \
                patch.object(pg, "WindowsCluster", return_value=cluster), \
                patch.object(Path, "exists", return_value=False), \
                patch.object(Path, "read_bytes", side_effect=[owner, log]) as read:
            if untrusted == "link":
                def checked(path):
                    if path.name == "postgres.log":
                        raise RuntimeError(APP_SECRET)
                    return path
                pg.local_file.side_effect = checked
            try:
                with pg.windows_cluster():
                    self.assertIsNone(init_error)
            except RuntimeError as exc:
                report = traceback.format_exc() + repr(vars(exc))
                self.assertNotIn(ADMIN_SECRET, report)
                self.assertNotIn(APP_SECRET, report)
                message = str(exc)
            else:
                self.fail("ログまたは回収の異常が報告されなかった")
        self.assertEqual(cluster.control.call_count, 3)
        if untrusted:
            read.assert_not_called()
        return message, cluster.closed

    def test_log_leak_is_reported_after_cleanup(self):
        message, closed = self.stopped_report(ADMIN_SECRET.encode(), APP_SECRET.encode())
        self.remove.assert_called_once_with(self.root)
        self.assertTrue(closed)
        self.assertIn("資格混入", message)
        self.assertIn("回収しました", message)
        self.assertNotIn("未確認", message)
        self.assertEqual(self.run.call_args.kwargs["env"]["LAB_LOG"], "yes")
        self.assertIn("postgres.log", self.run.call_args.args[0][-1])

    def test_log_unreadable_or_empty_source_is_not_a_leak(self):
        for owner, log in ((ADMIN_SECRET.encode(), OSError(ADMIN_SECRET)), (b"", b"ok"), (OSError(APP_SECRET), b"ok")):
            with self.subTest():
                self.remove.reset_mock()
                message, closed = self.stopped_report(owner, log)
                self.remove.assert_called_once_with(self.root)
                self.assertTrue(closed)
                self.assertIn("ログの資格検査が未確認", message)
                self.assertNotIn("資格混入", message)
                self.assertIn("回収しました", message)

    def test_log_failure_and_cleanup_failure_are_both_reported(self):
        self.remove.side_effect = OSError(APP_SECRET)
        message, closed = self.stopped_report(ADMIN_SECRET.encode(), ADMIN_SECRET.encode(),
                                               init_error=RuntimeError(ADMIN_SECRET))
        self.remove.assert_called_once_with(self.root)
        self.assertFalse(closed)
        self.assertIn("初期化・起動に失敗", message)
        self.assertIn("資格混入", message)
        self.assertIn("片付けが未確認", message)

    def test_unverified_log_or_owner_prevents_cleanup(self):
        for cause in ("acl", "link"):
            with self.subTest(cause=cause):
                message, closed = self.stopped_report(b"", b"", untrusted=cause)
                self.assertFalse(closed)
                self.assertIn("片付けが未確認", message)
                self.assertNotIn("資格混入", message)
                self.remove.assert_not_called()

    def archive_tools(self):
        self.server.folder = self.folder.absolute()
        self.server.versions = Mock()
        self.server.sql = Mock()
        self.lab.sql = Mock(return_value="t")
        self.mock(Path, "exists", return_value=False)
        return self.mock(pg.shutil, "which", side_effect=lambda tool: self.server.folder / tool)

    def test_archive_runs_checked_windows_tools(self):
        self.archive_tools()
        archive = b"fixture\x00\xff"
        with patch.object(exploration_recovery, "run", return_value=response(out=archive)) as run, \
                patch.object(exploration_recovery, "empty_cluster", return_value=nullcontext(self.lab)), \
                patch.object(exploration_recovery, "source_permissions", side_effect=LookupError), \
                patch("builtins.print"):
            self.assertEqual(exploration_recovery.backup(self.lab), archive)
            with self.assertRaises(LookupError):
                with exploration_recovery.restore("bin", archive, {}, {}):
                    self.fail("復元後の照合は別試験")
        dump, restore = run.call_args_list
        for call, name, flag in ((dump, "pg_dump", "--format=custom"), (restore, "pg_restore", "--single-transaction")):
            self.assertEqual(call.args[0], [self.server.folder / (name + ".exe"), "-w", "-d", pg.DATABASE, flag])
            self.assertIs(call.kwargs["env"], self.lab.pg)
            self.assertEqual(call.kwargs["stderr"], subprocess.PIPE)
        self.assertEqual(restore.kwargs["input"], archive)
        self.server.versions.assert_called_with(("pg_dump", "pg_restore"))

    def test_archive_refuses_unchecked_tool_or_connection(self):
        which = self.archive_tools()
        with self.assertRaises(ValueError):
            recovery.archive_command(self.lab, "psql")
        which.assert_not_called()
        with patch.object(Path, "exists", return_value=True), self.assertRaises(RuntimeError):
            recovery.archive_command(self.lab, "pg_restore")
        which.side_effect = lambda tool: Path("elsewhere") / tool
        with self.assertRaises(RuntimeError):
            recovery.archive_command(self.lab, "pg_dump")
        self.server.sql.assert_not_called()
        which.reset_mock()
        self.lab.pg["PGHOST"] = "other"
        with self.assertRaises(RuntimeError):
            recovery.archive_command(self.lab, "pg_restore")
        which.assert_not_called()

    def unix_archive(self):
        env = dict(PGHOST="/tmp/pg", PGPORT="5432", PGUSER="owner", PGDATABASE="strait_lab")
        return SimpleNamespace(pg=env, data=Path("example"), windows=None, sql=Mock(return_value="t"))

    def test_archive_keeps_unix_socket_arguments(self):
        unix = self.unix_archive()
        for name, flag in (("pg_dump", "--format=custom"), ("pg_restore", "--single-transaction")):
            self.assertEqual(recovery.archive_command(unix, name),
                             [name, "-w", "-h", "/tmp/pg", "-p", "5432", "-U", "owner", "-d", "strait_lab", flag])
            self.assertIn("inet_server_addr() IS NULL", unix.sql.call_args.args[0])
        unix.sql.return_value = "f"
        with self.assertRaises(AssertionError):
            recovery.archive_command(unix, "pg_restore")

    @contextmanager
    def failed_archive(self, target, name, error):
        with patch.object(exploration_recovery, "run", side_effect=error) as run:
            try:
                yield
            except (subprocess.CalledProcessError, RuntimeError) as failure:
                report = traceback.format_exc() + repr(vars(failure))
                self.assertNotIn(ADMIN_SECRET, report)
                self.assertNotIn(APP_SECRET, report)
                if isinstance(error, subprocess.CalledProcessError):
                    self.assertIsInstance(failure, subprocess.CalledProcessError)
                    self.assertEqual(failure.returncode, error.returncode)
                    self.assertEqual(failure.cmd, [name])
                else:
                    self.assertEqual(str(failure), f"{name} を実行できません")
            else:
                self.fail("探索の復旧コマンドの失敗が見落とされた")
        run.assert_called_once()
        options = run.call_args.kwargs
        self.assertIs(options["env"], target.pg)
        self.assertTrue(options["check"])
        self.assertEqual(options["stdout"], subprocess.PIPE)
        self.assertEqual(options["stderr"], subprocess.PIPE)

    def archive_failures(self):
        self.archive_tools()
        for target in (self.lab, self.unix_archive()):
            yield target, subprocess.CalledProcessError(3, [ADMIN_SECRET], output=APP_SECRET.encode(),
                                                        stderr=ADMIN_SECRET.encode())
            yield target, OSError(APP_SECRET)

    def test_exploration_dump_diagnostics_are_private(self):
        for target, error in self.archive_failures():
            with self.subTest(windows=target.windows is not None, cause=type(error)), patch("builtins.print") as log:
                with self.failed_archive(target, "pg_dump", error):
                    exploration_recovery.backup(target)
                log.assert_not_called()

    def test_exploration_restore_diagnostics_are_private(self):
        for target, error in self.archive_failures():
            with (
                self.subTest(windows=target.windows is not None, cause=type(error)),
                patch.object(exploration_recovery, "empty_cluster", return_value=nullcontext(target)),
                patch.object(exploration_recovery, "source_permissions") as read,
                patch.object(exploration_recovery, "reconcile_sources") as grant,
            ):
                with self.failed_archive(target, "pg_restore", error):
                    with exploration_recovery.restore("bin", b"fixture", {}, {}):
                        self.fail("復元失敗後に業務を開始した")
                read.assert_not_called()
                grant.assert_not_called()

    def test_no_stop_on_mismatch_no_cleanup_until_confirmed(self):
        self.server.control = Mock()
        self.server.verify_access = Mock()
        self.server.process.return_value = ("9999", "1798155919")
        with self.assertRaises(RuntimeError):
            self.server.close()
        self.server.control.assert_not_called()
        self.server.process.return_value = self.server.server
        self.server.control.side_effect = [response(), response(1)]
        with self.assertRaises(RuntimeError):
            self.server.close()
        self.remove.assert_not_called()
        self.server.control.side_effect = [response(), response(), response(3)]
        with patch.object(Path, "exists", return_value=False), \
                patch.object(Path, "read_bytes", side_effect=[ADMIN_SECRET.encode(), b"ok"]):
            self.server.close()
        self.remove.assert_called_once_with(self.root)
        self.assertTrue(self.server.closed)


if __name__ == "__main__":
    unittest.main()
