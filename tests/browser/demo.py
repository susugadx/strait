"""架空の営業デスクを対話端末で開く。終了時に専用クラスタを破棄する。"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from lab import laboratory, packet


def main():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SystemExit("一時キーを扱うので本人の対話端末で実行してください。")
    if not all((Path("web/dist") / name).is_file() for name in
               ("index.html", "assets/app.js", "assets/app.css")):
        raise SystemExit("先に web/ で npm run build を実行してください。")
    with laboratory(sys.argv[1]) as lab, lab.http():
        print("架空データ専用です。次のリンクは保存・共有しないでください。")
        print(lab.url + "/#token=" + lab.token)
        while True:
            command = input("訂正例を追加するには 1、終了するには Enter を押してください。")
            if command == "":
                break
            if command == "1":
                lab.ingest(packet(True))
                print("ブラウザーの「最新を読み込む」で同名の候補と保存時の出典を確認できます。")


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        pass
