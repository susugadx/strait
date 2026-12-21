# 自社集客の下書き

[Issue #15](https://github.com/susugadx/strait/issues/15) の架空例では、流入の測定結果がまだない状態からテーマを選びます。相談メモに所要時間と日程変更についての質問があるため、「予約前のよくある質問」をテーマとします。検索需要は未検証の仮説として残します。指標欄には公開後7日間に確認する流入と、現在は未計測であることを記録します。

## 原稿の入力

各例は下書き本体の JSON です。各操作の共通項目は [業務操作](api.md) を参照してください。

| 種別 | 必須の内容 | 架空例 |
| --- | --- | --- |
| `article` 記事 | テーマ `theme`、選定理由 `rationale`、需要の仮説 `demand_hypothesis`、見出し `headline`、本文 `body`、確認予定の指標 `metric` | [記事](../crates/strait-contract/tests/fixtures/acquisition/article.json) |
| `social` SNS原稿 | 本文 `body`、確認予定の指標 `metric`、派生元 `article` | [SNS原稿](../crates/strait-contract/tests/fixtures/acquisition/social.json) |
| `site` サイト修正案 | 修正内容 `body`、確認予定の指標 `metric`、派生元 `article` | [サイト修正案](../crates/strait-contract/tests/fixtures/acquisition/site.json) |

各原稿に `kind` と `source_versions` を指定します。出典は `source_id` と `revision` の組で1件以上必要です。同じ出典の異なる版はそれぞれ指定できます。空白だけの本文、重複キー、重複する出典版、余分な項目、位置指定の配列は拒否します。

## 保存・再開で確かめる例

1. 架空の相談メモの出典版を引用して記事を保存します。SNS原稿とサイト修正案の `article` には、記事の保存時に返された `artifact_id` と `revision` を指定します。JSON例には架空の記事 ID と版1が入っています。
2. 保存処理では、派生元が同じ仕事に保存された記事の指定版であることを照合します。別の仕事の記事、存在しない版、記事以外の下書きの参照は拒否します。
3. 記事を版2に改訂し、別の入口で保存済みのSNS原稿とサイト修正案を開きます。派生元は記事の版1で、引用からは各原稿の保存時に指定した出典版をたどれます。
4. 保存と改訂による公開・送信・指標取得の呼び出しが各0件であることを確認します。未計測は実測ゼロと区別します。

## 契約の検査

`cargo test --locked --manifest-path crates/strait-contract/Cargo.toml --test acquisition` で3種の原稿の往復と入力の拒否条件を確認します。同じ仕事の保存済み記事との照合、許諾、永続化と改訂、別入口での再開は [受入条件](acceptance.md) に沿って利用入口から別途確認します。
