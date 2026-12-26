# AI の回答を同じ条件で比べる

通常の AI を基準、Strait のランタイムを使う場合を候補に見立て、同じ課題への回答を `strait_analysis.paired.compare` で照合できます。架空の顧客運用例で、計測イベントの減少、受付実績の変化、資料の欠測や訂正を区別します。Python 3.12 の標準ライブラリだけで実行でき、呼び出し元が渡した記録をメモリ上で評価します。 [品質評価の試験設計](research/ai-runtime.md#架空データで再現する手順)

## 回答前に固定するもの

- `Conditions` に匿名の課題版、権限範囲の照合記録の版、回答に提示する資料版と道具版、実際に使うモデル識別子と版を含む設定、利用上限を指定します。出典は `Evidence` の ID と版番号の組です。資料と道具は提示順も照合し、同じ資料の訂正前後は別の版として指定できます。モデル設定は名前と値を明示し、設定項目の順序は任意です。
- `permissions` は参照可能な資料の範囲と実行できる操作を照合した匿名の記録を指します。範囲が変わった場合は記録の版を変えます。実行の条件を課題の条件と照合するので、両者とも同じ別の権限に変わった場合も保留します。認証情報や利用者の識別情報は入れません。この参照は認可に使えません。記録側は各実行時に有効な許可を確認します。
- `Case` の採点キーは回答前に用意し、回答する側には伏せます。判定、固定した項目 ID ごとの整数値または保留、必須の根拠版、保留理由、次に確認する事実の ID を指定します。現行と旧版は別の項目 ID を使います。値の `None` は明示した保留です。項目の省略と実測値の `0` は区別されます。キーには対象資料内の根拠版を指定します。[夜間の予約の内訳](search-quality.md)のように、資料を読めても設問の答えが分からない場合があります。根拠版を空にできるのは、保留理由を明記し、数値を一つも断定しない採点キーです。
- `Run` は、各実行で使った条件と構造化した回答を保持します。回答が得られなければ `answer=None` を指定します。判定者が確認した重大な因果・損失の誤断定などは `major_errors` に分類を記録します。空集合は判定済みの0件、`None` は未確認です。
- `Usage` の実行時間と入出力トークン数には再試行分も含めます。再試行件数・再試行に要した時間と、回答後に人が手直しした件数・時間は別々に記録します。時間はミリ秒で指定し、未計測は `None`、実測ゼロは `0` とします。上限は全試行の合計に適用され、観測した値の超過が判明した組は保留します。例えば再試行だけで51ミリ秒かかった場合は、総時間が不明でも50ミリ秒の上限を超えています。再試行の時間が正なら、実行は少なくとも2回です。超過を確認できず採点した組も、未計測の消費量や上限の遵守を確定した扱いにはしません。

## 架空の回答で試す

リポジトリの `analysis` から `python3.12 -B` を実行し、以下を入力します。架空の提出答案は計測差を保留し、実受付の差は0件と回答します。候補は受付の根拠だけを未登録の版で回答した設定です。

```python
from dataclasses import replace

from strait_analysis import Evidence
from strait_analysis.paired import Case, Conditions, Judgment, Limits, Run, Usage, compare

old = Evidence("架空の計測", 1)
current = Evidence("架空の計測", 2)
intake = Evidence("架空の受付", 1)
conditions = Conditions(
    task=Evidence("計測停止時の確認", 1),
    permissions=Evidence("架空の資料閲覧と集計", 1),
    materials=(old, current, intake),
    tools=(Evidence("資料読取", 1),),
    model="fictional-model-1",
    model_settings=(("reasoning", "high"), ("speed", "standard")),
    limits=Limits(attempts=2, input_tokens=2000, output_tokens=1000, elapsed_ms=8000),
)
key = Judgment(
    decision="計測欠測",
    facts=(("現行計測差", None), ("旧版計測差", -8), ("実受付差", 0)),
    evidence=(old, current, intake),
    hold_reason="現行の計測停止",
    next_checks=frozenset({"計測停止時刻"}),
)
baseline = Run(conditions, key, Usage(elapsed_ms=2100, edit_count=0), frozenset())
unknown_intake = Evidence(intake.source_id, 2)
candidate = Run(
    conditions,
    replace(key, evidence=(old, current, unknown_intake)),
    Usage(elapsed_ms=2400, retries=1, retry_elapsed_ms=600),
)
pair, = compare((Case(conditions, key),), (baseline,), (candidate,))
assert pair.baseline_checks.missing_evidence == ()
assert pair.candidate_checks.missing_evidence == (intake,)
assert pair.candidate_checks.unknown_evidence == (unknown_intake,)
assert pair.candidate_checks.fact_mismatches == ()
assert pair.baseline.usage.edit_count == 0 and pair.candidate.usage.edit_count is None
```

結果は課題順です。条件違い、実行記録や回答の欠落、確認できた上限超過では両側の採点を保留し、理由を該当側の `*_blockers` に返します。課題や同じ側の実行記録が重複する場合、課題版が未登録の場合、キーが対象外の根拠版を指定した場合は入力エラーです。照合できた組では、判定、個々の値、根拠の欠落と未知版、保留理由、次の確認を個別に評価します。判断と根拠の意味上の対応や重大性は、人が匿名の回答と元資料を見て確認します。

## 共通の課題で集計する

`summarize_comparison` に `compare` と同じ入力を渡すと、全課題の照合結果 `pairs` と、組として採点できなかった課題版 `blocked_tasks` が残ります。`totals` は採点できた組の品質と使用量を集計し、該当する組がなければ空になります。

`observed_totals` は、固定条件と一致する実行記録が両側にある組の実績です。未回答や観測値の上限超過があった組も含めます。条件違いや片側の記録の欠落は集計対象から外れ、理由は `pairs` に残ります。`answers` の合計は上限を超えて得られた回答も含む件数です。その `tasks` に並ぶ課題版の数が両側共通の分母です。両側に条件を満たす記録がそろった組がなければ `observed_totals` は空になります。

どちらの集計も、各指標の `tasks` に両側で値がそろった課題版を並べ、その組だけで合計します。値がそろった組が一つもない指標の合計は両側とも `None` です。総実行時間 `elapsed_ms` には再試行が含まれます。`retry_elapsed_ms` はその内訳として別に参照できます。

例えば上限8000ミリ秒の架空の2問で、Aは基準1000ミリ秒、候補500ミリ秒で両方が回答し、Bは基準が2000ミリ秒で回答、候補は7000ミリ秒を費やして未回答だったとします。採点集計の時間はAの1000対500ミリ秒です。実績集計の回答数は基準2/2問と候補1/2問、時間はA・Bを合わせて3000対7500ミリ秒です。結果を掲載するときは各指標の対象数と全課題数を併記します。

`fact_mismatches` は不一致の項目数、`missing_evidence` と `unknown_evidence` はそれぞれ不足・未登録の根拠版の数を課題ごとに数えて合計します。`tasks_with_major_errors` は両側の重大性判定がそろった範囲で、重大な誤りがあった課題数を示します。同じ回答に複数の分類が付いても1問です。

## 比較から外れた課題も含めて重大な誤りを確認する

`summarize_comparison` の `baseline_review` と `candidate_review` は、予定した全課題を片側ずつ確認するための一覧です。条件違いや上限超過の回答も含め、各課題版は各側で次のどれか一つに入ります。各欄には課題版が予定順に並び、理由や分類の詳細は `pairs` で追えます。

| 欄 | 対象 |
| --- | --- |
| `with_errors` | 人が重大な誤りを一つ以上記録した回答 |
| `without_errors` | 人が判定し、重大な誤りがなかった回答 |
| `unreviewed_answers` | 回答あり、重大性は未判定 |
| `missing_answers` | 実行記録あり、回答なし |
| `missing_runs` | 実行記録なし。未実行か記録漏れかは不明 |

全予定数は `len(result.pairs)`、各側の判定済み件数は `reviewed_count`、そのうち重大な誤りがある課題数は `major_error_count` です。判定済みがなければ重大な誤りの件数は `None` です。自動照合の一致・不一致から重大性を推定しません。

先ほどの例で、候補だけに人が重大な誤りを記録し、基準の実行記録が届かなかった場合を確認します。

```python
from strait_analysis.paired import summarize_comparison

reviewed = replace(candidate, major_errors=frozenset({"未登録の根拠版を断定"}))
result = summarize_comparison((Case(conditions, key),), (), (reviewed,))
assert result.totals == ()
assert result.baseline_review.missing_runs == (conditions.task,)
assert result.baseline_review.major_error_count is None
assert result.candidate_review.with_errors == (conditions.task,)
assert result.candidate_review.major_error_count == 1
```

ここでの全試行は、予定した課題版ごとに基準と候補の各1枠です。同じ側の同一課題版に複数の実行記録を渡すと拒否します。再試行や手直しは `Usage` の内訳に含め、別の回答として加算しません。記録外の試行や途中の回答、手直し前後の原文・資料との内容照合は対象外です。両側で判定できた課題が異なり得るため、この一覧から勝敗や採用条件は決めません。

ユニットテストは条件変更、欠落、重複、資料にない根拠版、保留とゼロ、観測値の上限超過を架空データで照合します。実行ログの真正性や、回答前に条件とキーが固定されたことの検証は記録側の責務です。製品ランタイムと通常 AI の実応答、実消費、手直し工数、事業上の効果は個別の評価で確認します。 [Python の検査手順](setup.md#検査する)・[初版の受入条件](acceptance.md#横断試験)
