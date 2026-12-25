"""架空の子だけで HTTP 起動とブラウザーのパイプ待機を確かめる。"""
from contextlib import contextmanager
import os
from pathlib import Path
from subprocess import PIPE, Popen
import sys
import unittest
from unittest.mock import Mock, patch

from lab import Lab
from pipe_lines import read_line

# 後続の試験が local/sales.py を読み込めるよう、ブラウザー側の優先はここだけにする。
with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "browser"), *sys.path]):
    from browser_steps import expect, wait_event


@contextmanager
def child(code):
    with Popen([sys.executable, "-B", "-c", "import sys\n" + code],
               stdin=PIPE, stdout=PIPE, text=True, encoding="utf-8") as process:
        try:
            yield process
        finally:
            process.stdin.close()
            process.wait(timeout=5)


class PipeLines(unittest.TestCase):
    def test_buffered_events_and_preview(self):
        with child("""
print('open\\nretarget\\nresume', flush=True)
for _ in range(3):
    if sys.stdin.readline() != 'null\\n':
        sys.exit(1)
""") as browser:
            expect(browser, "open")
            wait_event(browser, "条件変更待ち")
            wait_event(browser, "条件変更待ち")
            expect(browser, "retarget")
            expect(browser, "resume")
            self.assertEqual(browser.wait(timeout=5), 0)

    def test_partial_timeout_then_complete(self):
        with child("""
print('open', end='', flush=True)
sys.stdin.readline()
print('', flush=True)
""") as browser:
            with self.assertRaises(TimeoutError):
                read_line(browser.stdout, 0.1, "待機")
            reader = browser.stdout._pending_line.reader
            with self.assertRaises(TimeoutError):
                read_line(browser.stdout, 0.1, "待機")
            self.assertIs(reader, browser.stdout._pending_line.reader)
            print("release", file=browser.stdin, flush=True)
            expect(browser, "open")

    def test_timeout_cleanup(self):
        with child("sys.stdin.readline()") as browser:
            with self.assertRaises(TimeoutError):
                read_line(browser.stdout, 0.1, "待機")
            reader = browser.stdout._pending_line.reader
        reader.join(timeout=2)
        self.assertFalse(reader.is_alive())

    def test_line_limit(self):
        with child("print('x' * 4096)") as process:
            self.assertEqual(len(read_line(process.stdout, 5, "合図待ち")), 4096)

    def test_incomplete_or_invalid_output(self):
        for code in ("pass", "print('private', end='')", "print('x' * 4097)",
                     "sys.stdout.buffer.write(b'private\\xff\\n')"):
            with self.subTest(case=code), child(code) as browser:
                with self.assertRaises(RuntimeError) as failure:
                    expect(browser, "open")
                self.assertNotIn("private", str(failure.exception))

    def test_unexpected_event_gets_no_reply(self):
        with child("print('private', flush=True); sys.exit(int(bool(sys.stdin.read())))") as browser:
            with self.assertRaises(RuntimeError) as failure:
                expect(browser, "open", {"token": "private"})
            self.assertNotIn("private", str(failure.exception))
            browser.stdin.close()
            self.assertEqual(browser.wait(timeout=5), 0)

    def test_http_start(self):
        windows = None
        if os.name == "nt":
            # 起動案内だけを待つ。実際の DB や資格は作らない。
            windows = Mock(directory=Path("."), client=Mock(return_value={}), application=Mock(return_value={}))
        for url in ("http://127.0.0.1:1234", "private"):
            with child(f"print({url!r}, flush=True); sys.stdin.readline()") as proc, patch("lab.Popen", return_value=proc):
                lab = Lab(".", ".", windows=windows)
                if url == "private":
                    with self.assertRaises(RuntimeError) as failure, lab.http():
                        self.fail("起動拒否の確認")
                    self.assertNotIn(url, str(failure.exception))
                else:
                    with lab.http():
                        self.assertEqual(lab.url, url)
                self.assertIsNotNone(proc.poll())


if __name__ == "__main__":
    unittest.main()
