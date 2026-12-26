"""一時クラスタを使う業務試験を一つずつ実行する。"""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import signal
import sys

from local_cases import CASES, Case
from suite_process import capture


ROOT = Path(__file__).resolve().parents[2]


def business_lines(output: bytes, *, unix: bool) -> list[str]:
    text = output.decode("utf-8").replace("\r\n", "\n")
    if not text.endswith("\n"):
        raise ValueError("incomplete output")
    lines = iter(text[:-1].split("\n"))
    rows = []
    clusters = 0
    for line in lines:
        # lab.py は Unix のみ LC_ALL=C の pg_ctl -w の出力を継承する。
        if unix and re.fullmatch(r"waiting for server to start\.{3,} done", line):
            if next(lines, None) != "server started":
                raise ValueError("incomplete start")
            clusters += 1
        elif unix and re.fullmatch(r"waiting for server to shut down\.{3,} done", line):
            if clusters == 0 or next(lines, None) != "server stopped":
                raise ValueError("incomplete stop")
            clusters -= 1
        else:
            rows.append(line)
    if clusters:
        raise ValueError("missing stop")
    return rows


def matches(case: Case, output: bytes) -> bool:
    try:
        rows = business_lines(output, unix=os.name == "posix")
        for expected, line in zip(case.lines, rows, strict=True):
            if isinstance(expected, str):
                if expected != line:
                    return False
            else:
                match = expected.fullmatch(line)
                if not match:
                    return False
                if "utc" in match.groupdict():
                    datetime.fromisoformat(match["utc"])
    except ValueError:
        return False
    return True


def run_case(case: Case, binaries: str) -> tuple[str, int | None]:
    command = [sys.executable, "-B", "-X", "utf8", case.path]
    if case.needs_bin:
        command.append(binaries)
    try:
        returncode, stdout, stderr = capture(command, cwd=ROOT)
    except OSError:
        return "execution_error", None
    if returncode == -signal.SIGINT:
        return "interrupted", returncode
    if returncode != 0:
        return "failed", returncode
    if stdout is None or stderr is None or stderr or not matches(case, stdout):
        return "invalid_output", 0
    return "passed", 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries", type=Path, help="ビルド済みのサーバーバイナリのディレクトリ")
    parser.add_argument("--progress", action="store_true", help="着手と終了を1行ずつ JSON で通知する")
    args = parser.parse_args()
    if not __debug__ or sys.version_info[:2] != (3, 12):
        parser.error("Python 3.12 を最適化なしで使用してください")
    if not args.binaries.is_dir():
        parser.error("バイナリのディレクトリが必要です")
    binaries = str(args.binaries.resolve())
    results = []
    code = 0
    for case in CASES:
        if args.progress:
            print(json.dumps({"event": "start", "id": case.path}), flush=True)
        try:
            status, exit_code = run_case(case, binaries)
        except KeyboardInterrupt:
            status, exit_code = "interrupted", None
        result = {"id": case.path, "status": status, "exit_code": exit_code}
        results.append(result)
        if args.progress:
            # 全行と終了を照合できた試験だけ合格数を出す。復元点は合格行に含めない。
            passed = sum(isinstance(line, str) or "utc" not in line.groupindex
                         for line in case.lines) if status == "passed" else None
            print(json.dumps({"event": "finish", **result, "passed": passed}), flush=True)
        if status != "passed":
            code = 130 if status == "interrupted" else 1
            break
    print(json.dumps({"ok": code == 0, "cases": results}), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
