# 実施した施策の期間目標と実績を照合する

[自社集客・顧客運用の架空例](folio.md)で、実施した原稿・報告の版について、期間全体の訪問件数または受付件数が目標に届いたかを確認できます。[施策の履歴](actions.md)と[観測の訂正履歴](outcomes.md)を使う Python 3.12 の計算です。観測前の計画を呼び出し元で保管し、再開時に同じ目標で判定し直せます。

## 照合の手順

1. 施策を実施済みと記録したら、事業・目的・仕事、実施した原稿または報告の ID と版、実施 ID と新しい観測 ID を `TargetKey` として管理します。指標、期間、目標件数を加えた `Target` と、[現在の許可](../SECURITY.md)で取得した `read_work` の成功応答の `result` を `issue_target` に渡し、返ったバイト列をそのまま保管します。実施日時より前に始まる期間や、同じ観測 ID の登録が既にある場合は拒否します。未取得・取得失敗・欠測・暫定も登録済みです。別の観測 ID の登録は妨げになりません。
2. 観測の登録と訂正には計画と同じ観測 ID、実施 ID、指標、期間を使います。比較するたびに HTTP または専用 MCP から同じ仕事を読み直します。`restore_target` に保存したバイト列、呼び出し元が独立に管理する `TargetKey`、現在の許可で得た `result` を渡します。復元した計画とその同じ応答を使い、訂正後も目標は変更しません。利用許諾や取得元の確認は呼び出し元が行い、失効や読取失敗の際は以前の応答を再利用しません。
3. `compare(target, work)` は指定した観測 ID の最新の版を使います。`compare(target, work, revision=2)` は観測版2を照合します。原稿・報告版は `target.revision`、判定に使った観測版は戻り値の `revision` です。前後の判定と出典をまとめて確認するには `compare_history(target, work)` に一つの `result` を渡します。過去版の指定であっても閲覧可否は読む時点の許可で決まります。

### 保管と再開の境界

計画は版付き JSON の内部形式です。仕事の応答や判定は含みません。再整形、重複キー、未知の版や不正な値、選択した対象や現在の履歴との不一致は `ValueError` になります。期待する対象を保存物や再開時の応答から逆算すると、別の計画への取り違えを検出できません。

信頼する呼び出し元が観測 ID の採番と計画の唯一性を管理し、未登録の確認から正本の確定まで初回登録と競合しないよう排他し、計画を原子的に保存します。正本の真正性と発行時点の保証も呼び出し元の責任です。形式検査だけでは正しい形式の別の目標への書き換えや古い応答の再利用は検出できません。比較関数に直接渡した `Target` も事前発行の証明にはなりません。この計算は DB への計画の保存や追加の権限付与を行いません。

次の例は架空の顧客報告の初版を使います。ID は実際の架空例の仕事、実施済みの報告、登録予定の観測に合わせてください。

```python
from dataclasses import asdict
from strait_analysis.outcome_review import Target, TargetKey, compare_history, issue_target, restore_target

selection = TargetKey(
    business_id="00000000-0000-4000-8000-000000000001",
    purpose="client_operations",
    work_id="00000000-0000-4000-8000-000000000002",
    artifact_id="00000000-0000-4000-8000-000000000003",
    revision=1,
    implementation_id="00000000-0000-4000-8000-000000000004",
    outcome_id="00000000-0000-4000-8000-000000000005",
)
plan = Target(
    **asdict(selection),
    metric="receptions",
    start_at="2025-02-02T00:00:00+09:00",
    end_at="2025-02-09T00:00:00+09:00",
    time_zone="+09:00",
    goal=1,
)

# before は初回登録前の読取結果。saved を正本として保管する。
saved = issue_target(plan, before)

# 再開時は正本、別に管理した対象、読み直した result を使う。
target = restore_target(saved, selection, work)
history = compare_history(target, work)
for entry in history.revisions:
    review = entry.review
    print(review.revision, entry.previous_status, review.status, entry.observation_status,
          review.value, review.finality, review.source_id, review.source_revision,
          review.measurement_run_id, review.observed_at)
latest = history.latest
```

## 判定の読み方

目標は0以上の整数で、指標は `visits` または `receptions` です。例の目標は受付1件以上です。原稿や報告が改訂されても、実施した版と計画を照合します。

| 観測版 | 記録された状態 | 直前の判定 | 現在の判定 `status` | `value` | `finality` |
| --- | --- | --- | --- | --- | --- |
| 未入力 | 実施だけを記録 | — | `waiting` | `None` | `None` |
| 1 | 未取得 | `waiting` | `missing` | `None` | `None` |
| 2 | 取得失敗 | `missing` | `missing` | `None` | `None` |
| 3 | 欠測 | `missing` | `missing` | `None` | `None` |
| 4 | 暫定0件 | `missing` | `below_goal` | 0 | `provisional` |
| 5 | 確定2件 | `below_goal` | `achieved` | 2 | `final` |
| 6 | 確定0件に訂正 | `achieved` | `below_goal` | 0 | `final` |

`history.revisions` は同じ観測 ID の版をサーバーの受付順で並べたタプルです。`observed_at` は各版の申告を記録した日時で、並べ替えには使いません。各要素の `review` には、単版の判定と同じ `target`、`revision`、値、確定状態、`source_id`、`source_revision`、`measurement_run_id`、`observed_at` が残ります。`previous_status` は直前の版の目標判定で、初回は `waiting` です。`history.latest` は最後の版の判定です。未入力なら `latest.status` は `waiting`、観測版と出典は `None`、履歴は空です。

未取得・取得失敗・欠測はどれも判定が `missing` で、各要素の `observation_status` では `not_collected`、`failed`、`missing` と区別します。件数は `None` のままです。同じ期間・指標でも、別の観測 ID や別の実施版の値は集計対象外です。同じ観測 ID が別の実施済みの版に付け替わっている場合は、照合の不一致として扱います。

[期間](api.md#期間根拠取得状態)は開始を含み終了を含みません。両端の瞬間と固定時差を照合します。観測の登録で使える日付と時刻の区切り（`T`、`t`、半角空白）、小数秒の末尾のゼロ、UTC の `Z`、`z`、`+00:00` の表記差は同一と扱います。仕事、原稿・報告版、実施、指標、期間の不一致、対象の観測版の欠番・重複・順序違い、指定版の不在は `ValueError` です。`compare_history` は全版を検査できたときに履歴を返します。読取が拒否されるか、対象の照合に失敗したときは以前の履歴を表示から外してください。

[日次分析](analysis.md)への分解、予測、処理費の比較、施策の成否や因果の推定は行いません。[受入条件 C08・C11](acceptance.md)のうち、事前の目標と後日の実績の照合を扱います。

## 指定した観測版と最新版を比べる

`compare_revisions(target, work, revision=5)` は、一度の許可済みの読取結果から観測版5と最新版を選びます。別の読取時点の応答や保存しておいた過去の判定は使いません。`selected` と `latest` にはそれぞれの `HistoryEntry` があり、判定、観測状態、出典の ID と版、観測日時を確認できます。

上の例で版5を選ぶと、両版の目標との差（実測−目標）は `selected_goal_difference` が1件、`latest_goal_difference` が−1件です。`value_difference` は最新版の確定実測から指定版の確定実測を引いた値で、この例では−2件です。暫定、未取得、取得失敗、欠測の版では目標との差は `None` です。両版の確定実測がそろう場合だけ件数差を出すので、確定0件と未取得を区別できます。

同じ件数のまま出典が更新された場合、別の観測版として両方の出典を返します。双方が確定なら件数差は0です。最新版そのものを選んだ場合は `same_revision` が `True` となり、件数差は `None` です。件数差は同じ期間の観測の訂正による差で、施策の効果や因果を示す指標には使いません。

観測がまだ空なら履歴の `latest.status` を見て登録待ちを示します。観測版がある仕事で利用者の指定版が未登録なら、選び直せるようにします。指定版が存在しない場合、`compare_revisions` は `ValueError` を返します。

```python
from strait_analysis.outcome_review import compare_history, compare_revisions

history = compare_history(target, work)  # 読取に成功した result
selected_revision = 5  # 利用者が指定した観測版
if history.latest.status == "waiting":
    print("観測の登録待ち")
elif selected_revision > len(history.revisions):
    print("指定された観測版は未登録")
else:
    pair = compare_revisions(target, work, revision=selected_revision)
    print(pair.selected.review.status, pair.latest.review.status, pair.value_difference)
```

## 訪問と受付の目標を一緒に照合する

自社集客・顧客運用とも、同じ実施版の訪問目標と受付目標を `compare_saved_targets` で照合できます。観測前に指標ごとに `issue_target` で発行し、各計画の正本と、その計画とは別に管理する `TargetKey` を使います。訪問と受付はそれぞれ別の観測 ID を使います。

再開時に HTTP または専用 MCP で同じ仕事を一度だけ読み直し、その成功応答の `result` を渡します。両計画で事業・目的・仕事、原稿や報告の版、実施 ID、期間の両端と固定時差が一致している必要があります。両方の計画と観測履歴を検査してから結果を返すため、片側だけの不一致も `ValueError` になります。読取の拒否や照合の失敗時は両方の表示を外してください。

戻り値の `visits` と `receptions` は、それぞれ最新の判定、過去の観測版、出典を持つ `ReviewHistory` です。たとえば訪問を暫定3件と記録し、受付をまだ記録していない場合は、訪問の `provisional` と受付の `waiting` を同じ結果で確認できます。受付で確定0件を記録した後は、受付の目標とその確定値を比較できます。件数は指標ごとの目標に照らして読みます。

```python
from dataclasses import replace
from strait_analysis.outcome_review import compare_saved_targets, issue_target

# 上の受付の計画と、別の観測 ID を持つ訪問の計画を観測前に保管する。
visit_id = "00000000-0000-4000-8000-000000000006"
visit_selection = replace(selection, outcome_id=visit_id)
visit_plan = replace(plan, outcome_id=visit_id, metric="visits", goal=3)
saved_visits = issue_target(visit_plan, before)
saved_receptions = saved

# work は再開時の1回の読取に成功した result。
reviews = compare_saved_targets(
    work,
    saved_visits=saved_visits, expected_visits=visit_selection,
    saved_receptions=saved_receptions, expected_receptions=selection,
)
for history in (reviews.visits, reviews.receptions):
    latest = history.latest
    print(latest.target.metric, latest.target.goal, latest.status, latest.value, latest.finality)
```

### 訪問と受付で別の観測版を指定する

`compare_saved_target_revisions` に同じ1回の `read_work` の成功応答、両計画の正本と独立したキー、各指標で利用者が選んだ観測版を渡します。たとえば、架空の報告で訪問は観測版2の確定4件から版3の確定5件に訂正され、受付は観測版5の確定2件から版6の確定0件に訂正されたとします。訪問の目標3件に対する差は1件から2件に、受付の目標1件に対する差は1件から−1件に変わります。

```python
from strait_analysis.outcome_review import compare_saved_target_revisions

corrections = compare_saved_target_revisions(
    work,
    saved_visits=saved_visits, expected_visits=visit_selection,
    saved_receptions=saved_receptions, expected_receptions=selection,
    visits_revision=2, receptions_revision=5,
)
for comparison in (corrections.visits, corrections.receptions):
    for entry, difference in (
        (comparison.selected, comparison.selected_goal_difference),
        (comparison.latest, comparison.latest_goal_difference),
    ):
        review = entry.review
        print(review.target.metric, review.revision, entry.observation_status,
              review.value, review.finality, difference, review.source_id, review.source_revision,
              review.observed_at)
    print(comparison.value_difference, comparison.same_revision)
```

両側とも単一指標の比較と同じ規則を使い、指定版と最新版の根拠を返します。未取得や暫定を選んだ場合も観測状態と出典をたどれます。その版の目標との差と、版間の件数差は `None` です。同じ版を選ぶと、その指標の `same_revision` が `True` になり、版間の件数差は `None` です。もう一方の指標は指定どおり比較されます。片方でも指定版が存在しない場合は `ValueError` になります。仕事が違うときや閲覧を取り消されたときも、以前の応答で比較せず、両方の表示を外してください。

## 単体試験

リポジトリの `analysis` で実行します。[架空の入力による試験](../analysis/tests/test_outcome_review.py)では、両業務の判定と訂正後の再照合を確認します。DB への観測の保存、実際の読取と撤回は下記で確認します。

```sh
python3.12 -B -m unittest discover -s tests -v
```

## HTTP と専用 MCP で版を照合する

[結果の記録と同じ隔離環境](outcomes.md#試験)で、リポジトリのルートから[照合試験](../tests/local/outcome_review.py)を実行します。

```sh
python3 -B tests/local/outcome_review.py server/target/debug
```

架空の両業務で原稿や報告の初版を実施し、訪問と受付の目標を固定します。片側の観測に未取得・取得失敗・欠測・暫定0件・確定2件と、確定0件への訂正を記録します。別の観測と改訂版での別の実施を挟み、HTTP を再起動します。HTTP と専用 MCP それぞれの一つの応答から、確定0件に訂正した側と待機中の側を照合します。もう一方の観測も暫定3件から確定4件、確定5件と訂正します。各入口から1回ずつ読み、指標ごとに異なる指定版を選んで、最新版への件数差、各版と目標との差、各版の出典を同時に確かめます。未取得・暫定、確定0件、同じ版の指定を区別し、片方の版が未登録の場合、別の仕事の読取や閲覧撤回の場合は両方の比較を拒否します。計画の取り違えも検査します。試験用の呼び出し元がバイト列をメモリに保持し、永続化や同時登録の排他は検査しません。
