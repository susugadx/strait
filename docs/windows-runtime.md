# Windows でビルドした実行ファイルが起動しないとき

[Windows の検査](windows-checks.md)で標準の x64 ランタイムが使える場合は、ビルド先のまま進めます。以下は、既設の Visual Studio 2022 Build Tools の再頒布用ファイルを使って、架空例を通常権限で検査する手順です。

## 起動失敗を切り分ける

1. 失敗した工程、実行ファイル、終了値を手元に記録します。`0xC000007B` はイメージ形式の不一致、`0xC0000135` は DLL 不足を疑います。終了値だけで原因の DLL は特定できません。
2. ビルドに使った版と出力先を確認します。x64 の開発環境で `dumpbin.exe /headers` と `dumpbin.exe /dependents` に対象の exe の絶対パスをそれぞれ渡し、マシン種別と依存名を確認します。DLL もヘッダーの `8664 machine (x64)` を確認します。署名が正しい x86 版でも x64 用には使えません。
3. 標準の x64 再頒布可能パッケージの状態と、実行ファイルの隣や検索先にある同名 DLL を確認します。以下の条件に合わない場合はここで止めます。既設の DLL、システムディレクトリ、`PATH` は変更しません。

## 今回の試行だけに配置する

実機で補ったのは `vcruntime140.dll` だけです。使用権を確認し、既設の Build Tools 内の `VC\Redist\MSVC\14.44.35112\x64\Microsoft.VC143.CRT\vcruntime140.dll` の絶対パスを `$dll` に指定します。フォルダーの版とファイルの版は異なります。Microsoft Corporation の署名をオフラインで検証し、[公開前検査の固定値](windows-publication.md#cargo-deny-が標準の-vc-ランタイムを使えない場合)と照合します。

```powershell
$file = Get-Item -LiteralPath $dll -Force
$sha = (Get-FileHash -Algorithm SHA256 -LiteralPath $dll).Hash
if ($file.LinkType -or $file.Length -ne 124544 -or $file.VersionInfo.FileVersion -cne '14.44.35211.0' -or
    $sha -cne 'D5E4D9A3E835FA679450145D6A7D94E36573A509317111904D9B3712C30D9066') {
    throw 'x64 ランタイムの実測版と一致しません'
}
```

出所や署名が不明な場合も止めます。外部からの取得や他製品からの流用は行いません。この手順では公開前検査のスクリプトを起動する必要はありません。

1. リポジトリとビルド出力の外で、本人だけが書き込めるローカル固定ドライブに今回専用の空の領域を用意します。親を含め共有先やリンクを避けます。通常の `debug` と `debug\examples` はそのまま保ちます。
2. その中の新しい `bin` に、今回の `$bin` から `strait-api.exe`、`strait-worker.exe`、`strait-local.exe`、`strait-mcp.exe` の4本と、確認した DLL をコピーします。新規ファイルだけを作り、既存名があれば中止します。隠しファイルを含め5点だけで、各 SHA-256 がコピー元と一致することを確認します。
3. `$bin` をこの専用 `bin` の絶対パスに切り替え、[手順2の API 確認](windows-checks.md#2-rust-の28工程を実行する)から進みます。Cargo が直接起動する試験にはこの変数が効きません。Rust の28工程で止まった場合はそちらを先に解消し、失敗した工程からやり直します。

## Rust の例を Python から確認する

[検査手順](windows-checks.md)と同じシェルで、同じ版の入力と `CARGO_TARGET_DIR` を使います。未生成なら次の2本をビルドします。

```powershell
Invoke-StraitNative cargo.exe @('build','--locked','--offline','-j1','--manifest-path','crates/strait-intake/Cargo.toml','--example','repair_trial')
Invoke-StraitNative cargo.exe @('build','--locked','--offline','-j1','--manifest-path','crates/strait-research/Cargo.toml','--example','paired_trial')
$examples = Join-Path $env:CARGO_TARGET_DIR 'debug\examples'
```

標準環境ではそのまま実行します。個別配置が必要なら、専用領域に新しい `examples` を作り、`$examples` の `repair_trial.exe`、`paired_trial.exe` と検証済みの DLL だけを同じ条件でコピー・照合して、`$examples` をその絶対パスに切り替えます。例の実行ファイルにも隣接する DLL が必要です。

```powershell
foreach ($example in 'repair_trial','paired_trial') {
    Invoke-StraitNative python.exe @('-I','-B','-X','utf8',"tests/local/$example.py",(Join-Path $examples "$example.exe"))
}
```

両方の Python の終了値が 0 で、修復例は2件とも `OK`、対比較例は模擬比較1問の確認結果が1行出ることを確かめます。[Ubuntu の CI](../.github/workflows/server.yml) でも個別に確認します。

## 実測範囲と回収

Windows x64 の実機では x86 版が存在する環境で、修復例が `0xC000007B` で停止しました。同じ exe と入力で x64 版を隣に置くと、期限超過の入力に対して `Overdue` と想定の終了値 1 が返り、上記の Python 試験2本が成功しました。専用の4本を使う隔離 DB 試験32本、API の 200・404・400 と正常終了、引数なしのワーカーの未実装通知と終了値 1 も確認しました。新規端末での標準導入、別の版や DLL の組み合わせ、配布先での動作は未確認です。

試験後は自分が起動した子の終了と待受の解放を確認し、今回作ったファイルの名前・内容・所有を照合して専用のコピーだけを回収します。残存や追加物、差し替えの疑いがあれば回収を保留します。DLL や DLL 同梱の実行物はリポジトリや公開成果物に含めず、第三者へ配布しません。
