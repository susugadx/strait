# 支払いがあった案の試し方を見直す

[探索](exploration.md)で決めた案の版と、[誰が何に支払ったか](purchase-evidence.md)を確認した資料を使う。[purchase_review](../analysis/strait_analysis/purchase_review.py) は作業別に、無料で済んだ範囲、維持にかかった負担、見送りの根拠、再検討する条件、次に確かめることを返す。

## 架空の練習室の例

旅行者が予約支援の試行料を支払った。空室の検索と夜間の予約のどちらにいくら支払ったかは分からない。作業を分けて調べる。

| 追加で確認したこと | 次に試す対象と方法 | 見送りを再検討する条件 |
| --- | --- | --- |
| 予約支援への支払いだけ | 両方の作業を無料で試し、作業別の提示料金を選んだかと実際の決済を分けて記録する | まだ見送りの根拠がない |
| 無料の空室表で検索できたが、夜間の予約はできなかった | 夜間予約だけを代行し、完了の可否と所要時間を比べる | 無料の検索で空室を探せない利用条件を確認する |
| 空室表の毎晩の更新に人件費がかかった | 夜間予約もいったん見送り候補。更新範囲を夜間枠に絞り、維持費と工数を記録する | 更新範囲を絞ったときの負担の変化を確認する |
| 更新記録の新版で夜間枠だけの更新による負担軽減を確認した | 夜間予約だけを再検討する。検索は引き続き見送り候補 | 以前の決済を夜間予約単独への支払いに読み替えない |

## 資料を渡す

1. 同じ仕事の `Scope`、案の `Evidence(option_id, revision)`、重複しない作業名のタプル `tasks` を指定する。作業と利用条件の切り分けは呼出側で行う。
2. 出典版ごとに `Material(extraction, direct, indirect)` を作る。`extraction` はその資料の支払いに関する `Extraction`。支払い明細がない場合も同じ仕事・案・出典版を指定し、明細の集合を空にする。無料代替と維持負担は直接の記録を `direct`、転載や伝聞を `indirect` に、それぞれ `Finding` の `frozenset` で渡す。
3. `Finding` に元の観測を識別する `observation_id`、作業名 `task`、種別 `kind`、具体的な内容 `detail`、UTC の観測時点 `observed_at` を指定する。種別は無料で足りた `free_covers`、不足した `free_gap`、維持が負担になった `upkeep_burden`、負担軽減を確認した `upkeep_eased`。判定は原資料と照合した人が付ける。観測時点が不明なら `None` にする。将来の観測は使えない。

## 調査対象の変化を試す

`analysis` で[練習室の決済例](purchase-evidence.md#練習室の予約支援を例に試す)を実行した同じ Python セッションに続けて貼り付ける。架空の照合関数が参照する `current` に、各段階で利用できる現行版を明示する。固定の時刻と許可は例の中だけで使う。

```python
from strait_analysis.purchase_review import Finding, Material, purchase_review

tasks = ("空室検索", "夜間予約")
table = Extraction(scope, option, Evidence("table", 1), frozenset(), frozenset())
log = Extraction(scope, option, Evidence("log", 1), frozenset(), frozenset())
free = Finding("search", tasks[0], "free_covers", "無料の空室表で検索できた", observed_at)
gap = Finding("booking", tasks[1], "free_gap", "空室表では夜間の予約ができなかった", observed_at)
cost = Finding("updates", tasks[1], "upkeep_burden", "毎晩の更新に人件費がかかった", observed_at)

def show(materials):
    review = purchase_review(scope, option, tasks, materials, now=now, check=check)
    print("決済", len(review.report.payments), "調査対象", "・".join(review.proposed_tasks) or "なし")

materials = (Material(account),)
show(materials)
current = frozenset({account.source, table.source})
materials += (Material(table, direct=frozenset({free, gap})),)
show(materials)
current = frozenset({account.source, table.source, log.source})
materials += (Material(log, direct=frozenset({cost})),)
show(materials)
```

```text
決済 1 調査対象 空室検索・夜間予約
決済 1 調査対象 夜間予約
決済 1 調査対象 なし
```

最後の行では両作業が見送り候補になる。決済は予約支援全体の1件のまま。

`account` と `log` は呼出側が確認した決済資料と更新記録の抽出。毎回 `purchase_report` で同じ許可と現行版を照合する。`check` は支払い資料に加えて反証にも使える全資料の現行版と利用可能な版を返す。訂正後の版は前の版の全明細と観測を置き換える。確認して観測が消えた場合には空集合を渡す。現行版の欠落、同じ版や観測 ID の内容違い、別の仕事や案の版は拒否する。撤回時や現行版が不明なときは旧版を選び直さず、照合を止める。

## 結果を読む

- `report` は従来の支払い集計。買手と元取引の数え方、七つの段階は変わらない。支払いの観測日が不明なら、決済資料の日付と対象作業の内訳を確認する。
- `tasks` の各 `observations` は同じ元観測をまとめて出典版を残す。`confirmed` は直接資料があり観測時点も確認できた場合だけ真。転載だけ、日付不明、記録自体がない場合も、無料で足りない、維持負担がないとは推定しない。
- 独立した観測には別の ID を使う。同じ作業で直接の観測が食い違えば双方を残し、利用条件や更新期間をそろえる確認課題にする。日付の新しさや転載数で優劣を決めない。
- `defer_reasons` は見送りを検討する直接の観測、`reconsider_when` はその理由ごとの再検討条件。`proposed_tasks` は見送り候補を除いた調査対象で、未確認の仮説も含む。`next_checks` で作業別の確認方法を読む。支払い確率の計算、実験の実施、案の採否や再開、保存は行わない。以前の判断や結果の履歴は探索側で管理する。

[架空例の試験](../analysis/tests/test_purchase_review.py)は `analysis` で `python3.12 -B -m unittest discover -s tests -p test_purchase_review.py -v` を実行する。Windows では `python.exe -B -X utf8` に同じ `-m` 以降を指定する。
