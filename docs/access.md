# 仕事ごとの認可とデータ分離

[Issue #4](https://github.com/susugadx/strait/issues/4) のうち、[Rust の共通判定](../crates/strait-policy/src/lib.rs)と [PostgreSQL の認可・行制限](../db/migrations/0002_access.sql)を扱う。1事業を隔離の単位とする。同じ会社を扱う顧客でも、非公開情報を分ける場合は別の事業にする。

## 権限と入口

[集客原稿と顧客報告](folio.md)の保存には、同じ仕事の閲覧と下書き保存の両方が必要になる。営業の接触記録は他の目的では使えない。顧客報告で比較する資料は施策を行う前から引用できる出典版で、実施後の観測版は含まない。

[架空の営業例](sales.md)の結果追記は専用 DB でのみ試せる。Web の閲覧許可を確認した上で、同じ許可の発行番号に対する追加の追記許可を要求する。[専用 MCP からの追記](mcp-recording.md)では、現在の営業の閲覧許諾に加え、接続ごとに発行した追記許可を要求する。Web の許可は使わない。閲覧許可を削除すると追記許可も失効し、再発行した閲覧許可に継承されない。通常のロールに追記権限は追加しない。

[共通の入出力](api.md)を使う接続側は、許可された事業・目的・仕事に範囲を絞る。観測版を含む下書きの保存は、観測引用の権限を用意するまでは要求全体を拒否する。引用を取り除いて保存を続けない。

最新の観測値を返す `current_outcomes` は呼び出し元の権限で動作する。閲覧権限がない仕事は、元の `outcomes` と同じく集計の対象にも含めない。

過去の提案が参照する観測版（`artifact_outcomes`）も同じ仕事の閲覧権限で絞る。初期の営業下書きには観測版を追加する権限を付けない。

管理者が `strait.work_grants` に主体・事業・目的・仕事・入口・操作の組を登録する。1行につき1操作。対象の行を削除して撤回する。事業や入口が違う許諾は流用できない。新しい仕事の作成、権限管理、実際のログインはこの実行ロールに含めない。

| 操作 | 許可を設定できる入口 | データベースでできること |
| --- | --- | --- |
| `read_work` | `web`、`mcp`、`worker` | 選択した仕事の保存済み情報を参照する。会社・サイトはその仕事との関係、出典は実行で参照した版に絞る |
| `save_draft` | `web`、`worker` | `artifacts`、`artifact_revisions`、`artifact_sources` への追加。成果物の種類は提案など。本文に命令が書かれていても実行しない |
| `request_research` | `web`、`worker` | 通常は認可判定のみ。[営業の専用試験](research-request.md)では Web の閲覧と追加調査の許可を同じ取引で照合し、両方の発行番号を記録する。[ワーカー](resume.md)は両番号の有効性と、実行側の閲覧・追加調査の許可を予約時と確定時に照合する。実行表への直接追加は禁止 |

保存・追加調査から閲覧権限は得られない。外部送信、顧客横断集計、共通学習、課金、権限変更、未対応の操作は拒否する。下書きの保存は対外操作の承認にならない。

## サービスからの呼び出し

1. 信頼するサービスで認証済みの主体、入口、選択中の事業を確定する。要求本文や資料から取り出した値で置き換えない。検証済みの要求から対象の事業、目的、仕事、操作を取る。UUID は非ゼロ。目的は `sales`、`acquisition`、`client_operations`、`exploration`。
2. 1要求につき1つの短い `READ COMMITTED` トランザクションを開く。実行権限は `strait_app` に限る。値をバインドし、独立した SQL 文で `strait.begin_access(actor_id, business_id, purpose, work_id, entry, operation)` を呼ぶ。事業には選択中の事業を渡す。認証不成立や入力検証失敗の場合は業務処理に進まない。
3. 許可された場合だけ、関数に渡した6項目を現在の `Grant` として使う。拒否・不明なら `None` とする。`strait_policy::authorize(session, scope, operation, current)` で要求の事業と選択中の事業を含む全項目の一致を確認する。両方が許可した場合だけ同じトランザクションの次の文で操作する。権限判定の結果をキャッシュしない。
4. 再送、再開、返却の際にも現在の権限と対象を確認する。DB 内で主体が必要なら `strait.current_actor_id()`、操作の確認には `strait.has_access(business_id, purpose, work_id, operation)` を使う。拒否時に存在、件数、本文や SQL エラーを返さない。

`strait_app` はログインできない非所有者ロール。DB 管理者や移行用の資格情報をサービスで使わない。関数への引数とトランザクション設定はサービスの管理下に置く。利用者には SQL の実行や DB への直接接続を許可しない。RLS はサービスから渡された主体の本人確認をしない。

## 参照を含む営業下書き

候補や出典を照合するには閲覧と保存の両方の許諾が必要になる。DB の行制限だけでは本文中の ID を検査できない。信頼するサービスが、上記の同じ取引で、主体・入口・事業・目的・仕事と検証済み要求を固定して次の順で扱う。

1. `read_work` を上記の DB と Rust の両方で確認する。許可がなければ処理を終え、保存に進まない。
2. [候補の読取](candidates.md)と同じ条件で `work_candidate_evidence` から対象の候補 ID と当時の補足情報を復元し、取得できた出典の件数が `source_count` と一致することを確認する。`work_candidates` にだけ残る旧候補は宛先として保存しない。使用する実行について `run_sources` と `source_revisions` から要求中の出典 ID と版をすべて照合し、資料ごとの利用条件も確認する。改訂では対象成果物と基点の版も確認する。宛先や引用の不一致を新しい候補や別の版で補わない。参照不可や不明なら書き込みを行わず、詳細を伏せて拒否する。
3. `save_draft` を改めて両方で確認する。許可がなければ保存しない。保存の判定後は候補を読めないため、手順2で照合済みの内容だけを使う。原稿、版、引用を同時に登録する。失敗時は取引を取り消す。

検査では SQL の許可の切り替えと参照可能な行を確認する。[架空の営業例](sales.md)では Web の権限照合、参照の検査、競合判定と保存も確認する。[専用 MCP](mcp.md) は既定で読取専用。隔離した保存試験では[接続ごとに発行した許可](mcp-grants.md)も要求ごとに確認する。

## 撤回と監査

- `begin_access` は権限行を `FOR SHARE` で取得する。保存が先に取得すれば、撤回は保存トランザクションの終了を待つ。削除が先なら、認可判定はその確定を待ち、撤回後は拒否する。長時間の実行中にロックを保持しない。予約済みの処理でも更新の直前に判定し直す。
- 判定ごとに `strait.access_audit` に日時、対象、主体、入口、操作、許諾 ID と可否を記録する。本文、エラー、未知の操作名は記録しない。DB での認可判断を示す記録であり、処理全体の成否は示さない。アプリには監査表の直接参照や書き換えを許可しない。
- 現トランザクションの最新の監査行だけを、トランザクション内の設定 `strait.access_id` と現在の権限行に照合する。取引番号や設定値だけでは許可しない。拒否後に以前の成功を流用できない。コミット後・ロールバック後は接続を再利用しても再判定が必要。
- 業務更新前に `begin_access` が拒否を返したら、業務処理を行わず監査をコミットする。トランザクションのロールバック時は監査行も取り消される。途中のエラーでは全体をロールバックする。失敗した業務変更を監査のために確定しない。

## 架空データでの検査

PostgreSQL 16 の隔離した新品のクラスタを使い、接続先と移行権限を確認する。ロールはクラスタ全体に作成される。同名ロールが存在すれば移行は失敗する。実データのある環境で実行しない。

以下は空のクラスタから確認する手順。ホスト、ポート、試験用管理者、データベース名は専用の接続先に合わせる。[初回試験](database.md)まで実施済みなら同じ接続先で 0002 から実行する。

```powershell
$env:PGHOSTADDR = $env:PGSERVICE = $env:PGSERVICEFILE = $env:PGOPTIONS = $null
$conn = @("-X", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", 55432, "-U", "strait_test", "-d", "strait_schema_test")
psql @conn -f db/migrations/0001_initial.sql
if ($LASTEXITCODE -ne 0) { throw "initial migration failed" }
psql @conn -f db/migrations/0002_access.sql
if ($LASTEXITCODE -ne 0) { throw "access migration failed" }
psql @conn -f db/tests/access.sql
if ($LASTEXITCODE -ne 0) { throw "access tests failed" }
cargo fmt --manifest-path crates/strait-policy/Cargo.toml --check
if ($LASTEXITCODE -ne 0) { throw "formatting failed" }
cargo test --locked --offline --manifest-path crates/strait-policy/Cargo.toml
if ($LASTEXITCODE -ne 0) { throw "policy tests failed" }
```

[SQL 試験](../db/tests/access.sql)は事業・目的・仕事を切り替え、同じ会社の情報と下書きを照合する。接続再利用のため一部をコミットし、確定した監査行が残る。終了後は試験用クラスタを破棄する。[Rust 試験](../crates/strait-policy/tests/policy.rs)は一致する許諾、対象違い、許諾なし、禁止操作を照合する。

この段階は単体の検査。実認証、Web・専用 MCP・ジョブとの接続、候補や返却項目ごとの利用制限、検索索引・埋め込み・会話・キャッシュ・出力の分離、復元後の通し試験は[横断試験](acceptance.md)に残る。

## 保存と撤回を同時に試す

CI では最後に [別接続の競合試験](../db/tests/access_concurrency.py)を Python 3 と psql で実行する。事業が空の使い捨てクラスタに限る。保存が先なら撤回がコミットまで待ち、再開は拒否される。撤回が先なら認可が待ち、撤回確定後に拒否される。両方とも `pg_blocking_pids` で待ち合わせを確認する。試験用の事業と保存が残るため、試験後はクラスタを破棄する。

同じ例を手元で試す場合、上記の認可試験に続けて、専用の PowerShell で接続先を明示する。Python 3.9 以上と psql を PATH に用意する。試験用クラスタのデータディレクトリを `PGDATA` に絶対パスで指定する。両接続で実際のデータディレクトリと DB 名を照合してから書き込む。CI では別の宛先を示す環境変数を意図的に加え、接続時にそれらが除外されることも検査する。

```powershell
$env:PGHOST = "127.0.0.1"
$env:PGPORT = "55432"
$env:PGUSER = "strait_test"
$env:PGDATABASE = "strait_schema_test"
$env:PGDATA = (Resolve-Path -LiteralPath (Read-Host "試験専用クラスタのデータディレクトリ")).Path
python db/tests/access_concurrency.py
if ($LASTEXITCODE -ne 0) { throw "concurrency tests failed" }
```
