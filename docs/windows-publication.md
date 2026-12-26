# Windows で公開前に確認する

[公開前の検査](setup.md#公開前に確認する)を Windows x64 の PowerShell 7.4 以上から実行する手順です。信頼できるクリーンなチェックアウトのルートで、書き手を自分だけにします。[外部 PR の隔離条件](../SECURITY.md)を守り、認証情報や実データのない作業環境を使ってください。実行には [固定した Rust](../rust-toolchain.toml) と Cargo、npm 同梱の Node.js 22.20.0 が必要です。

## 実行する

cargo-deny が公開アドバイザリを取得するため、[Git for Windows](https://gitforwindows.org/) を用意します。`Get-Command git.exe -CommandType Application -All` で先頭が信頼できる配布元から導入した Git か確かめます。入口は配布物の取得前に、先頭の実行ファイルの製品名、元のファイル名と Windows 版の表示を確認します。これらの表示だけでは発行元を証明できません。

この検査だけの PowerShell セッションで、チェックアウトの外に新しい空フォルダーを用意し、`$env:CARGO_HOME` にローカル固定ドライブ上の絶対パスを設定します。親も含めてリンクを避け、検査中は他の用途に使わないでください。アドバイザリの更新で既存の取得先の変更が破棄される場合があるため、普段の Cargo キャッシュや以前の検査用 DB は再利用しません。検査終了後は所有と内容を確認し、今回の専用領域を利用者が片付けます。

cargo-deny の子環境で Git のシステム設定と個人設定を無効にし、対話を禁止して通信を HTTPS に限ります。認証や独自の接続設定を必要とする環境では検査を保留してください。

```powershell
pwsh -NoProfile -File .github/check-publication.ps1
```

実行時は GitHub の配布サービスと公開アドバイザリ、Cargo の依存元、npm の公開レジストリへの通信が発生します。

Windows の入口は [Web の検査](../web/package.json)を通じて `npm audit` を実行します。`--package-lock-only` と `--ignore-scripts` を指定しても、[npm の監査 API](https://docs.npmjs.com/cli/v10/commands/npm-audit/#audit-endpoints) への通信は発生します。

- 通常の照会（Bulk Advisory）では、監査対象のパッケージ名ごとに使用中の版の一覧を送ります。
- 通常の照会に失敗すると、npm は Quick Audit を試みます。Web プロジェクトの名前と版、直接依存の版指定、Node.js と npm の版、OS の種類、CPU アーキテクチャも送ります。npm の版やロック形式によっては依存ツリーも含まれます。監査時に `NODE_ENV` が設定されていれば、その値も送ります。

実行前に、利用する npm の版と設定を調べ、通常時と切り替え時の両方で何をどこに送るか確認します。非公開の依存名や取得先が含まれるおそれがある場合、送信範囲や必要な許可を確認できない場合は、実行を保留します。

1. Gitleaks の `dir . --redact --no-banner` で、作業ツリー内の秘密情報の候補を調べます。
2. `server/Cargo.toml` と `crates/*/Cargo.toml` の全件を、サーバー、クレート名順に cargo-deny で調べます。[同じ設定](../.github/deny.toml)と `--locked` を使い、アドバイザリ、ライセンス、依存元を確認します。
3. npm の `--prefix web run check:dependencies` で、[ロックの出所・ライセンス検査](../web/check-dependencies.mjs)と npm の監査を実行します。

最初の失敗で止まります。終了値 0 と全工程の成功を確認します。検査中の出力は画面やファイルに転記せず、工程名、検査順、終了値や取得・照合の失敗理由を使って切り分けます。検出内容は本人の隔離した環境で確認し、秘密の疑いがあれば公開を止めます。公開履歴、配布条件と利用上の表示も人が確認します。

## cargo-deny が標準の VC++ ランタイムを使えない場合

通常は上のコマンドを使います。標準の x64 ランタイムを利用できず、既に Visual Studio Build Tools の再頒布用ファイルがある場合だけ、`$dll` に次のファイルのローカル絶対パスを指定して実行できます。

```powershell
pwsh -NoProfile -File .github/check-publication.ps1 -VcRuntime140Path $dll
```

対象は `VC\Redist\MSVC\14.x.y\x64\Microsoft.VC143.CRT\vcruntime140.dll` の 1 点です。`14.x.y` はインストール済みの Redist フォルダーの版です。DLL は x64 版 14.44.35211.0、124544 バイト、SHA-256 `D5E4D9A3E835FA679450145D6A7D94E36573A509317111904D9B3712C30D9066` に固定しています。共有パス、リンク、別の版や内容は取得開始前に拒否します。

指定時だけ、確認済みのバイト列を検査ツールと同じ一時領域に置き、検査後に一緒に回収します。自動探索や失敗後の自動再試行は行いません。[Microsoft の再頒布手順](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files?view=msvc-170)に従い、標準の再頒布可能パッケージを優先してください。個別に配置した DLL の更新は利用側が管理するため、更新時には公式配布元と固定値を再確認してください。

## 配布物の照合

[Windows 入口](../.github/check-publication.ps1) は次の公式配布物を HTTPS で取得し、バイト数と SHA-256 を確認してから対象の実行ファイルだけを専用の一時領域に作ります。

| 版 | Windows x64 配布物 | 照合元 |
| --- | --- | --- |
| Gitleaks 8.30.1 | `gitleaks_8.30.1_windows_x64.zip` | [配布元の一覧](https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_checksums.txt) |
| cargo-deny 0.22.3 | `cargo-deny-0.22.3-x86_64-pc-windows-msvc.tar.gz` | [配布元の SHA-256](https://github.com/EmbarkStudios/cargo-deny/releases/download/0.22.3/cargo-deny-0.22.3-x86_64-pc-windows-msvc.tar.gz.sha256) |

版を更新したら、[Linux 入口](../.github/check-publication.sh)と両方で版、配布物、ハッシュ、対象メンバーを確認します。Linux と Ubuntu CI は従来どおり Bash 版を実行します。Windows と Linux で終了値を個別に記録します。

一時領域は自分だけが管理し、他の書き手やリンクを避けます。回収時は今回作ったファイルの作成時刻と内容を照合します。識別できない生成物や追加ファイルがある場合は回収を保留し、検査を失敗として扱います。

## 通信しない手順確認

```powershell
pwsh -NoProfile -File tests/windows/publication.ps1
```

メモリ内だけの架空の ZIP と tar.gz を使い、正常な内容、ハッシュ違い、サイズ違い、対象欠落と重複を確認します。任意指定のランタイムは架空のパスとファイル情報で、通常の配置とリンク、アーキテクチャやサイズ、ハッシュの違いを確認します。架空の Git と Cargo 用フォルダーで、前提の欠落、既存の内容やリンクの拒否、子プロセスへの設定を確認します。作業ツリーのマニフェスト一覧と各工程の引数、失敗時の停止を架空の実行先で確かめます。実配布物の取得、検査用プログラムの起動、依存監査と秘密情報の検査は上の正式な実行で確認します。
