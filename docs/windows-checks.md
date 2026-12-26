# Windows でサーバーと業務の試験を進める

Windows x64 で、WSL を起動せずに架空データを使う手順です。各工程の終了値と試験結果を個別に確認します。途中で失敗したらそこで止め、未実行やスキップした項目を合格に含めません。[Ubuntu の CI](../.github/workflows/server.yml) は別に実行します。

## 1. 開発環境を確認する

本人だけが使う信頼できる端末で、通常権限の PowerShell 7.4 以上を開きます。外部サービスの資格、実データ、既存 DB の接続設定は持ち込まず、以下の例はリポジトリのルートから同じシェルで順に実行します。

- Visual Studio 2022 Build Tools の C++ ツールと Windows SDK を使います。x64 用の開発環境でコンパイラ、リンカー、ヘッダーとライブラリをそろえます。検査に使った組み合わせは MSVC 14.44.35207 と Windows SDK 10.0.26100.0 です。
- [Rust 1.99.0 と rustfmt](../rust-toolchain.toml) は `x86_64-pc-windows-msvc` 用、Python は 3.12 を用意します。初回のツールと依存の取得には通信が必要です。以下の Rust 検査は各 `Cargo.lock` の対象依存を既に用意した環境で行います。
- 標準の Microsoft Visual C++ 再頒布可能パッケージの x64 版で起動できれば、そのまま進めます。DLL 不足や形式不一致は[起動できないときの切り分け](windows-runtime.md)を参照してください。新規環境での導入から検査までの通し確認は未完了です。

```powershell
$ErrorActionPreference = 'Stop'
function Invoke-StraitNative([string]$Exe, [string[]]$ArgList) {
    & $Exe @ArgList
    if ($LASTEXITCODE -ne 0) { throw "$Exe の終了値 $LASTEXITCODE" }
}
Get-Command cl.exe, link.exe, lib.exe, rc.exe, mt.exe, rustc.exe, cargo.exe, rustfmt.exe, python.exe -CommandType Application |
    Select-Object Name, Source
Invoke-StraitNative rustc.exe @('-vV')
Invoke-StraitNative cargo.exe @('-V')
Invoke-StraitNative cargo.exe @('fmt', '--version')
Invoke-StraitNative python.exe @('-B', '-c', 'import sys; sys.exit(0 if __debug__ and sys.version_info[:2] == (3, 12) else 1)')
```

表示された実行ファイルの場所、版と Rust の `host` を確認します。Python の最適化で検査用の `assert` を無効にしないでください。

## 2. Rust の28工程を実行する

今回だけの空の出力先をリポジトリ外に用意し、所有者と実体を確かめます。依存の確認9件、整形9件、サーバーのビルド1件、各パッケージの試験9件を順に行います。空き容量を確認し、出力先を他のビルドと共有しないでください。依存不足なら通信先と取得の許可を確認してから別途準備します。

```powershell
$target = Get-Item -LiteralPath (Read-Host '今回だけの出力先の絶対パス')
if (-not $target.PSIsContainer -or (Get-ChildItem -LiteralPath $target.FullName -Force)) { throw '空の出力先が必要です' }
$env:CARGO_TARGET_DIR = $target.FullName
$env:CARGO_NET_OFFLINE = 'true'
$packages = @('server/Cargo.toml') + @(Get-Item 'crates/*/Cargo.toml' | Sort-Object FullName | ForEach-Object FullName)
if ($packages.Count -ne 9) { throw 'サーバーと8クレートを確認してください' }
foreach ($p in $packages) {
    Invoke-StraitNative cargo.exe @('fetch','--manifest-path',$p,'--locked','--offline','--target','x86_64-pc-windows-msvc')
}
foreach ($p in $packages) {
    Invoke-StraitNative cargo.exe @('fmt','--manifest-path',$p,'--all','--check')
}
Invoke-StraitNative cargo.exe @('build','--manifest-path',$packages[0],'--locked','--offline','-j1','--bins')
foreach ($p in $packages) {
    Invoke-StraitNative cargo.exe @('test','--manifest-path',$p,'--locked','--offline','-j1')
}
$bin = Join-Path $env:CARGO_TARGET_DIR 'debug'
foreach ($name in 'strait-api','strait-worker','strait-local','strait-mcp') {
    if (-not (Test-Path -LiteralPath (Join-Path $bin "$name.exe") -PathType Leaf)) { throw "未生成 $name" }
}
```

4本の起動に x64 ランタイムが必要で標準環境では使えない場合だけ、[試行専用の配置](windows-runtime.md)で `$bin` を切り替えます。以降の業務試験と実ブラウザーにも同じ場所を指定します。

サーバーの試験では HTTP の 200・404・400 と、[引数なしのワーカー](../server/tests/worker.rs)がキュー未実装を通知して終了値 1 を返すことを確認します。API を手動で確かめる場合は次を実行し、別の PowerShell から `Invoke-WebRequest -NoProxy http://127.0.0.1:8000/health` で 200 と `Application up` を確認します。起動した画面で Ctrl+C を押し、自分の API を終了してから次に進みます。

```powershell
$env:APP_URL = 'http://127.0.0.1:8000'
& (Join-Path $bin 'strait-api.exe') serve --host 127.0.0.1 --port 8000
```

## 3. 分析と Python の試験を実行する

[本人専用の一時領域](windows-local.md#windows-の試験用一時領域)を確認します。アクセス権の試験ではシステムの Windows PowerShell を呼び、実際に一時ファイルを作ります。DB やブラウザーはまだ起動しません。

```powershell
Push-Location analysis
try {
    Invoke-StraitNative python.exe @('-B','-X','utf8','-m','unittest','discover','-s','tests','-v')
} finally { Pop-Location }
foreach ($name in 'notifications','test_pipe_lines','test_lab_connection','test_windows_cluster') {
    Invoke-StraitNative python.exe @('-B','-X','utf8',"tests/local/$name.py",'-v')
}
Invoke-StraitNative python.exe @('-B','-X','utf8','-m','unittest','discover','-s','tests/browser','-p','test_browser_env.py','-v')
```

## 4. 隔離 DB で32本を実行する

[隔離 DB の条件](windows-local.md)に従い、同じ PostgreSQL 16.15 の6本を確認します。各試験が専用クラスタを作り、接続と終了を管理します。既存のサービスは使いません。

```powershell
$pg = (Get-Item -LiteralPath (Read-Host 'PostgreSQL 16.15 の bin の絶対パス')).FullName
$env:Path = "$pg;$env:Path"
foreach ($tool in 'postgres','initdb','pg_ctl','psql','pg_dump','pg_restore') {
    $name = "$tool.exe"
    if (Test-Path -LiteralPath (Join-Path $PWD.Path $name)) { throw "作業先に同名の $name があります" }
    $exe = Join-Path $pg $name
    $first = Get-Command $name -CommandType Application | Select-Object -First 1
    if ($first.Source -ne $exe) { throw "実行先が異なります $name" }
    $version = & $exe --version
    if ($LASTEXITCODE -ne 0 -or $version -isnot [string] -or -not $version.EndsWith(' (PostgreSQL) 16.15')) {
        throw "PostgreSQL 16.15 の $name を確認してください"
    }
    $version
}
```

6本とも 16.15 であることを確認してから、[CI](../.github/workflows/server.yml) と同じ順に実行します。3本はディレクトリ引数なし、専用 MCP の4本を含む残り29本は今回の `$bin` を渡します。

```powershell
$cases = @(
    'local/sales', 'local/selection', 'local/discover', 'local/directory',
    'local/folio', 'local/unit_cost', 'local/file_reports', 'local/file_read',
    'local/exploration', 'local/intake_store', 'local/intake', 'local/intake_history',
    'local/publication_store', 'local/published', 'local/publication_recovery', 'local/action_store',
    'local/actions', 'local/outcome_store', 'local/outcomes', 'local/outcome_review',
    'local/recovery', 'local/research', 'local/resume', 'local/worker',
    'local/receipt', 'local/mcp_grants', 'mcp/drafts', 'local/contact_issuance',
    'mcp/recording', 'mcp/sales', 'mcp/publications', 'local/revisit_test'
)
foreach ($case in $cases) {
    $options = @('-B','-X','utf8',"tests/$case.py")
    if ($case -notin 'local/file_reports','local/intake_store','local/publication_store') { $options += $bin }
    Invoke-StraitNative python.exe $options
}
```

各試験の `PASS` と、[復旧](recovery.md)時の復元結果、終了後の回収を確認します。停止や所有者が不明なら後続を止め、[終了時の確認](windows-local.md#復旧と終了の確認)に従います。

## 5. 別に確認する項目

- [移行と SQL 単独試験](database.md)と並行試験は、業務32本とは別です。CI の Unix ソケット、Bash と終了時の処理は Ubuntu 用です。`paired_trial` と `repair_trial` の Rust の例も、CI での個別ビルドと Python による確認が必要です。
- [Web](web.md#手元で開く) は Node.js 22.20.0 を使います。[監査時の送信範囲](windows-publication.md)と依存取得の通信を確認し、`web` で `npm.cmd run check:dependencies`、`npm.cmd ci --ignore-scripts --no-audit --no-fund`、`npm.cmd test`、`npm.cmd run build` を順に実行して各終了値を確認します。リポジトリのルートに戻り、`node --test tests/browser/chromium.test.mjs` で起動条件の単体試験が成功したことを確認します。次に [実ブラウザー試験](setup.md#windows-で実ブラウザーの試験を起動する) で今回の `$bin` の場所を指定します。
- [Windows の公開前検査](windows-publication.md) は、通信先と送信範囲を確認し、このシェルのオフライン指定を引き継がない別のシェルで実行します。[Linux の検査](setup.md#公開前に確認する)と結果を分け、秘密情報や配布条件は人が確認します。
