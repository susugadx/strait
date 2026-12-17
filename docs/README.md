# 開発文書の案内

[Strait](../README.md)は設計段階です。[参加ガイド](../CONTRIBUTING.md)から文書の変更を始められます。実装に進む前に、該当する公開Issueの条件と、次の資料で分かることを照合してください。

## どこを読んで直すか

| 確認したいこと | 正本と更新する内容 |
| --- | --- |
| 誰が何をできるようにするか | [初版の範囲](scope.md)で3業務と13領域を定義する |
| どの部分が判断するか | [構成と責務](architecture.md)で各入口と処理の役割を定める |
| 同じ値や依頼をどう扱うか | [データと処理の規則](data.md)で版、訂正、再送、再開の意味を定める |
| どこまで許されるか | [公開とセキュリティ](../SECURITY.md)で公開条件と製品が守る境界を確認する |
| 何をもって初版を受け入れるか | [受入条件](acceptance.md)で11条件と横断試験を定め、[Issue #1](https://github.com/susugadx/strait/issues/1)で実際の達成状況を追う |
| なぜその方針にしたか | [設計の決定記録](decisions/README.md)に承認範囲、理由と見直す条件を残す |
| 今回どこまで変えるか | [Issues](https://github.com/susugadx/strait/issues)に成果物・依存・残件、PRに変更差分とその検証を残す。[開発手順](../AGENTS.md)に従う |

## 調査と先行試験

[Issue別の案内](research/issues.md)から対象を探すか、[横断試験の観点と最小例](research/select.md)から比較の範囲を確認してください。**承認済み**は合意した方針、**候補**は比較中の案です。**測定済み**の結果は記載の版・環境・入力に限ります。条件が違う場合や証拠がない範囲は**未確認**です。

| 調べたいこと | 読む記録 |
| --- | --- |
| 既存OSSの設計と上流の論点 | [13領域の静的調査](research/oss.md) |
| DB更新、後続処理、再送と再開 | [バックエンド](research/backend.md) |
| 媒体の利用条件、取得失敗と抽出 | [収集](research/collection.md) |
| 日本語の順位、検索漏れと出典 | [検索と引用](research/search.md) |
| モデル利用、専用MCPと評価 | [AIランタイム](research/ai-runtime.md) |
| 画面、編集と出力、採算・計測・評価 | [フロントエンド](research/frontend.md) |
| 集計の負荷、バックアップと復旧 | [運用基盤](research/infrastructure.md) |

### 例　営業の比較を翌日再開する

[Issue #14](https://github.com/susugadx/strait/issues/14)から営業支援（A03）と引き継ぎ・再開（C04・C05）を確認します。[構成](architecture.md)で保存ビューと一括実行を区別し、[再開の規則](data.md)で完了済みと許諾切れを除きます。[試作での観測](research/backend.md)を参照した上で、製品のWebとMCPから同じ仕事を開き、対象の混入も外部処理の二重実行もないことを改めて検証します。
