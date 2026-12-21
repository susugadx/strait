//! 架空の営業例で受け付けた実行を一件だけ処理する。
use std::{env, time::Duration};

use crate::{
    access::{authorized, uuid},
    local::{Context, connect},
};
use strait_contract::{
    ErrorCode::{self, Denied, Unavailable},
    Id,
};
use strait_policy::Operation;
use tokio_postgres::{Client, IsolationLevel, Transaction};

// 専用関数は同じ取引の直前の閲覧許可と現在の追加調査許可を照合する。
async fn begin_research<'a>(
    client: &'a mut Client,
    ctx: &Context,
) -> Result<Transaction<'a>, ErrorCode> {
    let tx = client
        .build_transaction()
        .isolation_level(IsolationLevel::ReadCommitted)
        .start()
        .await
        .map_err(|_| Unavailable)?;
    if !authorized(&tx, ctx, ctx.scope, Operation::ReadWork).await?
        || !authorized(&tx, ctx, ctx.scope, Operation::RequestResearch).await?
    {
        tx.commit().await.map_err(|_| Unavailable)?;
        return Err(Denied);
    }
    Ok(tx)
}

pub async fn run_local_research() -> Result<(), ErrorCode> {
    let call = async {
        let ctx = Context::load_worker()?;
        let run = env::var("STRAIT_RUN_ID").map_err(|_| Unavailable)?;
        let run = uuid(Id::try_from(run).map_err(|_| Unavailable)?);
        let mut client = connect().await?;

        let claim = begin_research(&mut client, &ctx).await?;
        let generation: Option<i64> = claim
            .query_one("SELECT strait_lab.claim_research($1)", &[&run])
            .await
            .and_then(|row| row.try_get(0))
            .map_err(|_| Unavailable)?;
        claim.commit().await.map_err(|_| Unavailable)?;
        let generation = generation.ok_or(Denied)?;

        // 予約が確定してから新しい取引で撤回を確認し、その世代だけを完了する。
        let finish = begin_research(&mut client, &ctx).await?;
        let done: bool = finish
            .query_one(
                "SELECT strait_lab.finish_research($1,$2)",
                &[&run, &generation],
            )
            .await
            .and_then(|row| row.try_get(0))
            .map_err(|_| Unavailable)?;
        if !done {
            return Err(Denied);
        }
        finish.commit().await.map_err(|_| Unavailable)
    };
    tokio::time::timeout(Duration::from_secs(12), call)
        .await
        .unwrap_or(Err(Unavailable))
}
