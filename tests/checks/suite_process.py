"""試験が後始末を続けられるよう、親の割込みで子の出力先を壊さない。"""

from contextlib import ExitStack
from pathlib import Path
import subprocess
from tempfile import TemporaryFile


OUTPUT_LIMIT = 1024 * 1024


def capture(command: list[str], *, cwd: Path) -> tuple[int, bytes | None, bytes | None]:
    close_failed = False

    def close(stream):
        nonlocal close_failed
        try:
            stream.close()
        except OSError:
            # 両方を閉じ、親の割込みや子の終了値を後始末の失敗で上書きしない。
            close_failed = True

    with ExitStack() as files:
        stdout = TemporaryFile()
        files.callback(close, stdout)
        stderr = TemporaryFile()
        files.callback(close, stderr)
        # Popen の with は例外の種類によって終了を待つ。子には割込みを転送しない。
        child = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL,
                                 stdout=stdout, stderr=stderr)
        while True:
            try:
                # Windows でも親が定期的に割込みを受け取れるようにする。
                code = child.wait(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                continue
        # 終了値が確定したら、合格の判定に必要な場合だけ出力を読む。
        if code != 0:
            return code, None, None
        try:
            stdout.seek(0)
            stderr.seek(0)
            output = stdout.read(OUTPUT_LIMIT + 1), stderr.read(OUTPUT_LIMIT + 1)
        except (OSError, MemoryError):
            return code, None, None
    if close_failed or any(len(data) > OUTPUT_LIMIT for data in output):
        return code, None, None
    return code, *output
