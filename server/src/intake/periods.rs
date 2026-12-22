//! 架空施設の受付履歴。仕事や期間をファイルから登録することはできない。
use super::{db_error, object, publication, restore};
use serde::Deserialize;
use serde_json::{Value, json, value::RawValue};
use strait_contract::{
    ErrorCode::{self, Denied, InvalidInput, Unavailable},
    Id, WorkScope,
};
use strait_intake::{Current, Definition, Metric, history};
use time::format_description::well_known::Rfc3339;
use tokio_postgres::Transaction;

pub(super) fn plan() -> Result<Vec<Definition>, ErrorCode> {
    let id =
        |n: u16| Id::try_from(format!("00000000-0000-4000-8000-{n:012x}")).map_err(|_| Unavailable);
    (0..12)
        .map(|i| {
            let period = serde_json::from_value(json!({
                "start_at": format!("2026-11-{:02}T00:00:00+09:00", i+1),
                "end_at": format!("2026-11-{:02}T00:00:00+09:00", i+2),
                "time_zone":"+09:00"
            }))
            .map_err(|_| Unavailable)?;
            Ok(Definition {
                source_id: id(0x710 + i)?,
                subject_id: id(0x701)?,
                period,
                usage_terms_id: id(0x706)?,
                metric: Metric::Receptions,
            })
        })
        .collect()
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Read<'a> {
    operation: String,
    #[serde(borrow)]
    scope: &'a RawValue,
}

pub(super) fn read_scope(input: &str) -> Result<WorkScope, ErrorCode> {
    let read: Read<'_> = object(input)?;
    if read.operation != "read_history" {
        return Err(InvalidInput);
    }
    object(read.scope.get())
}

pub(super) async fn read(tx: &Transaction<'_>, scope: WorkScope) -> Result<Value, ErrorCode> {
    let row = tx
        .query_opt(
            "SELECT generation, checkpoint FROM strait_lab.intake_history()",
            &[],
        )
        .await
        .map_err(super::grant_error)?
        .ok_or(Denied)?;
    let generation: i64 = row.try_get(0).map_err(db_error)?;
    let saved: Option<&[u8]> = row.try_get(1).map_err(db_error)?;
    let definitions = plan()?;
    let intake = restore(scope, &definitions, generation, saved)?;
    let mut periods = Vec::new();
    for item in history::current(&intake, scope, &definitions).map_err(|_| Unavailable)? {
        let mut value =
            json!({"source_id": item.definition.source_id, "period": item.definition.period});
        value["state"] = match item.current {
            Current::Empty => json!("empty"),
            Current::Held { .. } => json!("held"),
            Current::Available(entry) => {
                let mut detail = publication::detail(entry);
                detail["acquired_at"] = Value::String(
                    entry
                        .acquired_at
                        .checked_utc()
                        .ok_or(Unavailable)?
                        .format(&Rfc3339)
                        .map_err(|_| Unavailable)?,
                );
                value["detail"] = detail;
                json!("available")
            }
        };
        periods.push(value);
    }
    Ok(json!({"status":"ok","result":{
        "operation":"read_history", "scope":scope, "generation":generation.to_string(), "periods":periods
    }}))
}
