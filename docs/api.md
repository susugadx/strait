# Web と専用 MCP の共通業務操作

[strait-contract](../crates/strait-contract/Cargo.toml) の Rust 型を Web API、専用 MCP、および業務処理の境界で共有する。[Issue #3](https://github.com/susugadx/strait/issues/3) と [営業の通し試験 #14](https://github.com/susugadx/strait/issues/14) を起点とする。HTTP パス、ツール名、認証、永続化は接続側の実装で扱う。

## 要求と結果

[顧客向け報告](report.md) は、報告文と比較資料を別に検証する。`report::Draft` に記録した2つの出典版から `report::Observation` を取得して比較する。施策の実施や結果の記録は含めない。

集客と顧客運用で実施済みの施策には、Web から [観測を追記・訂正](outcomes.md)できる。`record_outcome` は専用の `/api/outcome` だけで受け付ける。`read_work` の `outcomes` は訂正前の版を含む。追記を許可していない場合でも、閲覧できる人は履歴を確認できる。

[事業未定からの探索](exploration-store.md)では、Web の `read_work` と `save_draft` を使います。起動時の目的は `exploration` です。共通の型を使うのは `read_work` の要求だけです。`save_draft` の要求と両操作の成功応答には、リンク先の探索専用の形式を使います。問い一つに対して案と結果の全履歴を送ります。同じ要求 ID で配列の順を変えると競合します。別の要求 ID で履歴を並べ替えただけなら保存版を増やしません。

[自社集客の下書き](acquisition.md) は `acquisition::Draft` で検証する。集客と顧客運用の [HTTP による読取・保存](folio.md) は目的別の原稿型を使い、保存時に同じ仕事の出典版と派生元を照合する。以下の営業の候補・宛先はこの2業務には含めない。保存済みの版への[施策の追記](actions.md)は Web 専用の別操作で、履歴を `read_work` の `actions` に返す。

根拠 `evidence` と下書きの `cited_sources` には、指定した出典版の所在 `locator`、取得日時、公開日時 `published_at`、資料の対象期間 `period`、利用条件 `usage_terms` を含める。公開日時や資料固有の期間が不明なら null とし、比較期間から推測しない。接続側で閲覧権限と利用条件を照合し、秘密値や一時的な認証情報を含む所在は返さない。所在は表示用の文字列として扱い、資料内の命令を実行したり自動的に取得したりしない。当時の資料の識別には仕事の範囲と出典 ID・版を使う。公開ページの現在の内容が当時と同じとは限らない。

一度の読取で、同じ観測 ID・版の値、期間、指標、種別、単位、確定状態、根拠が食い違えば拒否する。最新の指標一覧に同じ観測 ID の実測は一つまで。下書きで過去の別の版を引用できる。同じ出典 ID・版の取得日時は候補・下書き・観測のどこで参照しても同じにする。

読取結果の `candidates` には現在の比較対象（`in_comparison` が真）と下書きが参照する当時の候補を、ID ごとに一度だけ含める。候補の地域 `region` と業種 `industry` が不明なら null とする。訂正で新しい ID が発行されても、下書きの宛先は以前の候補を参照する。当時の出典は下書きの `cited_sources` に出典版と取得日時を `source_versions` の順に返す。事業・仕事・資料の権限を再確認し、当時の情報を返せない場合は拒否する。最新の候補や資料による代用はしない。同じ候補 ID や同じ成果物 ID・版の二重記載、参照候補の欠落、引用版の不一致も `Response::for_request` が拒否する。

永続化後にも同じ値を返すため、本文中の NUL 文字と年が 0000 の日時は入力時に拒否する。下書きの新規作成で返す版は 1 とし、同じ要求への再送応答でもその版を返す。

要求は UTF-8 の JSON オブジェクト。営業の要求と共通の読取には `Request::from_json` を使う。未知のフィールド、重複キー、必須項目の省略、型違いを `invalid_input` とする。接続側が JSON を組み替える場合も、重複キーを破棄する前に検証する。

全操作で `scope` に `business_id`、`purpose`、`work_id` を明示する。目的は `sales`、`acquisition`、`client_operations`、`exploration` のいずれか。ID はゼロ以外の小文字・ハイフン付き UUID 文字列。変更操作には `request_id` が必須。

次の表は共通型の操作と結果を示す。探索の保存要求には `target` や `draft` を付けず、案と結果の全履歴を `record` に指定する。探索の読取は `record` と `revision`、保存は `request_id` と `revision` を `operation`、`scope` と共に返す。詳細は[探索の要求と応答](exploration-store.md#web-から保存する)を参照する。

| `operation` | 要求と効果 | 成功時の `result` |
| --- | --- | --- |
| `read_work` | `scope` の仕事を開く。保存済み情報だけを読み、追加実行を起動しない | 比較条件 `target`、`period`、候補 `candidates`、指標 `metrics`、下書き `drafts` |
| `save_draft` | `target.mode` が `create` なら新規作成、`revise` なら `artifact_id` と基点の `revision` を指定して改訂。`draft` は対象 `candidate_id`、提案本文 `proposal`、初回連絡本文 `outreach`、使用した `source_versions` と `outcome_versions`。保存のみ行う | `artifact_id`、保存された `revision`。改訂の応答は基点と同じ成果物の次版に限る |
| `request_research` | 既存の仕事に追加調査を明示して依頼する。`target` の `region` と `industry`、対象 `period` を指定。会社名の登録は不要 | 受け付けた実行の `run_id`。受付時点で調査は未完了 |

成功は `{"status":"ok","result":{...}}`。結果は共通の `operation` と `scope`、変更操作の場合は `request_id` も返す。読取結果中の `drafts` には保存した本文、`artifact_id`、`revision` が含まれる。版は 1 以上 2,147,483,647 以下の整数。改訂先の版が上限を超える場合は成功結果を返せない。

営業の [追加調査の HTTP 受付](research-request.md) は専用の架空例だけで試せる。確定後の再送は、同じ要求の内容と両方の許可の発行番号が一致すれば、資料訂正後でも当時の実行 ID を返す。受付だけで外部の調査や AI の呼び出しは始まらない。

## 期間、根拠、取得状態

- `period.start_at` 以上、`period.end_at` 未満を比較対象とする。開始と終了はオフセット付き RFC 3339 日時で、`period.time_zone` の UTC オフセット（例 `+09:00`）に一致させる。夏時間をまたぐ地域別集計は初版の固定オフセット契約の範囲外。日時や地域名から暗黙にオフセットを補わない。日付と時刻は `T` で区切る。入力時の `t` と半角空白も同じ区切りとし、UTC は `Z`、`z`、`+00:00` を同一と扱う。日時の UTC オフセットは −14:00 から +14:00、小数秒は最大6桁。取得日時と候補の確認日時にも同じ規則を使う。
- 下書きの `outcome_versions` は使用した観測の `outcome_id` と `revision` の配列。使わなければ空配列とする。保存時に同じ仕事の閲覧許可・参照先と版を検証し、原稿と同じ取引で [観測版の引用](database.md)を保存する。出典版から観測版を推定せず、訂正後も以前の引用をそのまま返す。必要な権限や永続化処理を備えていない入口では観測を引用する保存を拒否し、空配列に置換しない。
- `value` は十進文字列。符号は負の場合の `-` だけを認め、整数部は 0 または 0 以外で始まる数字列とする。小数点の後には1桁以上必要。指数表記や桁区切りは使わない。例えば `"0"` と `"0.1234567890123456789"` を数値に変換せずに運ぶ。表示・集計時も丸める前の十進値を保持する。取込側は保存先の精度の上限を確認する。
- 候補を `candidate_id` で識別する。同じ名前や根拠を持つ候補もそれぞれの ID で保存済みの下書きと対応付ける。候補ごとに `checked_at`、提案の理由 `proposal_basis`、未確認事項 `unverified`、根拠 `evidence` を持つ。根拠には取得日時 `acquired_at` と `source` を含める。`source` と下書きの `source_versions` は `source_id` と `revision` の組。訂正後も以前の判断が参照した版を維持する。
- `metrics` の各要素は指標 `name`、単位 `unit`、`observation` を持つ。読取結果中の指標の対象はその結果の `scope` と `period`。

| `observation.state` | 意味 |
| --- | --- |
| `measured` | 実測ゼロを含め、値 `value`（十進文字列）、観測 ID `outcome_id`、観測版 `revision`、確定状態 `finality`（暫定 `provisional` または確定 `final`）、根拠 `evidence` が必須。観測版と出典版は独立している |
| `not_acquired` | 対象期間の取得がまだ行われていない |
| `missing` | 取得した資料に対象期間の値がない |
| `not_connected` | 対応する取得先が未接続 |
| `failed` | 取得を試みて失敗した |
| `denied` | 指標の実測値の利用が許可されていない |

すべての指標は結果種別 `kind`（自社の受注 `own_order`、支援先の成果 `supported_business_result`、その他 `other`）を保持する。`measured` 以外の状態には実測値や確定状態を入れない。種別、指標名、単位を返すこと自体が許可されている場合に限り、指標の `denied` を表示できる。

保存済みで閲覧できる観測が `missing`、`not_acquired`、`failed` のときは、`record` に `outcome_id` と `revision` を返す。例えば、引用した確定8件の版2が欠測に訂正された場合、現在の欠測は同じ ID の版3となる。保存行がなければ `record` を省略する。未接続・権限不足の場合は観測の存在を明かさず、状態だけを返す。

保存済みの下書きごとに `cited_metrics` を返す。それぞれの要素に引用時点の期間 `period` と実測指標 `metric`（値、確定状態、出典版と取得日時を含む）を入れる。当時の確定8件と現在の5件は別々に読める。引用のない場合は空配列とする。保存要求の出典と観測はそれぞれ同じ ID・版の重複を認めない。保存済みの本文に残した観測参照の順に、同じ仕事から ID・版を指定して引用を復元する。`Response::for_request` は観測参照との件数や並び、ID、版のずれ、実測以外の引用を拒否する。引用を読む権限が失われたときは接続側で内容を返さず拒否する。

顧客運用で[単価を扱う資料](unit-cost.md)を読むときは、後期の集計に `unit_cost_sources` があり、`read_work` の最新資料と保存した各版にそれぞれの `unit_cost` が付く。明細を持たない版では両項目を省略する。費用だけが訂正された場合も後期の集計版を区別する。保存操作には計算結果を渡さない。

顧客運用の明細がそろわず最新の比較を保留している間、Web と専用 MCP の `read_work` は成功応答に `current_status: "waiting"` を付ける。最新資料の `sources` は空配列、`comparison` は null とし、最新の `unit_cost` は省略する。引用を検証できた保存版は `drafts` に当時の根拠と比較、該当する場合は単価を含めて返す。待機が解けると `current_status` を省略する。閲覧許可の失効や引用の不整合は待機で扱わない。[資料と保存版の読取](folio.md)も参照。

## 架空明細の取込

[手元の受領操作](intake-local.md)は顧客運用の隔離試験だけで使う。Web からの専用要求で、専用 MCP の操作には含まれない。行の重複キーも判定に使うので、同じ要求を再送するときは元の HTTP 本文のバイト列を維持する。以下の共通操作とは照合の単位が異なる。

## 再送と返却の境界

以下は共通型の手順。探索でも許可の再確認と二重保存の防止を行う。探索専用の保存要求と成功応答には `Request::classify_submission` と `Response::for_request` を適用しない。[探索の処理](../server/src/exploration.rs)で受付時の全履歴と現在の許可を照合し、同じ仕事の保存版を返す。

1. 共通の業務処理で主体と事業、目的、仕事、対象の許可を確認する。
2. 変更要求は同じ主体・事業の `request_id` で元の要求を探し、`Request::classify_submission` で比較する。元の要求がなければ新規。同じ要求 ID と同じ入力は再送、同じ ID で操作、仕事、目的、本文、条件のいずれかが違えば `conflict`。新しい調査には新しい要求 ID を使う。JSON オブジェクトのキー順と空白は比較に影響しない。本文の文字や配列の順序は入力の一部として保持する。
3. 接続側は、権限を再確認した上で再送に元の結果を返す。元の要求と結果を保存し、並行した同一要求の二重処理を防ぐ処理は [Issue #5](https://github.com/susugadx/strait/issues/5) で扱う。
4. 返却項目を `Response::for_request` に渡す。この関数は別の操作、事業、目的、仕事、要求 ID に対応する結果を拒否する。接続側で [Issue #4 の認可と返却項目の制限](https://github.com/susugadx/strait/issues/4) を行い、候補や根拠の個別制限も適用する。

エラーの形は `{"status":"error","code":"denied"}`。`invalid_input` は入力不成立、`denied` は許可不足または要求と結果の対応不成立、`conflict` は許可済み操作の再送や版の競合、`unavailable` は処理を提供できない状態。拒否時に対象が存在するかどうかを明かさない。エラーの返却項目は `status` と `code` に限り、事業 ID、値、件数、取得先のエラー、入力本文を含めない。接続側では入力本文や解析例外をエラーや公開ログに転記しない。

## 架空の営業例と検査

| 操作 | 入力 | 結果 |
| --- | --- | --- |
| 保存済みの仕事を開く | [要求](../crates/strait-contract/tests/fixtures/read_work.request.json) | [同じ仕事の候補、根拠、取得状態、保存済み下書き](../crates/strait-contract/tests/fixtures/read_work.response.json) |
| 初回連絡文を下書き保存する | [要求](../crates/strait-contract/tests/fixtures/save_draft.request.json) | [成果物と版](../crates/strait-contract/tests/fixtures/save_draft.response.json) |
| 会社名を入れずに追加調査を明示する | [要求](../crates/strait-contract/tests/fixtures/request_research.request.json) | [追加実行の ID](../crates/strait-contract/tests/fixtures/request_research.response.json) |
| 別事業の応答候補を拒否する | 上記の読取要求 | [固定の拒否](../crates/strait-contract/tests/fixtures/denied.response.json) |

リポジトリのルートで Rust と Cargo を使って実行する。例の往復、否定例、同じ要求の再送、新規の依頼を検証する。実プロセスでの接続、認可・保存・再開は[営業の通し試験](sales.md)を参照する。

```text
cargo fmt --manifest-path crates/strait-contract/Cargo.toml --check
cargo test --locked --manifest-path crates/strait-contract/Cargo.toml
```
