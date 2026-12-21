# 候補の確認内容と出典版

[営業の一往復 #14](https://github.com/susugadx/strait/issues/14) では、同じ調査で見つけた二社でも根拠が異なる。[共通の読取例](../crates/strait-contract/tests/fixtures/read_work.response.json)では、青店の電話予約は青店の資料の第1版、緑店の予約フォームは緑店の資料の第2版で確認している。青店のオンライン予約導入状況は未確認のままにする。

## 記録と読み戻し

候補の補足情報には出典の件数 `source_count` を含める。取引の確定時には、1 から指定件数までのすべての位置に出典が必要になる。たとえば青店の出典を1件で確定すると、同じ調査で使った緑店の資料を青店の2件目として追加することはできない。出典を増やした調査結果は新しい実行・候補 ID に保存する。

- [0004](../db/migrations/0004_candidate_evidence.sql) は既存の `work_candidates` に、候補ごとの確認日時・提案理由・未確認点を `candidate_details` で結び付ける。`candidate_sources` はその候補に対応する出典と版を表示順 `position` 付きで記録する。複合外部キーで同じ事業・目的・仕事・実行と、その実行で使った版に限定する。
- 取込側は、資料の記述と候補の対応、利用条件、出典の過不足を確認して一つの取引で記録する。入力は[共通の型](api.md)で検証する。未確認点は空配列を許し、空白だけの文字列、null 要素や多次元配列は許さない。SQL の型だけではこれらの値や、同じ調査内で別の会社の資料を誤って指定したことまでは判別できない。
- 読取は [仕事の閲覧許可](access.md) を確認し、`strait.work_candidate_evidence` を事業・目的・仕事・候補で絞り、`position` 順に取得する。1行が1候補の1出典版に対応する。確認日時、資料の取得日時、公開日時は別々に扱う。現在の比較対象かどうかは選択条件を持つ側で決める。
- 出典0件と記録した候補は、補足情報を保持した1行を返す。位置と資料の列は NULL になり、共通の型に戻すときは `evidence` を空配列にする。補足自体が未登録の旧候補はビューから外れる。出典を推測して補完しない。
- 下書きに必要な候補や引用版を正しく返せない場合や、読めた出典の件数が `source_count` と異なる場合、読取処理は不完全な応答を返さず拒否する。訂正は新しい調査の別の候補 ID に記録し、保存済みの提案の宛先と当時の資料を保持する。

## 移行前に保存された提案

閲覧許可を確認後、`strait.saved_sales_recipients` で仕事の提案と版を先に特定する。保存時の本文と日時、本文の ID に対応する宛先が残る。引用は同じ事業・目的・仕事・成果物・版の `artifact_sources` で照合する。旧候補の補足がないときは `source_count` が NULL になる。候補 ID が不明な場合も提案を一覧から消さない。

この経路で DB に記録済みの情報を確認できても、当時の確認日や未確認点までは復元できない場合がある。引用をそのまま候補の出典一覧に転用しない。[共通の読取応答](api.md)に必要な候補が復元できなければ応答全体を拒否する。補足のある提案だけに絞って成功させない。返却対象が参照しない旧候補があるだけでは拒否しない。

## 試験

[保存前](access.md#参照を含む営業下書き)にも同じ復元条件を適用する。たとえば照合できる資料があっても、宛先に選んだ旧候補の補足が欠けていれば、下書きは保存しない。再接続試験ではこの拒否例と、同じ仕事で宛先と出典を読み戻せる青店の正常例を比べる。

[初回](database.md)、[認可](access.md)、[追加調査](jobs.md) の各移行と SQL 試験を順に終えた、事業が空の使い捨てクラスタを使う。初回試験の PowerShell で指定した接続先を維持する。実データや運用中のデータベースには適用しない。

```powershell
psql @straitConnection -f db/migrations/0004_candidate_evidence.sql
if ($LASTEXITCODE -ne 0) { throw "migration failed" }
psql @straitConnection -q -f db/tests/candidate_evidence.sql
if ($LASTEXITCODE -ne 0) { throw "candidate evidence test failed" }
```

次に同じクラスタで [保存と撤回の競合試験](access.md#保存と撤回を同時に試す) を行い、そこで指定した環境変数を使って次を順に実行する。いずれも架空の試験データをコミットする。再試験ではクラスタを作り直す。

```powershell
python -B db/tests/candidate_resume.py
if ($LASTEXITCODE -ne 0) { throw "candidate resume test failed" }
python -B db/tests/jobs_concurrency.py
if ($LASTEXITCODE -ne 0) { throw "concurrent jobs test failed" }
```

[再接続試験](../db/tests/candidate_resume.py) は二社の例を使い、Web 用の閲覧・保存許可で青店の下書きと引用を保存して接続を閉じる。資料と地域の訂正を別の実行で同名の新しい候補 ID に登録する。別接続で MCP 用の閲覧許可を確認し、保存本文の候補 ID から元の宛先と引用版を復元する。MCP 用の権限での保存は拒否する。両入口の権限を DB 上で使った試験であり、実際の認証、Web・MCP 経由の操作、取込元の品質判定、結果の追記は引き続き検証する。
