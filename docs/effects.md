# 施策の実施と結果を振り返る

[Issue #20](https://github.com/susugadx/strait/issues/20) のうち、[C08 と C11](acceptance.md) に関する計算を Python 3.12 の標準ライブラリで試せます。対象は発行時に観測期間を決められる、日ごとに加算可能な非負の整数件数（単位 `count`）です。期間合計を目標と比較します。

## 発行から再採点まで

1. `Plan` に提案の版、発行時点の [日次の観測](analysis.md)、評価期間、目標を指定します。別対象と比較する場合だけ、発行時に比較対象の名前を指定します。発行時の予測は `prediction` に残ります。待つ日数は施策や業種に応じて期間の長さで指定します。7・14・30・60・90 日は候補です。
2. `Execution` に同じ仕事と提案版、実施記録の出典版、確認時点、実施状況、試みた時刻、季節性と並行施策の情報を渡します。未実施も明示します。注記が不明なら「不明」と記します。基準と候補に使った処理費（円）、作業時間（分）、手直し回数をそれぞれ `Effort` に指定します。整数の 0 は実測ゼロ、不明は `None` です。
3. `review` に計画と実施記録、同じ確認時点の実績を渡します。発行時に指定していない比較対象は後から追加できません。指定した対象の実測が不足していれば補完を提案します。再採点するときは元の計画を維持し、訂正前も含む観測履歴からその時点の `Snapshot` を作り直します。実測は暫定も含みます。結果の `actuals` と `reference` にその時点の出典版と確定状態が残ります。
4. `suggest_next` は同じ仕事で得た結果や工数から次の確認案を返します。目標の達成や他の対象との差だけで因果関係は分かりません。季節性、並行施策、対象の条件を確認してください。提案の採用や実行は行いません。

実施時刻以降で最初の UTC 午前 0 時から観測し、最終日の翌日午前 0 時が確認期日です。午前 0 時ちょうどの実施ならその日を含めます。試行が発行前（`attempt_before_issue`）、または実施後の観測開始が計画と違う（`execution_period_mismatch`）場合は、実施記録を保持して `status=None` とし、比較できない理由を `reason` に返します。 例えば予定日の午前 0 時を 1 マイクロ秒過ぎて実施すると、最初の丸一日は翌日です。予定した期間の予測誤差は確認できますが、この期間の実績から施策の達否は判定しません。

| 状態 | 判定 |
| --- | --- |
| `not_started` 未実施 | 試みていない。効果は不明 |
| `failed` 実施失敗 | 実施に失敗。効果は不明 |
| `waiting` 結果待ち | 実施済みで確認期日前 |
| `missing` 観測欠測 | 期日以降に実測が 1 日以上不足。推計・未取得・取得失敗も実測に含めない |
| `below_goal` 目標未達 | 全日分の実測があり合計が目標未満 |
| `achieved` 達成 | 全日分の実測があり合計が目標以上 |

`outcome_difference` は対象と比較対象の期間合計の差です。両方がそろうまで保留します。`effort_differences` は候補から基準を引いた値を項目ごとに返し、片方でも不明ならその項目だけ保留します。`accuracy` は発行後に [既存の予測の採点](analysis.md) で計算します。基準と候補の予測誤差は同じ実測日で比較できるため、未実施や観測途中でも値を持つ場合があります。発行と同時なら `None` です。採点結果の `candidate_worse` は、同じ実測日で候補の平均絶対誤差が基準より大きいときだけ `True`、採点できないときは `None` です。表示用の値では差が見えない場合も、丸める前の誤差が大きければ再比較を提案します。

施策の達否、予測の精度、工数の確認案は独立しています。例えば7日間のうち最後の1日が欠測なら、期間合計は保留し、実測のある6日間で予測誤差を比べます。候補が基準より悪ければ、欠測の確認と予測の再比較の両方を提案します。未実施や失敗の場合も、予定した期間の予測と作業の負担は確認できます。予測の成績から施策の効果は推定しません。

目標を判定できても、予測を作れないことがあります。例えば発行前の連続3日分の実測がそろい、4日午前0時に発行して5日午前0時から評価する場合、間隔がちょうど24時間あるため予測は保留です。次回は発行から評価開始までの日程を見直すよう提案します。実測不足もあれば両方の確認案を出します。今回の発行時刻や期間は変更しません。

## 架空の受付件数で試す

`analysis` ディレクトリで実行します。5 月 4 日に発行・実施し、5〜11 日の 7 日間を観測します。

```sh
python3.12 -B -m unittest discover -s tests -v
python3.12 -B - <<'PY'
from datetime import datetime, timezone
from strait_analysis import Evidence, Observation, Period, Scope, Series, Snapshot
from strait_analysis.effects import Effort, Execution, Plan, review, suggest_next

scope = Scope("架空事業", "顧客運用", "受付の検証", "JP")
proposal = Evidence("案内の変更", 2)

def at(day, hour=0):
    return datetime(2026, 5, day, hour, tzinfo=timezone.utc)

def snapshot(term, start, values, cutoff):
    series = Series(term, "registrations", "count", "架空受付簿")
    rows = tuple(
        Observation(scope, series, at(day).date(), at(day + 1),
                    Evidence(f"{term}-{day}", 1), "measured", value, "final")
        for day, value in enumerate(values, start)
    )
    return Snapshot(scope, series, Period(rows[0].day, rows[-1].day), cutoff, rows)

history = snapshot("教室A", 1, [10, 20, 30], at(4, 1))
plan = Plan(proposal, history, Period(at(5).date(), at(11).date()), 140, "教室B")
record = Execution(scope, proposal, Evidence("実施記録", 1), at(12), "implemented",
                   at(4, 17), "連休あり", "チラシ配布", Effort(30, 10, 0), Effort(0, 12, None))
result = review(plan, record, snapshot("教室A", 5, [20]*7, at(12)), snapshot("教室B", 5, [21]*7, at(12)))
print(result.status, result.outcome, result.outcome_difference, result.effort_differences)
print(result.accuracy.baseline.mean_absolute_error, result.accuracy.candidate.mean_absolute_error)
print(*suggest_next(result), sep="\n")
PY
```

教室 A は目標の 140 件に達し、教室 B より 7 件少ない結果です。予測の平均絶対誤差は基準 10 件、候補 0 件。処理費は 30 円減り作業時間は 2 分増え、手直し回数は比較できません。次の確認案には時間が増えた工程の調査と手直しの記録が含まれます。

## 日次計画と訂正前の評価を開き直す

[標準の日次系列の履歴](../analysis/strait_analysis/evaluation_history.py)では、発行と各評価を独立した版で指定します。発行時は `HistoryKey(scope, proposal, issue)`、評価時はさらに `evaluation` を指定します。事業・目的・仕事・地域を表す `Scope` と、提案・発行・評価それぞれの ID と版番号を表す `Evidence` の組です。同じ提案を発行し直すときは発行版を、同時刻の訂正を採点するときも評価版を変えます。

1. 発行時に `encode_plan(key, plan)` の返すバイト列をそのまま保存します。発行時点の採用行、期間、目標、予定した比較対象、両手法が使用した日と予測値の分子・分母、予測できない場合の理由を残します。実施や実績の到着は待ちません。
2. `encode_evaluation(key, execution, actuals, reference, now=now, read=read)` は発行版を読み直し、指定時点での実施、両方の費用・作業時間・手直し回数、実績と比較対象の採用行を使って評価します。比較対象が未到着なら `reference=None` を渡します。発行版の内容を照合する指紋、評価に使った入力と結果を含むバイト列を新しい版に保存します。
3. `read_plan(key, now=now, read=read)` で計画を、`read_evaluation(key, now=now, read=read)` でその発行版と評価版を開きます。正本の採用行から `Plan` と `review` で再計算し、現行の形式・計算方式で一致する場合だけ返します。欠けた項目や版違いを最新の内容で補いません。`elapsed_ns` は再計算時の処理時間で、保存・照合の対象外です。実作業の記録 `Effort.minutes` は当時の値です。

接続側は信頼できる現在の UTC 日時を `now` に渡します。`read(key, now)` は、正確な版の現在の利用許可を確認し、`HistoryRecord(key, use, checked_at, valid_until, content)` を返します。発行は `read_plan`、評価は `read_evaluation` の用途で、`checked_at == now < valid_until` が必要です。許可不明や撤回時は `None` を返します。履歴を開けない場合は内容を含まない `PermissionError` になります。

保存の許可と採番、同じキーへの変更禁止、正本の真正性、保持期限、両版の許可を一貫した時点で照会する責任は接続側にあります。バイト列は内部保存用の UTF-8 JSON です。利用者の申告や提出ファイルを正本として受け付けません。読取だけで[次の実験](next-study.md)への利用を許可しません。評価と選択資料の両方に対する改善用途の許可が別に必要です。

[架空の保存先での試験](../analysis/tests/test_evaluation_history.py)では、同じ時点で受付40件を45件に訂正した後に、目標42件を達成した版と未達の版を逆順に読みます。発行時の予測、比較対象41件、作業時間の差2分は同じです。上記の分析試験で確認できます。実際の保存先や認可サービスには接続しません。

## 複数の発行で日次予測の精度を比べる

[Issue #10](https://github.com/susugadx/strait/issues/10) の予測を振り返るときは、標準の日次系列で発行ごとに[評価の一覧](next-study.md)を開き、使う評価版を一つずつ選びます。接続側で保持した一覧の `EvaluationChoice` を選択順に渡します。訂正後に旧版を選び直すこともできます。

```python
from strait_analysis.holdout import evaluate_holdout

report = evaluate_holdout(scope, series, (first_choice, second_choice), now=now, read=read)
for period in report.periods:
    print(period.accuracy.scored_days, period.accuracy.unscored_reasons)
    print(period.baseline_reused_days, period.candidate_reused_days)
if report.holdout is not None and report.holdout.scored_days:
    print(report.holdout.baseline_mae, report.holdout.candidate_mae)
```

接続側は対象の `Scope` と `Series`、本人の選択、現在時刻を確定し、すべての発行と評価について現在の読取・集計の許可と期限を同じ時点で確認します。集計できない場合も `read` は `None` を返します。閲覧の許可だけで集計や学習には進めません。各版の正本を再照会し、同じ発行から複数選んだ場合、範囲や系列・手法の不一致、一覧取得後の内容の差し替え、撤回や期限切れがあれば、全体を `PermissionError` として個別の結果も返しません。

- `rolling` は各発行時点で未知だった実績による成績です。評価期間の両端を含めて1日でも期間同士が重なれば、未採点の日でも `hold_reason` は `overlapping_periods` となり、総合値はどちらも `None` です。`periods` で個別の結果を確認できます。
- `holdout` には、さらに選択した全期間をどの発行の訓練にも使っていない場合だけ同じ成績が入ります。例えば4日の実績を7日の発行で直近3日平均に使えば、7日の `candidate_reused_days` に4日が残り、`unused_for_training` は `False`、`holdout` は `None` です。基準も `baseline_reused_days` で確認できます。各手法の `training_observations` の日付で調べるため、欠測日の後着や訂正版、採点できなかった発行の訓練も含みます。選択外の発行や手法選び・調整への利用は判定できません。
- 各期間の `accuracy` と総合値には、予定・採点・未採点の日数と未採点理由別の日数が入ります。発行と同時の評価は `at_issue`、その後の評価で予測がなければ `forecast_unavailable` です。予測があれば実測0件も採点し、行なしは `no_observation`、推計・欠測・未取得・取得失敗は日次の状態で区別します。`training_provisional` と `actuals_provisional` は採点に使った訓練と実績の暫定状態を分けて示します。採点0日なら両方の状態、MAE と優劣を示す `comparison` は `None` です。
- `daily_scores` の同じ実測日に対する絶対誤差を分数で合計し、採点日数で割ります。[架空の試験](../analysis/tests/test_holdout.py)では、1日間の MAE が基準10・候補0、別の3日間が基準0・候補19/3です。各期間を同じ重みで平均すると候補が良く見えますが、4日間の MAE は基準5/2・候補19/4で基準の誤差が小さくなります。

発行と評価の版は各期間の `evaluation.key`、実績と実施記録の出典は `evaluation.review`、業務成果・処理費・時間・手直し回数は `evaluation.facts` で確認します。重複の有無を判断できないため、これらの業務記録は合算しません。上記の分析試験では架空の保存先を使います。実際の認可や保存先への接続、手法の自動採用は含みません。

## 施策前後の実績ファイルを比較する

[ファイルによる取込](file-metrics.md)では、期間が異なる原本ごとに別の出典 ID を使います。[ファイルからの評価](../analysis/strait_analysis/file_effects.py)では、同じ対象・同じ媒体の検索クリック数またはページ表示数を、発行時に決めた期間で比較できます。検索クリック数やページ表示数から実際の予約件数は分かりません。

1. `issue_file_plan` に施策前のファイル履歴と、今後比較する実績の `FileReport` を渡します。ファイルからの評価は単一の対象に限り、実施記録と照合した場合も別対象の入力を求めません。発行時点までに利用できる施策前の1版から、日別総計だけを取り出して予測します。提案版、入力、予測、実績の対象と期間を保存します。
2. 呼び出し元は毎回、読取と評価への利用を許可できる原本について `EvaluationPermission` を返します。[日別総計の予測と同じ読取](../analysis/strait_analysis/file_forecast.py)を使います。`coverage_id` はプロパティ、絞り込み、指標定義、集計単位、日付の区切りが等しいと確認した取得条件の識別子です。日付の区切りは UTC を使います。原本の情報だけで特定できない条件は呼び出し元で確認し、不明なら許可を渡しません。
3. `review_file_plan` は、実績履歴を読む前に施策前と実績の両方の現在の許可、保持期限、取得条件を照合します。ファイルでの採点は発行時刻を過ぎてから行います。同じ対象と期間でも別の計画で指定した異なる原本は使えません。再採点には同じ発行済みの計画を使い、実施記録の確認時点までに利用できる実績の1版だけを選び直します。`FileReview` の `training` と `actuals` で原本、版、取得日時、利用可能日時をたどれます。採用できる実績の版がないときは `actuals` が空です。
4. [架空の訂正例](../analysis/tests/test_file_effects.py)では、2日間のクリック数が20件と0件なら期間合計は20件です。訂正で2日目の行が消えたり、値が空欄になったりしたら、再採点は1日分、期間合計は保留です。明細や旧版で補いません。

同時刻に複数版が利用可能な場合、時刻だけでは古い採点を再現できません。`review_file_plan` と `review_recorded_file` では、保存済みの結果の `actuals.evidence` を `actual_evidence` に渡すと、原本と版が一致する実績を使えます。指定しなければその時点の最新版を採用します。どちらも発行時の予測は変えず、現在の利用許可を照合します。

ファイルの発行内容と評価結果はこの処理のメモリ内にあります。原本の照合が必要なため、ファイルの計画・評価や実施記録と照合した評価から取り出した日次系列は、上の日次履歴に保存できません。過去の結果を再表示したり、改善案に使ったりする場合も、呼び出し元で現在の許可を確認します。

## 同じ原稿に複数の施策を実施した場合

[手作業の実施記録](actions.md)とファイル評価を照合する場合は、`FileImplementation` に発行済みの計画と実施 ID、現在の閲覧許可で `read_work` の結果を受け取る関数と UTC の時計を渡します。提案の出典 ID と版は保存した原稿や報告の ID と版に対応させます。実施記録の根拠 ID は実施 ID に対応させます。再採点では同じ対応を使います。

[実施記録の照合](../analysis/strait_analysis/recorded_effects.py)には、同じ仕事の閲覧許可をその都度確認して `read_work` の結果を返す処理と、原本ごとの評価許可を確認する処理を渡します。実施 ID、対象の版、実施日時と受付日時を再照合してから、発行時の入力と予測を保って実績を採点します。例えば4日の実施を8日に記録した場合、7日時点では未記録なので採点できません。別の施策を同じ版に記録していても代用しません。

受付日時は記録の確定前に付く場合があります。照合に使う最初の読取が成功してから時計を読み、その時刻を `read_at` として保持します。受付後でも、この時刻より前にさかのぼって採点することはできません。再採点でも元の対応と読取時刻を使い、実施日時や受付日時が変わった記録は使いません。対応を失って読み直した場合は、新たに確認できた時刻から採点します。現在の許可に基づく確定済みの応答と、時刻の正しさは信頼する呼び出し元が保証します。

[架空の試験](../analysis/tests/test_recorded_effects.py)では、受付後に20件の実績を25件に訂正した例、別施策、遅い受付、仕事の閲覧やいずれかの原本の許可が失効した例を扱います。対象は UTC 日次のファイルです。訪問・受付の期間観測は[別の目標照合](outcomes.md)で扱い、ファイルのクリックや表示回数に置き換えません。

## 標準の日次系列から次の実験を考える

標準の日次系列の評価だけを、同じ仕事で使える根拠と組み合わせて[次の実験](next-study.md)の下書きにできます。ファイルの評価、保存済みの実施記録と照合したファイルの評価、そこから切り出した日次評価は対象外です。

## 利用範囲

[利用許諾](../SECURITY.md) を確認した呼び出し元が、毎回、同じ事業・目的・仕事・地域で評価や改善案に使える記録だけを渡します。顧客横断学習や外部 AI は使いません。比較対象は指標定義・単位・取得系・期間・確認時点を合わせた別の対象です。対象と同じ原本 ID の流用、範囲・提案版・確認時点の不一致は拒否します。

記録の真正性、確認時点で利用可能な実施記録の選択、件数の加算可否、比較対象の妥当性、費用・工数の集計条件は呼び出し元で確認します。認可と撤回の実接続、記録の永続化、Web・MCP・ワーカーへの接続、実際の業務での有効性は未検証です。
