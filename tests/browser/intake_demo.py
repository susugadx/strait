"""架空明細の取込を、顧客運用の画面を見ながら一段ずつ進める。"""

from intake import COST, RECEPTIONS, receipt, request, row
from published import check_publication, check_waiting, enable_publication, prepare
from unit_cost import calculated, measured


def confirm(instructions):
    print(instructions)
    while True:
        answer = input("確認できたら「確認」と入力。中止は空のまま Enter。 ").strip()
        if answer in ("確認", ""):
            return answer == "確認"


def import_details(lab, scope, generation, expected, rows, outcomes, held=()):
    incoming = request(scope, 0x940 + generation, expected, *rows)
    if lab.post("intake", incoming) != receipt(incoming, generation, outcomes, held):
        raise SystemExit("明細取込の受付が想定と一致しません。デモを終了します。")


def read_work(lab, read):
    response = lab.post("work", read)
    if response.get("status") != "ok" or response["result"]["scope"] != read["scope"]:
        raise SystemExit("顧客運用の仕事を確認できません。デモを終了します。")
    return response["result"]


def wait_for_saved(lab, read, confirmed_work):
    while confirm(
        "画面の「最新を読み込む」を押し、確定8件・1,500円/件を確認します。\n"
        "架空の報告文・未確定事項・次の確認事項を入力し、「下書きを保存する」を押してください。"
    ):
        work = read_work(lab, read)
        if work["drafts"]:
            saved, = work["drafts"]
            assert saved["revision"] == 1
            assert saved["unit_cost"] == confirmed_work["unit_cost"]
            assert saved["comparison"] == confirmed_work["comparison"]
            assert saved["cited_sources"] == [source["evidence"] for source in confirmed_work["sources"]]
            assert saved["cited_content"] == [source["content"] for source in confirmed_work["sources"]]
            return work
        print("保存済みの下書きがまだありません。画面の保存結果を確認してください。")
    return None


def interact(lab):
    if not __debug__:
        raise SystemExit("照合を有効にするため、Python の最適化を使わずに実行してください。")

    read = prepare(lab)
    scope = read["scope"]
    enable_publication(lab)
    cost_row = row(COST, 1, "円", "12000")
    provisional = row(RECEPTIONS, 1, "件", "6", "provisional")
    confirmed = row(RECEPTIONS, 2, "件", "8")
    conflict = row(RECEPTIONS, 2, "件", "99")
    corrected = row(RECEPTIONS, 3, "件", "5")
    cost = measured(12000)

    with lab.http():
        import_details(lab, scope, 1, "both", (cost_row, provisional), ["first", "first"])
        initial = read_work(lab, read)
        check_publication(initial, 2, 1, 1, cost, measured(6, "provisional"),
                          calculated(2000, "provisional"))
        print("本人だけが使う架空例です。一時リンクを記録・共有しないでください。")
        print(lab.url + "/#token=" + lab.token)
        if not confirm("ブラウザーでリンクを開き、費用12,000円、暫定6件・2,000円/件を確認します。"):
            return
        assert read_work(lab, read) == initial

        import_details(lab, scope, 2, "receptions", (confirmed,), ["updated"])
        current = read_work(lab, read)
        check_publication(current, 3, 1, 2, cost, measured(8), calculated(1500))
        saved_work = wait_for_saved(lab, read, current)
        if saved_work is None:
            return
        assert saved_work == {**current, "drafts": saved_work["drafts"]}

        import_details(lab, scope, 3, "receptions", (conflict,), ["conflict"], [RECEPTIONS])
        waiting = read_work(lab, read)
        check_waiting(waiting)
        assert waiting["drafts"] == saved_work["drafts"]
        if not confirm(
            "確定時と同じ版に異なる受付件数が届きました。ブラウザーでページを再読み込みし、"
            "最新の比較の保留を確認します。続いて保存済みの下書きを開き、1,500円/件を確認します。"
        ):
            return
        assert read_work(lab, read) == waiting

        import_details(lab, scope, 4, "receptions", (confirmed,), ["replay"])
        assert read_work(lab, read) == saved_work
        if not confirm(
            "正規の受付行を再取込しました。「最新を読み込む」の後に「新しい報告」を開き、"
            "最新の比較が確定8件・1,500円/件に戻ったことを確認します。"
        ):
            return
        assert read_work(lab, read) == saved_work

        import_details(lab, scope, 5, "receptions", (corrected,), ["updated"])
        latest = read_work(lab, read)
        check_publication(latest, 4, 1, 3, cost, measured(5), calculated(2400))
        assert latest["drafts"] == saved_work["drafts"]
        if not confirm(
            "「最新を読み込む」の後に保存済みの下書きを開き、保存時の1,500円/件を"
            "「単価CSVを保存」で保存します。「最新の資料を反映」で5件・2,400円/件を表示し、"
            "もう一度CSVを保存します。2ファイルの整数商と受付出典版を照合してください。"
        ):
            return
        assert read_work(lab, read) == latest
        print("明細取込のデモを終了します。ブラウザーのタブを閉じてください。")
