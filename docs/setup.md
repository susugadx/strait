# サーバーの起動と検査

Laravel Rust の API プロセスで `GET /health` を確認できます。ワーカーは引数なしではキューの未実装を通知します。[架空の営業例](local-worker.md)では専用の引数で1件だけ処理できます。隔離 DB を使う [営業](sales.md)と[自社集客・顧客運用](folio.md)の HTTP 試験には専用の起動手順があります。保存した原稿や報告への[施策の追記](actions.md)は、閲覧に加えて[専用の許可](action-store.md)を設定した架空例で確認します。旧版の架空例で集客・報告を再開する前に、[隔離 DB の更新](action-store.md#隔離-db-の更新)が必要です。実認証や外部接続の受入は [Issue #1](https://github.com/susugadx/strait/issues/1) で追跡しています。

## 必要な環境

Windows x64 では [PowerShell での検査](windows-checks.md)から、ビルド、隔離 DB、実ブラウザー、公開前検査へ進めます。

以下の Bash の手順は WSL 2 上の Ubuntu 24.04（x86_64、GCC 13、標準のビルド設定）で確認しました。Ubuntu のシェルで Git、rustup とビルドツール（`build-essential`）を使います。この構成では CMake を使用していません。異なるプラットフォームや設定では [AWS-LC のビルド要件](https://aws.github.io/aws-lc-rs/)も確認してください。

初回は Rust と依存の取得にネット接続が必要です。Rust 1.99.0 と rustfmt は [`rust-toolchain.toml`](../rust-toolchain.toml) で指定し、Laravel Rust 0.4.0 と依存の組み合わせは [`server/Cargo.lock`](../server/Cargo.lock) で固定します。この段階は DB、Redis、Docker、`.env`、認証情報を用意せずに試せます。

## ローカルで起動する

リポジトリのルートで、API をループバックに起動します。コマンドに渡す `APP_URL` のホストを、クライアントがアクセスするホストとそろえます。

```sh
APP_URL=http://127.0.0.1:8000 cargo run --locked --manifest-path server/Cargo.toml --bin strait-api -- serve --host 127.0.0.1 --port 8000
```

同じ環境の別ターミナルから次を実行し、HTTP `200` と `Application up` を確認します。`/health` は通常のリクエスト処理の手前で API プロセスの起動状態を返します。DB、ワーカー、業務操作の動作確認は個別に行います。停止は起動側で `Ctrl+C` を押します。ポートが使用中なら `APP_URL`、`--port`、確認先の番号をそろえて変更します。

```sh
curl -i http://127.0.0.1:8000/health
```

ワーカーの起動入口は次のコマンドです。引数がない場合は `the database queue is not implemented yet` を標準エラーへ出して終了コード `1` を返します。`--local-research` の隔離試験では、内部処理に限り期限切れの実行を予約し直せます。キューの常時処理と定期実行は後続の対象です。 [Issue #5](https://github.com/susugadx/strait/issues/5)

```sh
cargo run --locked --manifest-path server/Cargo.toml --bin strait-worker
```

## 検査する

リポジトリのルートで、CI と同じコマンドを実行します。テストでは `/health` の `200`、未登録パスの `404`、通常のリクエストで未信頼のホストを拒否する `400`、別プロセスで実行したワーカーの終了コードと標準エラーを確認します。

サーバーと独立したクレートを Bash で順に検査します。[共通の入出力例](api.md)、[明細の取込](intake.md)、[採算と工数](profit.md)の試験も含みます。

```sh
set -euo pipefail
for manifest in server/Cargo.toml crates/*/Cargo.toml; do
  cargo fmt --manifest-path "$manifest" --all --check
  cargo test --locked --manifest-path "$manifest"
done
```

[日次の分析と評価](analysis.md)は Python 3.12 の標準ライブラリを使います。リポジトリのルートで次を実行します。

```sh
(cd analysis && python3.12 -B -m unittest discover -s tests -v)
```

### HTTP 起動とブラウザーの合図を待つ試験

リポジトリのルートで Python 3.12 を使います。Windows の PowerShell では次を実行します。Linux では同じ引数で `python3.12` を使います。

```powershell
python -B tests/local/test_pipe_lines.py -v
```

架空の子プロセスだけで、連続した合図、先読みと応答の順序、改行が届かない場合の期限切れ、途中終了を確認します。実際の HTTP 起動では15秒、ブラウザーの合図では45秒以内に改行まで届くことを求めます。起動 URL と合図は改行を除いて最大4096文字です。実 DB と実ブラウザーの検査は[営業](sales.md)と[Web](web.md)の手順で別に行います。

### Windows で実ブラウザーの試験を起動する

[Web のビルドと実ブラウザー試験](web.md#実ブラウザーでの回帰試験)と[Windows の隔離 DB](windows-local.md)の準備を済ませます。Node.js、Python 3.12、PostgreSQL 16.15 のコマンドを使える通常権限の PowerShell を試験専用に開き、リポジトリのルートから実行します。外部接続やデバッグの設定、実サービスの資格情報は持ち込まないでください。ブラウザーは Playwright Core に対応する公式の試験用 Chrome Headless Shell を用意し、サンドボックスを有効にしたまま使います。

試行ごとに、本人だけが使えるローカルの一時領域に新しい空フォルダーを用意します。リポジトリや普段のプロファイルの外に置き、親を含めリンクを経由せず、隔離 DB 用に ASCII 文字だけの絶対パスを使います。次は架空の顧客報告を CSV・PNG に保存する試験の例です。入力はすべて絶対パスです。

```powershell
$ErrorActionPreference = 'Stop'
$folder = Get-Item -LiteralPath (Read-Host '試行専用の空フォルダー')
if (-not $folder.PSIsContainer -or $folder.FullName -match '[^\x00-\x7F]' -or
    (Get-ChildItem -LiteralPath $folder.FullName -Force)) {
    throw '試行専用の空フォルダーを確認してください'
}
$env:STRAIT_BROWSER_TEMP = $folder.FullName
$env:TMPDIR = $env:TEMP = $env:TMP = $folder.FullName
$env:STRAIT_PLAYWRIGHT = Read-Host 'playwright-core のディレクトリ'
$env:STRAIT_CHROMIUM = Read-Host '試験用 chrome-headless-shell.exe'
$bin = Get-Item -LiteralPath (Read-Host 'ビルドしたサーバーと MCP の実行ファイルがあるディレクトリ')
python -B -X utf8 tests/browser/exports.py $bin.FullName
if ($LASTEXITCODE -ne 0) { throw 'ブラウザー試験に失敗しました' }
```

Python とサーバーはリポジトリのルートで動きます。Windows の[起動処理](../tests/browser/chromium.mjs)は、専用の Node.js 子プロセスの作業先を上の一時領域に移してから Playwright を読み込みます。失敗しても終了まで戻さないため、共有の Node.js プロセスから呼び出さないでください。Linux では作業先を変更しません。

ダウンロード時に一時領域の下に `Microsoft\Windows\Caches` や、文字どおり `%SystemDrive%` で始まる相対パスのキャッシュが残ることがあります。試験の成否にかかわらず、DB とブラウザーを含む子プロセスの終了を確認し、今回作成した専用領域とその中の生成物だけを回収します。環境変数を展開してシステム側のキャッシュを消さないでください。所有者や実体、使用状況が不明なものは残して確認します。

## 公開前に確認する

Linux x86_64 のクリーンなチェックアウトで、リポジトリのルートから次を実行します。Bash、curl、tar、sha256sum、上記の Rust と Node.js 22.20.0、npm を用意します。[Web の依存検査](web.md#公開前の依存検査)も含みます。

```sh
bash .github/check-publication.sh
```

CI でも同じ検査を実行します。スクリプトは Gitleaks と cargo-deny の配布物を取得して SHA-256 を照合します。作業ディレクトリ内の秘密情報の候補と、各パッケージの依存元、既知の問題、[ライセンスの許可一覧](../.github/deny.toml)を確認します。依存パッケージと公開アドバイザリの取得には通信が必要です。

警告や失敗の原因を調べ、公開できない内容をログや Issue に貼らないでください。過去のコミット、第三者の表示義務、公開する文章や画像は[公開範囲](../SECURITY.md)に沿って個別にも確認します。
