"""実際の DB・ブラウザー・子プロセスを使わず CLI の境界を確認する。"""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import signal
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

import local_suite as suite
from local_cases import CASES, Case


POINT = "復元点（更新停止中の取得開始） 2026-01-02 03:04:05.12 UTC / 350 bytes"
SECONDS = "0.031 秒"


def sample(case):
    rows = []
    for line in case.lines:
        if isinstance(line, str):
            rows.append(line)
        elif "utc" in line.groupindex:
            rows.append("探索の" + POINT if "探索" in line.pattern else POINT + " / 復元と照合 " + SECONDS)
        else:
            rows.append(line.pattern.split("）")[0] + "） " + SECONDS)
    return ("\n".join(rows) + "\n").encode()


class LocalSuiteTests(unittest.TestCase):
    def invoke(self, processes, *, progress=False, files=io.BytesIO):
        out = io.StringIO()
        flushed = []
        out.flush = lambda: flushed.append(out.tell())
        argv = ["local_suite.py", "."] + (["--progress"] if progress else [])
        children = iter(processes)

        def start(command, *, cwd, stdin, stdout, stderr):
            child = next(children)
            if isinstance(child, BaseException):
                raise child
            self.assertEqual(stdin, subprocess.DEVNULL)
            self.assertIsNot(stdout, stderr)
            stdout.write(child.stdout)
            stderr.write(child.stderr)
            return child

        with patch.object(sys, "argv", argv), redirect_stdout(out), \
                redirect_stderr(io.StringIO()) as err, \
                patch("suite_process.TemporaryFile", side_effect=files), \
                patch("subprocess.Popen", side_effect=start) as popen:
            code = suite.main()
        self.assertEqual(err.getvalue(), "")
        self.assertNotIn("private", out.getvalue())
        data = out.getvalue()
        if progress:
            self.assertEqual(flushed, [i + 1 for i, char in enumerate(data) if char == "\n"])
            return code, [json.loads(line) for line in data.splitlines()], popen.call_args_list
        self.assertEqual(data.count("\n"), 1)
        return code, json.loads(data), popen.call_args_list

    def test_progress(self):
        code, lines, calls = self.invoke([Fake(sample(case)) for case in CASES], progress=True)
        self.assertEqual((code, len(calls), len(lines)), (0, 32, 65))
        summary = lines[-1]
        self.assertTrue(summary["ok"])
        self.assertEqual(len(summary["cases"]), 32)
        self.assertEqual(sum(line["passed"] for line in lines[1:-1:2]), 223)
        for i, case in enumerate(CASES):
            result = {"id": case.path, "status": "passed", "exit_code": 0}
            self.assertEqual(lines[2 * i], {"event": "start", "id": case.path})
            self.assertEqual(summary["cases"][i], result)
            points = {"tests/local/exploration.py": 2, "tests/local/recovery.py": 1}
            expected = len(case.lines) - points.get(case.path, 0)
            self.assertEqual(lines[2 * i + 1], {"event": "finish", **result, "passed": expected})

    def test_progress_stops(self):
        for process, code, status, exit_code in (
            (Fake(sample(CASES[0]), code=9), 1, "failed", 9),
            (Fake(sample(CASES[0]), code=-signal.SIGINT), 130, "interrupted", -signal.SIGINT),
            (Fake(sample(CASES[0]), code=-9), 1, "failed", -9),
            (Fake(sample(CASES[0]), error=b"private"), 1, "invalid_output", 0),
            (OSError("private"), 1, "execution_error", None),
            (Fake(b"private"), 1, "invalid_output", 0),
            (KeyboardInterrupt(), 130, "interrupted", None),
        ):
            got, lines, calls = self.invoke([process], progress=True)
            self.assertEqual((got, len(calls)), (code, 1))
            row = {"id": CASES[0].path, "status": status, "exit_code": exit_code}
            self.assertEqual(lines, [
                {"event": "start", "id": CASES[0].path},
                {"event": "finish", **row, "passed": None},
                {"ok": False, "cases": [row]},
            ])

    def test_interrupt_during_wait(self):
        # 親だけが中断された場合も、子が同時に終了した場合も再待機しない。
        for code in (None, -signal.SIGINT, 0):
            with self.subTest(child_code=code):
                child = Fake(b"private", code=code, error=b"private")
                child.wait.side_effect = KeyboardInterrupt()
                got, lines, calls = self.invoke([child], progress=True)
                self.assertEqual((got, len(calls)), (130, 1))
                child.wait.assert_called_once()
                self.assertGreater(child.wait.call_args.kwargs["timeout"], 0)
                row = {"id": CASES[0].path, "status": "interrupted", "exit_code": None}
                self.assertEqual(lines, [
                    {"event": "start", "id": CASES[0].path},
                    {"event": "finish", **row, "passed": None},
                    {"ok": False, "cases": [row]},
                ])

    def test_output_errors_after_wait(self):
        # 出力と回収のどちらを失っても、既に得た子の終了値は失わない。
        for code, status, overall in ((0, "invalid_output", 1), (-signal.SIGINT, "interrupted", 130),
                                      (-9, "failed", 1), (-11, "failed", 1), (9, "failed", 1)):
            for stream in ("stdout", "stderr"):
                for operation in ("seek", "read", "close"):
                    with self.subTest(code=code, stream=stream, operation=operation):
                        stdout, stderr = Mock(wraps=io.BytesIO()), Mock(wraps=io.BytesIO())
                        target = stdout if stream == "stdout" else stderr
                        getattr(target, operation).side_effect = OSError("private")
                        child = Fake(sample(CASES[0]), code=code)
                        self.check_failure(child, [stdout, stderr], overall, status, code)
                        if code != 0:
                            for file in (stdout, stderr):
                                file.seek.assert_not_called()
                                file.read.assert_not_called()

    def test_bounded_reads(self):
        limit = 1024 * 1024
        for index in (0, 1):
            for size in (0, limit, limit + 1):
                with self.subTest(index=index, size=size):
                    files = [Mock(wraps=io.BytesIO()), Mock(wraps=io.BytesIO())]
                    data = [b"out", b"err"]
                    data[index] = b"x" * size
                    for stream, content in zip(files, data, strict=True):
                        stream.write(content)
                    with patch("suite_process.TemporaryFile", side_effect=files), \
                            patch("subprocess.Popen", return_value=Fake(b"")):
                        result = suite.capture(["example"], cwd=suite.ROOT)
                    for stream in files:
                        stream.read.assert_called_once_with(limit + 1)
                        stream.close.assert_called_once_with()
                    self.assertEqual(result, (0, *data) if size <= limit else (0, None, None))

    def test_incomplete_output_stops_the_suite(self):
        # 第1試験の全合格行だけを上限まで読めても、余分な1バイトを捨てない。
        case = CASES[0]._replace(lines=("x" * (1024 * 1024 - 1),))
        with patch.object(suite, "CASES", (case, CASES[1])):
            self.assertTrue(suite.matches(case, sample(case)))
            for index in (0, 1):
                for failure in ("overflow", "memory"):
                    with self.subTest(index=index, failure=failure):
                        files = [Mock(wraps=io.BytesIO()), Mock(wraps=io.BytesIO())]
                        child = Fake(sample(case))
                        if failure == "memory":
                            files[index].read.side_effect = MemoryError("private")
                        elif index == 0:
                            child.stdout += b"x"
                        else:
                            child.stderr = b"x" * (1024 * 1024 + 1)
                        self.check_failure(child, files, 1, "invalid_output", 0)

    def test_cleanup_failure_priority(self):
        for stage, error, err_close, out_close, overall, status, code in (
            ("create", OSError, None, OSError, 1, "execution_error", None),
            ("launch", KeyboardInterrupt, OSError, OSError, 130, "interrupted", None),
            ("wait", OSError, OSError, OSError, 1, "execution_error", None),
            ("wait", KeyboardInterrupt, OSError, OSError, 130, "interrupted", None),
            ("read", KeyboardInterrupt, OSError, OSError, 130, "interrupted", None),
            ("read", OSError, OSError, OSError, 1, "invalid_output", 0),
            ("close", None, KeyboardInterrupt, OSError, 130, "interrupted", None),
            ("close", None, OSError, KeyboardInterrupt, 130, "interrupted", None),
        ):
            with self.subTest(stage=stage, error=error, err_close=err_close):
                stdout, stderr = Mock(wraps=io.BytesIO()), Mock(wraps=io.BytesIO())
                stdout.close.side_effect = out_close
                stderr.close.side_effect = err_close
                child = Fake(sample(CASES[0]), code=-signal.SIGINT if stage == "close" else 0)
                if stage == "create":
                    stderr = error("private")
                elif stage == "launch":
                    child = error("private")
                elif stage == "wait":
                    child.wait.side_effect = error
                elif stage == "read":
                    stdout.read.side_effect = error
                self.check_failure(child, [stdout, stderr], overall, status, code)

    def check_failure(self, child, files, overall, status, code):
        got, lines, calls = self.invoke([child], progress=True, files=files)
        self.assertEqual((got, len(calls)), (overall, 0 if isinstance(files[1], OSError) else 1))
        row = {"id": CASES[0].path, "status": status, "exit_code": code}
        self.assertEqual(lines, [
            {"event": "start", "id": CASES[0].path},
            {"event": "finish", **row, "passed": None},
            {"ok": False, "cases": [row]},
        ])
        for file in files:
            if not isinstance(file, OSError):
                file.close.assert_called_once_with()

    def test_wait_polls_until_finished(self):
        case = CASES[0]
        child = Fake(sample(case))
        child.wait.side_effect = [subprocess.TimeoutExpired("example", 0.25), 0]
        with patch.object(suite, "CASES", (case,)):
            code, report, calls = self.invoke([child])
        self.assertEqual((code, report["ok"], len(calls)), (0, True, 1))
        self.assertEqual(child.wait.call_count, 2)
        self.assertTrue(all(call.kwargs["timeout"] > 0 for call in child.wait.call_args_list))

    def test_all_commands(self):
        self.assertEqual(len(CASES), 32)
        self.assertEqual(len({case.path for case in CASES}), 32)
        self.assertEqual(sum(len(case.lines) for case in CASES), 226)
        self.assertTrue(all((suite.ROOT / case.path).is_file() for case in CASES))
        self.assertEqual(sum(case.path.startswith("tests/mcp/") for case in CASES), 4)
        no_bin = {"tests/local/file_reports.py", "tests/local/intake_store.py", "tests/local/publication_store.py"}
        self.assertEqual({case.path for case in CASES if not case.needs_bin}, no_bin)
        code, report, calls = self.invoke([Fake(sample(case)) for case in CASES])
        self.assertEqual(code, 0)
        self.assertTrue(report["ok"])
        for case, call, row in zip(CASES, calls, report["cases"], strict=True):
            command = [sys.executable, "-B", "-X", "utf8", case.path]
            if case.path not in no_bin:
                command.append(str(suite.ROOT))
            self.assertEqual(call.args[0], command)
            self.assertEqual(call.kwargs["cwd"], suite.ROOT)
            self.assertEqual(row, {"id": case.path, "exit_code": 0, "status": "passed"})

    def test_stop_without_exposing_logs(self):
        output = sample(CASES[1])
        rows = output.splitlines(keepends=True)
        for child, status, exit_code in (
            (Fake(output, code=9), "failed", 9),
            (Fake(output, error=b"private"), "invalid_output", 0),
            (Fake(b"".join(rows[1:])), "invalid_output", 0),
            (Fake(output + rows[0]), "invalid_output", 0),
            (Fake(rows[1] + rows[0] + b"".join(rows[2:])), "invalid_output", 0),
            (Fake(rows[1] + b"".join(rows[1:])), "invalid_output", 0),
            (Fake(output[:-1]), "invalid_output", 0),
            (Fake(output + b"private\xff\n"), "invalid_output", 0),
            (OSError("private"), "execution_error", None),
            (Fake(output, code=-signal.SIGINT), "interrupted", -signal.SIGINT),
            (Fake(output, code=-11), "failed", -11),
            (KeyboardInterrupt(), "interrupted", None),
        ):
            with self.subTest(status=status, exit_code=exit_code):
                code, report, calls = self.invoke([Fake(sample(CASES[0])), child])
                self.assertEqual(code, 130 if status == "interrupted" else 1)
                self.assertFalse(report["ok"])
                self.assertEqual(len(calls), 2)
                self.assertEqual(report["cases"][-1], {"id": CASES[1].path, "status": status, "exit_code": exit_code})

    def test_measurements(self):
        for case in CASES:
            if case.path.endswith(("/exploration.py", "/recovery.py")):
                data = sample(case).decode()
                self.assertTrue(suite.matches(case, data.replace("\n", "\r\n").encode()))
                for old, new in (("2026-01", "2026-13"), ("350 bytes", "0 bytes"),
                                 (SECONDS, "-0.003 秒"), (POINT, ""), (SECONDS, "0.03 秒")):
                    self.assertFalse(suite.matches(case, data.replace(old, new, 1).encode()))

    def test_unix_messages(self):
        data = b"waiting for server to start.... done\nserver started\nPASS: example\n"
        end = b"waiting for server to shut down.... done\nserver stopped\n"
        self.assertEqual(suite.business_lines(data + end, unix=True), ["PASS: example"])
        self.assertNotEqual(suite.business_lines(data + end, unix=False), ["PASS: example"])
        for invalid in (data, end, data.replace(b"server started", b"PASS: example")):
            with self.assertRaises(ValueError):
                suite.business_lines(invalid, unix=True)

    def test_cluster_output_by_platform(self):
        start = b"waiting for server to start... done\nserver started\n"
        stop = b"waiting for server to shut down... done\nserver stopped\n"
        output = start + sample(CASES[0]) + stop
        for system, expected in (("posix", True), ("nt", False)):
            with self.subTest(system=system), patch.object(suite.os, "name", system):
                self.assertEqual(suite.matches(CASES[0], output), expected)
                self.assertTrue(suite.matches(CASES[0], sample(CASES[0])))
                self.assertFalse(suite.matches(CASES[0], output + b"extra\n"))

    def test_repeated_labels(self):
        case = Case("example", False, ("PASS: same", "PASS: different", "PASS: same"))
        self.assertTrue(suite.matches(case, b"PASS: same\nPASS: different\nPASS: same\n"))
        self.assertFalse(suite.matches(case, b"PASS: same\nPASS: same\nPASS: different\n"))


class Fake:
    def __init__(self, output, *, code=0, error=b""):
        self.wait = Mock(return_value=code)
        self.stdout = output
        self.stderr = error


if __name__ == "__main__":
    unittest.main()
