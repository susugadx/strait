# 事業案を試す前に、誰が何に支払ったかを確認する

[探索](exploration.md)で案が1件できたら、[分析の入口](../analysis/strait_analysis/purchase_evidence.py)の `purchase_report` に同じ仕事と案の版を渡す。問いだけの段階には対象の案がない。仕事の `business_id`、目的 `exploration`、`work_id` に分析対象の地域を加えて `Scope` を作り、案は `Evidence(option_id, revision)`、各資料は `Evidence(source_id, revision)` で区別する。同名の案や改訂後の案に取引を転用しない。

## 元の取引で数える

許可された資料から人が確認した明細を、出典版ごとに `Extraction` にまとめる。各 `Fact` の `original_id` は仕事内で元の観測、募集、契約、決済を一意に識別する値とする。同じ出来事の掲載先、転載先、領収書の写しには同じ値を使う。`buyer_id` には同じ買手を識別できる値、`subject` には対象の業務や何に困っているかを入れる。不明な項目は `None` にする。個人名や口座番号を使わない。別名の照合や原文の真偽の判断は呼出元で行う。

| 架空の資料 | 種別 | 確認できること |
| --- | --- | --- |
| 練習室の手配業務の公募を載せた3サイト | `notice` | 元の募集1件。支払いは未確認 |
| 旅行手配一式の契約 | `bundle` | 契約1件。予約支援単体への支払いは未確認 |
| 買手Aが予約支援の試行料を実際に支払った記録 | `paid_trial` | 対象の初回支払い1件 |
| 同じ買手が予約支援の更新料を支払った別の決済記録 | `renewal` | 継続の支払い1件。初回と合わせて支払い2件、買手1者 |
| 何を購入したか確認できないメモ | `unknown` | 未確認 |

資料自体が明示する事実だけを `direct` に入れる。転載・伝聞は `indirect` に入れる。公募や一式契約は原資料を確認しても対象商品の決済に含めない。継続はその事実を明記する直接の記録があれば確認できる。購入回数からは推定しない。

## 資料が直接示す段階を確認する

`Transaction.fact.kind` に資料の内容を残し、`Transaction.stage` で直接確認できた段階を読む。段階は元の事実ごとに独立している。例えば、似た業務に支出した実績から、今回の商品の予算が決まったとは判断できない。段階の順番で点数や購入確率を計算しない。

| 架空の例 | 種別 | 確認できる段階 |
| --- | --- | --- |
| 予約先が分かりにくいという利用者の声 | `complaint` | 不満 |
| 空室を電話で確かめるのに毎回30分かかる | `workaround` | 負担のある回避策。負担の内容を `burden` に記録 |
| 予約代行を探す、または委託先を公募する | `search`、`notice` | 解決策・委託先の探索 |
| 会計担当が予約支援に3,000円を予算化した | `budget` | 明示された具体的な予算 |
| 機材手配の代行料を支払った | `similar_payment` | 類似業務への実支出 |
| 予約支援の試行料を支払った | `paid_trial` | 対象商品の有償試行 |
| 予約支援の更新料を支払った | `renewal` | 対象商品の継続 |

段階の値は原則として種別と同じ。公募は `search` とする。値下げ要求、求人、落札、契約だけではこの7段階のどれを裏付けるか確定しないため、段階は `unknown` とする。間接資料しかない場合、対象業務が不明な場合、回避策の負担や具体的な予算額を確認できない場合、買手不明の支出も該当の段階は未確認にする。

分かる範囲で `user_role` に利用者の役割、`decision_role` に決裁者の役割、`region` に観測地域、`observed_at` に元の事実の観測時点を UTC で入れる。分析対象の地域や転載時刻で補わない。確認時点より後の観測は受け付けない。

金額は `Amount(Decimal("3000"), "JPY", "budget")` のように十進値、通貨、意味を合わせて `amount` に残す。値下げ要求 (`discount_request`) の希望価格は `requested_price`、求人 (`job`) の給与は `salary`、公募は `advertised`、落札 (`award`) は `award`、契約 (`contract`、`bundle`) は `contract`、予算は `budget`、実支出3種は `paid` を使う。意味の食い違いや支払済みの金額が0の場合は拒否する。支払い自体は確認できて金額だけが不明なら `None` とする。金額の推定、合算、換算は行わない。

## 版と許可を確かめる

`check(scope, option, now)` は、選択した資料について現在の利用許可を照合する呼出元の関数。照合ごとに、この仕事と案の版、UTC の確認時刻 `checked_at` と有効期限 `valid_until`、出典 ID ごとの現行版集合 `current`、分析に利用できる版集合 `allowed` を `PurchaseAccess` で返す。閲覧用の一覧や手元の抽出の最大版から現行版を推測しない。最新版を確定できないとき、撤回で旧版だけ見えるとき、許可が不明なときは `None` を返す。照合先の失敗、時点違い、期限到達、無許可の版は `PermissionError` で止まる。

現行版の抽出はすべて必要。訂正した版は以前の版の全明細を置き換える。確認の結果、明細がなくなった場合は両方の集合を空にしてその版を渡す。現行版の抽出が欠けている、仕事や案が異なる、同じ版の抽出や元の取引の内容が矛盾する場合は `ValueError` で止まる。

## 練習室の予約支援を例に試す

`analysis` で `python.exe -B -X utf8` を起動し、次を貼り付ける。練習室の予約支援に対する試行料を1人が支払った架空の例。固定時刻と `check` の返す版・許可は練習用に決めた値で、実際の許可照合には使えない。手元の資料から現行版を推測しない。

```python
from datetime import datetime, timedelta, timezone
from strait_analysis import Evidence, Scope
from strait_analysis.purchase_evidence import Extraction, Fact, PurchaseAccess, purchase_report

scope = Scope("example", "exploration", "trip", "JP")
option = Evidence("practice-room", 1)
now = datetime(2026, 6, 8, tzinfo=timezone.utc)
observed_at = now - timedelta(days=1)
paid = Fact("payment", "buyer", "練習室の予約支援", "paid_trial", observed_at=observed_at)
account = Extraction(scope, option, Evidence("account", 1), frozenset({paid}), frozenset())
extracts = (account,)
current = frozenset({account.source})

def check(work, idea, at):
    return PurchaseAccess(scope, option, now, now + timedelta(hours=1), current, current)

result = purchase_report(scope, option, extracts, now=now, check=check)
for row in result.transactions:
    print(row.fact.buyer_id, row.fact.subject, row.fact.kind, row.stage)

print("決済", len(result.payments), "買手", len(result.buyers))
```

```text
buyer 練習室の予約支援 paid_trial paid_trial
決済 1 買手 1
```

このまま同じセッションで[無料で済む作業と維持費を確認する](purchase-review.md)。

`reviewed` は照合に使った版、`transactions` は元の取引ごとの事実と出典版の一覧。元の識別子が不明な記録は `unidentified` に分ける。買手・対象・元の取引がそろい、対象商品の有償試行・継続で直接確認できた支払いだけが `payments` と `buyers` に入る。0件でも需要がないとは判断できない。支払い意思や案の採否を変更せず、許可の発行、資料の取得、保存、Web 表示も行わない。

[架空例](../analysis/tests/test_purchase_evidence.py)は `analysis` で `python3.12 -B -m unittest discover -s tests -p test_purchase_evidence.py -v` を実行する。Windows は `python.exe -B -X utf8` に続けて同じ `-m` 以降を指定する。
