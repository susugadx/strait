"""環境を絞って Node を呼ぶ試験で、Windows の一時領域も引き渡す。"""
import os


def browser_env():
    keys = ("PATH", "STRAIT_PLAYWRIGHT", "STRAIT_CHROMIUM")
    if os.name == "nt":
        # 一時領域の一致と利用可否は全入口に共通の chromium.mjs で確認する。
        keys += ("SYSTEMROOT", "STRAIT_BROWSER_TEMP", "TMP", "TEMP", "TMPDIR")
    return {key: os.environ[key] for key in keys if key in os.environ}
