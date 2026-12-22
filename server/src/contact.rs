//! ローカルの結果記録。送信処理を持たず、記録は下書きの版にひも付ける。
use crate::{
    access,
    local::{Context, connect},
};
use serde::Deserialize;
use serde_json::{Value, json};
use strait_contract::{
    ErrorCode::{self, Conflict, Denied, InvalidInput, Unavailable},
    Id, Revision, WorkScope,
};
use strait_policy::{Entry, Operation};
use tokio_postgres::{Transaction, error::SqlState};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(tag = "operation", rename_all = "snake_case", deny_unknown_fields)]
enum Action {
    ListContacts {
        scope: WorkScope,
    },
    RecordContact {
        scope: WorkScope,
        request_id: Id,
        artifact_id: Id,
        revision: Revision,
        kind: String,
        note: String,
    },
}

impl Action {
    fn parse(input: &[u8]) -> Result<Self, ErrorCode> {
        // 配列で構造体の位置を指定する形式は受け付けない。
        let value: Value = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
        if !value.is_object() || !value["scope"].is_object() {
            return Err(InvalidInput);
        }
        let action: Self = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
        if let Self::RecordContact { kind, note, .. } = &action
            && (!matches!(kind.as_str(), "contacted" | "no_reply" | "replied" | "lost")
                || note.chars().count() > 2000
                || note.contains('\0'))
        {
            return Err(InvalidInput);
        }
        Ok(action)
    }
    fn scope(&self) -> WorkScope {
        match self {
            Self::ListContacts { scope } | Self::RecordContact { scope, .. } => *scope,
        }
    }
}

pub(super) async fn check_read(tx: &Transaction<'_>, ctx: &Context) -> Result<bool, ErrorCode> {
    if ctx.session.entry != Entry::Web {
        return Err(Denied);
    }
    access::authorized(tx, ctx, ctx.scope, Operation::ReadWork).await
}

pub(super) async fn execute(ctx: &Context, input: &[u8]) -> Result<Value, ErrorCode> {
    let action = Action::parse(input)?;
    if ctx.scope.purpose != strait_contract::Purpose::Sales || action.scope() != ctx.scope {
        return Err(Denied);
    }
    let mut client = connect().await?;
    let tx = client.transaction().await.map_err(|_| Unavailable)?;
    let allowed = match ctx.session.entry {
        Entry::Web => check_read(&tx, ctx).await?,
        Entry::Mcp if ctx.may_record_contact && matches!(action, Action::RecordContact { .. }) => {
            // 同じ取引で発行番号を保持し、追記関数でその接続の追加許可を検査する。
            access::authorized(&tx, ctx, ctx.scope, Operation::ReadWork).await?
        }
        _ => false,
    };
    if !allowed {
        tx.commit().await.map_err(|_| Unavailable)?;
        return Err(Denied);
    }
    if let Action::RecordContact {
        request_id,
        artifact_id,
        revision,
        kind,
        note,
        ..
    } = action
    {
        let recorded: Option<i64> = tx
            .query_one(
                "SELECT strait_lab.record_contact($1,$2,$3,$4,$5)",
                &[
                    &access::uuid(request_id),
                    &access::uuid(artifact_id),
                    &i32::from(revision),
                    &kind,
                    &note,
                ],
            )
            .await
            .and_then(|r| r.try_get(0))
            .map_err(|e| match e.code() {
                Some(&SqlState::UNIQUE_VIOLATION) | Some(&SqlState::RAISE_EXCEPTION) => Conflict,
                _ => Unavailable,
            })?;
        if recorded.is_none() {
            tx.commit().await.map_err(|_| Unavailable)?;
            return Err(Denied);
        }
        if ctx.session.entry == Entry::Mcp {
            // 結果の追記で、他の版を含む接触履歴を接続先に渡さない。
            tx.commit().await.map_err(|_| Unavailable)?;
            return Ok(json!({"status":"ok","result":{"recorded":true}}));
        }
    }
    // 再送のときも、表示を古い履歴で上書きしないよう最新まで返す。
    let events: Value = tx
        .query_one(
            "SELECT COALESCE(jsonb_agg(jsonb_build_object(
            'artifact_id',artifact_id,'revision',revision,'kind',kind,'note',note,
            'recorded_at', recorded_at::timestamptz) ORDER BY event_id),'[]'::jsonb)
         FROM strait_lab.contact_events
         WHERE business_id=$1 AND purpose='sales' AND work_id=$2",
            &[
                &Uuid::from_u128(ctx.session.selected_business_id.get()),
                &access::uuid(ctx.scope.work_id),
            ],
        )
        .await
        .and_then(|r| r.try_get(0))
        .map_err(|_| Unavailable)?;
    tx.commit().await.map_err(|_| Unavailable)?;
    Ok(json!({"status":"ok","result":{"events":events}}))
}
