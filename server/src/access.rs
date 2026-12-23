//! 認証済みの事業と仕事に限って、閲覧・保存と再送の受付を共有する。
use crate::local::Context;
use std::num::NonZeroU128;
use strait_contract::{
    ErrorCode::{self, Denied, Unavailable},
    Id, Purpose, Revision, SourceRef, WorkScope,
};
use strait_policy::{self as policy, Entry, Grant, Operation};
use tokio_postgres::{Client, IsolationLevel, Transaction, error::SqlState};
use uuid::Uuid;

pub(super) fn purpose(value: Purpose) -> Result<(&'static str, policy::Purpose), ErrorCode> {
    Ok(match value {
        Purpose::Sales => ("sales", policy::Purpose::Sales),
        Purpose::Acquisition => ("acquisition", policy::Purpose::Acquisition),
        Purpose::ClientOperations => ("client_operations", policy::Purpose::ClientOperations),
        Purpose::Exploration => return Err(Denied),
    })
}

pub(super) fn uuid(id: Id) -> Uuid {
    Uuid::parse_str(&String::from(id)).expect("共通契約で検証済みのUUID")
}

// 専用関数は同じ取引の直前の閲覧許可と現在の追加調査許可を照合する。
pub(super) async fn begin_research<'a>(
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

pub(super) async fn authorized(
    tx: &Transaction<'_>,
    ctx: &Context,
    scope: WorkScope,
    operation: Operation,
) -> Result<bool, ErrorCode> {
    Ok(current_permission(tx, ctx, scope, operation)
        .await?
        .is_some())
}

pub(super) async fn current_permission(
    tx: &Transaction<'_>,
    ctx: &Context,
    scope: WorkScope,
    operation: Operation,
) -> Result<Option<Grant>, ErrorCode> {
    let session = ctx.session;
    if scope != ctx.scope || (operation == Operation::SaveDraft && !ctx.may_save) {
        return Ok(None);
    }
    let entry = match session.entry {
        Entry::Web => "web",
        Entry::Mcp => "mcp",
        Entry::Worker => "worker",
    };
    let action = match operation {
        Operation::ReadWork => "read_work",
        Operation::SaveDraft => "save_draft",
        Operation::RequestResearch => "request_research",
        _ => return Ok(None),
    };
    // 探索の読み書きは専用の Web 入口に限る。三業務の下書き保存には渡さない。
    let (name, requested_purpose) = if scope.purpose == Purpose::Exploration {
        if session.entry != Entry::Web
            || !matches!(operation, Operation::ReadWork | Operation::SaveDraft)
        {
            return Ok(None);
        }
        ("exploration", policy::Purpose::Exploration)
    } else {
        purpose(scope.purpose)?
    };
    let work = uuid(scope.work_id);
    let actor = Uuid::from_u128(session.actor_id.get());
    let business = Uuid::from_u128(session.selected_business_id.get());
    let row = if let Some(issuance) = ctx.issuance {
        tx.query_one(
            "SELECT strait_lab.begin_mcp($1,$2,$3,$4,$5,$6)",
            &[&issuance, &actor, &business, &name, &work, &action],
        )
        .await
    } else {
        tx.query_one(
            "SELECT strait.begin_access($1,$2,$6,$3,$4,$5)",
            &[&actor, &business, &work, &entry, &action, &name],
        )
        .await
    };
    let allowed: bool = row
        .and_then(|row| row.try_get(0))
        .map_err(|_| Unavailable)?;
    let requested = policy::WorkScope {
        business_id: NonZeroU128::new(uuid(scope.business_id).as_u128()).ok_or(Denied)?,
        purpose: requested_purpose,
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
    let check = if ctx.issuance.is_some() {
        policy::authorize_issued_mcp
    } else {
        policy::authorize
    };
    Ok(grant.filter(|g| check(session, requested, operation, Some(*g)).is_ok()))
}

pub(super) async fn key_used(tx: &Transaction<'_>, id: Id) -> Result<bool, ErrorCode> {
    tx.query_one("SELECT strait.save_key_used($1)", &[&uuid(id)])
        .await
        .and_then(|r| r.try_get(0))
        .map_err(|_| Unavailable)
}

pub(super) struct Write<'a> {
    pub scope: WorkScope,
    pub request_id: Id,
    pub artifact_id: Id,
    pub revision: Revision,
    pub run: Uuid,
    pub kind: &'a str,
    pub content: serde_json::Value,
    pub sources: &'a [SourceRef],
}

impl Write<'_> {
    // 同時に同じ版または同じ要求IDを確定した相手がいれば、取引ごと戻して読み直す。
    pub async fn insert(self, tx: &Transaction<'_>) -> Result<bool, ErrorCode> {
        let refs = serde_json::to_value(self.sources).map_err(|_| Unavailable)?;
        match tx
            .execute(
                include_str!("sales/save.sql"),
                &[
                    &uuid(self.scope.business_id),
                    &uuid(self.scope.work_id),
                    &uuid(self.artifact_id),
                    &i32::from(self.revision),
                    &self.run,
                    &self.content,
                    &uuid(self.request_id),
                    &purpose(self.scope.purpose)?.0,
                    &self.kind,
                    &refs,
                ],
            )
            .await
        {
            Ok(1) => Ok(true),
            Err(e) if e.code() == Some(&SqlState::UNIQUE_VIOLATION) => Ok(false),
            _ => Err(Unavailable),
        }
    }
}
