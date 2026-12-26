# Python の軽量検査

リポジトリのルートで、最適化を無効にした Python 3.12 を使います。[一括実行](../tests/checks/python_suite.py)は標準ライブラリだけを使い、各組を別プロセスで順に実行します。業務 DB、ブラウザー、外部の通知先には接続しません。

## 共通の2組

Ubuntu で[サーバーの CI](../.github/workflows/server.yml)と同じ分析と通知の試験を実行します。

```sh
python3.12 -B tests/checks/python_suite.py common
```

Windows でも `python.exe -B -X utf8 tests/checks/python_suite.py common` でこの2組を選べます。共通の327件が成功しても Windows の残り4組は未確認です。

## Windows の全6組

通常権限で[Windows の手順](windows-checks.md)の環境と[本人専用の一時領域](windows-local.md)を確認します。通知の試験は一時ファイルを使います。パイプの試験は架空の子プロセスを、アクセス権の試験はシステムの Windows PowerShell を起動します。次のコマンドで同手順の第3節をまとめて確認できます。

```powershell
python.exe -B -X utf8 tests/checks/python_suite.py windows --progress
if ($LASTEXITCODE -ne 0) { throw 'Python の検査を完了できませんでした' }
```

| 組の ID | 件数 | 範囲 |
| --- | ---: | --- |
| `analysis/tests` | 309 | 共通 |
| `tests/local/notifications.py` | 18 | 共通 |
| `tests/local/test_pipe_lines.py` | 7 | Windows 手順で追加 |
| `tests/local/test_lab_connection.py` | 15 | Windows 手順で追加 |
| `tests/local/test_windows_cluster.py` | 36 | Windows 手順で追加 |
| `tests/browser/test_browser_env.py` | 3 | Windows 手順で追加 |

`windows` は共通分を含む388件です。Windows 以外で指定した場合は実行前に終了します。両方の範囲とも、分析は `analysis`、ほかの組はリポジトリのルートから同じ Python で実行します。すべて `-B` と `-v`、Windows ではさらに `-X utf8` を使います。

## 結果の読み方

最後の1行は JSON です。`target` は選択した範囲、`ok` はその全組が合格したか、`cases` は着手順の記録です。各組に `id`、`status`、子の終了値 `exit_code` を記録します。値が得られなければ `null` です。任意の `--progress` を付けると、各組の開始と終了時にも `event` が `start` と `finish` の JSON を1行ずつ出力します。終了時の `passed` は合格した組の件数で、それ以外では `null` です。

子の終了値0、標準出力が空、標準エラーが Python 3.12 の通常の詳細表示と一致するときだけ `passed` です。試験名ごとの成功行、件数、最後の `OK` を照合します。重複、除外、予期した失敗や余分な出力も合格にしません。子の出力や例外の本文は転記しません。

終了値0のとき、各組の標準出力と標準エラーをそれぞれ 1 MiB（1,048,576 バイト）まで照合します。超過を検出するために各出力を最大でさらに1バイト読みます。どちらかが上限を超えたら、先頭だけでは判定せず `invalid_output` として `exit_code` に0を残し、後続を止めます。子が実行中に一時ファイルへ書き込む量はこの上限では制限されません。

例えば分析309件の試験名から、所要時間を `1.234s`、改行を CRLF として成功時の標準エラーを組み立てると 53,853 バイトです。これは見積もりで、実行時の出力量は試験名や所要時間の桁数、改行で変わります。

試験定義を確認できない場合は `invalid_definition` です。子の終了値を取得する前に入出力エラーが起きた場合は `execution_error` で、`exit_code` は `null` です。

終了値0でも、出力が異なる場合や、どちらかの出力を読み取れない、一時ファイルを閉じられないときは `invalid_output` です。`exit_code` には0を残します。非ゼロの終了値が分かったら出力の読み取りは不要です。一時ファイルを閉じる際の入出力エラーで子の終了値や親の割り込みを上書きしません。

親が `KeyboardInterrupt` を受けた場合と、子の終了値が `-signal.SIGINT` の場合だけ `interrupted` とし、一括実行の終了値は130です。子のほかの非ゼロ終了は `failed` とし、正の130や負の値もそのまま `exit_code` に記録します。割り込み以外の不合格では一括実行の終了値は1です。

最初の不合格や割り込みで停止します。後続の組は起動せず、一覧に現れません。終了値0と選んだ全組の最終結果の両方を確認してください。

子の出力は専用の一時ファイルで受け取ります。親の待機中に割り込むと、子の終了を待ち直さず、`exit_code` は `null` になります。`finish` は親がその組の判定を終えたことを示します。子がまだ動いている可能性があるので、子の終了と一時領域の後始末を別途確認してください。不明な間は再実行せず、確認後に対象範囲の先頭から実行します。

## 試験を変更したとき

1. 同じ版の個別コマンドを[Windows の手順](windows-checks.md)と[共通の手順](setup.md)で確認し、追加・変更・削除した試験名、件数、除外がないことを確認します。
2. [実行定義](../tests/checks/python_suite.py)の `COMMON` と `WINDOWS`、[照合試験](../tests/checks/test_python_suite.py)、この表を同じ変更で更新します。試験名は実行前に原本から読みます。現在の形式は直下のモジュールで `TestCase` または `unittest.TestCase` を直接継承するクラスの通常の試験メソッドです。継承による追加、動的な生成、説明行の追加、Python の版変更などで形式が変わる場合は、個別コマンドの結果を基に照合処理と拒否例を見直します。
3. `python3.12 -B tests/checks/test_python_suite.py -v`（Windows は `python.exe -B -X utf8` を使用）で架空の応答による照合を確認し、各環境で該当する範囲の実試験を再度実行します。
