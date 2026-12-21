"""架空の仕事を対話端末で開く。終了時に専用クラスタを破棄する。"""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from lab import laboratory, packet
from actions import allow_actions
from folio import configure, correct


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries", help="ビルド済みのサーバーがあるディレクトリ")
    parser.add_argument("purpose", nargs="?", choices=("sales", "acquisition", "client_operations"), default="sales")
    args = parser.parse_args()
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SystemExit("一時キーを扱うので本人の対話端末で実行してください。")
    if not all((Path("web/dist") / name).is_file() for name in
               ("index.html", "assets/app.js", "assets/app.css")):
        raise SystemExit("先に web/ で npm run build を実行してください。")
    with laboratory(args.binaries) as lab:
        scope = None if args.purpose == "sales" else configure(lab, args.purpose)
        if scope is not None:
            allow_actions(lab, scope)
        interact(lab, scope)


def interact(lab, scope):
    with lab.http():
        print("架空データ専用です。次のリンクは保存・共有しないでください。")
        print(lab.url + "/#token=" + lab.token)
        corrected = False
        while True:
            command = input("訂正例を追加するには 1、終了するには Enter を押してください。")
            if command == "":
                break
            if command == "1":
                if not corrected:
                    if scope is None:
                        lab.ingest(packet(True))
                    else:
                        correct(lab, scope)
                    corrected = True
                print("訂正例を追加済みです。「最新を読み込む」で資料と保存版を確認できます。")


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        pass
