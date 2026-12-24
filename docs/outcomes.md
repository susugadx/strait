# 実施した施策の結果を記録する

[自社集客と顧客運用のローカル例](folio.md)で、人が[実施済みと記録した施策](actions.md)について、その後に確認した件数や取得できなかった理由を保存する。[架空データ用の隔離 DB と専用の追記許可](outcome-store.md)を使う。

[ブラウザーでの記録と訂正](web.md#実施した施策の結果を残す)では実施した施策の保存版を選び、結果の入力と履歴の確認ができる。

## Web API で保存する

[一時キーと隔離環境の制限](../SECURITY.md)が適用される。POST のパスは `/api/outcome`。JSON には例の全項目を指定する。`scope` は起動時の仕事、`implementation_id` は同じ仕事で実施済みと記録した施策の実施 ID に置き換える。

```json
{
  "operation": "record_outcome",
  "scope": {
    "business_id": "00000000-0000-4000-8000-000000000001",
    "purpose": "client_operations",
    "work_id": "00000000-0000-4000-8000-000000000002"
  },
  "request_id": "00000000-0000-4000-8000-000000000003",
  "implementation_id": "00000000-0000-4000-8000-000000000004",
  "outcome_id": "00000000-0000-4000-8000-000000000005",
  "expected_revision": 0,
  "metric": "receptions",
  "period": {
    "start_at": "2025-02-02T00:00:00+09:00",
    "end_at": "2025-02-09T00:00:00+09:00",
    "time_zone": "+09:00"
  },
  "observation_status": "observed",
  "finality": "provisional",
  "value": 0,
  "note": "架空の受付台帳を確認。集計は暫定。"
}
```

- 初回は新しい `outcome_id` と `request_id` を指定し、`expected_revision` を0にする。訂正は同じ `outcome_id`、新しい `request_id`、直前の版を指定する。例えば上の暫定ゼロが後日2件と確定したら、`expected_revision` は1、`finality` は `final`、`value` は2とし、注記を更新する。実施 ID、指標、期間とその時差は訂正時も固定する。
- 指標は `receptions`（受付件数）または `visits`（訪問件数）。`period` は[共通の形式](api.md#期間根拠取得状態)を使い、両端を UTC に換算した年も1から9999の範囲に限る。期間は実施日時以降に始まり、記録時には終了していること。注記は空白だけの文字列を除いた1〜2,000文字。
- 成功時は `status` が `ok` となり、`result` に `operation`、`scope`、`request_id`、`implementation_id`、`outcome_id`、保存された `revision` を返す。応答を失ったら同じ要求を再送する。その後に訂正があっても、当時の版を返す。

| `observation_status` | `finality` | `value` |
| --- | --- | --- |
| `observed` 実測 | `provisional` 暫定、または `final` 確定 | 0〜2,147,483,647の整数 |
| `not_collected` 未取得、`failed` 取得失敗、`missing` 欠測 | `null` | `null` |

失敗時は[共通のエラー](api.md)を返す。必須項目の省略、入力形式や状態・値の組み合わせの不整合は `invalid_input`。閲覧や追記の許可不足、別の仕事、対象の実施記録を確認できない場合は `denied`。使用済みの要求 ID を別の内容や操作に使った場合、許可の再発行後に以前の要求を送った場合、版が競合した場合は `conflict`。競合後は履歴を読み直して訂正先を選ぶ。

## Web と専用 MCP で読み直す

集客と顧客運用の `read_work` は、同じ仕事で受け付けた全版を `outcomes` に受付順で返す。記録がなければ空配列。各要素を `implementation_id` で施策の履歴に結び付ける。

| 項目 | 内容 |
| --- | --- |
| `implementation_id`、`outcome_id`、`revision` | 実施 ID、観測 ID、保存版 |
| `kind`、`metric`、`unit` | 結果種別は顧客運用が `supported_business_result`、自社集客が `other`。指標は保存時の値、単位は `count` |
| `period` | `start_at`、`end_at`、`time_zone` を含む保存時の期間 |
| `observation_status`、`finality`、`value`、`note` | 保存時の状態、確定状態、件数と注記。取得できなかった版の確定状態と値は `null` |
| `observed_at` | 申告を記録した日時 |
| `measurement_run_id`、`source_id`、`source_revision` | この版の測定実行と申告資料 |

`can_record_outcome` は読み取った時点の Web での結果追記許可を示す。追記時には閲覧・専用許可と原稿・報告の版を再検査する。追記許可だけが撤回された場合、過去の履歴は引き続き読める。[専用 MCP](mcp.md) の `can_record_outcome` は常に `false`。

[目標との照合](outcome-review.md)では、観測を登録する前に決めた期間と件数を使う。改訂後の資料と実施した版を区別し、同じ観測 ID の訂正だけを追う。

## 試験

[集客と顧客運用の試験環境](folio.md#試験)で、Linux の一般利用者としてリポジトリのルートから実行する。

```sh
export PATH="/usr/lib/postgresql/16/bin:$PATH"
cargo build --locked --manifest-path server/Cargo.toml --bins
python3 -B tests/local/outcomes.py server/target/debug
```

[HTTP 試験](../tests/local/outcomes.py)では、未取得と実測ゼロ、版を残す訂正、再送、権限撤回を確認する。[DB 受付の試験](outcome-store.md#試験)では、実行ロールの受付と保存版ごとの出典を照合する。

[ブラウザー試験](../tests/browser/outcomes.py)は[ブラウザーの検査手順](web.md#実ブラウザーでの回帰試験)で実行する。顧客運用では、フォーム送信イベントが20件から10件に減り、実受付が未取得の仕事で、報告を保存して保留から手動の実施記録まで進む。試験側で受付台帳を実測0件に訂正した後、画面で「最新を読み込む」「最新の資料を反映」の順に選び、本文・未確定事項・次の確認事項を見直して同じ報告の第2版を保存する。両版を開き直し、イベントはどちらも10件、実受付は改訂版で0件、初版で未取得と表示することを確認する。初版の判断保留と施策の保留・実施の履歴も初版で確認する。改訂版に別の施策を用意し、初版の施策だけに結果を記録して、応答消失からの再送と未取得から確定0件への訂正を試す。HTTP と専用 MCP の両方で、報告本文、引用した資料版、施策と観測の履歴が対応することを確認する。
