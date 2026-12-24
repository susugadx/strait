# 次に試す施策の下書き

[Issue #20](https://github.com/susugadx/strait/issues/20) の [C08・C11](acceptance.md) に対応する、[日ごとの施策評価](effects.md)からの改善案です。本人が選んだ公開研究か同じ仕事の事例を1件使い、実施と観測の記録を見ながら次に確かめることを整理します。モデルや顧客横断学習を使わず、結果はメモリ内の下書きとして返します。

## 架空例

架空の体験教室で、受付案内を差し替えた2日間の受付は40件、目標は42件、同じ期間の比較対象は41件でした。受付案内に使った作業時間は基準の10分から12分に増えました。候補側の手直し回数は未記録です。前回の提案第2版、実施記録第3版、日別の観測版を下書きからたどれます。

本人は架空の公開研究第4版から「対象クラスを先に伝えた事例では条件の確認時間が短かった」という要点を選び、次は案内の冒頭に対象クラスを移す1項目を試します。受付件数を維持しつつ作業時間を減らせるかが仮説です。新しく指定する5月12〜13日に、同じ定義と取得方法で、現行手順と変更案の受付件数、処理費、時間、手直し回数を記録します。両方の季節性や並行施策を確認し、前回作業時間が増えた工程も調べます。

前回の実績と工数は `facts`、研究の記述は `finding`、試したい変更と仮説は `trial_change` と `hypothesis` に入ります。前回の結果が欠測、観測中、未実施、実施失敗の場合は `hold_reason` と既存の日次評価に基づく `next_checks` で区別します。受付の実測ゼロは値として扱い、暫定値が集計に含まれる場合は明示します。訂正で40件が45件になれば次の下書きは45件と訂正後の観測版を示し、前回の評価結果を上書きしません。

この例では日別の受付が20件ずつで、直近の実測値を使う基準手法の平均絶対誤差は10件、3日分の平均を使う候補手法は0件です。`facts.baseline_score` と `facts.candidate_score` には同じ実測日で採点した手法名と平均絶対誤差が入り、採点できない場合はどちらも `None` です。表示用の誤差は丸められることがあります。`candidate_forecast_worse` は丸める前に候補が基準を上回る誤差だったかを示し、`False` には同点も含みます。

期間合計が出る前にも予測を採点できます。`facts` の `outcome_provisional` は対象の合計、`reference_provisional` は比較対象の合計、`forecast_score_provisional` は予測の採点について、暫定実測を使えば `True`、確定実測だけなら `False`、結果がなければ `None` です。採点では実測済みの日と、発行時に基準・候補の計算に使った観測を調べます。`scored_days` は採点した日数で、未採点なら0です。`includes_provisional` はどれかの結果が暫定なら `True` になります。例えば2日間のうち初日の暫定実測だけで予測誤差が悪化した場合は、合計を保留し、1日分の暫定の採点に基づく再比較案を返します。

## 訂正前後を比較して一方を選ぶ

信頼する接続側が[日次履歴](effects.md#日次計画と訂正前の評価を開き直す)から候補版を用意し、[比較の入口](../analysis/strait_analysis/evaluation_comparison.py)の `list_evaluation_choices(issue, candidates, now=now, read=read)` に渡します。`issue` は評価版を含まない発行の `HistoryKey` です。候補はその事業・目的・仕事・地域・提案版・発行版を持つ一意な評価キーに限ります。空の候補列には空のタプルを返します。

返る順序は候補の指定順です。`key` で評価版、`as_of` で実績の確認時点、`execution_status` で実施状態、`status` で目標との照合結果や保留を確認できます。`goal` と `outcome` は目標と実績で、実測0件は `0`、合計できないときは `None` です。`outcome_provisional` と `forecast_score_provisional` は暫定実測の使用を結果ごとに示し、`scored_days` は採点した日数です。同じ確認時点にも複数の評価版を指定できます。候補集めは接続側が行い、比較する版は利用者が選びます。

一覧から選んだ2つの `EvaluationChoice` を `compare_evaluations(left, right, now=now, read=read)` に渡します。比較時に両方の評価と発行内容を現在の許可で正本から読み直し、同じ発行に属し、それぞれの内容が一覧取得時と一致することを確かめます。要約が同じでも出典版や費用が変わった場合、またはどちらかを再読できない場合は `PermissionError` になり、比較結果は返りません。選び直すときは一覧を再取得します。

従来どおり、2つの `HistoryKey` で比較する場合は現在の正本と許可を使います。一覧との照合が必要な操作では両方に一覧から取得した項目を渡してください。片側だけにキーを渡すと `PermissionError` になります。

次の表は上の教室の例で、確認時点が同じ2版を指定した結果です。左右の順は指定どおりです。

| 確認項目 | 左・初回 | 右・訂正 | 差（右 − 左） |
| --- | --- | --- | --- |
| 受付実績（目標42件） | 40件、未達 | 45件、達成 | +5件 |
| 比較対象 | 41件 | 41件 | 0件 |
| 基準手法の平均絶対誤差 | 10件 | 7.5件 | −2.5件 |
| 候補手法の平均絶対誤差 | 0件 | 2.5件 | +2.5件 |
| 候補の作業時間 | 12分 | 12分 | 0分 |
| 候補の手直し | 未記録 | 未記録 | 比較不能 |

各側の `key` が評価版、`review` が実施記録・日ごとの採用行・出典と判定、`facts` が実績・暫定状態・両手法の費用や精度を示します。欠測・未実施・失敗などで合計が出ない場合は実測ゼロと区別します。`outcome_change` は実績、`reference_change` は比較対象の変化です。`baseline_change` と `candidate_change` で手法ごとに処理費・時間・手直し回数と誤差の変化を確認します。値が片方でも不明な項目の差は `None` です。

日ごとの内訳は対象の `actual_changes` と比較対象の `reference_changes` で確認します。例えば5月5日と6日の実測が20件ずつから15件と25件になれば、合計は40件のままでも、5日の−5件と6日の+5件が日付順に並びます。採用行が異なる日だけを返し、件数が同じで出典版だけが変わった日も含みます。

各日の `day` と左右の採用行（`left`、`right`）から、出典版 `evidence`、利用可能になった時刻 `available_at`、状態 `state`、値 `value`、確定区分 `finality` をたどれます。行がない側は `None` です。比較対象の記録自体の有無は各側の `review.reference` で確認します。`measured_change` は両側が実測のときだけ右から左を引いた件数です。例えば左が未取得で右が実測0件なら、右の値は0、差は `None` です。左右は指定順で、どちらが先の評価か、なぜ出典版が変わったかは推定しません。

採点できない版があるときは `score_hold` が `unscored`、採点した日付が異なるときは `different_days` となり、誤差の差を保留します。`displayed_mae` は表示値の差で、0でも丸め前の誤差が等しいとは限りません。各版で候補が基準より悪化したかは `facts.candidate_forecast_worse` で確認します。訂正による判定の変化から、施策の因果関係は分かりません。

### 予測誤差を日別にたどる

`pair.error_days` は左右の少なくとも一方で採点した日を、変更のない日も含めて UTC の日付順に返します。各日の `day` と、`left`・`right` それぞれの `actual` から、実測値、出典版、利用可能時刻、暫定・確定を確認できます。発行時の予測値は `baseline_prediction` と `candidate_prediction`、日別の絶対誤差は `baseline_error` と `candidate_error` です。予測値と誤差は丸めずに分数（`Fraction`）で保持します。

各手法について、日別の絶対誤差は「実測値 − 発行時の予測値」の絶対値です。各版でその合計を採点日数で割ると平均絶対誤差（MAE）になります。上の例では発行時の予測が基準30件、候補20件です。

| 日付 | 実測（左 → 右） | 基準の絶対誤差（左 → 右） | 候補の絶対誤差（左 → 右） |
| --- | --- | --- | --- |
| 5月5日 | 20 → 20 | 10 → 10 | 0 → 0 |
| 5月6日 | 20 → 25 | 10 → 5 | 0 → 5 |

6日の訂正で、右の基準の MAE は (10 + 5) ÷ 2 = 7.5件、候補は (0 + 5) ÷ 2 = 2.5件になります。発行後の実績で予測を更新せず、比較対象の系列も採点には使いません。

例えば6日の実測0件が右で初めてそろえば、その日の左は `None`、右の絶対誤差は基準30件、候補20件です。この場合は採点日が違うため、両版の MAE の差は保留します。両方とも未採点の日は並びません。予測保留などで採点日がなければ空のタプルになります。未採点の理由は各側の `review.accuracy` と日次の採用行で確認します。発行と同時の評価では `review.accuracy` 自体が `None` です。

### 訂正で精度の判定が変わったかを調べる

`pair.accuracy_comparison` は、同じ発行の両版で採点日が一致したときに使えます。`score_hold` があるときは `None` です。各版の `mae_gap` は候補の MAE から基準の MAE を引いた値です。日ごとの絶対誤差の差（`error_gap`）を全採点日で平均し、分数のまま比較します。表示値が丸めで同じになる場合も、`candidate_error_order` で候補の誤差が小さい（`smaller`）、同点（`equal`）、大きい（`larger`）を区別できます。各版の `provisional` は発行時の入力と採点した実測に暫定値が含まれるかを示します。

例えば5日の実績が25件で、6日の実績を20件から30件に訂正した場合を試します。`analysis` ディレクトリで Python 3.12 を使い、[比較試験](../analysis/tests/test_evaluation_comparison.py)と同じ架空の保存先を読みます。

```python
import sys
sys.path.insert(0, "tests")
from strait_analysis.evaluation_comparison import compare_evaluations, list_evaluation_choices
from test_evaluation_comparison import THIRD, stored
from test_evaluation_history import FIRST, ISSUE, SECOND
from test_next_study import NOW, at, evaluation

archive = stored(evaluation((25, 20)), evaluation((25, 20), corrected=30))
archive.save(THIRD, evaluation(()))
missing, initial, corrected = list_evaluation_choices(
    ISSUE, (THIRD, FIRST, SECOND), now=NOW, read=archive.read,
)
assert (missing.outcome, initial.outcome, corrected.outcome) == (None, 45, 55)
# 担当者が初回と訂正版を選び、比較時点の許可で読み直す。
pair = compare_evaluations(initial, corrected, now=at(9), read=archive.read)
result = pair.accuracy_comparison
assert (result.left.mae_gap, result.right.mae_gap) == (-5, 5)
assert (result.left.candidate_error_order, result.right.candidate_error_order) == ("smaller", "larger")
assert result.decision_changed and result.mae_gap_change == 10
change, = result.changed_days
assert change.scores.day.isoformat() == "2026-05-06" and change.gap_change == 20
assert change.scores.right.actual.evidence.revision == 2
```

`decision_changed` は判定の変化、`mae_gap_change` は指定した右の版から左の版を引いた MAE 差の変化です。この例で6日を23件に訂正するだけなら、MAE 差は−5件から−2件になりますが、候補のほうが誤差は小さいままです。

`changed_days` は日別の誤差の差が動いた日だけを返します。`gap_change` はその日の右の差から左の差を引いた値で、`scores` から `error_days` と同じ日別の根拠をたどれます。別の日と相殺しても両日を残します。出典版だけが変わった日は `actual_changes` で確認します。ここで比べるのは予測精度だけです。手法の採用や再学習には進みません。

### 次の実験に使う版を選ぶ

次の実験に使う版を本人が選んだら、`draft_from_comparison(pair, chosen, knowledge, period, now=now, read=read, allowed=allowed)` に比較結果と左右どちらかのキーを渡します。選んだ評価と発行内容だけを再読し、比較時の入力と照合します。`allowed` は選択キー、評価の版、資料の版、確認時刻を受け取り、利用できる場合に限り、確認したキー・評価の許可・資料の許可の組を返します。正本の内容が同じでも別のキーで代用できません。下の `draft_next_study` と同じ両許可を確認し、選択キーと、その版に基づく下書きと根拠を返します。次の実験を実施するかは担当者が判断します。

### 最初の評価から次の実験へ進む

評価が1版だけでも、一覧から使いたい版を本人が選び、`draft_from_evaluation(issue, chosen, knowledge, period, now=now, read=read, allowed=allowed)` に発行キーと一覧が返した `EvaluationChoice` を渡せます。接続側は一覧の要点を表示し、選択に対応する項目を手元に保持します。選択を取り消したら下書きの操作を中止します。

選択時の現在の読取許可で選んだ評価と発行内容の正本を取り直し、一覧取得時の内容と照合します。合計が同じでも出典版・費用・日次観測が変わったら `PermissionError` になり、下書きは返りません。再開するには一覧を読み直し、版を選び直します。一覧取得時の比較値は接続側で保持する内容照合用です。改変の有無を照合するために使い、権限や本人性の判断は接続側が行います。

比較から選ぶ場合と同じ `allowed` で改善用途の両許可を確認します。未選択、別仕事・別発行の選択、指定された版の取り違え、撤回や期限切れでも `PermissionError` になります。従来どおり `HistoryKey` 単独を渡す呼び出しでは、現在の正本と許可で下書きにします。一覧取得時との照合が必要な操作には、一覧から得た `EvaluationChoice` を使ってください。

架空の体験教室で初回の評価を確認し、根拠に使う資料を選んだ場合の例です。接続側は評価と資料の正確な版の許可を確認し、評価の許可に正本の入力を含めます。以下の保存先と許可は試験用です。

```python
import sys
sys.path.insert(0, "tests")
from strait_analysis.evaluation_comparison import draft_from_evaluation, list_evaluation_choices
from strait_analysis.evaluation_history import read_evaluation
from test_evaluation_history import Archive, FIRST, ISSUE
from test_next_study import KNOWLEDGE, NEXT_PERIOD, NOW, at, evaluation, permit

initial = evaluation()
archive = Archive(initial.plan)
archive.save(FIRST, initial)
choice, = list_evaluation_choices(ISSUE, (FIRST,), now=NOW, read=archive.read)
assert choice.outcome == 40


def allowed(key, evaluation_version, knowledge_version, now):
    if key == FIRST and knowledge_version == KNOWLEDGE.version:
        original = read_evaluation(key, now=now, read=archive.read)
        return key, *permit(evaluation_version, knowledge_version, now, original=original)
    return None


# 本人が評価と根拠を選んだ時点で、発行キーと一覧が返した項目を使う。
selected = draft_from_evaluation(
    ISSUE, choice, KNOWLEDGE, NEXT_PERIOD, now=at(9), read=archive.read, allowed=allowed,
)
assert selected.key == FIRST and selected.draft.facts.outcome == 40
assert selected.draft.trial_change == KNOWLEDGE.trial_change
assert (selected.basis.goal_difference, selected.basis.reference_difference) == (-2, -1)
assert selected.basis.forecast_accuracy.mae_gap == -10
assert selected.basis.reworks_difference is None
```

### 選んだ版の判断をたどる

一覧と比較のどちらの入口でも、`SelectedStudy.basis` に選択した1版の根拠が入ります。差の向きは次のとおりです。

| 項目 | 差の取り方 | 上の体験教室の例 |
| --- | --- | --- |
| `goal_difference` | 選択版の期間合計 − 発行時の目標 | 40 − 42 = −2件 |
| `reference_difference` | 選択版の期間合計 − 同期間の比較対象の合計 | 40 − 41 = −1件 |
| `forecast_accuracy.mae_gap` | 候補手法の MAE − 基準手法の MAE | 0 − 10 = −10件 |
| `processing_yen_difference`、`minutes_difference`、`reworks_difference` | 候補手法 − 基準手法 | −30円、+2分、手直しは未計測 |

未計測や比較に必要な値がそろわない差は `None`、計測値が等しい差は0です。合計、基準・候補の記録値、暫定かどうか、保留理由は `draft.facts` と `draft.hold_reason` から確認できます。期間合計と同期間の比較対象との差を読むときは、季節性や並行施策なども確認します。

`daily_scores` は選択版の採点に使った日だけを日付順に返します。各 `DailyScore.actual` で観測日、実績値、出典版、暫定かどうかを確かめ、発行時の予測と両手法の絶対誤差までたどれます。訂正した版では、その版が採用した観測値と出典版を使います。日別の誤差の差を平均した `mae_gap` と `candidate_error_order` は丸め前の値に基づき、`forecast_accuracy.provisional` は採点した実測または採点に用いた発行時の入力に暫定値が含まれることを示します。

採点日がなければ `forecast_accuracy` は `None`、`daily_scores` は空です。期間合計が欠測で保留のときや、比較時に両側の採点日が違うときも、選んだ版で採点済みの日があれば、その日だけで求めた精度を確認できます。比較のもう一方の版や版同士の差は、比較結果から確認してください。

## 接続側で確認する条件

- [分析の入口](../analysis/strait_analysis/next_study.py)の `draft_next_study` に、仕事の `Scope`、標準の日次系列から得た `Review`、本人が選んだ `SelectedKnowledge`、新しい UTC の日別期間、現在時刻を渡します。期間は今日と前回評価期間の両方より後に始めます。最終日の翌日が評価の締切になるため、9999年12月31日を最終日には指定できません。接続側が、評価の生成元、各版の内容、手動選択、要点と資料との対応を確認します。
- 許可の照会には評価の提案版・実施記録版・発行時と評価時の観測版、選んだ根拠の版と利用可能時点を渡します。いずれも同じ事業・目的・仕事・地域に限ります。接続側は現在利用できる正確な版を確認し、評価と根拠の両方についてその時点の改善用途 `next_study` の許可を一度の照会で返します。読取だけの許可や資料が公開されていることから改善用途の許可を推定しません。
- 評価の許可を返す接続側は、照会された版に対応する正本を独立に読み、`EvaluationInputs.from_review` で取り出した発行条件・発行済み予測・実施記録・採用した日次観測を `StudyPermission.evaluation_inputs` に入れます。下書きの依頼者から渡された評価をそのまま返すと、正本との照合になりません。照会の引数と下書きにはこの正本を含めません。
- 同じ入力で作り直すときも照会を実行します。撤回、失効、根拠や判定の未確認、古い版や別の仕事の混入があれば、数値や本文を含まない `PermissionError` を返します。版と許可の正本、信頼できる UTC の時計、各許可を確認する時点の一貫性は接続側の責務です。
- 評価の正本がない場合や、提案・発行時の履歴・期間・目標・比較対象・実施記録・評価時の観測や比較値が一致しない場合も拒否します。例えば、同じ提案版で目標だけを42件から40件に差し替え、達成と採点し直しても、元の許可は使えません。許可の確認後、同じ発行済みの計画と日次スナップショットから既存の評価処理で整合を確認します。基準と候補の発行時の手法・訓練観測・予測値や予測を保留した理由も照合します。予測・採点の計測所要時間の揺れを除いて評価が一致した場合に限り、渡された評価を下書きに使います。ファイルの評価と保存済みの実施記録との照合は、それぞれの原本や実施との結び付きを保持できる入口が必要です。現時点では `FileReview` や `RecordedReview`、それらから切り出した `Review` は対象外です。
- 仕事に合わせた比較対象の選定、実験を実施するかの判断、施策の因果関係の確認は担当者が行います。ここで確認できるのは架空入力に対する下書きと許可照合です。Web・MCP からの読取、許可の保存と撤回、実験の実施、外部接続は未確認です。

## 検査

`analysis` ディレクトリで Python 3.12 の標準ライブラリだけを使います。[架空の試験](../analysis/tests/test_next_study.py)で、同一仕事と別仕事、欠測とゼロ、訂正と許可の再照合、両方の許可の撤回を確認できます。[比較の試験](../analysis/tests/test_evaluation_comparison.py)では同時刻の3版の選択、別の発行や重複の拒否、読取中と選択後の許可失効、発行内容の不一致を確認します。初回評価の選択では選んだ版だけで下書きができること、同じ表示のまま根拠・費用・発行時の入力や比較対象の実測が差し替わると拒否されること、読取や改善用途の許可の撤回後には下書きが返らないことを確認します。一覧から2版を比較する試験では、両側の再照会、片側だけの出典版・費用の差替え、キーとの混在の拒否を確認します。比較結果では合計が同じ日の内訳、出典版だけの変更、実測0件と未取得、左右の入れ替え、比較不能な項目を照合します。

```sh
python3.12 -B -m unittest discover -s tests -p test_next_study.py -v
python3.12 -B -m unittest discover -s tests -p test_evaluation_comparison.py -v
```
