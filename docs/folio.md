# 自社集客と顧客運用を保存して再開する

同じ仕事に戻ったとき、どの資料で書いたのかを確認するためのローカル試験。架空の資料を使い、Web の HTTP 入口と PostgreSQL による保存を試す。現在は [営業](sales.md) に加えて [自社集客](acquisition.md) と [顧客向け報告](report.md) を扱う。実際の公開、連絡、計測、AI や外部認証は呼び出さない。

## 原稿と資料の改訂

- 自社集客では相談メモを選び、記事、SNS 原稿、サイト修正案をそれぞれ保存する。流入が未計測でも始められる。派生原稿の元記事は同じ仕事で保存した記事の特定版に固定する。派生原稿の本文や引用資料を改訂しても、元記事の版は変えない。新しい記事版をもとにする場合は別の原稿を作る。
- 顧客運用では前期と後期の集計資料を指定する。報告の数値と比較結果はその版から復元する。例ではフォーム送信イベントが20件から10件、実際の受付が8件から4件に減る。台帳が訂正されると最新の受付は5件になる。旧報告に残る4件と照合し、訂正を反映したい場合は新しい出典版を指定して改訂する。
- 報告の本文は人が入力した説明。記載した原因や金額の裏付けは資料に戻って確認する。施策実施前の2期間の比較から因果関係や損失額を推定しない。公開した版の記録、施策の実施と結果の追記はこの試験に含めない。

## ローカルの HTTP 入口

訂正したメモを取り込むとき、比較に必要な同じ仕事の旧版も今回の資料組に含める。現在の一覧には出典ごとの最新のメモを返す。原稿は資料組から訂正前後の両版を選んで引用できる。実施後の観測版まで引用している既存の原稿は、履歴の一部だけを返さず読取・再送を拒否する。

[営業と同じ制限](../SECURITY.md)を使用する。`STRAIT_PURPOSE` に `acquisition` または `client_operations` を指定した専用プロセスを試験側が起動する。省略時は `sales`。起動設定の目的・事業・仕事と現在の許可を照合する。営業の接触記録は営業だけで受け付ける。

| POST の送信先 | 本文 | 成功時の情報 |
| --- | --- | --- |
| `/api/context` | 空オブジェクト | 読取を許可した `scope` |
| `/api/work` | `operation: read_work` と `scope` | 目的文、最新の資料、比較、保存版の一覧 |
| `/api/work` | `operation: save_draft` と `scope`、`request_id`、`target`、`draft` | 保存した成果物の ID と版 |

[共通操作](api.md)と同じ新規・改訂の指定と応答形式を使う。業務別の `draft` は [記事](../crates/strait-contract/tests/fixtures/acquisition/article.json)・[投稿](../crates/strait-contract/tests/fixtures/acquisition/social.json)・[サイト修正案](../crates/strait-contract/tests/fixtures/acquisition/site.json)・[報告](../crates/strait-contract/tests/fixtures/report/draft.json) の例を参照。投稿とサイト修正案の元記事には保存応答の ID と版を使う。

読取結果の `sources` は最新の資料組で、各要素は出典情報 `evidence` と内容 `content` の組。顧客運用では前期・後期の順。保存版 `drafts` の `cited_sources` と `cited_content` はその原稿が指定した版を指定順に返す。`comparison` は現在の資料と各保存版のそれぞれについて返し、自社集客では null とする。読み戻す際に資料を再取得する外部通信はしない。

下書き、引用関係、受付は同じ取引で確定する。保存には同じ仕事の閲覧許可と保存許可の両方が必要。応答を失った場合は同じ要求を再送する。別の内容への ID の使い回しや、古い版を基点にした新しい改訂は競合になる。受付情報を確認するときも権限は再検査する。

## 専用 MCP から再開する

同じ仕事を [ローカル MCP](mcp.md) の `read_work` から開ける。事業・目的・仕事と閲覧許諾を毎回確かめ、HTTP の読取と同じ原稿、引用、比較を返す。MCP からの改訂は許可しない。一方の入口の閲覧許諾を撤回しても、もう一方の許諾まで変更しない。

## 試験

[営業の検査環境](sales.md)で実行する。DB だけを試す場合は専用の空の検査用 DB で 0005 まで順に適用した後、次を実行する。

```sh
psql -X -v ON_ERROR_STOP=1 -f db/migrations/0006_draft_purposes.sql
psql -X -v ON_ERROR_STOP=1 -f db/tests/draft_purposes.sql
```

HTTP 試験では Linux 上に別の隔離 DB を作って全移行と[架空例](../db/fixtures/folio.sql)を適用する。一般利用者としてリポジトリのルートで実行する。

```sh
export PATH="/usr/lib/postgresql/16/bin:$PATH"
cargo build --locked --manifest-path server/Cargo.toml --bins
python3 -B tests/local/folio.py server/target/debug
```

[通し試験](../tests/local/folio.py)で同時保存、再起動、資料訂正、許可の撤回、別の目的と事業、実受付の未取得・ゼロ・不変を確認する。少量の架空例向けに履歴を一括で返す。実データ用の取込、閲覧範囲と応答量の制限、実運用の認証は別途検証が必要。
