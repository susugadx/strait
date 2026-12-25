"""対話 psql への入力順と隔離を、DB や実プロセスを使わず確かめる。"""
import io
from pathlib import Path
import subprocess
import sys
from threading import Event, current_thread
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import lab
import sales
import windows_cluster as pg

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] / "db/tests"), *sys.path]):
    import access_concurrency as db


def child(output):
    process = MagicMock()
    process.__enter__.return_value = process
    process.stdout = io.StringIO(output)
    process.stdin = Mock()
    return process


def sent(process):
    return "".join(call.args[0] for call in process.stdin.write.call_args_list)


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path.cwd() / "fixture"
        self.enterContext(patch.object(Path, "is_file", return_value=True))
        self.enterContext(patch.object(pg, "identity", return_value=(1, 2)))
        self.enterContext(patch.object(pg, "local_file", side_effect=lambda file: file))
        self.reply_wait = db._Reply.wait
        self.start = self.enterContext(patch.object(subprocess, "Popen"))
        self.sales_start = self.enterContext(patch.object(lab, "Popen"))
        self.cluster = pg.WindowsCluster(self.directory, Path("system"), Path("dedicated"))
        self.cluster.port = "34567"
        self.cluster.name = "ab" * 16
        self.cluster.password = "cd" * 32
        self.cluster.server = ("2101", "1798000000")
        self.cluster.process = Mock(return_value=self.cluster.server)
        self.lab = lab.Lab(self.directory, "bin", windows=self.cluster)

    def stalled(self, initial, late, *, prefix="lab_verified\n"):
        # 改行の続きは、子の終了処理か試験側の合図まで返さない。
        release = Event()

        class Delayed(io.StringIO):
            def readline(self, size=-1):
                line = super().readline(size)
                if line.endswith("\n"):
                    return line
                self.reader = current_thread()
                release.wait(2)
                return line + late + "\n"

        process = self.start.return_value = child("")
        process.stdout = Delayed(prefix + initial)
        process.wait.side_effect = lambda **kw: release.set()
        self.addCleanup(release.set)
        wait = self.reply_wait

        def short_wait(reply, timeout):
            if process.stdout.tell() == len(prefix) + initial.rfind("\n") + 1:
                self.assertGreater(timeout, 0)
                self.assertLessEqual(timeout, 5 if initial.startswith("21\n") else 15)
                timeout = 0.02
            return wait(reply, timeout)

        self.enterContext(patch.object(db._Reply, "wait", short_wait))
        return process, release

    def other_connections(self):
        env = {"PGHOST": "/tmp/example", "PGPORT": "5432", "PGDATABASE": "demo",
               "PGDATA": str(self.lab.data), "PGHOSTADDR": "other"}
        unix = SimpleNamespace(windows=None, data=self.lab.data, pg=env)
        self.enterContext(patch.object(Path, "is_dir", return_value=True))
        self.enterContext(patch.object(Path, "samefile", return_value=True))
        self.enterContext(patch.object(db, "os", SimpleNamespace(name="posix", environ=env)))
        return unix, None

    def test_unix_and_standalone_timeout_reaps_psql(self):
        for instance in self.other_connections():
            with self.subTest(standalone=instance is None):
                process, release = self.stalled("21\npath\ndemo\nt", "", prefix="")
                with db.connection(instance) as client:
                    with self.assertRaises(RuntimeError):
                        client.wait_for_blocked(SimpleNamespace(pid=22))
                    release.set()
                    process.stdout.reader.join(timeout=2)
                    with self.assertRaises(RuntimeError):
                        client.receive()
                    with self.assertRaises(RuntimeError):
                        client.send("SELECT 99")
                self.assertFalse(process.stdout.reader.is_alive())
                self.assertNotIn("SELECT 99", sent(process))
                self.assertEqual(sent(process).count("pg_blocking_pids"), 1)
                process.wait.assert_called_once()

    def test_unix_and_standalone_reject_partial_replies(self):
        for instance in self.other_connections():
            for data in ("21", "21\npath\ndemo\nt"):
                with self.subTest(standalone=instance is None, data=data):
                    process = self.start.return_value = child(data)
                    with self.assertRaises(RuntimeError):
                        with db.connection(instance) as client:
                            client.wait_for_blocked(SimpleNamespace(pid=22))
                    if data == "21":
                        self.assertNotIn("SHOW data_directory", sent(process))
                    process.wait.assert_called_once()

    def test_dialog_keeps_long_and_consecutive_replies(self):
        payload = '["' + "長" * 5000 + '"]'
        for instance in (*self.other_connections(), self.lab):
            windows = instance is self.lab
            with self.subTest(windows=windows, standalone=instance is None):
                login = "lab_verified\n21\n" if windows else "21\npath\ndemo\n"
                process = self.start.return_value = child(login + payload + "\nf\nt\n")
                with db.connection(instance) as client:
                    self.assertEqual(client.receive(), payload)
                    self.assertEqual((client.receive(), client.receive()), ("f", "t"))
                process.wait.assert_called_once()

    def unix_sales(self):
        self.lab.windows = None
        self.lab.pg = {"PGHOST": "/tmp/example", "PGDATABASE": "demo"}
        self.lab.ingest = Mock()
        self.lab.sql = Mock(return_value="1")
        self.lab.post = Mock(side_effect=AssertionError("premature HTTP"))

    def test_unix_sales_requires_complete_lock_before_post(self):
        self.unix_sales()
        for partial in ("123", "diagnostic"):
            with self.subTest(partial=partial):
                process = self.start.return_value = child(partial)
                with self.assertRaises(RuntimeError) as caught:
                    sales.test_shared_source(self.lab)
                self.assertNotIn(partial, str(caught.exception))
                self.assertIn("FOR UPDATE", sent(process))
                self.assertNotIn("INSERT INTO", sent(process))
                self.lab.post.assert_not_called()
                process.wait.assert_called_once()

    def test_unix_sales_timeout_stops_before_post(self):
        self.unix_sales()
        process, release = self.stalled("12", "3", prefix="")
        with self.assertRaises(RuntimeError):
            sales.test_shared_source(self.lab)
        self.assertTrue(release.is_set())
        self.assertFalse(process.stdout.reader.is_alive())
        self.lab.post.assert_not_called()
        self.assertIn("FOR UPDATE", sent(process))
        self.assertNotIn("INSERT INTO", sent(process))
        process.wait.assert_called_once()

    def test_pid_timeout_reaps_psql(self):
        process, release = self.stalled("", "21")

        def wait(timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired("psql", timeout)
            release.set()

        process.wait.side_effect = wait
        with self.assertRaises(RuntimeError), db.connection(self.lab):
            self.fail("期限を過ぎた PID")
        process.kill.assert_called_once_with()
        process.wait.assert_called_with()
        self.assertTrue(release.is_set())
        reader = process.stdout.reader
        reader.join(timeout=2)
        self.assertFalse(reader.is_alive())

    def test_lock_timeout_discards_late_reply(self):
        process, release = self.stalled("21\nt", "")
        with db.connection(self.lab) as session:
            with self.assertRaises(RuntimeError):
                session.wait_for_blocked(SimpleNamespace(pid=22))
            release.set()
            reader = process.stdout.reader
            reader.join(timeout=2)
            self.assertFalse(reader.is_alive())
            with self.assertRaises(RuntimeError):
                session.receive()
        self.assertEqual(sent(process).count("pg_blocking_pids"), 1)
        process.wait.assert_called_once()

    def test_sales_lock_timeout_stops_before_post(self):
        process, release = self.stalled("12", "3")
        self.lab.ingest = Mock()
        self.lab.sql = Mock(return_value="1")
        self.lab.post = Mock()
        with self.assertRaises(RuntimeError):
            sales.test_shared_source(self.lab)
        self.assertIn("FOR UPDATE", sent(process))
        self.assertNotIn("INSERT INTO", sent(process))
        self.lab.post.assert_not_called()
        self.assertTrue(release.is_set())
        process.wait.assert_called_once()

    def test_incomplete_reply_is_not_a_pid(self):
        for partial in ("21", "diagnostic"):
            with self.subTest(partial=partial):
                process = self.start.return_value = child("lab_verified\n" + partial)
                with self.assertRaises(RuntimeError) as caught, db.connection(self.lab):
                    self.fail("不完全な PID")
                self.assertNotIn(partial, str(caught.exception))
                process.wait.assert_called_once()

    def test_two_sessions_check_before_pid_and_lock(self):
        first = child("lab_verified\n21\nt\n")
        second = child("lab_verified\n22\n1\n")
        self.start.side_effect = [first, second]
        poison = {"PGHOSTADDR": "other", "PGPASSWORD": "fake", "PGSERVICE": "wrong",
                  "PGOPTIONS": "-c role=other", "PSQL_HISTORY": "other", "PGDATA": "wrong"}
        with patch.object(db, "os", SimpleNamespace(name="nt", environ=poison)):
            with db.connection(self.lab) as owner, db.connection(self.lab) as service:
                self.assertEqual((owner.pid, service.pid), (21, 22))
                service.send("SELECT 1")
                owner.wait_for_blocked(service)
                self.assertEqual(service.receive(), "1")
        self.assertEqual(self.start.call_count, 2)
        for process, call in zip((first, second), self.start.call_args_list):
            self.assertEqual(call.args[0], [self.cluster.folder / "psql.exe", "-XwqAt", "-v", "ON_ERROR_STOP=1"])
            self.assertEqual(call.kwargs["stderr"], subprocess.DEVNULL)
            env = call.kwargs["env"]
            self.assertEqual(env, self.cluster.client())
            self.assertNotIn(self.cluster.password, repr(call))
            self.assertNotIn("fake", repr(call))
            self.assertEqual(env["PGREQUIREAUTH"], "scram-sha-256")
            self.assertEqual((env["PGSSLMODE"], env["PGGSSENCMODE"], env["PSQL_HISTORY"]),
                             ("disable", "disable", "NUL"))
            sql = sent(process)
            self.assertIn(self.cluster.check_sql(), sql)
            self.assertLess(sql.index("SELECT 'lab_verified'"), sql.index("pg_backend_pid()"))
            process.stdin.close.assert_called_once()
            process.wait.assert_called_once()

    def test_sales_variables_only_after_confirmation(self):
        process = self.start.return_value = child("lab_verified\n123\n")
        value = "架空の値'\n\\connect other"
        with self.lab.psql_session("run=" + value, "actor=a", "req=b") as owner:
            print("BEGIN; SELECT 123;", file=owner.stdin, flush=True)
            self.assertEqual(owner.receive(), "123")
        self.sales_start.assert_not_called()
        self.assertNotIn(value, repr(self.start.call_args))
        sql = sent(process)
        self.assertNotIn("\\connect", sql)
        self.assertLess(sql.index("SELECT 'lab_verified'"), sql.index(value.encode().hex()))
        self.assertLess(sql.index('AS "req"'), sql.index("BEGIN;"))

    def test_wrong_process_data_or_environment_before_start(self):
        self.cluster.process.return_value = ("2102", self.cluster.server[1])
        with self.assertRaises(RuntimeError), db.connection(self.lab):
            self.fail("別のプロセス")
        self.cluster.process.return_value = self.cluster.server
        with patch.object(self.lab, "data", self.directory / "other"):
            with self.assertRaises(RuntimeError), db.connection(self.lab):
                self.fail("別のデータ領域")
        with patch.dict(self.lab.pg, PGHOSTADDR="other"):
            with self.assertRaises(RuntimeError), self.lab.psql_session("run=a"):
                self.fail("接続先の上書き")
        self.start.assert_not_called()
        self.sales_start.assert_not_called()

    def test_authentication_failure_eof_and_unexpected_reply(self):
        for response, code in (("", 2), ("", 3), ("lab_verified", 1), ("diagnostic\n", 0)):
            with self.subTest(code=code):
                process = self.start.return_value = child(response)
                process.wait.return_value = code
                with self.assertRaises(RuntimeError) as caught, self.lab.psql_session("run=example"):
                    self.fail("照合に失敗した対話接続")
                self.assertNotIn("diagnostic", str(caught.exception))
                self.assertNotIn('AS "run"', sent(process))
                process.stdin.close.assert_called_once()
                process.wait.assert_called_once()
        process = self.start.return_value = child("f\n")
        with self.assertRaises(RuntimeError), db.connection(self.lab):
            self.fail("照合に失敗した並行試験")
        self.assertNotIn("pg_backend_pid", sent(process))

    def test_start_failure_does_not_report_detail(self):
        self.start.side_effect = OSError("diagnostic")
        with self.assertRaises(RuntimeError) as caught, db.connection(self.lab):
            self.fail("起動失敗")
        self.assertNotIn("diagnostic", str(caught.exception))

    def test_unix_and_standalone_keep_directory_and_database_checks(self):
        env = {"PGHOST": "/tmp/example", "PGPORT": "5432", "PGDATABASE": "demo",
               "PGDATA": str(self.lab.data), "PGHOSTADDR": "other"}
        unix = SimpleNamespace(windows=None, data=self.lab.data, pg=env)
        self.enterContext(patch.object(Path, "is_dir", return_value=True))
        same = self.enterContext(patch.object(Path, "samefile", return_value=True))
        for instance in (unix, None):
            with self.subTest(standalone=instance is None):
                parent = SimpleNamespace(name="posix", environ={} if instance else env)
                with patch.object(db, "os", parent):
                    self.start.return_value = child("21\npath\ndemo\n")
                    with db.connection(instance) as client:
                        self.assertEqual(client.pid, 21)
                    same.assert_called_with("path")
                    settings = self.start.call_args.kwargs["env"]
                    self.assertEqual(settings["PGHOST"], "/tmp/example")
                    self.assertNotIn("PGHOSTADDR", settings)
                    self.start.return_value = child("21\npath\nother\n")
                    with self.assertRaises(RuntimeError), db.connection(instance):
                        self.fail("別の DB")
                    with patch.object(Path, "samefile", return_value=False):
                        self.start.return_value = child("21\nother\ndemo\n")
                        with self.assertRaises(RuntimeError), db.connection(instance):
                            self.fail("別のクラスタ")


if __name__ == "__main__":
    unittest.main()
