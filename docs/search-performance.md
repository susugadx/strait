# 検索語とページの日次実績

[分析 Issue #10](https://github.com/susugadx/strait/issues/10) と [自社集客 Issue #15](https://github.com/susugadx/strait/issues/15) の検索実績を、取得範囲と出典版付きで確認する Python の部品です。検索語とページの組ごとに、実測のクリック数と表示回数を確認できます。 [初版の範囲と受入条件](scope.md)

## 入力と結果

- 呼び出し元が現在の許可を確かめた事業・目的・仕事・地域の観測を渡します。両指標に同じ `Scope`、検索語、ページ識別子 `page`、取得元 `source`、日次の観測期間 `period`、判定時刻 `as_of` を指定します。`coverage_id` は取得時の絞り込み条件を識別します。異なる条件を同じ識別子にまとめず、条件を原本から確かめられる識別子を再表示にも使います。
- ページ別検索の系列では `SearchSeries` に `search_clicks` と `search_impressions` を指定します。単位は件数 `count` です。例えばページ別の表示回数を、対象範囲の異なる `site_impressions` として需要比に渡すと集計の意味が変わります。 [需要比較の指標](analysis.md#計算と保留)
- `covered_period` は呼び出し元が指定する取得対象期間です。取得対象がないことが分かっている場合は `None` を渡します。対象外の日は `outside_coverage` で、採用できる行が渡されていたら範囲の矛盾として拒否します。対象内で行がなければ観測行なし、行があればその `state` と `finality` を確認できます。取得対象期間が連続しないときは区間ごとに実行します。
- 実測の件数は暫定の値とゼロを含め `click_count` と `impression_count` で返します。未取得、欠測、取得失敗、推計には実測件数がありません。クリック率 `ctr` は両方が確定実測で、同じ `Evidence`（原本 ID と版）を参照し、表示回数が正の場合に限り、クリック数を表示回数で割った `Fraction` です。いずれかが未確定、出典版が不一致、表示回数がゼロの場合は対応する保留理由が残ります。
- `Snapshot` が同じ版の再送をまとめ、判定時点で利用できた最大の版を日ごとに選びます。結果の日別 `clicks` と `impressions` から採用した行の取得元、原本 ID、版、日付、利用可能になった UTC の時刻をたどれます。再確認時は取得条件と対象期間を揃え、元の版履歴からスナップショットを作り直します。 [日次観測の契約](analysis.md#入力と根拠)

## 同じ検索語とページで2期間を比較する

比較では前期と後期の日だけ日別の結果を作ります。期間の間にある観測も含め、採用した全行の取得範囲と実測件数は検査します。全期間の日別表示を要求した場合は、日数に応じたメモリが必要です。

`compare_search(clicks, impressions, before=前期, after=後期, covered_period=取得範囲)` に、同じ時点で取得条件をそろえた2系列と、同じ日数の重ならない前期・後期を渡します。期間の両端を含み、間の日は集計に含めません。比較結果の `period` は入力の観測期間、`covered_period` は取得対象期間です。比較した期間は `before.period` と `after.period` に残ります。各期の `days` で日別の実測値、出典版、保留理由を確認できます。

| 架空の2日間 | クリック | 表示 | 期間のクリック率 |
| --- | ---: | ---: | ---: |
| 前期 | 1 + 9 = 10 | 2 + 98 = 100 | 10% |
| 後期 | 0 + 8 = 8 | 0 + 40 = 40 | 20% |

クリックは2件減（前期比20%減）、表示は60件減、クリック率は10ポイント上昇です。クリック率は期間の合計同士で割ります。表示機会とクリック率の変化を分けて確認できます。順位低下などの原因を推定するには別の資料が必要です。

`fixed_ctr_scenario` は前期のクリック率を後期の表示回数に仮に当てた参考試算です。この例では仮定のクリック数 `assumed_clicks` が4、前期実測からの差 `change_from_before` が−6、後期実測と仮定の差 `difference_from_assumed` が+4で、差の合計は実測の−2です。値は丸めない `Fraction` で返します。両期間の確定した率と件数が必要で、どちらかの率が保留なら試算もありません。率が0の場合は使えます。これは一つの仮定であり、率や順位の変化を差の原因と断定しません。

- 各指標の合計には全日分の確定実測が必要です。片方の指標が欠測でも、もう片方がそろえばその差を返します。
- クリックと表示の出典版が異なる日は、それぞれの実測を確認できますが期間の率とその差を保留します。同じ版で両方が実測ゼロの日は合計に含めます。
- 前期のクリック数が0なら増減率は保留します。期間の表示合計が0ならその期間のクリック率と率の差を保留します。

## 手元のファイルで検索語とページを比較する

[実績ファイル](file-metrics.md)の対象、UTC 日付、文字数、件数、保持期限、原本 ID の規則を使います。検索語とページを同時に特定できるときは、次の正規化した5列を使います。これは架空の入力例です。検索語別の総計だけからページ別の実績は復元できません。

```csv
day,query,page,search_clicks,search_impressions
2026-05-01,架空の練習室,/lesson,1,2
2026-05-01,架空の練習室,/other,70,100
2026-05-02,架空の練習室,/lesson,9,98
2026-05-03,架空の練習室,/lesson,0,0
2026-05-04,架空の練習室,/lesson,8,40
```

1. 取込と再読取のたびに、呼出側がその仕事の検索語・ページ別の利用と取得条件を認可元で照合します。`SearchFileAccess` にその時のファイル許可と取得条件 ID を渡します。サイト総計の許可だけでは使えません。時刻 `now` は現在の許可の照合、`as_of` は利用できる版の選択に使います。
2. `parse_search_file` に両期間を含む1つの検索原本と版を渡します。日付・検索語・ページの同じ行が重複した場合や、日次の列と異なる場合はその版を保留します。件数欄の空白文字は不正、空欄は欠測、0 は実測です。取得元で全件の取得が完了し、結果が0行と確認できた場合に限り、正しい5列のヘッダーと `confirmed_empty=True` を渡します。全行が消えた訂正版にも版を付け、旧版の実測を引き継ぎません。取得に失敗した場合や途中で切れた場合は版を追加しません。ヘッダーのない入力、未確認の0行、0行の確認と明細が同時にある入力は拒否します。
3. `compare_search_file` に版履歴、検索語、ページ、前期・後期を渡します。上の検索語と `/lesson` を指定し、1〜2日と3〜4日を比べると、上表の10件と8件になります。`/other` の70件は含めません。別サイトや取得条件が異なる履歴も混ぜません。
4. 比較時点で使える版がなければ結果は `None` です。使える版がある場合は、ファイル全体で採用版を決めてから指定の組を抽出します。例えば訂正で `/lesson` が消えた場合も、`origin` に採用した版と取得・利用可能日時が残り、`comparison` に旧版の日別値は現れません。

### 当時の版を復元する

取込記録には、0行でも原本 ID と版、対象、期間、取得条件 ID、取得時刻と利用可能時刻を残します。行数と内容の照合には、取込版と同じ正規化済みの不変な観測行を参照します。生の CSV は複製しません。

`SearchFileRevision` を組み直すときは、復元する版が1つだけでも、信頼できる取込記録と全行を照合します。行順や件数のゼロ埋めが違っても、日付・検索語・ページごとの観測が同じなら再送できます。行の欠落、8件から7件への変更、実測0と欠測の入れ替え、暫定から確定への変更は、新しい版として取り込みます。

許可を確認済みの履歴から特定の版を選んで新しく比較するときは、`compare_search_file` または[複数の組を比較する](analysis.md#検索語とページを選んでクリック率の変化を分ける) `compare_search_mix` の `evidence` にその版の `origin.evidence` を指定します。選んだ版にない行は他の版から補いません。

取込記録と復元する行の両方が差し替わると、この照合では検出できません。接続側で取得完了と保存内容の真正性を確かめ、取込記録を保護し、過去版を含む各版の現在の利用許可と保有期限を確認してください。

### 保存した比較を同じ条件で開き直す

信頼できる保存側から前回の比較結果を渡します。単独の `FileSearchComparison` には `reopen_search_file(report, saved, now=now, allowed=allowed, read=read)`、複数の組の `SearchMix` には同じ引数で `reopen_search_mix` を使います。現在の仕事と原本を示す `report` は接続側で決めます。検索語とページの組と順序、前後の期間、取得条件、判定時刻は保存結果から引き継ぎます。

1. 現在の `report` と保存先の仕事・対象・原本を照合し、`allowed(report, "read")` で5列の利用許可と取得条件を確認します。仕事の取り違え、許可の撤回、取得条件の変更があれば版を要求しません。
2. `read(origin)` には当時の `FileOrigin` だけを渡します。保存側は受領時にその版に結び付けた原本情報・保有期限・明細を `RetainedSearchFile(origin, retain_until, revision)` で返します。指定した版がなければ `None` を返します。原本 ID と版に加え、取得時刻と利用可能時刻も一致する必要があります。
3. 例えば、資料の閲覧許可が5月20日まで再発行されても、版1の保有期限が5月10日午前0時 UTC なら、その時刻以降は版1を使えません。期限不明も同様です。版2に置き換えたり、過去の判定時刻で期限を調べたりしません。
4. 指定版から日別の値と比較を再計算し、複数の組では選択計・寄与・逆転の判定まで含めて保存結果と照合します。許可や期限を満たさなければ `PermissionError`、指定版がない場合や版・結果が食い違う場合は `ValueError` で中止します。

これは Python 内の再計算です。接続側は保存結果と受領記録の真正性を保ち、返却前に現在の許可と指定版・期限を同じ取引で再確認します。比較に現れない行の変更や、誤った期限を同じ版に付け直したことは比較結果だけからは判定できません。実際の保存処理や認可元との接続は別途検証します。

[架空ファイルの試験](../analysis/tests/test_search_files.py)では、別ページ、同じ版の再送、後着訂正、組み直した行の対象違いと許可撤回を確認します。公式の出力形式への対応、複数原本の結合、掲載順位の取得は別工程です。

## 架空の12日を再確認する

リポジトリの `analysis` ディレクトリで Python 3.12 を使います。

```sh
python3.12 -B - <<'PY'
from dataclasses import replace
from datetime import UTC, date, datetime
from strait_analysis import Evidence, Observation, Period, Scope, Snapshot
from strait_analysis.search_performance import SearchSeries, search_performance

scope = Scope("架空事業", "自社集客", "予約案内の検索確認", "JP")
clicks = SearchSeries("架空の練習室", "search_clicks", "count", "架空の検索実績", "/practice", "架空の検索対象")
impressions = replace(clicks, metric="search_impressions")
requested = Period(date(2026, 5, 1), date(2026, 5, 12))
covered = Period(requested.start, date(2026, 5, 11))

def history(series, count):
    rows = tuple(
        Observation(scope, series, date(2026, 5, day), datetime(2026, 5, day + 1, tzinfo=UTC),
                    Evidence(f"架空日次-{day}", 1), "measured", count, "final")
        for day in range(1, 10)
    )
    day = date(2026, 5, 10)
    return rows + (
        Observation(scope, series, day, datetime(2026, 5, 11, tzinfo=UTC),
                    Evidence("架空日次-10", 1), "measured", count, "provisional"),
        Observation(scope, series, day, datetime(2026, 5, 14, tzinfo=UTC),
                    Evidence("架空日次-10", 2), "measured", count, "final"),
        Observation(scope, series, date(2026, 5, 11), datetime(2026, 5, 12, tzinfo=UTC),
                    Evidence("架空日次-11", 1), "not_acquired"),
    )

for day in (13, 14):
    as_of = datetime(2026, 5, day, tzinfo=UTC)
    result = search_performance(
        Snapshot(scope, clicks, requested, as_of, history(clicks, 3)),
        Snapshot(scope, impressions, requested, as_of, history(impressions, 40)),
        covered_period=covered,
    )
    print(as_of.date(), "CTRが確認できる日数", sum(point.ctr is not None for point in result.days))
    for point in result.days[-3:]:
        print(point.day, point.click_count, point.impression_count, point.ctr, point.ctr_pending_reason,
              point.clicks and (point.clicks.state, point.clicks.finality, point.clicks.evidence.revision))
PY

python3.12 -B -m unittest discover -s tests -v
```

5月13日の判定では12日のうち9日分が確定しています。10日は版1の暫定実測で、11日は未取得、12日は取得対象外です。14日の判定では後から届いた10日の版2が反映され、同日のクリック率が `3/40` になります。11日と12日は引き続き値がありません。実測ゼロとは分けて確認できます。

この実績で判断できるのは渡された事業・ページ・検索語・条件・期間の観測です。掲載順位や市場全体の検索数、クリック後の成約、前後差の原因を判断するには別の根拠が必要です。取得、認可、保存、Web・専用 MCP の入出力と実媒体での確認は別工程です。 [データの扱い](data.md#分析と評価) [受入条件](acceptance.md)
