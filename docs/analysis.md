# 日次の統計、分類、需要と予測

[Issue #10](https://github.com/susugadx/strait/issues/10) の計算部分を Python 3.12 の標準ライブラリで提供します。2026年5月の架空例を使い、観測をいつの版で集計したか、後日の実測で予測がどの程度外れたかを手元で再現できます。 [分析と評価の規則](data.md#分析と評価)

## 入力と根拠

[本人の検索・アクセス実績](file-metrics.md)の例では、読取の許可を確かめて選んだ1版の日別総計だけを使います。

- 呼び出し元は事業・目的・仕事・地域を決め、実行と結果の利用が許可された値を渡します。Python は渡された範囲と入力行を照合します。取得、認証、利用許諾、撤回、出典 ID や取得時刻の真正性の確認は呼び出し元の責務です。 [守る境界](../SECURITY.md)
- 時刻には UTC オフセットがゼロの日時を使います。地域の時計が巻き戻る時間帯でも同じ瞬間は同じ入力として扱えるよう、観測・分類・評価の時刻は固定 UTC にそろえます。
- 日次の系列は対象語・指標定義・単位・取得系で区別します。UTC の暦日と両端を含む観測期間、対象日の終了後に値が利用可能になった UTC 時刻、出典 ID と正の版番号を指定します。比較する対象語で取得系や指標定義が等価であることは、呼び出し元が確認します。
- `Snapshot` の `history` には対象系列の元の版履歴を渡します。結果の `observations` には採用した版だけが残ります。期間や時点を変えるときは、訂正前も含む元の履歴から作り直してください。時点だけの差し替えは拒否します。
- `Snapshot` は観測期間内で指定時刻までに利用可能だった値だけを採用します。同じ系列・日付は一つの原本とし、利用可能な最大の版を選びます。同じ版の完全な再送は一件として扱い、同じ版の内容違い、同日に別の原本が混じった入力は拒否します。単位違いや別事業・別目的・別仕事・別地域の行も拒否します。
- `measured` は実測を表し、値 `0` も含みます。実測には `finality` を必ず指定します。`provisional`（暫定）と `final`（確定）のどちらも分析でき、判定時点の出典版と確定状態が計算の入力に残ります。訂正や確定時は新しい版を使います。実測以外の `finality` は `None` にします。`estimated` は推計値、`missing` は欠測、`not_acquired` は未取得、`failed` は取得失敗です。観測のない日は欠測数に含めます。推計の行と、理由のある欠測・未取得・失敗の行はスナップショット上で確認できます。計算や採点には実測を使います。
- 分類は呼び出し元が同じ規則で作った特徴語の集合と、確定済みのラベルを入力します。ラベルと特徴にはそれぞれ出典版と利用可能時刻が必要です。対象語自身のラベルは除外し、参照例は同一仕事の各対象語につき一つの固定済みの例を渡します。判定時点で利用できた対象の特徴を `target`、実際に比較した例を `examples` に対象語順で返します。再検証時は現在の利用許可を確認し、この両方と結果の `as_of`、`minimum_similarity` を同じ手法に渡します。後日追加されたラベルや未取得の特徴語は判定時の入力に含めません。

## 計算と保留

| 入口 | 結果を出す条件と計算 | 条件が足りないとき |
| --- | --- | --- |
| `summarize` | 実測の件数、最小・最大、平均、中央値、母標準偏差。推計と欠測の件数も返す | 実測が0件なら数値の統計は保留 |
| `detect_anomaly` | 期間の最終日の実測と、直前から連続する実測日の平均を比較。欠測や推計の日より前は使わず、基準の日数を `baseline_days` に残す。平均からの差の二乗が母分散の9倍を超えると異常候補。表示の丸めは判定後に行う。母標準偏差がゼロなら平均からの変化を候補にする | 最終日か、先行する3日以上の連続した実測日が不足する場合は保留 |
| `classify` | 同じ時点までに特徴とラベルがそろった例から、Jaccard 係数が最大のラベルと根拠を返す。閾値の既定値は0.5 | 特徴なし、閾値未満、最上位のラベルが割れた場合は保留 |
| `compare_demand` | 加算できる検索回数 `search_volume` と自サイトの表示回数 `site_impressions` の件数 `count` に限定。同じ取得系、指標、単位、地域、観測期間、利用可能時点で両方の実測が揃うと、対象語の観測合計を比較語の観測合計で割る。自サイトの表示回数なら自サイト上の相対値 | 順位・率など対象外の指標、実測日の不足、比較語の合計ゼロは保留 |
| `estimate_search_traffic` | 指標が地域内の検索回数 `search_volume`、単位が `count` で、期間全体の実測が必要。過去の日平均検索回数が続く場合の、指定した将来日数 × 到達率 × クリック率からクリック数を試算する。利用可能時点の翌 UTC 日からの合計 | 欠測や自サイトの表示回数しかない場合は保留。明示した割合がゼロなら試算もゼロ |
| `forecast` と `evaluate` | 直近1日の実測値を使う基準と、直近3日の実測平均を使う予測を、固定した評価期間の同じ実測日で MAE（平均絶対誤差）により比較 | 発行日の前日までの連続3日分が発行時に揃わない、または評価開始が発行から24時間以上先なら予測を保留。採点時に実測が一部不足すれば未採点日数を返し、実測が0日なら MAE も保留 |

観測期間は発行日の前日までとし、評価期間は発行時刻以降で最初の UTC 午前0時から始めます。例えば5月1〜3日の実測が4日午前0時に揃い、その場で発行すれば4日から評価します。4日午前1時に揃って発行した場合は、すでに始まった4日を飛ばして5日から評価します。どちらも4日以降の実測や発行後の訂正を訓練には使いません。各手法は評価期間の全日に同じ値を使い、評価期間の値で更新しません。予測値は入力された数の比（`Fraction`）で保持し、採点前に丸めません。平均・中央値・母標準偏差、平均絶対誤差、需要比、クリック試算が浮動小数点の範囲を超えるか、ゼロに丸められるほど絶対値が小さな非ゼロの値になる場合は `ValueError` とします。将来日数が暦の上限を超える場合も受け付けません。後から利用できるようになった訓練期間の訂正は発行時の入力を変えません。採点時点を変えると実績の訂正版を使って再採点でき、発行時と採点時の両方の出典版が結果に残ります。発行する前に観測期間と評価期間を決め、評価の結果を見て調整した期間は次の評価に使わないでください。

## 検索語とページを選んでクリック率の変化を分ける

[検索実績の5列ファイル](search-performance.md)で、各組のクリック率（CTR）が上がっても、表示の多い組が入れ替わると選択計の率は下がることがあります。次の架空例を `analysis` で Python 3.12 から実行できます。

```python
from datetime import UTC, datetime
from strait_analysis import Period, Scope
from strait_analysis.file_metrics import FilePermission, FileReport
from strait_analysis.search_files import SearchFileAccess, parse_search_file
from strait_analysis.search_mix import compare_search_mix

def at(day):
    return datetime(2026, 5, day, tzinfo=UTC)

scope = Scope("架空事業", "自社集客", "架空教室", "JP")
report = FileReport(scope, "架空サイト", "search_console",
                    Period(at(1).date(), at(2).date()), "架空の原本")

def allowed(target, operation):
    # この架空例だけの模擬許可
    if target == report and operation in ("import", "read"):
        return SearchFileAccess(FilePermission(report, operation, at(4), at(5)), "架空条件")

text = """day,query,page,search_clicks,search_impressions
2026-05-01,甲,/a,90,900
2026-05-01,乙,/b,1,100
2026-05-02,甲,/a,11,100
2026-05-02,乙,/b,18,900
"""
file = parse_search_file(report, text, revision=1, acquired_at=at(3), available_at=at(3),
                         finality="final", now=at(4), allowed=allowed)
mix = compare_search_mix(
    report, [file], pairs=[("甲", "/a"), ("乙", "/b")],
    before=Period(at(1).date(), at(1).date()), after=Period(at(2).date(), at(2).date()),
    as_of=at(4), now=at(4), allowed=allowed,
)
print(mix.selected_before.ctr, mix.selected_after.ctr, mix.ctr_delta, mix.reversal)
print(mix.contribution)
for item in mix.items:
    print(item.comparison.series.term, item.comparison.ctr_delta, item.contribution)
```

甲は10%から11%、乙は1%から2%に上がります。選んだ2組ではクリック計を表示計で割ると9.1%から2.9%に下がります。サイト全体の総計や別の組は含みません。各組の前期率を固定して表示の構成比だけを後期に替えた場合の率は1.9%です。次の寄与はこの仮定に基づく内訳で、変化の原因は断定できません。

| 寄与（ポイント） | 甲 | 乙 | 選択計 |
| --- | ---: | ---: | ---: |
| 表示配分 `allocation`（後期と前期の表示構成比の差 × 前期率） | −8 | +0.8 | −7.2 |
| 組内 `within`（後期の表示構成比 × 組の率差） | +0.1 | +0.9 | +1 |

率と寄与は丸めず `Fraction` で返します。各寄与を合計すると選択計の率差 `ctr_delta`（この例では−6.2ポイント）に一致します。全組が上昇して選択計が低下したとき、またはその逆のときだけ `reversal` が真になります。

- 重複のない検索語とページの組を1組以上指定します。同じ対象・取得条件で現在の許可を確認し、原本全体から1版を選びます。再確認時は `evidence=mix.origin.evidence` で版を指定できます。各組の `comparison` に比較時点や日ごとの根拠が残ります。
- 利用可能な版がない場合は `None` です。版を指定して読めない場合はエラーになります。確認済みの空版でも `origin` は残り、消えた行は旧版やゼロで補いません。
- 欠測や未確定があれば該当する期間・指標の計を保留し、確認できた件数は残します。確定した0クリック・0表示の組を含む場合も、他の組に表示があり、全組の件数がそろえば選択計の率を出せます。表示0でクリックがある日はその期の率を保留します。どれかの組の期間率が求まらない場合、寄与と逆転の判定は `None` です。

## 架空データで比較する

リポジトリの `analysis` ディレクトリで Python 3.12 を使います。

```sh
python3.12 -B -m unittest discover -s tests -v
```

同じディレクトリを開いた Ubuntu などのシェルで、公開関数を直接実行できます。

```sh
python3.12 -B - <<'PY'
from datetime import date, datetime, timezone

from strait_analysis import (
    Evidence, Observation, Period, Scope, Series, Snapshot,
    estimate_search_traffic, evaluate, forecast, summarize,
)

scope = Scope("架空事業", "自社集客", "練習室調査", "JP")
series = Series("架空の練習室", "search_volume", "count", "架空の検索回数資料")
rows = tuple(
    Observation(
        scope, series, date(2026, 5, day),
        datetime(2026, 5, day + 1, tzinfo=timezone.utc),
        Evidence(f"架空日次-{day}", 1), "measured", value, "final",
    )
    for day, value in enumerate((10, 20, 30, 18, 22), 1)
)
train = Period(date(2026, 5, 1), date(2026, 5, 3))
test = Period(date(2026, 5, 4), date(2026, 5, 5))
history = Snapshot(scope, series, train, datetime(2026, 5, 4, tzinfo=timezone.utc), rows)
prediction = forecast(history, test)
actuals = Snapshot(scope, series, test, datetime(2026, 5, 6, tzinfo=timezone.utc), rows)
result = evaluate(prediction, actuals)
scenario = estimate_search_traffic(history, days=4, visibility_share=0.5, click_through_rate=0.2)

print("観測日数・観測平均", summarize(history).measured_count, summarize(history).mean)
print("検索クリック試算", scenario.expected_clicks)
for run, accuracy in ((prediction.baseline, result.baseline), (prediction.candidate, result.candidate)):
    print(run.method, "予測値", run.daily_value, "訓練日数", len(run.training_observations),
          "予測時間(ns)", run.elapsed_ns, "採点日数", accuracy.scored_days,
          "MAE", accuracy.mean_absolute_error, "採点時間(ns)", accuracy.elapsed_ns)
print("未採点日数", result.unscored_days)
PY
```

観測は3日で平均20件、4日分の検索クリック試算は8件です。基準は実測1日から30件／日を予測し、候補は実測3日から20件／日を予測します。採点はどちらも5月4日と5日の2日間で、MAE は基準10件、候補2件です。実測時間は `perf_counter_ns` による処理内の経過時間で、値は実行ごとに変わります。処理量の内訳は用いた実測日数と採点日数です。スナップショット作成、入出力、運用費は計測対象外です。

架空の数値は計算と境界を確かめる例です。実際の精度、分類ラベルの品質、異常の原因、季節性、掲載状況、クリック後の訪問・成約、事業効果は個別に検証が必要です。Web・MCP・ワーカーとの接続、予測や採点の永続化、実データでの負荷と費用の検証は残っています。 [受入条件](acceptance.md)
