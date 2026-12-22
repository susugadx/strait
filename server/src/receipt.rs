//! Web で受け付けた営業の内部処理を、受付本人が一件ずつ照会する。
use crate::{
    access::{begin_research, uuid},
    local::{Context, connect},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::time::Duration;
use strait_contract::{
    ErrorCode::{self, Denied, InvalidInput, Unavailable},
    Id, Purpose, Response, WorkScope,
};
use strait_policy::Entry;
use tokio_postgres::error::SqlState;

#[derive(Deserialize)]
#[serde(tag = "operation", rename_all = "snake_case", deny_unknown_fields)]
enum Lookup {
    ReadResearch { scope: WorkScope, run_id: Id },
}

async fn read(input: &[u8]) -> Result<Value, ErrorCode> {
    let body: Value = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
    if !body.is_object() || !body["scope"].is_object() {
        return Err(InvalidInput);
    }
    let Lookup::ReadResearch { scope, run_id } =
        serde_json::from_slice(input).map_err(|_| InvalidInput)?;
    let ctx = Context::load(Entry::Web)?;
    if scope.purpose != Purpose::Sales || scope != ctx.scope {
        return Err(Denied);
    }

    let mut client = connect().await?;
    let tx = begin_research(&mut client, &ctx).await?;
    let receipt: Option<Value> = tx
        .query_one("SELECT strait_lab.research_receipt($1)", &[&uuid(run_id)])
        .await
        .and_then(|row| row.try_get(0))
        .map_err(|err| match err.code() {
            Some(&SqlState::UNDEFINED_FUNCTION)
            | Some(&SqlState::INVALID_SCHEMA_NAME)
            | Some(&SqlState::INSUFFICIENT_PRIVILEGE) => Denied,
            _ => Unavailable,
        })?;
    tx.commit().await.map_err(|_| Unavailable)?;

    // 予約の世代や発行番号など、内部情報を応答に混ぜない。
    let receipt = receipt.ok_or(Denied)?;
    let mut result = json!({"operation":"read_research","scope":scope,"run_id":run_id});
    match receipt["state"].as_str() {
        Some("pending" | "leased" | "unknown") => {}
        Some("done")
            if receipt["candidate_count"].as_u64() == Some(2)
                && matches!(receipt["source_count"].as_u64(), Some(1 | 2)) =>
        {
            result["candidate_count"] = receipt["candidate_count"].clone();
            result["source_count"] = receipt["source_count"].clone();
        }
        _ => return Err(Denied),
    }
    result["state"] = receipt["state"].clone();
    Ok(json!({"status":"ok","result":result}))
}

pub async fn web_receipt(input: &[u8]) -> Value {
    tokio::time::timeout(Duration::from_secs(12), read(input))
        .await
        .unwrap_or(Err(Unavailable))
        .unwrap_or_else(|code| json!(Response::Error { code }))
}
