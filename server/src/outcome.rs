//! 実施済みの施策について隔離 DB に手動の観測結果を追記する。
use crate::{
    access::{authorized, uuid},
    folio,
    local::{Context, connect},
};
use serde::Deserialize;
use serde_json::{Value, json};
use strait_contract::{
    ErrorCode::{self, Conflict, Denied, InvalidInput, Unavailable},
    Id, Period, Purpose, Revision, Text, Timestamp, WorkScope,
};
use strait_policy::{Entry, Operation};
use time::{UtcOffset, format_description::well_known::Rfc3339};
use tokio_postgres::error::SqlState;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Record {
    operation: String,
    scope: WorkScope,
    request_id: Id,
    implementation_id: Id,
    outcome_id: Id,
    expected_revision: i32,
    metric: String,
    period: Period,
    observation_status: String,
    #[serde(deserialize_with = "Option::deserialize")]
    finality: Option<String>,
    #[serde(deserialize_with = "Option::deserialize")]
    value: Option<i32>,
    note: Text,
}

impl Record {
    fn parse(input: &[u8]) -> Result<Self, ErrorCode> {
        let raw: Value = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
        if !raw.is_object() || !raw["scope"].is_object() || !raw["period"].is_object() {
            return Err(InvalidInput);
        }
        // 元のバイト列から読み直し、入力内の重複キーを検出する。
        let data: Self = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
        let valid_observation = matches!(
            (
                data.observation_status.as_str(),
                data.finality.as_deref(),
                data.value,
            ),
            (
                "observed",
                Some("provisional" | "final"),
                Some(0..=i32::MAX)
            ) | ("not_collected" | "failed" | "missing", None, None)
        );
        if data.operation != "record_outcome"
            || data.expected_revision < 0
            || !matches!(data.metric.as_str(), "receptions" | "visits")
            || !valid_observation
            || data.note.as_str().chars().count() > 2000
        {
            return Err(InvalidInput);
        }
        Ok(data)
    }
}

fn utc(timestamp: Timestamp) -> Result<String, ErrorCode> {
    timestamp
        .as_datetime()
        .checked_to_offset(UtcOffset::UTC)
        .filter(|dt| (1..=9999).contains(&dt.year()))
        .ok_or(InvalidInput)?
        .format(&Rfc3339)
        .map_err(|_| InvalidInput)
}

pub(super) async fn execute(ctx: &Context, input: &[u8]) -> Result<Value, ErrorCode> {
    let data = Record::parse(input)?;
    let start = utc(data.period.start_at())?;
    let end = utc(data.period.end_at())?;
    if ctx.session.entry != Entry::Web
        || !matches!(
            ctx.scope.purpose,
            Purpose::Acquisition | Purpose::ClientOperations
        )
        || data.scope != ctx.scope
    {
        return Err(Denied);
    }
    let zone = serde_json::to_value(data.period.time_zone()).map_err(|_| Unavailable)?;
    let zone = zone.as_str().ok_or(Unavailable)?;
    let amount = data.value.map(i64::from);
    let mut client = connect().await?;
    let tx = client.transaction().await.map_err(|_| Unavailable)?;
    if !authorized(&tx, ctx, ctx.scope, Operation::ReadWork).await? {
        tx.commit().await.map_err(|_| Unavailable)?;
        return Err(Denied);
    }
    // 専用の追記許可、実施日時、直前版と再送は DB の受付で照合する。
    let receipt: Option<i64> = tx
        .query_one(
            "SELECT strait_lab.record_outcome($1,$2,$3,$4,$5,$6::text::timestamptz,$7::text::timestamptz,$8,$9,$10,$11,$12)",
            &[
                &uuid(data.request_id),
                &uuid(data.implementation_id),
                &uuid(data.outcome_id),
                &data.expected_revision,
                &data.metric,
                &start,
                &end,
                &zone,
                &data.observation_status,
                &data.finality,
                &amount,
                &data.note.as_str(),
            ],
        )
        .await
        .and_then(|row| row.try_get(0))
        .map_err(|error| match error.code() {
            Some(&SqlState::RAISE_EXCEPTION) => Conflict,
            _ => Unavailable,
        })?;

    let Some(receipt) = receipt else {
        tx.commit().await.map_err(|_| Unavailable)?;
        return Err(Denied);
    };
    // 再送時も受付が指す実施の原稿・報告版と、現在の資料を同じ取引で検査する。
    let saved = tx
        .query_opt(
            "SELECT a.artifact_id, a.revision, o.revision
             FROM strait_lab.outcome_events o
             JOIN strait_lab.action_events a USING (business_id,purpose,work_id,implementation_id)
             WHERE o.event_id = $1 AND a.disposition = 'accepted'",
            &[&receipt],
        )
        .await
        .map_err(|_| Unavailable)?
        .ok_or(Denied)?;
    let artifact_id = saved.try_get::<_, Uuid>(0).map_err(|_| Unavailable)?;
    let artifact_id = Id::try_from(artifact_id.to_string()).map_err(|_| Denied)?;
    let artifact_revision = saved.try_get::<_, i32>(1).map_err(|_| Unavailable)?;
    let artifact_revision = Revision::try_from(artifact_revision).map_err(|_| Denied)?;
    let revision = saved.try_get::<_, i32>(2).map_err(|_| Unavailable)?;
    let revision = Revision::try_from(revision).map_err(|_| Denied)?;
    folio::check_action_target(&tx, ctx.scope, artifact_id, artifact_revision).await?;
    tx.commit().await.map_err(|_| Unavailable)?;
    Ok(json!({"status":"ok","result":{
        "operation":"record_outcome","scope":ctx.scope,"request_id":data.request_id,
        "implementation_id":data.implementation_id,"outcome_id":data.outcome_id,"revision":revision
    }}))
}
