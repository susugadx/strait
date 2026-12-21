//! 架空の営業例の読取・保存。接続側で認証済みの主体・入口と strait_app 接続を用意する。
mod snapshot;

use std::num::NonZeroU128;
use strait_contract::{
    ErrorCode::{self, Conflict, Denied, Unavailable},
    Id, Purpose, Reply, Request, Response, WorkScope,
};
use strait_policy::{self as policy, Entry, Grant, Operation, Session};
use tokio_postgres::{Client, IsolationLevel, Transaction, error::SqlState};
use uuid::Uuid;

use snapshot::Snapshot;

pub(super) fn uuid(id: Id) -> Uuid {
    Uuid::parse_str(&String::from(id)).expect("共通契約で検証済みのUUID")
}

pub(super) async fn authorized(
    tx: &Transaction<'_>,
    session: Session,
    scope: WorkScope,
    operation: Operation,
) -> Result<bool, ErrorCode> {
    let entry = match session.entry {
        Entry::Web => "web",
        Entry::Mcp => "mcp",
        Entry::Worker => "worker",
    };
    let action = match operation {
        Operation::ReadWork => "read_work",
        Operation::SaveDraft => "save_draft",
        _ => return Ok(false),
    };
    let work = uuid(scope.work_id);
    let actor = Uuid::from_u128(session.actor_id.get());
    let business = Uuid::from_u128(session.selected_business_id.get());
    let allowed: bool = tx
        .query_one(
            "SELECT strait.begin_access($1,$2,'sales',$3,$4,$5)",
            &[&actor, &business, &work, &entry, &action],
        )
        .await
        .and_then(|row| row.try_get(0))
        .map_err(|_| Unavailable)?;
    let requested = policy::WorkScope {
        business_id: NonZeroU128::new(uuid(scope.business_id).as_u128()).ok_or(Denied)?,
        purpose: policy::Purpose::Sales,
        work_id: NonZeroU128::new(work.as_u128()).ok_or(Denied)?,
    };
    let grant = allowed.then_some(Grant {
        actor_id: session.actor_id,
        entry: session.entry,
        scope: policy::WorkScope {
            business_id: session.selected_business_id,
            ..requested
        },
        operation,
    });
    Ok(policy::authorize(session, requested, operation, grant).is_ok())
}

pub async fn execute(
    client: &mut Client,
    session: Session,
    request: &Request,
) -> Result<Response, ErrorCode> {
    let scope = request.scope();
    if scope.purpose != Purpose::Sales || matches!(request, Request::RequestResearch { .. }) {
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
        if !authorized(&tx, session, scope, Operation::ReadWork).await? {
            tx.commit().await.map_err(|_| Unavailable)?;
            return Err(Denied);
        }
        let snapshot = Snapshot::load(&tx, request).await?;
        let (reply, insert) = match request {
            Request::ReadWork { .. } => (snapshot.read(scope), None),
            Request::SaveDraft { request_id, .. } => {
                // 保存不可なら、再送や版競合の有無も返さない。
                if !authorized(&tx, session, scope, Operation::SaveDraft).await? {
                    tx.commit().await.map_err(|_| Unavailable)?;
                    return Err(Denied);
                }
                let used: bool = tx
                    .query_one("SELECT strait.save_key_used($1)", &[&uuid(*request_id)])
                    .await
                    .and_then(|row| row.try_get(0))
                    .map_err(|_| Unavailable)?;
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
            Request::RequestResearch { .. } => return Err(Denied),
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
            match tx
                .execute(
                    include_str!("sales/save.sql"),
                    &[
                        &uuid(scope.business_id),
                        &uuid(scope.work_id),
                        &uuid(*artifact_id),
                        &i32::from(*revision),
                        &run,
                        &content,
                        &uuid(*request_id),
                    ],
                )
                .await
            {
                Ok(1) => (),
                Err(e) if e.code() == Some(&SqlState::UNIQUE_VIOLATION) => {
                    tx.rollback().await.map_err(|_| Unavailable)?;
                    continue;
                }
                _ => return Err(Unavailable),
            }
        }
        tx.commit().await.map_err(|_| Unavailable)?;
        return Ok(response);
    }
    Err(Conflict)
}
