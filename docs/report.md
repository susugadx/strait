# 顧客向け報告の計測と受付を照合する

問い合わせフォームの送信完了イベントが20件から10件に減ったとき、受付台帳を確認すると、実際の受付も減ったのか、計測経路を点検すべきかを切り分けられる。[顧客運用の受入例](acceptance.md)に沿って、[報告用の比較処理](../crates/strait-contract/src/report.rs)を架空資料で試す。

比較した結果を説明する際は、[回答に使う件数](report-claims.md)を引用先の資料と照合できる。保存した時点の回答には、そのときに引用した版を使う。

## 同じ対象の2期間を比べる

[前期](../crates/strait-contract/tests/fixtures/report/before.json)は2026年12月1日から7日まで、イベント20件、受付8件。後期は8日から14日まで。いずれも UTC+09:00 で、翌日午前0時を終了境界とし、その時刻は含めない。

| 後期の資料 | イベント | 受付 | 照合結果と確認事項 |
| --- | ---: | ---: | --- |
| [両方減少](../crates/strait-contract/tests/fixtures/report/after.json) | 10 | 4 | `both_decreased_cause_unknown`。両方減少したが、原因は未確定 |
| [受付は不変](../crates/strait-contract/tests/fixtures/report/steady_receptions.json) | 10 | 8 | `check_measurement`。計測経路を点検する。計測漏れの有無は未確認 |
| [受付が未取得](../crates/strait-contract/tests/fixtures/report/unavailable.json) | 10 | 未取得 | `pending`。イベントの減少は記録し、受付を確認するまで判断を保留 |
| [受付ゼロ](../crates/strait-contract/tests/fixtures/report/zero.json) | 10 | 0 | `both_decreased_cause_unknown`。実測ゼロを受付の減少として扱う |
| [両方不変](../crates/strait-contract/tests/fixtures/report/unchanged.json) | 20 | 8 | `unchanged`。どちらにも件数の変化はない |

`report::compare` は、例えば受付が不変の例で次の結果を返す。

```json
{"events":"decreased","receptions":"unchanged","assessment":"check_measurement"}
```

各指標の変化は減少 `decreased`、不変 `unchanged`、増加 `increased`、不明 `unknown` のいずれか。前期・後期の一方でも未取得なら、その指標だけを不明とし、総合判断 `assessment` は `pending` とする。両方の変化が分かり、表にない組み合わせなら `other_changes` とする。施策の効果や損失額は算出しない。

## 下書きと出典の版

[下書き](../crates/strait-contract/tests/fixtures/report/draft.json)の `report::Draft` には本文 `body`、不確かな点 `uncertainties`、次の確認事項 `next_steps` を空白だけでない文字列で入力する。前期 `before` と後期 `after` は、それぞれ出典 ID と版の組で指定する。同一の組を二度指定したり、件数や判定を別項目で入力したりすると拒否する。本文は人が編集した記述として扱い、数値の根拠は資料で確かめる。

1. 接続側は[仕事ごとの認可](access.md)を確認し、同じ顧客、目的 `client_operations`、仕事の範囲で `Draft::source_versions()` が返す前期、後期の順に指定版を読む。出典の利用条件と取得日時を確認する。
2. 各資料の内容を `report::Observation` として読み、出典の期間と `Observation::period()` を照合する。JSON は各階層でオブジェクトを使い、重複キーを失う変換の前に検証する。未知の項目や必須項目の省略も拒否する。
3. 対象 `subject_id`、イベントの定義 `event_definition`、受付の定義 `reception_definition` が一致し、単位 `unit` が「件」であることを確認する。[共通の期間形式](api.md)を使い、UTC オフセットと期間の長さをそろえる。前期の終了と後期の開始は同時刻でも間隔があってもよい。逆順や重複を含め、比較条件が合わなければ判定を返さない。
4. 後期の受付4件が[5件に訂正](../crates/strait-contract/tests/fixtures/report/corrected.json)されたら、後期の同じ出典 ID に版2を追加する。以前の下書きは版1を参照し続ける。訂正を反映するには版2を指定して報告を改訂する。権限を失った版を別の資料で代用しない。

`events` と `receptions` は両方必須。実測は `{"state":"measured","value":"0"}` のように、0〜18446744073709551615 の十進整数を文字列で指定する。符号、余分な先頭ゼロ、小数、指数表記は使えない。未取得は `{"state":"not_acquired"}` とする。この比較が扱うのはこの2状態に限る。欠測、取得失敗、利用許諾の不足を未取得やゼロに読み替えない。

後期の集計から費用と受付の出典版を指定した場合は、[実受付1件当たりの費用](unit-cost.md)も確認できる。下書きの引用は前期・後期の2件のままで、後期の版を介して保存時の明細に戻る。

## 比較処理の試験

リポジトリのルートで次を実行する。

```text
cargo test --locked --manifest-path crates/strait-contract/Cargo.toml --test report
```

[試験](../crates/strait-contract/tests/report.rs)は上記の架空例、定義や期間の不一致、入力の誤り、出典版の指定を確認する。DB での版取得・認可、画面での編集・再開、施策の実施・評価は別途確認する。
