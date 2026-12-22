//! 架空の営業例の読取・保存・調査受付。認証済みの主体・入口と strait_app 接続を使う。
mod research;
mod snapshot;

use crate::access::{Write, authorized, key_used, uuid};
use crate::local::Context;
use strait_contract::{
    ErrorCode::{self, Conflict, Denied, Unavailable},
    Purpose, Reply, Request, Response,
};
use strait_policy::{Entry, Operation};
use tokio_postgres::{Client, IsolationLevel};

use snapshot::Snapshot;
pub(crate) use snapshot::{permitted, permitted_locator};

pub async fn execute(
    client: &mut Client,
    ctx: &Context,
    request: &Request,
) -> Result<Response, ErrorCode> {
    let scope = request.scope();
    if scope.purpose != Purpose::Sales
        || (matches!(request, Request::RequestResearch { .. }) && ctx.session.entry != Entry::Web)
    {
        return Err(Denied);
    }
    // 並行する保存が先に確定したら、新しい取引でその結果だけを確認する。
    for rechecking in [false, true] {
        let tx = client
            .build_transaction()
            .isolation_level(IsolationLevel::ReadCommitted)
            .start()
            .await
            .map_err(|_| Unavailable)?;
        tx.batch_execute("SET LOCAL TIME ZONE 'UTC'")
            .await
            .map_err(|_| Unavailable)?;
        if !authorized(&tx, ctx, scope, Operation::ReadWork).await? {
            tx.commit().await.map_err(|_| Unavailable)?;
            return Err(Denied);
        }
        let (reply, insert) = match request {
            Request::ReadWork { .. } => (Snapshot::load(&tx, request).await?.read(scope), None),
            Request::SaveDraft { request_id, .. } => {
                let snapshot = Snapshot::load(&tx, request).await?;
                // 保存不可なら、再送や版競合の有無も返さない。
                if !authorized(&tx, ctx, scope, Operation::SaveDraft).await? {
                    tx.commit().await.map_err(|_| Unavailable)?;
                    return Err(Denied);
                }
                let used = key_used(&tx, *request_id).await?;
                if used && !snapshot.has_receipt() {
                    // 読取直後に同じ仕事の保存が確定した可能性がある。
                    // 先行分を含む新しい取引でも本文がなければ別操作か別仕事。
                    if !rechecking {
                        tx.rollback().await.map_err(|_| Unavailable)?;
                        continue;
                    }
                    return Err(Conflict);
                }
                snapshot.prepare(request)?
            }
            Request::RequestResearch { request_id, .. } => {
                if !authorized(&tx, ctx, scope, Operation::RequestResearch).await? {
                    tx.commit().await.map_err(|_| Unavailable)?;
                    return Err(Denied);
                }
                let run_id = research::submit(&tx, request).await?;
                (
                    Reply::RequestResearch {
                        scope,
                        request_id: *request_id,
                        run_id,
                    },
                    None,
                )
            }
        };
        let response = Response::for_request(request, Ok(reply));
        let Response::Ok { result } = &response else {
            return Err(Denied);
        };

        if let Some(run) = insert {
            if rechecking {
                return Err(Conflict);
            }
            let (
                Request::SaveDraft {
                    draft, request_id, ..
                },
                Reply::SaveDraft {
                    artifact_id,
                    revision,
                    ..
                },
            ) = (request, result)
            else {
                return Err(Denied);
            };
            let content = serde_json::to_value(draft).map_err(|_| Unavailable)?;
            let write = Write {
                scope,
                request_id: *request_id,
                artifact_id: *artifact_id,
                revision: *revision,
                run,
                kind: "proposal",
                content,
                sources: &draft.source_versions,
            };
            if !write.insert(&tx).await? {
                tx.rollback().await.map_err(|_| Unavailable)?;
                continue;
            }
        }
        tx.commit().await.map_err(|_| Unavailable)?;
        return Ok(response);
    }
    Err(Conflict)
}
