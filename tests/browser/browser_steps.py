"""ブラウザー操作と試験用のサーバーを同じ段階まで進める。"""
import json
from select import select


def expect(browser, event, reply=None):
    if not select([browser.stdout], [], [], 45)[0] or browser.stdout.readline().strip() != event:
        raise RuntimeError("ブラウザー試験中断 " + event)
    print(json.dumps(reply), file=browser.stdin, flush=True)
