"""架空の改善依頼だけを読み、開発担当の返答を模擬する。"""

import json
from pathlib import Path
from subprocess import PIPE, Popen
import sys
from threading import Timer
import unittest
from uuid import uuid4


def reply(request, report="Fixed", **changes):
    fields = {"request_id": request["request_id"], "revision": request["revision"],
              "report": report, **changes}
    return json.dumps(fields).encode() + b"\n"


class RepairTrial(unittest.TestCase):
    def exchange(self, candidate, respond, expected):
        request_id = str(uuid4())
        with Popen([BINARY, candidate, request_id], stdin=PIPE, stdout=PIPE,
                   stderr=PIPE, bufsize=0) as child:
            # 依頼を返答より先に読む。出力の flush がなければ試験を失敗させる。
            timer = Timer(15, child.kill)
            timer.start()
            try:
                line = child.stdout.readline(1024)
                self.assertTrue(line.startswith(b"{") and line.endswith(b"\n"))
                pairs = json.loads(line, object_pairs_hook=list)
                self.assertEqual(len(pairs), 5)
                request = dict(pairs)
                self.assertEqual(request, {
                    "request_id": request_id,
                    "revision": 4,
                    "reproduce": "列を改名して旧設定で読む",
                    "expected": "対応のない列は停止",
                    "verify": "明示した対応で新旧の資料を試し、重複列も拒否する",
                })
                extra, log = child.communicate(respond(request))
            finally:
                timer.cancel()
        self.assertEqual(extra, b"")
        self.assertEqual(log, expected)
        self.assertEqual(child.returncode, 0 if expected.endswith(b"\nResolved\n") else 1)
        return request

    def test_verification_and_recovery(self):
        resolved = b"AwaitingVerification\nAwaitingRecovery\nResolved\n"
        first = self.exchange("new", reply, resolved)
        self.exchange("new", lambda r: reply(r) * 2, resolved)
        self.exchange("old", reply, b"AwaitingVerification\nOldColumnRejected\nUnresolved\n")
        self.exchange("new", lambda r: reply(r, "Unresolved"), b"Unresolved\n")
        self.exchange("new", lambda _: reply(first), b"Overdue\n")

    def test_entire_input_before_receipt(self):
        self.exchange("new", lambda r: reply(r).rjust(512),
                      b"AwaitingVerification\nAwaitingRecovery\nResolved\n")
        invalid = {
            "no reply": lambda r: b"",
            "partial": lambda r: reply(r)[:-3],
            "no newline": lambda r: reply(r)[:-1],
            "wrong revision": lambda r: reply(r, revision=5),
            "unknown report": lambda r: reply(r, "Run"),
            "extra field": lambda r: reply(r, command="private-test"),
            "duplicate": lambda r: b'{"report":"Fixed",' + reply(r)[1:],
            "missing field": lambda r: reply(r).replace(b'"revision": 4, ', b""),
            "array": lambda r: json.dumps([r["request_id"], 4, "Fixed"]).encode() + b"\n",
            "invalid UTF-8": lambda r: b"\xff" + reply(r),
            "too large": lambda r: reply(r).rjust(513),
            "other request on replay": lambda r: reply(r) + reply(r, request_id=str(uuid4())),
            "conflict": lambda r: reply(r) + reply(r, "Unresolved"),
            "partial replay": lambda r: reply(r) + reply(r)[:-1],
            "extra replay": lambda r: reply(r) * 3,
        }
        for name, respond in invalid.items():
            with self.subTest(name=name):
                self.exchange("new", respond, b"Overdue\n")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("信頼できる repair_trial の実行ファイルを1つ指定してください")
    BINARY = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
