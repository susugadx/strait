"""Python 3.12 の軽量検査を選択した範囲で順に実行する。"""

import argparse
import ast
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import signal
import sys

from suite_process import capture


ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Suite:
    path: str
    count: int

    def command(self) -> tuple[Path, list[str]]:
        options = [sys.executable, "-B"]
        if os.name == "nt":
            options.extend(["-X", "utf8"])
        if self.path == "analysis/tests":
            return ROOT / "analysis", [*options, "-m", "unittest", "discover", "-s", "tests", "-v"]
        path = Path(self.path)
        if path.parent == Path("tests/browser"):
            return ROOT, [*options, "-m", "unittest", "discover", "-s", "tests/browser", "-p", path.name, "-v"]
        return ROOT, [*options, self.path, "-v"]

    def expected(self) -> set[str]:
        source = ROOT / self.path
        if self.path == "analysis/tests":
            files = sorted(source.glob("test*.py"))
        else:
            files = [source]
        names = set()
        for file in files:
            module = "__main__" if file.parent == ROOT / "tests/local" else file.stem
            names.update(methods(module, file.read_bytes()))
        if not names or len(names) != self.count:
            raise ValueError("試験数を確認してください")
        return names


COMMON = (Suite("analysis/tests", 309), Suite("tests/local/notifications.py", 18))
WINDOWS = COMMON + (
    Suite("tests/local/test_pipe_lines.py", 7),
    Suite("tests/local/test_lab_connection.py", 15),
    Suite("tests/local/test_windows_cluster.py", 36),
    Suite("tests/browser/test_browser_env.py", 3),
)


def methods(module: str, source: bytes) -> set[str]:
    # この案件の直接定義した TestCase だけを読む。検査前の import で試験を二重起動しない。
    names = set()
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "load_tests":
            raise ValueError("動的な試験一覧")
        if not isinstance(node, ast.ClassDef):
            continue
        bases = [ast.unparse(base) for base in node.bases]
        for method in node.body:
            if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) or not method.name.startswith("test"):
                continue
            if bases not in (["TestCase"], ["unittest.TestCase"]) or isinstance(method, ast.AsyncFunctionDef):
                raise ValueError("未対応の試験定義")
            name = f"{method.name} ({module}.{node.name}.{method.name}) ... ok"
            if name in names:
                raise ValueError("重複した試験名")
            names.add(name)
    return names


def matches(expected: set[str], stderr: bytes) -> bool:
    # unittest -v は成功行も集計も標準エラーに書く。個別名、全件数、末尾を別々に照合する。
    lines = stderr.decode("utf-8").replace("\r\n", "\n").split("\n")
    count = len(expected)
    return (
        len(lines) == count + 6
        and set(lines[:count]) == expected
        and lines[count:count + 2] == ["", "-" * 70]
        and re.fullmatch(rf"Ran {count} tests in [0-9]+\.[0-9]{{3}}s", lines[count + 2]) is not None
        and lines[-3:] == ["", "OK", ""]
    )


def run_suite(suite: Suite) -> tuple[str, int | None]:
    try:
        expected = suite.expected()
    except (OSError, ValueError, SyntaxError):
        return "invalid_definition", None
    cwd, command = suite.command()
    try:
        code, stdout, stderr = capture(command, cwd=cwd)
    except OSError:
        return "execution_error", None
    if code == -signal.SIGINT:
        return "interrupted", code
    if code != 0:
        return "failed", code
    try:
        if stdout == b"" and stderr is not None and matches(expected, stderr):
            return "passed", 0
    except UnicodeDecodeError:
        pass
    return "invalid_output", 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("target", choices=("common", "windows"), help="共通2組または Windows の全6組")
    parser.add_argument("--progress", action="store_true", help="着手と終了を1行ずつ JSON で通知する")
    args = parser.parse_args()
    if not __debug__ or sys.version_info[:2] != (3, 12):
        parser.error("Python 3.12 を最適化なしで使用してください")
    if args.target == "windows" and os.name != "nt":
        parser.error("Windows の実機で実行してください")
    results = []
    code = 0
    suites = WINDOWS if args.target == "windows" else COMMON
    for suite in suites:
        if args.progress:
            print(json.dumps({"event": "start", "id": suite.path}), flush=True)
        try:
            status, exit_code = run_suite(suite)
        except KeyboardInterrupt:
            status, exit_code = "interrupted", None
        result = {"id": suite.path, "status": status, "exit_code": exit_code}
        results.append(result)
        if args.progress:
            passed = suite.count if status == "passed" else None
            print(json.dumps({"event": "finish", **result, "passed": passed}), flush=True)
        if status != "passed":
            code = 130 if status == "interrupted" else 1
            break
    print(json.dumps({"target": args.target, "ok": code == 0, "cases": results}), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
