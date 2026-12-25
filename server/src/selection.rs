//! 営業の保存条件と手動確認。受付や再開の可否は隔離 DB の専用関数が決める。
use crate::{
    access::{authorized, begin_research, uuid},
    local::{Context, connect, selection_demo},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{collections::HashSet, time::Duration};
use strait_contract::{
    ErrorCode::{self, Conflict, Denied, InvalidInput, Unavailable},
    Id, Purpose, Response, Revision, Text, Timestamp, WorkScope,
};
use strait_policy::{Entry, Operation};
use tokio_postgres::{Transaction, types::ToSql};

const MAX_MEMBERS: usize = 1000;
const MAX_REPLY_BYTES: usize = 4 * 1024 * 1024;

#[derive(Deserialize)]
#[serde(tag = "operation", rename_all = "snake_case", deny_unknown_fields)]
enum Action {
    SaveSelection {
        scope: WorkScope,
        view_id: Id,
        region: Text,
        industry: Text,
    },
    SelectionMembers {
        scope: WorkScope,
        view_id: Id,
    },
    SelectionDetail {
        scope: WorkScope,
        view_id: Id,
        candidate_id: Id,
    },
    FreezeSelection {
        scope: WorkScope,
        view_id: Id,
        batch_id: Id,
        candidate_ids: Vec<Id>,
    },
    PendingSelection {
        scope: WorkScope,
        batch_id: Id,
    },
    PendingDetail {
        scope: WorkScope,
        batch_id: Id,
        candidate_id: Id,
    },
    FinishSelection {
        scope: WorkScope,
        batch_id: Id,
        candidate_id: Id,
    },
}

impl Action {
    fn parse(input: &[u8]) -> Result<Self, ErrorCode> {
        // 型へ直接読み込んで重複を拒否し、構造体の位置指定や文字列以外のタグも拒否する。
        let action: Self = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
        let shape: Value = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
        if !shape["scope"].is_object() || !shape["operation"].is_string() {
            return Err(InvalidInput);
        }
        match &action {
            Self::SaveSelection {
                region, industry, ..
            } => {
                if region.as_str().chars().count() > 256 || industry.as_str().chars().count() > 256
                {
                    return Err(InvalidInput);
                }
            }
            Self::FreezeSelection { candidate_ids, .. } => {
                if !(1..=MAX_MEMBERS).contains(&candidate_ids.len())
                    || candidate_ids.iter().collect::<HashSet<_>>().len() != candidate_ids.len()
                {
                    return Err(InvalidInput);
                }
            }
            _ => {}
        }
        Ok(action)
    }

    fn scope(&self) -> WorkScope {
        match self {
            Self::SaveSelection { scope, .. }
            | Self::SelectionMembers { scope, .. }
            | Self::SelectionDetail { scope, .. }
            | Self::FreezeSelection { scope, .. }
            | Self::PendingSelection { scope, .. }
            | Self::PendingDetail { scope, .. }
            | Self::FinishSelection { scope, .. } => *scope,
        }
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Member {
    candidate_id: Id,
    run_id: Id,
    source_id: Id,
    source_revision: Revision,
    display_name: Text,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Evidence {
    checked_at: Timestamp,
    acquired_at: Timestamp,
    proposal_basis: Text,
    unverified: Vec<Text>,
}

#[derive(Serialize)]
struct Detail {
    #[serde(flatten)]
    member: Member,
    #[serde(flatten)]
    evidence: Evidence,
}

async fn members(
    tx: &Transaction<'_>,
    id: Id,
    pending: bool,
    candidate_id: Option<Id>,
) -> Result<Vec<Member>, ErrorCode> {
    // 名前だけで上限を超える一覧は JSON 化や転送の前に拒否する。NULL は型検査を通らない。
    let rows = tx
        .query(
            "SELECT CASE WHEN sum(octet_length(m.display_name)) OVER () <= $4 THEN to_jsonb(m) END
             FROM strait_lab.selection_display($1,$2) m
             WHERE $5::uuid IS NULL OR m.candidate_id=$5
             ORDER BY m.candidate_id LIMIT $3",
            &[
                &uuid(id),
                &pending,
                &(MAX_MEMBERS as i64 + 1),
                &(MAX_REPLY_BYTES as i64),
                &candidate_id.map(uuid),
            ],
        )
        .await
        .map_err(|_| Unavailable)?;
    if rows.len() > MAX_MEMBERS {
        return Err(Unavailable);
    }
    rows.into_iter()
        .map(|row| {
            let item: Value = row.try_get(0).map_err(|_| Unavailable)?;
            serde_json::from_value(item).map_err(|_| Unavailable)
        })
        .collect()
}

async fn detail(
    tx: &Transaction<'_>,
    ctx: &Context,
    id: Id,
    pending: bool,
    candidate_id: Id,
) -> Result<Detail, ErrorCode> {
    // 最新・未完了はこの照会時点で決め、許諾の共有ロックを保持したまま当該版を読む。
    let mut selected = members(tx, id, pending, Some(candidate_id)).await?;
    let member = selected.pop().ok_or(Denied)?;
    if !selected.is_empty() || member.candidate_id != candidate_id {
        return Err(Unavailable);
    }
    // 行制限が参照するのは最後の操作だけ。追加調査の許可で閲覧を代用しない。
    if !authorized(tx, ctx, ctx.scope, Operation::ReadWork).await? {
        return Err(Denied);
    }
    let remaining = (MAX_REPLY_BYTES - member.display_name.as_str().len()) as i64;
    let item: Value = tx
        .query_one(
            "SELECT CASE WHEN octet_length(e.proposal_basis) +
                 coalesce((SELECT sum(octet_length(item) + 3) FROM unnest(e.unverified) t(item)),0)
                 <= $7 THEN jsonb_build_object(
                     'checked_at',e.checked_at::timestamptz,'acquired_at',e.acquired_at::timestamptz,
                     'proposal_basis',e.proposal_basis,'unverified',e.unverified) END
             FROM strait.work_candidate_evidence e
             WHERE (e.business_id,e.purpose,e.work_id,e.candidate_id,e.run_id,e.source_id,e.source_revision)
                 = ($1,'sales',$2,$3,$4,$5,$6) AND e.source_count=1",
            &[
                &uuid(ctx.scope.business_id),
                &uuid(ctx.scope.work_id),
                &uuid(member.candidate_id),
                &uuid(member.run_id),
                &uuid(member.source_id),
                &i32::from(member.source_revision),
                &remaining,
            ],
        )
        .await
        .and_then(|row| row.try_get(0))
        .map_err(|_| Unavailable)?;
    Ok(Detail {
        member,
        evidence: serde_json::from_value(item).map_err(|_| Unavailable)?,
    })
}

async fn write(
    tx: &Transaction<'_>,
    sql: &str,
    params: &[&(dyn ToSql + Sync)],
) -> Result<bool, ErrorCode> {
    tx.query_one(sql, params)
        .await
        .and_then(|row| row.try_get(0))
        .map_err(|_| Unavailable)
}

async fn execute(input: &[u8]) -> Result<Value, ErrorCode> {
    if !selection_demo()? {
        return Err(Denied);
    }
    let ctx = Context::load(Entry::Web)?;
    let action = Action::parse(input)?;
    let scope = action.scope();
    if scope.purpose != Purpose::Sales || scope != ctx.scope {
        return Err(Denied);
    }
    let mut client = connect().await?;
    let tx = begin_research(&mut client, &ctx).await?;
    let result = apply(&tx, &ctx, action).await;
    if matches!(result, Ok(_) | Err(Conflict | Denied)) {
        tx.commit().await.map_err(|_| Unavailable)?;
    }
    let reply = json!({"status":"ok","result":result?});
    if serde_json::to_vec(&reply).map_err(|_| Unavailable)?.len() > MAX_REPLY_BYTES {
        return Err(Unavailable);
    }
    Ok(reply)
}

async fn apply(tx: &Transaction<'_>, ctx: &Context, action: Action) -> Result<Value, ErrorCode> {
    let scope = ctx.scope;
    let (accepted, result) = match action {
        Action::SaveSelection {
            view_id,
            region,
            industry,
            ..
        } => (
            write(
                tx,
                "SELECT strait_lab.save_selection($1,$2,$3)",
                &[&uuid(view_id), &region.as_str(), &industry.as_str()],
            )
            .await?,
            json!({"operation":"save_selection","scope":scope,"view_id":view_id}),
        ),
        Action::SelectionMembers { view_id, .. } => (
            true,
            json!({"operation":"selection_members","scope":scope,"view_id":view_id,
                "members":members(tx, view_id, false, None).await?}),
        ),
        Action::SelectionDetail {
            view_id,
            candidate_id,
            ..
        } => (
            true,
            json!({"operation":"selection_detail","scope":scope,"view_id":view_id,
                "candidate_id":candidate_id,"detail":detail(tx, ctx, view_id, false, candidate_id).await?}),
        ),
        Action::FreezeSelection {
            view_id,
            batch_id,
            candidate_ids,
            ..
        } => {
            let ids: Vec<_> = candidate_ids.into_iter().map(uuid).collect();
            let accepted = write(
                tx,
                "SELECT strait_lab.freeze_selection($1,$2,$3)",
                &[&uuid(view_id), &uuid(batch_id), &ids],
            )
            .await?;
            let reply = json!({"operation":"freeze_selection","scope":scope,
                "view_id":view_id,"batch_id":batch_id});
            (accepted, reply)
        }
        Action::PendingSelection { batch_id, .. } => (
            true,
            json!({"operation":"pending_selection","scope":scope,"batch_id":batch_id,
                "members":members(tx, batch_id, true, None).await?}),
        ),
        Action::PendingDetail {
            batch_id,
            candidate_id,
            ..
        } => (
            true,
            json!({"operation":"pending_detail","scope":scope,"batch_id":batch_id,
                "candidate_id":candidate_id,"detail":detail(tx, ctx, batch_id, true, candidate_id).await?}),
        ),
        Action::FinishSelection {
            batch_id,
            candidate_id,
            ..
        } => (
            write(
                tx,
                "SELECT strait_lab.finish_selection($1,$2)",
                &[&uuid(batch_id), &uuid(candidate_id)],
            )
            .await?,
            json!({"operation":"finish_selection","scope":scope,
                "batch_id":batch_id,"candidate_id":candidate_id}),
        ),
    };
    if !accepted {
        return Err(Conflict);
    }
    Ok(result)
}

pub async fn web_selection(input: &[u8]) -> Value {
    tokio::time::timeout(Duration::from_secs(12), execute(input))
        .await
        .unwrap_or(Err(Unavailable))
        .unwrap_or_else(|code| json!(Response::Error { code }))
}
