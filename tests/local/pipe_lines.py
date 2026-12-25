"""隔離 HTTP の起動 URL とブラウザーの合図を、改行まで期限付きで待つ。"""
from threading import Thread


class _PendingLine:
    def __init__(self, stream):
        self.value = None
        self.reader = Thread(target=self._receive, args=(stream,), daemon=True)
        self.reader.start()

    def _receive(self, stream):
        try:
            # 一行の上限は起動案内と短いイベント名専用。改行も確認する。
            line = stream.readline(4097)
        except (OSError, ValueError):
            return
        if line.endswith("\n"):
            self.value = line.strip()


def read_line(stream, timeout, message, *, peek=False):
    """同じ入口で順に呼ぶ。先読みや期限切れの後も同じ一行を待つ。

    子の停止とパイプの破棄は呼出元の finally が担う。待ち時間を
    超えた読取も、その子が出力を閉じると終了する。
    """
    pending = getattr(stream, "_pending_line", None)
    if pending is None:
        pending = stream._pending_line = _PendingLine(stream)
    pending.reader.join(timeout)
    if pending.reader.is_alive():
        raise TimeoutError(message)
    if pending.value is None:
        raise RuntimeError("子プロセスから完全な行を取得できません")
    if not peek:
        del stream._pending_line
    return pending.value
