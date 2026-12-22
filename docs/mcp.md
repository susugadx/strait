# ローカル専用 MCP で仕事を読む

[Issue #12](https://github.com/susugadx/strait/issues/12) のローカル受入では、クライアントから子プロセスとして `strait-mcp` を起動し、既に保存された仕事を開きます。使用するプロトコルは MCP `2025-11-25` の stdio です。クライアントは `initialize` の応答で版を確認し、`notifications/initialized` を送ってから `tools/list` と `tools/call` を使います。この版を使用できるクライアントで試験します。接続は標準入力の EOF で終了します。 [初期化と終了](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)・[stdio](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)・[ツール](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

既定の `tools/list` で公開するツールは `read_work` 一つです。`tools/call` の `arguments` に `scope` を指定し、その中に `business_id`、`purpose`、`work_id` を含めます。目的の選択肢は営業（`sales`）、自社集客（`acquisition`）、顧客運用（`client_operations`）です。引数の例には [共通の読取要求](../crates/strait-contract/tests/fixtures/read_work.request.json) の `scope` を使用できます。

- 成功時の `result.content[0].text` は [共通契約](api.md)の読取結果を JSON 文字列で返します。起動時に選んだ事業・目的・仕事がすべて一致し、その時点で有効な MCP 用許諾がある場合だけ読めます。同じ接続で再度読むときも許諾を確認します。 [仕事ごとの認可](access.md)
- 自社集客の原稿と顧客報告では、現在の資料とは別に、保存時に引用した資料の版と内容を下書きの中に返します。顧客報告では比較結果にも当時の版を使います。[施策の記録](actions.md)を `actions` に受付順で返します。MCP では `can_record_action` は常に `false` で、施策を追記できません。実施した施策の[結果と訂正履歴](outcomes.md)は `outcomes` に返し、MCP の `can_record_outcome` は常に `false` です。 [自社集客](acquisition.md)・[顧客報告](report.md)
- [ツール呼出のエラー区分](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#error-handling)に従います。`tools/call` の `params.arguments` を指定する場合は JSON オブジェクトが必要です。`null`、配列、数値、文字列など呼出形式が不正な場合は JSON-RPC の `-32602` を返します。
- 正しい呼出形式で `read_work` の `arguments` や `scope` が省略された場合や、オブジェクト内の値が不正な場合は `invalid_input`、処理を提供できない場合は `unavailable` を共通エラーとして返します。別事業、別目的、許諾なし、許諾撤回後、未知の仕事は同じ `denied` を返し、仕事の存在や本文を明かしません。共通エラーは `result.isError` が真です。
- 既定の起動では未知のツール、下書き保存、結果記録、追加調査、送信の指定は JSON-RPC エラーで拒否します。受信は1行あたり改行を含め16 KiBまでです。ツール呼び出しは直列で開始間隔を最低50ミリ秒に制限します。標準出力には MCP 応答だけを出し、接続処理は入力本文・保存本文・環境変数の値をログへ出力しません。

[営業結果の追記](mcp-recording.md)では、運用者が許可した営業の接続にだけ、手元で確認した接触結果を記録する操作を追加できます。接触履歴を一覧する操作は提供しません。

[下書き保存の試験](mcp-drafts.md)では、隔離した別の環境で[接続ごとの資格](mcp-grants.md)を用意して `save_draft` も試せます。既定の試験にこの資格や保存の設定を渡さないでください。ChatGPT・Codexでの実接続、配布時のSDK選定、OAuth、ネットワーク公開は今後の検討・検証に残ります。

## 架空データで検査する

要求 ID は文字列または整数表記を使います。1行の受信上限内で、64ビットを超える整数も成功時・エラー時ともに元の値を返します。小数点・指数を含む表記や `null` は受け付けません。JSON の解析に失敗した場合や要求自体が不正な場合は、エラー応答の `id` を省略します。

[営業例の環境](sales.md)で、リポジトリのルートから実行してください。試験が一時クラスタを作ります。試験クライアントとサーバーは別プロセスで動きます。MCP の子プロセスにはソケットの場所、MCP の架空主体、選択中の事業・目的・仕事の設定を渡します。Web の一時キーを共用しません。

```sh
export PATH="/usr/lib/postgresql/16/bin:$PATH"
cargo build --locked --manifest-path server/Cargo.toml --bins
python3 -B tests/mcp/sales.py server/target/debug
python3 -B tests/mcp/publications.py server/target/debug
```

Python は標準ライブラリだけを使います。[プロトコルの試験](../tests/mcp/smoke.py)で初期化と一覧、同じ仕事の再読取、未知のツールと不正入力、別の仕事・事業・目的の拒否、標準ストリームと終了を確認します。[営業の通し試験](../tests/mcp/sales.py)で Web との比較、同じ接続中の許諾撤回、保存時の出典版、Web での追記と再開を確かめます。[集客・顧客運用の通し試験](../tests/mcp/publications.py)では Web で保存した記事と報告を MCP で読み、訂正後も保存時の引用を確認します。後期の受付を4件から8件へ訂正した例では、最新の資料からは計測の点検を促し、保存時の報告ではイベントと実受付がともに減ったという当時の判定を維持します。記事を改訂した後に別プロセスで再開し、SNS 原稿とサイト修正案が元の記事の第1版とその資料を参照し続けることも確認します。別の事業や目的と書込要求の拒否、MCP 接続中の許諾撤回後も Web で読み取れることを確かめます。
