# ローカル専用 MCP で仕事を読む

[Issue #12](https://github.com/susugadx/strait/issues/12) のローカル受入では、クライアントから子プロセスとして `strait-mcp` を起動し、既に保存された仕事を開きます。使用するプロトコルは MCP `2025-11-25` の stdio です。クライアントは `initialize` の応答で版を確認し、`notifications/initialized` を送ってから `tools/list` と `tools/call` を使います。この版を使用できるクライアントで試験します。接続は標準入力の EOF で終了します。 [初期化と終了](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)・[stdio](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)・[ツール](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

`tools/list` で公開するツールは `read_work` 一つです。 `tools/call` の `arguments` に `scope` を指定し、その中に `business_id`、`purpose`、`work_id` を含めます。引数の例には [共通の読取要求](../crates/strait-contract/tests/fixtures/read_work.request.json) の `scope` を使用できます。

- 成功時の `result.content[0].text` は [共通契約](api.md)の `Response` を JSON 文字列で返します。閲覧には現在の MCP 用許諾が必要です。事業・目的・仕事を指定しただけでは権限を得られません。 [仕事ごとの認可](access.md)
- [ツール呼出のエラー区分](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#error-handling)に従います。`tools/call` の `params.arguments` を指定する場合は JSON オブジェクトが必要です。`null`、配列、数値、文字列など呼出形式が不正な場合は JSON-RPC の `-32602` を返します。
- 正しい呼出形式で `read_work` の `arguments` や `scope` が省略された場合や、オブジェクト内の値が不正な場合は `invalid_input`、処理を提供できない場合は `unavailable` を共通エラーとして返します。別事業、許諾なし、許諾撤回後、未知の仕事は同じ `denied` を返し、仕事の存在や本文を明かしません。共通エラーは `result.isError` が真です。
- 未知のツール、下書き保存、結果記録、追加調査、送信の指定は JSON-RPC エラーで拒否します。受信は1行あたり改行を含め16 KiBまでです。ツール呼び出しは直列で開始間隔を最低50ミリ秒に制限します。標準出力には MCP 応答だけを出し、接続処理は入力本文・保存本文・環境変数の値をログへ出力しません。

今回の版は隔離した開発環境でローカル子プロセスから保存情報を読むための範囲です。ChatGPT・Codexでの実接続、配布時のSDK選定、OAuth、ネットワーク公開は今後の検討・検証に残ります。

対象の目的は営業（`sales`）のみです。共通型にある他の業務はこのローカルツールの一覧に提示せず、直接指定しても読めません。

## 架空データで検査する

要求 ID は文字列または整数表記を使います。1行の受信上限内で、64ビットを超える整数も成功時・エラー時ともに元の値を返します。小数点・指数を含む表記や `null` は受け付けません。JSON の解析に失敗した場合や要求自体が不正な場合は、エラー応答の `id` を省略します。

[営業例の環境](sales.md)で、リポジトリのルートから実行してください。試験が一時クラスタを作ります。試験クライアントとサーバーは別プロセスで動きます。子プロセスにはソケットの場所、MCP の架空主体、事業と仕事の ID だけを渡します。Web の一時キーを共用しません。

```sh
export PATH="/usr/lib/postgresql/16/bin:$PATH"
cargo build --locked --manifest-path server/Cargo.toml --bins
python3 -B tests/mcp/sales.py server/target/debug
```

Python は標準ライブラリだけを使います。[プロトコルの試験](../tests/mcp/smoke.py)で初期化と一覧、同じ仕事の再読取、未知のツールと不正入力、未知の仕事と別事業の拒否、標準ストリームと終了を確認します。[営業の通し試験](../tests/mcp/sales.py)で Web との比較、同じ接続中の許諾撤回、保存時の出典版、Web での追記と再開を確かめます。
