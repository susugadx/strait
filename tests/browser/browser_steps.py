"""ブラウザー操作と試験用のサーバーを同じ段階まで進める。"""
import json


def _event_line(browser, timeout_message, *, peek=False):
    # 一部の試験はこのモジュールを読み込んだ後に local を探索先に追加する。
    from pipe_lines import read_line
    return read_line(browser.stdout, 45, timeout_message, peek=peek)


def wait_event(browser, message):
    """次の合図が届いてから DB を操作し、その後に expect で照合・応答する。"""
    _event_line(browser, message, peek=True)


def expect(browser, event, reply=None):
    if _event_line(browser, "ブラウザー試験中断 " + event) != event:
        raise RuntimeError("ブラウザー試験中断 " + event)
    print(json.dumps(reply), file=browser.stdin, flush=True)
