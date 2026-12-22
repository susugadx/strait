"""架空の3業務を切り替え、同じ一時 DB の保存内容を開き直す。"""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from actions import allow_actions
from folio import configure, correct
from lab import Lab, SCOPE, laboratory, packet
from unit_cost import add_run, measured


CHOICES = {"1": "sales", "2": "acquisition", "3": "client_operations"}


def _check_purpose(purpose):
    if purpose not in CHOICES.values():
        raise ValueError("架空例の対象外の業務です。")


def select_work(lab, purpose):
    """接続先だけを共有し、目的を明示した新しい入口を用意する。"""
    _check_purpose(purpose)
    selected = Lab(lab.pg["PGHOST"], lab.path)
    selected.scope["STRAIT_PURPOSE"] = purpose
    selected.mcp_env["STRAIT_PURPOSE"] = purpose
    return selected


def prepare(lab, *, unit_cost=False):
    """ラボで準備済みの営業に、集客と顧客運用を初回だけ追加する。"""
    if hasattr(lab, "_revisit_steps"):
        return
    for purpose in ("acquisition", "client_operations"):
        selected = select_work(lab, purpose)
        scope = configure(selected, purpose)
        allow_actions(selected, scope)
        if unit_cost and purpose == "client_operations":
            add_run(lab, scope, 2, 1, 1, cost=measured(12000), receptions=measured(6, "provisional"))
    lab._revisit_unit_cost = unit_cost
    lab._revisit_steps = dict.fromkeys(CHOICES.values(), 0)


def advance_example(lab, purpose) -> bool:
    """選んだ業務の次の資料を、この一時 DB に取り込む。"""
    _check_purpose(purpose)
    step = lab._revisit_steps[purpose]
    scope = {**SCOPE, "purpose": purpose}
    if lab._revisit_unit_cost and purpose == "client_operations":
        receptions = (8, 5)
        if step >= len(receptions):
            return False
        add_run(lab, scope, step + 3, 1, step + 2, receptions=measured(receptions[step]))
    else:
        if step:
            return False
        if purpose == "sales":
            lab.ingest(packet(True))
        else:
            correct(lab, scope)
    lab._revisit_steps[purpose] += 1
    return True


def _next_selection(lab, purpose=None):
    action = "確定・訂正" if lab._revisit_unit_cost and purpose == "client_operations" else "訂正"
    correction = f"、c {action}" if purpose else ""
    while True:
        command = input(f"1 営業、2 自社集客、3 顧客運用{correction}、空の Enter で終了 > ").strip()
        if not command or command in CHOICES:
            return CHOICES.get(command)
        if command == "c" and purpose is not None:
            added = advance_example(lab, purpose)
            print(f"{action}例を追加しました。" if added else f"この業務の{action}例は追加済みです。")
            print("画面の「最新を読み込む」で資料と保存版を確認できます。")
        else:
            print("表示された選択肢を入力してください。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries", help="ビルド済みのサーバーがあるディレクトリ")
    parser.add_argument("--unit-cost", action="store_true", help="顧客運用で実受付1件当たりの費用を試す")
    args = parser.parse_args()
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SystemExit("一時キーを扱うので本人の対話端末で実行してください。")
    if not all((Path("web/dist") / name).is_file() for name in
               ("index.html", "assets/app.js", "assets/app.css")):
        raise SystemExit("先に web/ で npm run build を実行してください。")

    with laboratory(args.binaries) as lab:
        prepare(lab, unit_cost=args.unit_cost)
        purpose = _next_selection(lab)
        while purpose is not None:
            with select_work(lab, purpose).http() as web:
                print("架空データ専用です。次のリンクは保存・共有しないでください。")
                print(web.url + "/#token=" + web.token)
                purpose = _next_selection(lab, purpose)


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        pass
