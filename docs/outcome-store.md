# 手動で実施した施策の結果を記録する

[自社集客と顧客運用](folio.md)で[実施済みと記録した施策](action-store.md)に、本人が後から確認した件数や、確認できなかった理由を残す。実施を記録した時点の観測は0件。結果を記録しても外部からの取得、公開、送信は行わない。施策の効果や因果関係の判定は含まない。

## 隔離 DB の準備

[架空例の制限](../SECURITY.md)を守り、使い捨ての `strait_lab` だけを使う。通常の移行に追加しない。[施策の準備](action-store.md)で `actions.sql` まで適用した後、接続先と未適用であることを所有者が確認し、リポジトリのルートから一度だけ実行する。

旧版のプロセスを止め、`psql -X -d strait_lab -c "SELECT current_database(), to_regclass('strait_lab.outcome_events') IS NULL AS missing;"` で対象と未適用（`missing` が真）を確認する。集客と顧客運用では結果を記録しない場合も読取に必要で、未適用のままでは `unavailable` となる。適用に失敗した場合は起動を見合わせる。

```sh
psql -X -v ON_ERROR_STOP=1 -d strait_lab -f db/fixtures/outcomes.sql
```

読み込んだだけでは追記できない。所有者が対象の主体・事業・目的・仕事に一致する Web の `read_work` の発行番号を確認し、`strait_lab.outcome_grants(grant_id)` に1件登録する。原稿の保存、施策の記録、営業の接触記録の許可は流用しない。

## 結果を保存する

[仕事ごとの認可](access.md)に従い、実行ロール `strait_app` で要求ごとに短い `READ COMMITTED` 取引を開く。`strait.begin_access` で Web の閲覧を確認した同じ取引で、[専用 SQL](../db/fixtures/outcomes.sql) の次の関数を使う。`strait_lab.may_record_outcome()` は照会時の許可を示す。記録時に閲覧と結果追記の両方を改めて確認する。

```sql
SELECT strait_lab.record_outcome(
    :'req', :'implementation', :'outcome', 0, 'receptions',
    '2025-02-02T00:00:00+09:00', '2025-02-09T00:00:00+09:00', '+09:00',
    'observed', 'provisional', 0, '架空の受付台帳を確認。集計は暫定。'
);
```

- 例では2月1日に実施済みの施策を使う。`implementation` は同じ仕事の `strait_lab.action_events` で `accepted` の行の `implementation_id`。保留と見送りには結果を付けられない。要求 ID `req` と観測 ID `outcome` にはそれぞれ新しい UUID を指定する。各 ID に全桁ゼロは使えない。
- 初回の `expected_revision` は0。例えば後日2件と確定したら、同じ観測 ID に対し、新しい要求 ID で直前の版1を指定し、確定状態を `final`、値を2にして注記を更新する。版2が追加され、版1の暫定ゼロも残る。確定後の訂正も同じ手順を使う。
- 実施 ID、指標 `metric`、期間の両端と時差は固定する。異なる観測には新しい観測 ID を使う。指標は `receptions`（受付件数）または `visits`（訪問件数）、単位は `count`。結果種別は顧客運用が `supported_business_result`、自社集客が `other`。
- 期間は実施日時以降で、開始を含み終了を含まない。開始より終了が後で、記録時には終了していること。両端の年は UTC と指定時差での現地時刻の両方で1〜9999とする。元の時差 `zone` は[既存の範囲](database.md)に従う。注記 `note` は全状態で必須。空白だけを除き1〜2,000文字とする。

| 取得状態 `status` | 確定状態 `finality` | 値 `amount` |
| --- | --- | --- |
| `observed` 実測 | `provisional` 暫定、または `final` 確定 | 0〜2,147,483,647の整数 |
| `not_collected` 未取得、`failed` 取得失敗、`missing` 欠測 | `NULL` | `NULL` |

## 読み直しと再送

Web と専用 MCP の各閲覧資格で、同じ仕事の `strait_lab.outcome_events` を `ORDER BY event_id` で読める。閲覧範囲は既存の `read_work` の行制限に従う。要求 ID と許可の発行番号は返さない。実施 ID から施策と保存当時の原稿・報告の版に戻れる。

`strait.outcomes` に各版を追加し、`strait.current_outcomes` で最新の状態を確認する。版ごとに測定専用の実行と固有の出典（版1）を作る。取得できなかった場合にも、本人申告があったことをこの資料で示す。`measurement_run_id` と `source_id`、`source_revision` から同じ仕事の `run_sources` を通じて申告資料をたどれる。`manual_outcome` と記した出典には、実施・観測の ID と版、結果種別、指標、単位、UTC の期間と元の時差、取得・確定状態、値、注記を残す。`observed_at` は申告を記録した日時。原稿用の資料組と外部取得の記録には含めない。

- 成功時は受付 ID を返す。応答が消えたら同じ要求 ID と全項目で再送する。訂正後に旧版を再送しても当時の受付 ID を返す。同時に同じ要求が届いても、実行・出典・結果・受付は各1件。
- 許可がなければ再送でも `NULL`。新規要求で入力が不正な場合や、同じ仕事に対象の実施記録がない場合も `NULL`。未対応の観測版を引用した原稿・報告がある仕事では施策と同様に新規と再送を拒否する。
- 同じ事業・主体で使用済みの要求 ID を変更した内容や別の操作に使うと競合する。直前版の違い、固定項目の変更、この受付を経ていない最新の観測版への追記も競合。競合（`P0001`）では取引を取り消してから履歴を再確認する。
- 結果追記だけ撤回すれば履歴を引き続き読める。閲覧を撤回すると、その発行番号の追記許可も失効する。再発行後の許可で過去の要求を再送すると競合する。

## 試験

[集客・顧客運用の試験環境](folio.md#試験)で Linux の一般利用者としてリポジトリのルートから実行する。

```sh
export PATH="/usr/lib/postgresql/16/bin:$PATH"
cargo build --locked --manifest-path server/Cargo.toml --bins
python3 -B tests/local/outcome_store.py server/target/debug
```

実施直後の観測が0件であること、未取得と実測ゼロの違い、訂正前後の出典、再送と競合、許可の撤回と再発行を照合する。この試験の結果記録と閲覧は DB の操作に限る。[HTTP と専用 MCP の試験](outcomes.md#試験)では実際の入口を使って確認する。
