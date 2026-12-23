"""架空の仕事を対話端末で開く。終了時に専用クラスタを破棄する。"""
import argparse
from pathlib import Path
from subprocess import TimeoutExpired
from uuid import UUID
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
from lab import ComparisonDenied, laboratory, packet
from actions import allow_actions
from folio import configure, correct


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries", help="ビルド済みのサーバーがあるディレクトリ")
    parser.add_argument("purpose", nargs="?", choices=("sales", "acquisition", "client_operations", "exploration"), default="sales")
    parser.add_argument("--research", action="store_true", help="営業の追加調査の受付と内部確認を試す")
    parser.add_argument("--outcomes", action="store_true", help="集客・報告で実施後の結果の追記を試す")
    parser.add_argument("--intake", action="store_true", help="顧客報告に架空明細を取り込んで単価を確認する")
    parser.add_argument("--discover", action="store_true", help="地域と業種だけで架空名簿を検索し、比較する")
    args = parser.parse_args()
    if args.discover and (args.purpose != "sales" or args.research):
        parser.error("--discover は営業の最初の探索だけに使えます。")
    if args.intake and (args.purpose != "client_operations" or args.research or args.outcomes):
        parser.error("--intake は顧客運用の架空例だけで単独で使えます。")
    if args.outcomes and args.purpose not in ("acquisition", "client_operations"):
        parser.error("--outcomes は自社集客か顧客運用の架空例だけで使えます。")
    if args.research and args.purpose != "sales":
        parser.error("--research は営業の架空例だけで使えます。")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SystemExit("一時キーを扱うので本人の対話端末で実行してください。")
    if not all((Path("web/dist") / name).is_file() for name in
               ("index.html", "assets/app.js", "assets/app.css")):
        raise SystemExit("先に web/ で npm run build を実行してください。")
    if args.purpose == "exploration":
        from exploration import prepare, records, web_grant
        from lab import empty_cluster

        scope = records()[0]["scope"]
        with empty_cluster(args.binaries) as lab:
            prepare(lab, scope)
            web_grant(lab, scope, "read_work")
            web_grant(lab, scope, "save_draft")
            return interact(lab, scope)
    with laboratory(args.binaries, seed_sales=not args.discover) as lab:
        if args.discover:
            return start_discovery(lab)
        if args.intake:
            from intake_demo import interact as interact_intake

            return interact_intake(lab)
        scope = None if args.purpose == "sales" else configure(lab, args.purpose)
        if scope is not None:
            allow_actions(lab, scope)
            if args.outcomes:
                from outcome_store import allow as allow_outcomes

                allow_outcomes(lab, args.purpose)
        if args.research:
            prepare_research(lab)
        interact(lab, scope, args.research)


def start_discovery(lab):
    from registry import comparison, find

    print("架空の名簿を照合します。会社名やサイトは不要です。")
    while True:
        region = input("地域（架空市・架空町、空欄で終了） ").strip()
        if not region:
            return
        industry = input("業種（例 自転車修理） ").strip()
        if not industry:
            print("業種を指定してください。")
            continue
        candidates = find(lab, region, industry)
        if candidates is None:
            raise SystemExit("探索できません。閲覧許可と入力を確認してください。")
        print(f"該当する登録は{len(candidates)}件です。")
        for item in candidates:
            print(item["name"], item["proposal_basis"], "未確認", "・".join(item["unverified"]))
        if len(candidates) != 2:
            print("2件の比較には候補が足りません。条件を見直してください。")
            continue
        if input("この2件を比較するには「比較」と入力してください。 ") == "比較":
            lab.ingest(comparison(region, industry, candidates))
            return interact(lab, None, discovery=candidates)


def prepare_research(lab):
    from research import RESEARCH, permit
    from resume import STEPS, grant_worker

    for name in ("research", "resume", "receipt"):
        lab.sql("", "-f", f"db/fixtures/{name}.sql")
    lab.scope["STRAIT_WEB_RESEARCH_DEMO"] = "1"
    permit(lab, RESEARCH)
    for operation in STEPS:
        grant_worker(lab, operation)


def process_research(lab, entry):
    from worker import worker, worker_env

    try:
        run_id = UUID(entry.strip())
    except ValueError:
        return False
    if not run_id.int or str(run_id) != entry.strip().lower():
        return False
    try:
        return worker(lab, worker_env(lab, str(run_id))).returncode == 0
    except TimeoutExpired:
        return False


def interact(lab, scope, research=False, *, discovery=None):
    with lab.http():
        print("架空データ専用です。次のリンクは保存・共有しないでください。")
        print(lab.url + "/#token=" + lab.token)
        if scope and scope["purpose"] == "exploration":
            input("終了すると架空の比較記録も消えます。終了するには Enter を押してください。")
            return
        corrected = False
        while True:
            prompt = "訂正例を追加するには 1、"
            if research:
                prompt += "受付済みの追加調査を1件処理するには 2、"
            command = input(prompt + "終了するには Enter を押してください。")
            if command == "":
                break
            if command == "2" and research:
                ok = process_research(lab, input("営業画面の受付 ID を入力してください。"))
                print("内部確認が完了しました。" if ok else "処理の完了を確認できませんでした。")
                print("営業画面で受付 ID を指定し「状態を確認」を押してください。")
            if command == "1":
                if not corrected:
                    if discovery is not None:
                        from registry import corrected as correction

                        lab.ingest(correction(lab, discovery))
                    elif scope is None:
                        lab.ingest(packet(True))
                    else:
                        correct(lab, scope)
                    corrected = True
                print("訂正例を追加済みです。「最新を読み込む」で資料と保存版を確認できます。")


if __name__ == "__main__":
    try:
        main()
    except ComparisonDenied as error:
        raise SystemExit(str(error)) from None
    except (EOFError, KeyboardInterrupt):
        pass
