# 営業の追加調査を1件ずつ照会する

[追加調査の受付](research-request.md)で返った `scope` と `run_id` を使い、同じ Web 利用者がローカルの `POST /api/research` に次の形式で問い合わせる。例の ID は架空の値。再送用の `request_id` は使わない。

```json
{
  "operation": "read_research",
  "scope": {
    "business_id": "00000000-0000-4000-8000-000000000001",
    "purpose": "sales",
    "work_id": "00000000-0000-4000-8000-000000000003"
  },
  "run_id": "00000000-0000-4000-8000-000000000004"
}
```

成功時は `status` が `ok` となり、`result` に要求と同じ3項目と `state` が入る。

| `state` | 読み方 |
| --- | --- |
| `pending` | 受付済み。まだ予約されていない |
| `leased` | 予約中。期限を過ぎても照会では予約し直さない |
| `unknown` | 結果不明。照会で再実行しない |
| `done` | [内部処理](resume.md)が完了。今回の世代で確定した候補数 `candidate_count` と出典版数 `source_count` を整数で返す |

件数は `done` のときだけ `result` に入る。例えば、受付時の2社で同じ出典版を使っていれば候補2件、出典版1件。後から比較資料を訂正しても数え直さない。

## 表示と許可

[営業の専用デモ](web.md#営業)の起動側が `STRAIT_WEB_RESEARCH_DEMO=1` を設定した場合、営業の `POST /api/context` の応答に、`scope` とは別に `research_demo: true` が加わる。通常のデモではこの項目がなく、画面には調査操作を表示しない。これは表示指定であり、受付や照会の許可は各要求で確認する。画面を開き直したときは受付 ID を改めて入力する。

## 照会できる範囲

同じ短い `READ COMMITTED` 取引内で Web の閲覧、追加調査の順に[認可](access.md)し、`strait_lab.research_receipt(run_id)` を呼ぶ。受付時と主体・事業・目的・仕事・両許可の発行番号が一致した場合だけ、指定した実行の状態と、完了時には件数を返す。アプリには照会関数の実行だけを追加し、表への直接アクセスは追加しない。

対象がない場合、許可の撤回・再発行後、別人・別の仕事の場合は SQL の NULL を返す。[受領 ID](jobs.md) だけで完了した処理など、同じ実行・世代の内部結果がない `done` も同様。Web は照会関数を設置していない場合も含めて `{"status":"error","code":"denied"}` を返し、理由を区別しない。要求の形式が不正なら `invalid_input` となる。

## 試験

[営業の試験環境](sales.md)で Linux の一般利用者としてリポジトリのルートから実行する。使い捨て DB に `research.sql`、`resume.sql`、[照会用 SQL](../db/fixtures/receipt.sql) の順で適用する。通常の移行には含めない。

```sh
export PATH="/usr/lib/postgresql/16/bin:$PATH"
cargo build --locked --manifest-path server/Cargo.toml --bins
python3 -B tests/local/receipt.py server/target/debug
```

HTTP で状態ごとの応答と拒否を確認し、DB では照会を繰り返しても認可の記録以外に変更がないことを確かめる。通常の `read_work` や専用 MCP に照会結果を加えない。[営業画面での試験](web.md#営業)は別に行う。外部への調査依頼、AI の利用や営業送信は対象外。
