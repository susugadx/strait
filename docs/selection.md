# 営業候補を絞り込み、選んだ相手の確認を再開する

地域と業種を保存しておくと、次に開いたときは最新の比較から該当する候補を探せる。一方、途中で止めた追加調査を再開するときは、選んだ時点の候補と出典版を使う。[保存ビュー](architecture.md)と[中断後の再開](data.md)を、架空の営業の仕事で試す。

## 隔離 DB で試す

[開発環境](setup.md)に PostgreSQL 16 と Python 3.12 を用意する。Linux の一般利用者としてリポジトリのルートで実行する。実データや既存の DB は使わない。

```sh
export PATH="/usr/lib/postgresql/16/bin:$PATH"
cargo build --locked --manifest-path server/Cargo.toml --bins
python3 -B tests/local/selection.py server/target/debug
```

使い捨ての [営業試験用 DB](sales.md) に所有者が [research.sql](../db/fixtures/research.sql)、[selection.sql](../db/fixtures/selection.sql) の順で適用する。通常の移行や2社のデモには組み込まない。ここでの完了は人が確認したという記録だけで、[追加調査の依頼](research-request.md)、ジョブの登録、外部通信は行わない。実際の Web や専用 MCP からの操作と認証は試験の対象外。

### 開き直したときに確かめること

1. 同名の2社を含む100社のうち、候補 ID で3社を選ぶ。同じ一括 ID で順番を変えて再送できる。別の組み合わせには差し替えられない。
2. 1社の確認を完了し、別の1社は資料の利用許諾を撤回する。新しい比較で101社に入れ替える。
3. 別接続から保存条件を開くと新しい101社が見える。一括 ID で再開すると、当初の3社のうち確認できる残り1社と当時の出典版だけが見える。完了済みや、許諾を再発行した相手は戻らない。

## 許可と操作

試験では短い `READ COMMITTED` 取引で `SET LOCAL ROLE strait_app` を使う。各操作の前に [仕事の認可](access.md) を同じ取引で、同じ主体・事業・営業の仕事に対する Web の `read_work`、`request_research` の順で通す。所有者だけが `strait_lab.selection_grants` に主体、事業、仕事、出典 ID と版を登録し、追加調査への利用を許す。撤回時は行を削除し、再発行時は新規登録する。通常の仕事の閲覧権には影響しない。

| `strait_lab` の関数 | 結果 |
| --- | --- |
| `save_selection(view_id, region, industry)` | 主体と仕事にひも付けて地域と業種を保存する。同じ条件の再送は成功し、変更には新しい ID が必要。 |
| `selection_members(view_id)` | [営業の読取](../server/src/sales/snapshot.sql)と同じ順で最新の比較を選び、地域・業種が完全一致し、出典が1件でその版の許諾がある候補を返す。 |
| `freeze_selection(view_id, batch_id, candidate_ids)` | 選んだ全員が表示対象のときに一括で固定する。空、重複、対象外の混在は受け付けない。同じビュー・集合と受付時の両方の Web 許可で再送すると、既存の受付に対して成功だけを返す。進捗や現在の資料許諾は示さない。 |
| `pending_selection(batch_id)` | 受付時の両方の Web 許可と各資料版の許諾が同じ発行番号で残る未完了分を返す。 |
| `finish_selection(batch_id, candidate_id)` | 再開できる1件を完了する。同時に操作しても成功するのは初回のみ。 |

一覧で返すのは候補 ID、発見時の実行 ID、出典 ID と版。書き込みの拒否は `false`、読取で許可されない対象は0行になる。許可を確認した取引が先なら、その取引が終わるまで撤回は待つ。撤回が先なら、再開と完了のどちらにも古い許諾を使えない。
