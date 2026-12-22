# 原稿や報告の版に施策を記録する

[集客・顧客運用のローカル例](folio.md)で保存した原稿や報告について、人が保留、実施済み、見送りのいずれかを記録する。架空データと使い捨て DB でのみ試す。施策を記録しても公開、送信、計測は起きない。実施と効果の確認は別の段階で、ここでは観測結果を作らない。

## Web で記録する

[一時キーと隔離環境の制限](../SECURITY.md)が適用される。`POST /api/action` の JSON には次の全項目を指定する。例の `scope` は起動した仕事、`artifact_id` と `revision` は保存した版に置き換える。営業では利用できない。

```json
{
  "operation": "record_action",
  "scope": {
    "business_id": "00000000-0000-4000-8000-000000000001",
    "purpose": "client_operations",
    "work_id": "00000000-0000-4000-8000-000000000002"
  },
  "request_id": "00000000-0000-4000-8000-000000000003",
  "artifact_id": "00000000-0000-4000-8000-000000000004",
  "revision": 1,
  "action_id": "00000000-0000-4000-8000-000000000005",
  "disposition": "deferred",
  "note": "受付手順を変える前に担当者に確認する。",
  "performed_at": null,
  "review_at": "2025-02-08T10:00:00+09:00"
}
```

日時は[共通の形式](api.md)で、UTC に換算した年も 1 から 9999 の範囲に限る。日時を指定しない項目には `null` が必要。判断と日時の組合せ、理由の長さ、施策の遷移は[記録の規則](action-store.md)を参照。

- 保留後に手作業で実施したら、同じ `action_id` と版を指定し、`disposition` を `accepted` とする。実施内容と理由を `note` に、実施日時を `performed_at` に、効果の確認予定を `review_at` に記入する。見送りなら `rejected` とし、日時は両方とも `null` にする。いずれも新しい `request_id` を使う。
- 成功時は `status` が `ok` となり、`result` に `operation`、`scope`、`request_id`、`artifact_id`、`revision`、`action_id` を返す。応答を失ったら同じ要求をそのまま再送する。同じ版の別施策には新しい施策 ID と要求 ID を使う。
- 失敗時は[共通のエラー](api.md)を返す。追記許可が失効していれば再送も `denied`。許可があっても、使用済みの要求 ID を別の成果物や版に使うと、変更先の版が未保存でも `conflict` となる。許可の再発行後に過去の要求を再送した場合や、別の要求が先に同じ施策を確定した場合は `conflict` となる。履歴を再読してから続ける。

## Web と専用 MCP で読み直す

自社集客と顧客運用の `read_work` は、原稿と同じ仕事の `actions` を受付順に返す。記録がなければ空配列。各要素は `action_id`、`artifact_id`、`revision`、`disposition`、`note`、記録日時 `recorded_at`、実施 ID `implementation_id`、`performed_at`、`review_at`。実施 ID は実施済みの記録だけに入り、未設定の ID や日時は `null`。上の例なら改訂後も版1に判断が残る。

`can_record_action` は読み取った時点で Web から追記できるかを示す。閲覧に加えて専用の許可が必要で、記録時に再検査する。最新の資料まで含めて同じ仕事を読めることを確認してから確定する。例えば報告の後期だけ計測定義が変わると、過去の引用が正しくても、現在の比較と同様に追記・再送を受け付けない。追記許可だけを撤回しても過去の履歴は読める。[専用 MCP](mcp.md) は閲覧専用なので常に `false` を返す。

## 実施後の確認

実施済みの施策に [結果を記録](outcomes.md)するときは、`implementation_id` で対象を指定する。追記許可は別々に扱う。実施を記録しただけでは訪問や受付の件数は分からず、観測は作られない。

## 試験

[HTTP 試験の環境](folio.md#試験)で、Linux の一般利用者としてリポジトリのルートから実行する。

```sh
export PATH="/usr/lib/postgresql/16/bin:$PATH"
cargo build --locked --manifest-path server/Cargo.toml --bins
python3 -B tests/local/actions.py server/target/debug
python3 -B tests/mcp/publications.py server/target/debug
```

[HTTP 試験](../tests/local/actions.py)では、両業務で同時再送、改訂後の実施、別要求との競合、追記と閲覧の撤回を確認する。[別プロセスからの試験](../tests/mcp/publications.py)では、接続を維持したまま Web で初版に保留と見送りを記録し、MCP で同じ履歴を読み直す。これらの試験ではブラウザー画面や外部サービスとの接続を検証しない。
