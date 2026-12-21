//! 保存済みの原稿・報告について人が行った判断だけを追記する。
use crate::{
    access::{authorized, uuid},
    folio,
    local::{Context, connect},
};
use serde::Deserialize;
use serde_json::{Value, json};
use strait_contract::{
    ErrorCode::{self, Conflict, Denied, InvalidInput, Unavailable},
    Id, Purpose, Revision, Text, Timestamp, WorkScope,
};
use strait_policy::{Entry, Operation};
use time::{UtcOffset, format_description::well_known::Rfc3339};
use tokio_postgres::error::SqlState;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Record {
    operation: String,
    scope: WorkScope,
    request_id: Id,
    artifact_id: Id,
    revision: Revision,
    action_id: Id,
    disposition: String,
    note: Text,
    // 日時がない場合も null を明示する。省略による入力漏れを拒否する。
    #[serde(deserialize_with = "Option::deserialize")]
    performed_at: Option<Timestamp>,
    #[serde(deserialize_with = "Option::deserialize")]
    review_at: Option<Timestamp>,
}

impl Record {
    fn parse(input: &[u8]) -> Result<Self, ErrorCode> {
        let raw: Value = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
        if !raw.is_object() || !raw["scope"].is_object() {
            return Err(InvalidInput);
        }
        // 元のバイト列から読み直し、入力内の重複キーを検出する。
        let data: Self = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
        if data.operation != "record_action"
            || !matches!(
                data.disposition.as_str(),
                "deferred" | "accepted" | "rejected"
            )
            || data.note.as_str().chars().count() > 2000
        {
            return Err(InvalidInput);
        }
        Ok(data)
    }
}

fn utc(value: Option<Timestamp>) -> Result<Option<String>, ErrorCode> {
    // DB から UTC で読み戻すときにも共通日時の年の範囲に収める。
    value
        .map(|t| {
            t.as_datetime()
                .checked_to_offset(UtcOffset::UTC)
                .filter(|dt| (1..=9999).contains(&dt.year()))
                .ok_or(InvalidInput)?
                .format(&Rfc3339)
                .map_err(|_| InvalidInput)
        })
        .transpose()
}

pub(super) async fn execute(ctx: &Context, input: &[u8]) -> Result<Value, ErrorCode> {
    let data = Record::parse(input)?;
    if ctx.session.entry != Entry::Web
        || !matches!(
            ctx.scope.purpose,
            Purpose::Acquisition | Purpose::ClientOperations
        )
        || data.scope != ctx.scope
    {
        return Err(Denied);
    }
    let performed = utc(data.performed_at)?;
    let review = utc(data.review_at)?;
    let mut client = connect().await?;
    let tx = client.transaction().await.map_err(|_| Unavailable)?;
    if !authorized(&tx, ctx.session, ctx.scope, Operation::ReadWork).await? {
        tx.commit().await.map_err(|_| Unavailable)?;
        return Err(Denied);
    }
    // 追記許可・判断の遷移・再送は DB で同じ仕事への記録を直列化して照合する。
    let receipt: Option<i64> = tx
        .query_one(
            "SELECT strait_lab.record_action($1,$2,$3,$4,$5,$6,$7::text::timestamptz,$8::text::timestamptz)",
            &[
                &uuid(data.request_id),
                &uuid(data.artifact_id),
                &i32::from(data.revision),
                &uuid(data.action_id),
                &data.disposition,
                &data.note.as_str(),
                &performed,
                &review,
            ],
        )
        .await
        .and_then(|row| row.try_get(0))
        .map_err(|error| match error.code() {
            Some(&SqlState::RAISE_EXCEPTION) => Conflict,
            _ => Unavailable,
        })?;
    // 競合判定後、同じ取引で引用と保存版を検査する。読めない記録は確定しない。
    if receipt.is_some() {
        folio::check_action_target(&tx, ctx.scope, data.artifact_id, data.revision).await?;
    }
    tx.commit().await.map_err(|_| Unavailable)?;
    receipt.ok_or(Denied)?;
    Ok(json!({"status":"ok","result":{
        "operation":"record_action","scope":ctx.scope,"request_id":data.request_id,
        "artifact_id":data.artifact_id,"revision":data.revision,"action_id":data.action_id
    }}))
}
