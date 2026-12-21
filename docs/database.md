# PostgreSQL の初回マイグレーション

[Issue #2](https://github.com/susugadx/strait/issues/2) の初期スキーマを [0001_initial.sql](../db/migrations/0001_initial.sql) で定義する。PostgreSQL 16 の `psql` で適用できる。空のデータベースに `strait` スキーマを作成する。途中のSQLが失敗するとトランザクションが取り消されるため、原因を除いてから再適用する。適用済みのデータベースでは新しいマイグレーションを用意する。

## 適用と試験

CI では PostgreSQL 16 の一時クラスタを作り、専用ディレクトリのソケットから接続する。TCP は待ち受けない。以下の手元の試験でも、業務用の接続設定は使わない。

リポジトリのルートに移動し、隔離したPostgreSQL 16 に用意した空の使い捨てデータベースを使う。以下の接続先、ポート、ロール、データベース名は試験環境に合わせる。試験するロールには、そのデータベースでスキーマを作成できる権限を与える。

```powershell
$env:PGHOSTADDR = $env:PGSERVICE = $env:PGSERVICEFILE = $env:PGOPTIONS = $null
$straitConnection = @("-X", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", 55432, "-U", "strait_test", "-d", "strait_schema_test")
psql @straitConnection -f db/migrations/0001_initial.sql
if ($LASTEXITCODE -ne 0) { throw "migration failed" }

psql @straitConnection -q -f db/tests/initial_schema.sql
if ($LASTEXITCODE -ne 0) { throw "schema test failed" }
```

[試験SQL](../db/tests/initial_schema.sql)は成功した検査ごとに `PASS` を出力し、失敗すると終了値が非ゼロになる。架空データは最後にロールバックする。適用直後に同じ試験を繰り返せる。

## 初期スキーマの使い方

移行順は 0001 → 0002 → [0003_jobs.sql](../db/migrations/0003_jobs.sql) → [0004_candidate_evidence.sql](../db/migrations/0004_candidate_evidence.sql)。0003 は追加調査を受け付けるための内部処理で、アプリ用ロールからの実行は許可していない。[受付と中断後の回収](jobs.md)に手順を示す。0004 は[候補の確認内容と出典版](candidates.md)を実行内で候補別に識別する。

CI は初回試験の後で、同じ使い捨てクラスタに [0002_access.sql](../db/migrations/0002_access.sql) を適用し、別セッションで [認可試験](access.md)を行う。0002 ではクラスタにロールを作るので、専用クラスタの管理者で実行する。手元でこの順に行う場合、初回移行を再度実行しない。

| 参照したいもの | テーブルとキー |
| --- | --- |
| 会社とサイトの関係 | `companies` は共通のUUIDだけを持つ。会社名と役割は `business_companies` に事業別に保存する。 `business_sites` は、事業内で会社と役割が確定している場合にその組を参照できる |
| 会社・サイト未定の仕事 | `works` の `(business_id, purpose, work_id)` と目的の記述で開始する。候補は `work_candidates` に実行とともに保存し、 `work_company_links` で選択した候補を確定する。候補の紐付け有無はこの関連から求める。サイトは `work_sites` で後から登録する |
| 取得した資料と訂正 | `source_revisions` は `(business_id, purpose, source_id, revision)` で参照する。URL等の所在、公開日時、取得日時、対象期間、利用条件、保存内容を版に含める。訂正時は同じ出典に次の版を追加する |
| 調査で参照した版 | `work_runs` に仕事、実行、依頼ID、入力を記録する。 `run_sources` で参照した出典の版を記録する。新しい根拠を使う再調査には別の `run_id` を発行する |
| 原稿と根拠、採否、実施 | `artifact_revisions` は原稿の版と作成した実行を保持する。 `artifact_sources` はその版が実際に引用した出典の版を保持する。 `decisions` は原稿の版、 `implementations` は判断を、それぞれ同じ仕事の中で参照する |
| 実施の結果 | `outcomes` は実施、観測期間、指標、単位、状態を保持する。集計は事業と結果種別を使い、 `own_order` と `supported_business_result` を別々に扱う。 `observed` ではゼロを値として保存できる。 `not_collected`、 `failed`、 `missing` では値を空欄にする |

目的の値は `sales`（営業）、 `acquisition`（自社集客）、 `client_operations`（顧客運用）、 `exploration`（探索）。IDはUUID、版は1〜2,147,483,647の整数で、1から順に追加する。時刻は `timestamptz` で保存する。観測・取得対象の期間は開始を含み終了を含まない。期間を保存する際は両端と元のUTCオフセット（例 `+09:00`）を指定する。オフセットは±14:00の範囲で、オフセット不明を表す `-00:00` を拒否する。

## 履歴の書き込みと参照

実測した結果はゼロ件でも、計測資料を取得した実行と出典版を保存する。`outcomes` の `measurement_run_id`、`source_id`、`source_revision` は、同じ事業・目的・仕事内の `run_sources` を参照する。提案時の根拠とは区別する。資料がない欠測は3項目をすべて空にする。日時は有限の値に限る。

取得実行を登録するとき、計測専用なら `work_runs.is_measurement` を真にする。通常の調査・原稿作成は偽（既定値）とする。DBの外部キーで実測と原稿の実行を分ける。計測資料の内容が対象の指標や観測期間に合うかは取り込み時に照合する。

実施後の独立した観測ごとに `outcome_id` を割り当てる。訂正は元と同じ事業、目的、仕事、実施、観測 ID に連番の `revision` で追記する。期間や指標が同じだけでは訂正とみなさない。当時の値を復元するときは `outcomes` に保存した ID と版を指定する。

実測の各版には取得状態とは別に、確定状態（finality）の provisional（暫定）または final（確定）を必ず保存する。実測がない場合は空欄にする。確定後の訂正でも版を追加し、その版の確定状態を記録する。費用12,000円で暫定6件、確定8件、確定値を5件に訂正した例では、各版の単価を順に2,000円、1,500円、2,400円と再現できる。補完値や推計値はこの実測欄に入れない。

集計には `current_outcomes` を使い、事業・目的・結果種別・期間・取得状態・確定状態・指標・単位を指定する。同じ単位でも問い合わせ件数とセッション数は指標ごとに分ける。合計は加算できる指標で計測範囲の重複がない場合に限る。

候補は発見した時点の記録として残す。候補名や地域を訂正する場合は、新しい調査実行に別の `candidate_id` で追加する。過去の下書きは保存した ID の候補を表示し、名前の一致や最新の調査から宛先を推測しない。

観測を使った提案は、原稿の版と同じトランザクションで `artifact_outcomes` に使用した観測 ID と版をすべて保存する。同じ事業・目的・仕事の中で、提案の版からこの表を経て `outcomes` の当時の版と計測資料をたどる。例えば確定8件を使った提案には、訂正後も当時の単価1,500円を表示する。最新の分析で使う2,400円とは区別する。

- 入力と出典参照は、実行の保存トランザクションで記録する。成果物の版と引用は同じトランザクションで保存する。既存行の更新・削除と履歴表の切り詰めをDBで拒否する。
- 過去の判断を読み直す場合、 `decisions` が参照する版から `artifact_sources` をたどる。最新の出典版や、実行全体の `run_sources` を引用に補わない。例えば当初の出典版の人数が20、訂正版が12なら、旧判断からは20を開き、再調査で保存した版から12を開ける。
- 事業・目的から仕事、実行、出典と成果物の版へ、複合外部キーと同じ列で結合する。会社・サイトへの関係は事業内に限定する。仕事に対して実施の記録がなければ、未実施として扱う。
- 営業下書きの本文に入る `candidate_id` は、保存時に同じ事業・目的・仕事から当時の情報を復元できる候補に限る。[保存前の参照確認](access.md#参照を含む営業下書き)は書き込み側の責務となる。会社を確定する操作は `work_company_links` の外部キーで同じ範囲を照合する。
- 0001 は行の参照整合性を、0002 は仕事別の許可と行制限を扱う。サービス認証と接続後の認可は [#4](https://github.com/susugadx/strait/issues/4) で追跡する。既存の実行や成果物の版への関連行の後付け INSERT は現時点の DB では可能なので、書き込み側が版作成と同時に関連行を確定する。実行の封印、進捗、再送の重複制御は [#5](https://github.com/susugadx/strait/issues/5) で扱う。再送判定には事業と主体のスコープが必要となる。
