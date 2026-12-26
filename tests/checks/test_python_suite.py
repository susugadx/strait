"""6組の本体は起動せず、試験一覧と合成した子の応答で照合する。"""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import signal
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import python_suite as suite
import suite_process


def sample(group):
    tests = sorted(group.expected())
    return ("\n".join(tests + ["", "-" * 70, f"Ran {len(tests)} tests in 1.234s", "", "OK", ""])).encode()


def process(stderr, code=0, stdout=b""):
    return code, stdout, stderr


class PythonSuiteTests(unittest.TestCase):
    def invoke(self, target, processes, *, system="nt", progress=False):
        out, err = io.StringIO(), io.StringIO()
        argv = ["python_suite.py", target] + (["--progress"] if progress else [])
        with patch.object(sys, "argv", argv), patch.object(suite, "os", SimpleNamespace(name=system)), \
                patch.object(suite, "capture", side_effect=processes) as capture, \
                redirect_stdout(out), redirect_stderr(err):
            code = suite.main()
        self.assertEqual(err.getvalue(), "")
        self.assertNotIn("private", out.getvalue())
        return code, [json.loads(line) for line in out.getvalue().splitlines()], capture.call_args_list

    def test_windows_commands_and_progress(self):
        fixtures = [process(sample(group).replace(b"\n", b"\r\n")) for group in suite.WINDOWS]
        code, events, calls = self.invoke("windows", fixtures, progress=True)
        self.assertEqual((code, len(calls), len(events)), (0, 6, 13))
        self.assertEqual(events[-1]["target"], "windows")
        self.assertTrue(events[-1]["ok"])
        self.assertEqual([event["passed"] for event in events[1::2]], [317, 18, 7, 15, 36, 3])
        arguments = [
            ["-m", "unittest", "discover", "-s", "tests", "-v"],
            ["tests/local/notifications.py", "-v"],
            ["tests/local/test_pipe_lines.py", "-v"],
            ["tests/local/test_lab_connection.py", "-v"],
            ["tests/local/test_windows_cluster.py", "-v"],
            ["-m", "unittest", "discover", "-s", "tests/browser", "-p", "test_browser_env.py", "-v"],
        ]
        for i, call in enumerate(calls):
            self.assertEqual(call.args[0], [sys.executable, "-B", "-X", "utf8", *arguments[i]])
            self.assertEqual(call.kwargs, {"cwd": suite.ROOT if i else suite.ROOT / "analysis"})
            result = {"id": suite.WINDOWS[i].path, "status": "passed", "exit_code": 0}
            self.assertEqual(events[2 * i], {"event": "start", "id": result["id"]})
            self.assertEqual(events[2 * i + 1], {"event": "finish", **result, "passed": suite.WINDOWS[i].count})
            self.assertEqual(events[-1]["cases"][i], result)

    def test_common_is_explicit_on_both_platforms(self):
        for system in ("nt", "posix"):
            code, (result,), calls = self.invoke("common", [process(sample(g)) for g in suite.COMMON], system=system)
            self.assertEqual((code, result["target"], result["ok"], len(calls)), (0, "common", True, 2))
            self.assertEqual([r["id"] for r in result["cases"]], ["analysis/tests", "tests/local/notifications.py"])
            prefix = [sys.executable, "-B"] + (["-X", "utf8"] if system == "nt" else [])
            self.assertEqual(calls[0].args[0], [*prefix, "-m", "unittest", "discover", "-s", "tests", "-v"])
            self.assertEqual(calls[1].args[0], [*prefix, "tests/local/notifications.py", "-v"])

    def test_wrong_platform_does_not_skip_windows_checks(self):
        with self.assertRaises(SystemExit) as error:
            self.invoke("windows", [], system="posix")
        self.assertEqual(error.exception.code, 2)

    def test_real_unittest_format_for_two_synthetic_methods(self):
        class Dummy(unittest.TestCase):
            def test_a(self):
                pass

            def test_b(self):
                pass

        Dummy.__qualname__ = "Dummy"
        tests = unittest.defaultTestLoader.loadTestsFromTestCase(Dummy)
        stream = io.StringIO()
        unittest.TextTestRunner(stream=stream, verbosity=2).run(tests)
        names = suite.methods(__name__, b"class Dummy(unittest.TestCase):\n def test_a(self): pass\n def test_b(self): pass")
        self.assertTrue(suite.matches(names, stream.getvalue().encode()))

    def test_duplicate_missing_and_skipped_tests_do_not_pass(self):
        first_group, good = map(sample, suite.COMMON)
        first, second, _ = good.split(b"\n", 2)
        for bad in (good.replace(first, second), good.replace(first, b"test_a (other.Suite.test_a) ... ok"),
                    good.replace(first + b"\n", b""), good.replace(b" ... ok", b" ... skipped 'private'", 1),
                    good.replace(b"18 tests", b"17 tests"), good.replace(b"OK", b"OK (skipped=1)"),
                    good.replace(b"OK", b"FAILED"), good + b"private", good[:-1], b"\xff"):
            code, events, calls = self.invoke("windows", [process(first_group), process(bad)], progress=True)
            self.assertEqual((code, len(calls), events[-1]["ok"]), (1, 2, False))
            self.assertEqual(events[-2]["status"], "invalid_output")
            self.assertIsNone(events[-2]["passed"])
            self.assertEqual(len(events[-1]["cases"]), 2)

    def test_stops_on_first_failure_without_echoing_diagnostics(self):
        ok = sample(suite.COMMON[0])
        for child, status, exit_code, code in (
            (process(ok, stdout=b"private"), "invalid_output", 0, 1),
            (process(ok, stdout=None), "invalid_output", 0, 1),
            (process(None), "invalid_output", 0, 1),
            (process(None, stdout=None), "invalid_output", 0, 1),
            (process(ok, 2), "failed", 2, 1),
            (process(b"private", 130), "failed", 130, 1),
            (process(b"private", -9), "failed", -9, 1),
            (process(b"private", -11), "failed", -11, 1),
            (process(b"private", -signal.SIGINT), "interrupted", -signal.SIGINT, 130),
            (OSError("private"), "execution_error", None, 1),
            (KeyboardInterrupt(), "interrupted", None, 130),
        ):
            actual, (result,), calls = self.invoke("common", [child])
            self.assertEqual((actual, len(calls), result["ok"]), (code, 1, False))
            self.assertEqual(result["cases"], [{"id": "analysis/tests", "status": status, "exit_code": exit_code}])

    def test_capture_success_uses_both_outputs(self):
        for newline in (b"\n", b"\r\n"):
            with self.subTest(newline=newline):
                streams = [io.BytesIO(data) for group in suite.COMMON
                           for data in (b"", sample(group).replace(b"\n", newline))]
                with patch.object(suite_process, "TemporaryFile", side_effect=streams), \
                        patch.object(suite_process.subprocess, "Popen") as popen:
                    popen.return_value.wait.return_value = 0
                    code, (result,), calls = self.invoke("common", suite_process.capture)
                self.assertEqual((code, result["ok"], len(calls), popen.call_count), (0, True, 2, 2))
                self.assertTrue(all(file.closed for file in streams))

    def test_capture_stops_at_output_error_and_preserves_exit_or_interrupt(self):
        good = sample(suite.COMMON[0])
        for wait, operation, status, child_code, overall in (
            (0, "seek", "invalid_output", 0, 1),
            (0, "read", "invalid_output", 0, 1),
            (0, "close", "invalid_output", 0, 1),
            (-9, "close", "failed", -9, 1),
            (130, "close", "failed", 130, 1),
            (-signal.SIGINT, "close", "interrupted", -signal.SIGINT, 130),
            (OSError("private"), "close", "execution_error", None, 1),
            (KeyboardInterrupt("private"), "close", "interrupted", None, 130),
        ):
            with self.subTest(wait=wait, operation=operation):
                out, err = Mock(wraps=io.BytesIO()), Mock(wraps=io.BytesIO(good))
                getattr(err, operation).side_effect = OSError("private")
                if operation == "close":
                    out.close.side_effect = OSError("private")
                with patch.object(suite_process, "TemporaryFile", side_effect=[out, err]), \
                        patch.object(suite_process.subprocess, "Popen") as popen:
                    popen.return_value.wait.side_effect = [wait]
                    code, events, calls = self.invoke("common", suite_process.capture, progress=True)
                self.assertEqual((code, len(calls), popen.call_count, len(events)), (overall, 1, 1, 3))
                row = {"id": "analysis/tests", "status": status, "exit_code": child_code}
                self.assertEqual(events[1], {"event": "finish", **row, "passed": None})
                self.assertEqual(events[2], {"target": "common", "ok": False, "cases": [row]})
                out.close.assert_called_once_with()
                err.close.assert_called_once_with()
                if child_code != 0:
                    out.read.assert_not_called()
                    err.read.assert_not_called()

    def test_parent_interrupt_stops_without_waiting_again_or_claiming_child_exit(self):
        first = process(sample(suite.COMMON[0]))
        code, events, calls = self.invoke("windows", [first, KeyboardInterrupt("private")], progress=True)
        self.assertEqual((code, len(calls), len(events)), (130, 2, 5))
        interrupted = {"id": suite.COMMON[1].path, "status": "interrupted", "exit_code": None}
        self.assertEqual(events[2], {"event": "start", "id": interrupted["id"]})
        self.assertEqual(events[3], {"event": "finish", **interrupted, "passed": None})
        passed = {"id": suite.COMMON[0].path, "status": "passed", "exit_code": 0}
        self.assertEqual(events[4], {"target": "windows", "ok": False, "cases": [passed, interrupted]})

    def test_unsupported_or_changed_definition(self):
        for code in (b"class Tests(Base):\n def test_new(self): pass", b"def load_tests(*args): pass",
                     b"class C(TestCase):\n def test_a(self): pass\n def test_a(self): pass"):
            with self.assertRaises(ValueError):
                suite.methods("test_demo", code)
        with patch.object(suite, "COMMON", (suite.Suite("tests/local/notifications.py", 1),)):
            code, (result,), calls = self.invoke("common", [])
            self.assertEqual((code, len(calls)), (1, 0))
            self.assertEqual(result["cases"][0]["status"], "invalid_definition")


if __name__ == "__main__":
    unittest.main()
