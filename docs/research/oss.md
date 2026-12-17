# 13領域のOSS調査

[Strait](../../README.md) の設計に役立つ公開資料を2026年12月17日に静的に調べた記録です。[対象領域](../scope.md)、[構成](../architecture.md)、[受入条件](../acceptance.md)を参照してください。Straitは設計段階で、以下は実装結果ではありません。

既存OSSから知見を得て、製品の設計はStrait自身で行います。30件のうち23件は参考、3件は既存方針、4件は比較候補で、コード取り込みの推奨はありません。既存方針はpgvector、scraper、Playwright、比較候補はMCP Rust SDK、Apache ECharts、scikit-learn、Spiderです。「既存方針」は調査開始時の分類です。この分類だけでは採否や版は決まりません。現在、[意味検索にpgvectorを使う方針](../architecture.md)は決まっています。[収集の試験](collection.md)では、取得済みHTMLの解析にscraperを、ブラウザでの描画にPlaywrightを個別に使いました。両者をつないだ経路は未確認です。現在の判断は[構成と責務](../architecture.md)と[決定記録](../decisions/README.md)で確認してください。

上流リンクのコミットは調査対象であり、リリース版とは限りません。IssueやPRは上流での報告・要望です。終了状態は修正の証明ではなく、未終了でも調査対象版での再現を意味しません。この静的調査では動作、性能、復旧、通信先を実測していません。後続の隔離試験は[収集](collection.md)、[検索](search.md)、[AIとMCP](ai-runtime.md)、[画面](frontend.md)、[復元](infrastructure.md)に記録しています。調査版と試験版が異なる場合があります。依存関係全体とライセンスの最終確認は残っています。

## 領域ごとの試験観点

以下は架空の例と試験案です。参照先は下の一覧に対応します。

| 領域 | 正常例と失敗時の確認 | 調査先 |
| --- | --- | --- |
| 事業管理 | 期限に保留中の仕事を開く。完了後の古い通知や権限を失った仕事は再表示しない。 | OpenProject、pg-boss |
| 市場調査 | 同じ年度・単位で地域を比べる。地域改編や単位の混在があれば比較を止める。 | CKAN、sdmx1、scikit-learn、Frictionless、Spider、scraper、Firecrawl Local、Crawl4AI |
| 営業支援 | 同名企業を所在地等で区別し、選択した根拠と文面を保存する。顧客化時に非許諾資料を自動転送しない。 | Frappe CRM |
| SEO | 12区分中9区分が到着したら9/12と表示する。未着をゼロとせず、後着分を重複なく加える。 | OpenSEO、CrawlSEO、dlt、pg-boss、Spider、scraper |
| 競合分析 | 同じ抽出条件で前回と今回を比べる。取得拒否、確認画面や価格単位の変更を通常の変化と混同しない。 | CrawlSEO、changedetection.io、Spider、scraper、Playwright、Firecrawl Local、Crawl4AI |
| SNS | 投稿した版と反応を結ぶ。文面や宛先の変更後に旧承認を使わず、下書き保存では投稿しない。 | Postiz、dlt |
| アクセス解析 | 受付とイベントの両方を照合する。イベントだけの減少や受付の未取得を、受付減少と断定しない。 | Umami、Frictionless、dlt、Playwright |
| コンテンツ制作 | 編集中の原稿と実際に公開した版を分ける。古い版の保存競合と、根拠訂正後の過去版を確認する。 | Wagtail |
| 経営分析 | 売上10万円から外注3万円と内部工数原価2万円を引いた残り5万円を工数と併記する。工数不明をゼロとせず、返金を重複計上しない。 | ERPNext、Kimai、Frictionless |
| AIアシスタント | 同じ仕事から根拠と未処理分を復元する。権限撤回、別顧客の同名資料、外部処理の結果不明では停止する。 | LangGraph、MCP Rust SDK、pgvector、pg-boss、Firecrawl Local、Crawl4AI |
| 可視化 | グラフ、明細、CSV、MCPで同じ条件と版を照合する。表示20行と該当80行を区別する。 | Apache Superset、Apache ECharts |
| 効果測定 | 実施版と評価期間を固定し、単純な基準と比べる。未実施を失敗とせず、対照への施策波及があれば因果を留保する。 | CausalImpact、scikit-learn、GrowthBook |
| 新規事業の発見・企画・検証 | 課題から複数案と小さな実験を比較する。途中回答や賛成票を購入意向と同一視しない。 | GrowthBook、Formbricks、Fider |

## 再利用と保留

- ライブラリ等を検討する際も、対象版と依存、通信先、保守状況、ライセンス、表示・改変・再配布条件を個別に確認する。上流製品のライセンスと取得データや同梱物の権利は別に扱う。
- 外部コードを取り込む場合は必要性、対象ファイル、出典と版、義務、更新担当、撤去手順を確認してから判断する。今回、コードは転載していない。
- 製品一式の導入や外部送信は、この調査だけでは許可されない。取得先の許諾や利用規約は人が確認し、無許可通信、顧客混入、二重反映がある案は保留する。
- 手作業や既存の表を対照に、同じ入力で欠落、誤判断、手直し、所要時間、メモリ、再試行を含む費用を比較する。比較値は未測定。

例えば架空の費用12,000円と件数6→8→5なら単価は2,000→1,500→2,400円。8件時点の報告を保持しつつ、最新のWeb・CSV・MCPは2,400円で一致することを試す。部分取込の再開、送信先と許諾、顧客分離、承認後に改訂された原稿も優先して確認する。具体的な受入方法は[受入条件](../acceptance.md)を正本とする。

## 上流30件

各リンクは調査時点の上流コミットとライセンス入口です。Issue・PRの説明は上流の報告に基づく試験観点で、再現結果ではありません。利用方針は調査時の整理であり、実装の承認を意味しません。

### OpenProject　｜　参考のみ

[opf/openproject @ 2a466fb15](https://github.com/opf/openproject/tree/2a466fb15ac0d6b01b863bce77705baed2bc51bc)　｜　[GPL-3.0](https://github.com/opf/openproject/blob/2a466fb15ac0d6b01b863bce77705baed2bc51bc/LICENSE)

通知が参照する対象と、仕事にある事業・期日・工数を分けて扱う。通知を閉じても仕事は消さない設計の参考になる。

- [PR #24812](https://github.com/opf/openproject/pull/24812)　個別通知のリンク先から読めないとのPR。期限通知から元の仕事を再取得できるか試す。
- **Straitでの扱い**　Railsの業務モデルや外部通知は導入せず、初版は自分の一覧で再提示。フォント・ロゴも転用しない。

### CKAN　｜　参考のみ

[ckan/ckan @ adccb51b0](https://github.com/ckan/ckan/tree/adccb51b09609d4ef25a92a0f3e504189291130a)　｜　[AGPL-3.0以降](https://github.com/ckan/ckan/blob/adccb51b09609d4ef25a92a0f3e504189291130a/LICENSE.txt)

データセットの権利・提供組織と、個々の配布物の形式・更新日時・ハッシュを区別。

- [Issue #8476](https://github.com/ckan/ckan/issues/8476)　追加項目の重複表示報告。別名の列を新しい統計と数えない。
- **Straitでの扱い**　カタログと配布元の権利は別々に確認。URLの自動巡回も初期状態では許可しない。

### sdmx1　｜　参考のみ

[khaeru/sdmx @ beaac45bd](https://github.com/khaeru/sdmx/tree/beaac45bd1e8ad15fb4525d3373d3bacbb3dece0)　｜　[Apache-2.0](https://github.com/khaeru/sdmx/blob/beaac45bd1e8ad15fb4525d3373d3bacbb3dece0/LICENSE)

地域・時期などの次元と観測値を区別し、コード体系と一緒に読める。

- [Issue #142](https://github.com/khaeru/sdmx/issues/142)　コード表の注記・有効期間が欠ける報告。改編前後の地域を同一視しない。
- **Straitでの扱い**　Pythonの取得クライアントを使うと対象機関への通信が発生する。初期は手元の表で足り、SDMXを使う取得元が決まったら再評価。

### Frappe CRM　｜　参考のみ

[frappe/crm @ 0479d76ec](https://github.com/frappe/crm/tree/0479d76ece6bccfc99c7ab4bb416bc3f3fc4a64a)　｜　[AGPL-3.0](https://github.com/frappe/crm/blob/0479d76ece6bccfc99c7ab4bb416bc3f3fc4a64a/LICENSE)

見込み客から商談を作る際に、事前入力する情報を選別する。状態はそのまま引き継がない。

- [Issue #1647](https://github.com/frappe/crm/issues/1647)　転換後も元の候補を残したいという要望。履歴と現在の営業対象を分ける。
- **Straitでの扱い**　Frappe一式とメール連携を持ち込まない。顧客化時は利用許諾を確認し、選択した根拠だけを移す。

### OpenSEO　｜　参考のみ

[every-app/open-seo @ 90ec204ee](https://github.com/every-app/open-seo/tree/90ec204eea64ac7ee6347f01ddd50f3c8edbd246)　｜　[MIT](https://github.com/every-app/open-seo/blob/90ec204eea64ac7ee6347f01ddd50f3c8edbd246/LICENSE)

確定分を段階的に保存し、遅れた対象を扱う経路がある。期限切れと結果ゼロを分ける参考。

- [Issue #662](https://github.com/every-app/open-seo/issues/662)　一部の語が待機中でも完了していたとの報告。終了後に届く結果まで照合する。
- **Straitでの扱い**　調べたDataForSEO経路はキーワード、地域、言語、端末等を送る。Cloro関連処理もある。外部順位取得と課金処理は対象外。

### CrawlSEO　｜　参考のみ

[crawlseo/crawlseo @ 074b591cf](https://github.com/crawlseo/crawlseo/tree/074b591cfedb93ce22e7170e6987d4b9eaecdb99)　｜　[MIT](https://github.com/crawlseo/crawlseo/blob/074b591cfedb93ce22e7170e6987d4b9eaecdb99/LICENSE)

ジョブに紐づく巡回の生存確認と、紐づかない旧データの復旧を別に扱う。画面も状態を追う。

- [Issue #57](https://github.com/crawlseo/crawlseo/issues/57)　停止後に実行中のまま再実行できない報告。稼働中の遅い処理を巻き込まない回復を試す。
- **Straitでの扱い**　DataForSEOは任意だが、未設定でも候補語をGoogleに送る経路がある。Google・Bingの連携、定期取得、通知、更新確認も個別に判定。

### changedetection.io　｜　参考のみ

[dgtlmoon/changedetection.io @ 9c3ed979f](https://github.com/dgtlmoon/changedetection.io/tree/9c3ed979f69d02b4e4d89135a995f0135175a28a)　｜　[Apache-2.0](https://github.com/dgtlmoon/changedetection.io/blob/9c3ed979f69d02b4e4d89135a995f0135175a28a/LICENSE)

確認日時・エラーと変更履歴を別に持ち、フィルターが見つからない場合を扱う。

- [Issue #2196](https://github.com/dgtlmoon/changedetection.io/issues/2196)　複数フィルターで誤検出した報告。抽出規則を変えた時は同じ版の規則で新旧を比較する。
- **Straitでの扱い**　監視対象と通知先は別の外部送信先。外部通知やブラウザサービスを自動追加しない。

### Postiz　｜　参考のみ

[gitroomhq/postiz-app @ 72275330d](https://github.com/gitroomhq/postiz-app/tree/72275330d1c078915a29ef032efe56a0d34b6dc1)　｜　[AGPL-3.0](https://github.com/gitroomhq/postiz-app/blob/72275330d1c078915a29ef032efe56a0d34b6dc1/LICENSE)

投稿先と公開状態、日時、外部識別子を保持する。下書きから予約へ移す処理には別の判断が要る。

- [Issue #2363](https://github.com/gitroomhq/postiz-app/issues/2363)　既存下書きの更新とレビューコメント引き継ぎの要望。改訂で承認の対象が変わることを示す。
- **Straitでの扱い**　Temporalや各媒体への投稿経路は導入しない。許可された実績の取込と原稿作成を先行。

### Umami　｜　参考のみ

[umami-software/umami @ 71b7be542](https://github.com/umami-software/umami/tree/71b7be542490e6b7b342e4cf6873af592fbc1833)　｜　[MIT](https://github.com/umami-software/umami/blob/71b7be542490e6b7b342e4cf6873af592fbc1833/LICENSE)

訪問識別子とイベント種別・名前を別に持つ。グラフに表示した件数は受付件数を意味しない。

- [Issue #4359](https://github.com/umami-software/umami/issues/4359)　イベント名を指定しない集計画面でエラーの報告。未選択、全件、失敗を区別する。
- **Straitでの扱い**　新しいトラッカーを一律設置しない。既存の許可済み計測先から必要項目だけ取得し、生識別子の外部送信を避ける。

### Wagtail　｜　参考のみ

[wagtail/wagtail @ edac94298](https://github.com/wagtail/wagtail/tree/edac942982e7497114aa71e35247b8c2c7e4fbd1)　｜　[BSD-3-Clause](https://github.com/wagtail/wagtail/blob/edac942982e7497114aa71e35247b8c2c7e4fbd1/LICENSE)

公開中の版と未公開変更を別に扱い、特定の版を公開する。版間比較はレビューに使える。

- [Issue #7754](https://github.com/wagtail/wagtail/issues/7754)　翻訳で最新の下書きより古い版が選ばれた報告。派生物に参照元の版を持たせる。
- **Straitでの扱い**　Django CMSや公開処理は持ち込まない。編集・比較で公開先や翻訳サービスを呼ばない。

### ERPNext　｜　参考のみ

[frappe/erpnext @ 89bd9825e](https://github.com/frappe/erpnext/tree/89bd9825e48073031b72aa6b71d872b421560040)　｜　[GPL-3.0](https://github.com/frappe/erpnext/blob/89bd9825e48073031b72aa6b71d872b421560040/license.txt)

案件の請求額と費用を使う評価と、販売明細の粗利計算では金額の単位が違う。

- [Issue #66667](https://github.com/frappe/erpnext/issues/66667)　提案中の変更に対する返品の重複計上指摘。現行版の障害とは扱わず、分割請求への一度だけの配賦を試す。
- **Straitでの扱い**　会計処理を置換せず、許可された台帳の必要列だけを読む。Frappeへの同期は前提にしない。

### Kimai　｜　参考のみ

[kimai/kimai @ 8db457a92](https://github.com/kimai/kimai/tree/8db457a923c75492d3f165dde7bd46ee8b8dd051)　｜　[AGPL-3.0](https://github.com/kimai/kimai/blob/8db457a923c75492d3f165dde7bd46ee8b8dd051/LICENSE)

時間・内部単価・請求可否と案件の予算を別に管理。請求できない時間も余力を消費する。

- [Issue #6394](https://github.com/kimai/kimai/issues/6394)　既存の時間記録を編集すると内部単価が変わるとの報告。摘要の訂正で過去の原価を動かさない。
- **Straitでの扱い**　勤怠・認証システムは追加しない。個人別単価を対外資料やモデル入力に含めない。

### LangGraph　｜　参考のみ

[langchain-ai/langgraph @ 4748a0f96](https://github.com/langchain-ai/langgraph/tree/4748a0f968a89d49985f1a5fdada93897e687afe)　｜　[MIT](https://github.com/langchain-ai/langgraph/blob/4748a0f968a89d49985f1a5fdada93897e687afe/LICENSE)

処理単位ごとに保存点を持つ。再試行で処理の先頭に戻る場合、承認の前後で副作用を分ける必要がある。

- [Issue #10148](https://github.com/langchain-ai/langgraph/issues/10148)　再開時の書き込みが別スレッドの確認を飛ばすとの報告。再開用の保存値に承認を流用しない。
- **Straitでの扱い**　Rust側が実行状態を所有する。外部モデル、LangSmithへのトレース送信、クラウド実行は自動で加えない。

### MCP Rust SDK　｜　比較候補

[modelcontextprotocol/rust-sdk @ ebb42a1f2](https://github.com/modelcontextprotocol/rust-sdk/tree/ebb42a1f2c09a472bc19f4f90b03191b573243e6)　｜　[Apache-2.0移行中・一部MIT](https://github.com/modelcontextprotocol/rust-sdk/blob/ebb42a1f2c09a472bc19f4f90b03191b573243e6/LICENSE)

要求の文脈を伴うツール呼び出しを、通信と業務処理の境界の参考にできる。

- [Issue #1530](https://github.com/modelcontextprotocol/rust-sdk/issues/1530)　中止通知を書けずタイムアウト処理が待ち続けるとの報告。通信終了と業務の確定を分ける。
- **Straitでの扱い**　rmcp 3.15.0の宣言を確認。ルートの移行条項・旧MIT分と文書のCC BYを区別。接続先への返却項目と認証はStrait側で制御。

### pgvector　｜　既存方針

[pgvector/pgvector @ 0deb5b5be](https://github.com/pgvector/pgvector/tree/0deb5b5be26c07d5189ccf0a0246e3a2f1f002ab)　｜　[PostgreSQL系・本文参照](https://github.com/pgvector/pgvector/blob/0deb5b5be26c07d5189ccf0a0246e3a2f1f002ab/LICENSE)

共有近似索引では他顧客のベクトルが検索速度や再現率に影響し得る。公式READMEのMultitenancy節と条件付き試験を参照。

- [Issue #916](https://github.com/pgvector/pgvector/issues/916)　条件付き検索の遅延に関する相談。顧客ごとの正解集合と所要時間を別々に測る。
- **Straitでの扱い**　PostgreSQL内での検索と外部での埋め込み生成を分離。顧客分割の要否は実測後。拡張の対象版を配布時に固定する。

### Apache Superset　｜　参考のみ

[apache/superset @ 35cae2d70](https://github.com/apache/superset/tree/35cae2d70705c17ba4c3810e0a611360ed4fae0d)　｜　[Apache-2.0](https://github.com/apache/superset/blob/35cae2d70705c17ba4c3810e0a611360ed4fae0d/LICENSE.txt)

条件、上限、期間、指標をまとめて扱い、詳細表示の初期フィルターを渡す。

- [Issue #19944](https://github.com/apache/superset/issues/19944)　ダッシュボード移行後に絞り込みの適用先が消える報告。保存、再読込、出力で同じ選択を再現する。
- **Straitでの扱い**　別のBIサーバー、共有リンク、独立したDB権限を増やさない。Straitの条件と認可を通す。

### Apache ECharts　｜　比較候補

[apache/echarts @ 51b1f214a](https://github.com/apache/echarts/tree/51b1f214ab522b2737f2833b43a55b42fa219dc2)　｜　[Apache-2.0](https://github.com/apache/echarts/blob/51b1f214ab522b2737f2833b43a55b42fa219dc2/LICENSE)

変換に上流のデータを受け渡せる。描画処理の中に独自の業務集計が入り得る箇所を確認した。

- [Issue #21742](https://github.com/apache/echarts/issues/21742)　縦持ちデータのピボット機能への要望。変形後にも元明細の識別子を維持できるか比べる。
- **Straitでの扱い**　描画だけを候補にする。集計は共通処理で行い、外部CDN・地図・画像に頼らず、同梱時はNOTICEを確認。

### CausalImpact　｜　参考のみ

[google/CausalImpact @ 0f5bf8d97](https://github.com/google/CausalImpact/tree/0f5bf8d97cfb13321926c68b7eaeec74bb692b61)　｜　[Apache-2.0](https://github.com/google/CausalImpact/blob/0f5bf8d97cfb13321926c68b7eaeec74bb692b61/LICENSE)

施策前後を分けて区間を推定する。対照が施策の影響を受けず関係が安定することが解釈の条件。

- [Issue #32](https://github.com/google/CausalImpact/issues/32)　特定の日付を除くと処理できないとの報告。観測区間に穴がある場合の扱いを先に決める。
- **Straitでの扱い**　Rと分析依存を初版に追加しない。手元の集計値だけで前提を検討し、単純な前後差には因果の表現を使わない。

### scikit-learn　｜　比較候補

[scikit-learn/scikit-learn @ 532ffb2ce](https://github.com/scikit-learn/scikit-learn/tree/532ffb2cea4d028d5664ab18722f9266a5f72da2)　｜　[BSD-3-Clause](https://github.com/scikit-learn/scikit-learn/blob/532ffb2cea4d028d5664ab18722f9266a5f72da2/COPYING)

時系列順の分割、訓練期間の上限、予測までの間隔を設定できる。

- [Issue #22523](https://github.com/scikit-learn/scikit-learn/issues/22523)　移動窓を指定したいという要望。全履歴と直近期間のどちらが有効か同じ未来の期間で比べる。
- **Straitでの扱い**　Pythonでローカル評価する候補。予測時点で未着の実績を予測入力には含めない。後から確定した実績は、利用許諾と学習用・評価用の分割を守り、版を記録してそれぞれの正解ラベルに使える。外部サンプルの自動取得は不要。

### GrowthBook　｜　参考のみ

[growthbook/growthbook @ d2053c5bf](https://github.com/growthbook/growthbook/tree/d2053c5bfa1831d98d87cfb8fa712387a526206b)　｜　[MIT Expat・Enterprise等別条件](https://github.com/growthbook/growthbook/blob/d2053c5bfa1831d98d87cfb8fa712387a526206b/LICENSE)

仮説、目標指標、段階と分析時点を区別する。途中の評価と最終報告を分ける参考になる。

- [Issue #7710](https://github.com/growthbook/growthbook/issues/7710)　バンディット実験の分位点を期間別に平均することへの指摘。期間を統合した中央値と日次中央値の平均を混同しない。
- **Straitでの扱い**　倉庫への接続や実験配信は追加しない。Enterprise対象のディレクトリは調査対象コードから除外。

### Formbricks　｜　参考のみ

[formbricks/formbricks @ 4e001c25e](https://github.com/formbricks/formbricks/tree/4e001c25e37ba25b1c70c1a14ff58621de2024b8)　｜　[AGPLv3中心・MITとEE例外](https://github.com/formbricks/formbricks/blob/4e001c25e37ba25b1c70c1a14ff58621de2024b8/LICENSE)

回答と調査定義を分け、回答途中の状態を記録する。

- [Issue #4795](https://github.com/formbricks/formbricks/issues/4795)　部分回答を締切件数に含めるかを扱う要望。開始数、完了数、有効回答数を別にする。
- **Straitでの扱い**　調査SaaSへ実データを送らず、許可のある手元の回答から始める。EEやSDKの条件を一律に扱わない。

### Fider　｜　参考のみ

[getfider/fider @ db16d311f](https://github.com/getfider/fider/tree/db16d311f0aa5f1abe839e7e951655268d0911d8)　｜　[AGPL-3.0](https://github.com/getfider/fider/blob/db16d311f0aa5f1abe839e7e951655268d0911d8/LICENSE)

票の数、対応状態、返答の記録を分けている。支持数と採否は別の判断。

- [Issue #1352](https://github.com/getfider/fider/issues/1352)　投票APIのメール項目が消えたという報告。連絡先を取得できることに依存した人数推計を避ける。
- **Straitでの扱い**　公開投票サイトの常設は不要。内部の着想と公開意見を分け、投票者を外部照合しない。

### Frictionless　｜　参考のみ

[frictionlessdata/frictionless-py @ a89290dd7](https://github.com/frictionlessdata/frictionless-py/tree/a89290dd78145a6b30c41da03994c8d4a00d1370)　｜　[MIT](https://github.com/frictionlessdata/frictionless-py/blob/a89290dd78145a6b30c41da03994c8d4a00d1370/LICENSE.md)

列ごとの欠測表現と制約を持ち、エラーと警告を返す。

- [Issue #1623](https://github.com/frictionlessdata/frictionless-py/issues/1623)　複合キーの一部が欠けても通るとの報告。キー各列の必須条件と組全体の一意性を別々に試す。
- **Straitでの扱い**　Rustの入力検証との二重管理を避ける。任意URLを含む記述の自動解決を行わない。

### dlt　｜　参考のみ

[dlt-hub/dlt @ d84d5d2f8](https://github.com/dlt-hub/dlt/tree/d84d5d2f86694802f5562f86457af67cd7aeb50d)　｜　[Apache-2.0](https://github.com/dlt-hub/dlt/blob/d84d5d2f86694802f5562f86457af67cd7aeb50d/LICENSE.txt)

増分取得に主キーやハッシュと、少し前まで遡る考え方がある。

- [Issue #4052](https://github.com/dlt-hub/dlt/issues/4052)　データ書込後に進捗保存が失敗して再取込で重複した報告。反映単位と再開位置を突き合わせる。
- **Straitでの扱い**　Pythonの別パイプラインや外部倉庫への同期は持ち込まない。送信先は承認済みの保存先だけ。

### pg-boss　｜　参考のみ

[timgit/pg-boss @ 2b1a42bde](https://github.com/timgit/pg-boss/tree/2b1a42bde9d4c92a24946695398ef620bf6e9ca2)　｜　[MIT](https://github.com/timgit/pg-boss/blob/2b1a42bde9d4c92a24946695398ef620bf6e9ca2/LICENSE)

PostgreSQLで行を取り合わずに扱う処理と、期限切れの後処理を分けている。

- [Issue #942](https://github.com/timgit/pg-boss/issues/942)　同じキーを並行登録すると重複し得るとの報告。受付だけでなく効果の反映まで一度に限定。
- **Straitでの扱い**　Node.jsワーカーは追加しない。DB内の排他だけで外部先の実行結果まで保証しない。

### Spider　｜　比較候補

[spider-rs/spider @ 3466a3900](https://github.com/spider-rs/spider/tree/3466a3900a4acb33d695d3c49d0f12e629586701)　｜　[MIT](https://github.com/spider-rs/spider/blob/3466a3900a4acb33d695d3c49d0f12e629586701/LICENSE)

2.54.10。SmartはChrome関連機能を含む。1ページの取得では通常のrobots設定だけで確認されない経路がある。

- [Issue #184](https://github.com/spider-rs/spider/issues/184)　robotsの扱いに関する過去の報告。単ページ、巡回、描画の各入口で同じ対象を拒否できるか比較。
- **Straitでの扱い**　許可済みの取得先に限定。転送先、描画時の追加通信、外部ブラウザと有料クラウドを個別に制限。想定負荷での測定が必要。

### scraper　｜　既存方針

[rust-scraper/scraper @ 583500d15](https://github.com/rust-scraper/scraper/tree/583500d157f6a6a75a71678b2d8654c156567d54)　｜　[ISC](https://github.com/rust-scraper/scraper/blob/583500d157f6a6a75a71678b2d8654c156567d54/LICENSE)

0.29.0。HTML文字列の解析とセレクターでの抽出を取得処理から分離できる。

- [Issue #232](https://github.com/rust-scraper/scraper/issues/232)　自己終了形式のタグで想定と違う木構造になる報告。HTMLとXMLの前提を分け、壊れた表を正しい空欄と扱わない。
- **Straitでの扱い**　保存可能なHTMLをローカルで再処理する。html5ever等の依存、対象版の表示義務を確認。

### Playwright　｜　既存方針

[microsoft/playwright @ d4b2d9416](https://github.com/microsoft/playwright/tree/d4b2d94168e1ccf49a2e1105cef3f2fec7f342a0)　｜　[Apache-2.0](https://github.com/microsoft/playwright/blob/d4b2d94168e1ccf49a2e1105cef3f2fec7f342a0/LICENSE)

ブラウザ文脈の分離と通信の監視を使える。Service Workerのため経路を捉えられない場合がある。

- [Issue #44287](https://github.com/microsoft/playwright/issues/44287)　Service Workerの切替時に画面遷移が終わらないとの報告。上限で止め、別の仕事に進めるか試す。
- **Straitでの扱い**　必要な操作だけ。ブラウザ本体の条件も別。経路制御だけに依存せず、通信先制限と顧客別の分離、履歴破棄を確認。

### Firecrawl Local　｜　参考のみ

[firecrawl/firecrawl @ 4610879f8](https://github.com/firecrawl/firecrawl/tree/4610879f889832a1df865985c124bb517af9de90)　｜　[AGPL-3.0](https://github.com/firecrawl/firecrawl/blob/4610879f889832a1df865985c124bb517af9de90/LICENSE)

apps/local 0.1.1。巡回と一括処理はメモリ上で開始1時間後に失効。検索・取得拒否時の代替経路等は既定のautoでクラウド連携。

- [Issue #5963](https://github.com/firecrawl/firecrawl/issues/5963)　中間の確認画面が本文扱いされたとの報告。取得成功でも目的の資料か確認し、拒否時は停止。
- **Straitでの扱い**　組込み・進捗管理は対象外。比較時はFIRECRAWL_CLOUD=off、ログインなし、外向き通信制限。取得先自体への通信とCloudは別。

### Crawl4AI　｜　参考のみ

[unclecode/crawl4ai @ 67b33bd82](https://github.com/unclecode/crawl4ai/tree/67b33bd827ca110c171d1e28100c26c03de0946f)　｜　[Apache-2.0表記＋帰属条項](https://github.com/unclecode/crawl4ai/blob/67b33bd827ca110c171d1e28100c26c03de0946f/LICENSE)

CSS抽出とLLM抽出の入口がある。READMEには帰属推奨と必須の両方の文言があり、固定版LICENSE末尾は表示を要求。

- [Issue #1920](https://github.com/unclecode/crawl4ai/issues/1920)　結合セル情報の欠落報告。注記と金額が別の行に付かないか見る。
- **Straitでの扱い**　Pythonでの非LLM表抽出の挙動を参考にする。外部モデル・ブラウザの通信を確認。帰属条件解決まで再配布しない。
