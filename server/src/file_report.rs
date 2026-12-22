//! 隔離した自社集客の Web で、指定した媒体の保存版だけを読む。
mod document;

use crate::{
    access::{authorized, uuid},
    local::{Context, connect},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{env, time::Duration};
use strait_contract::{
    ErrorCode::{self, Denied, InvalidInput, Unavailable},
    Id, Purpose, Response, Revision, WorkScope,
};
use strait_policy::{Entry, Operation};

#[derive(Clone, Copy, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Medium {
    SearchConsole,
    Ga4,
}

impl Medium {
    fn settings(self) -> (&'static str, &'static str) {
        match self {
            Self::SearchConsole => ("search_console", "STRAIT_FILE_SEARCH"),
            Self::Ga4 => ("ga4", "STRAIT_FILE_VIEWS"),
        }
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Lookup {
    operation: String,
    scope: WorkScope,
    medium: Medium,
    #[serde(skip_serializing_if = "Option::is_none")]
    revision: Option<Revision>,
}

impl Lookup {
    fn parse(input: &[u8]) -> Result<Self, ErrorCode> {
        let data: Self = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
        if data.operation != "read_file_report" || !matches_input(input, &data) {
            return Err(InvalidInput);
        }
        Ok(data)
    }
}

// 型への直接の読込で重複キーを拒否し、再構成で変わる配列形式や省略と null の混同も拒否する。
fn matches_input(input: &[u8], data: &impl Serialize) -> bool {
    let Ok(original) = serde_json::from_slice::<Value>(input) else {
        return false;
    };
    serde_json::to_value(data).is_ok_and(|normalized| normalized == original)
}

fn binding(value: &str) -> Option<(Id, i64)> {
    let (source, number) = value.split_once(':')?;
    let permission = number.parse::<i64>().ok()?;
    if permission <= 0 || permission.to_string() != number {
        return None;
    }
    Some((Id::try_from(source.to_owned()).ok()?, permission))
}

// 版選択は追加許可を確認する DB 関数内で行う。選択後に不一致でも他の版を探さない。
const READ: &str = r#"
    SELECT revision, property_id,
           to_char(period_start, 'YYYY-MM-DD') AS period_start,
           to_char(period_end, 'YYYY-MM-DD') AS period_end,
           to_char(acquired_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS acquired_at,
           to_char(available_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS available_at,
           payload
    FROM strait_lab.read_file_report($1, $2, clock_timestamp(), $3)
    WHERE source_id = $1 AND medium = $4 AND ($3 IS NULL OR revision = $3)
      AND period_start >= DATE '0001-01-01' AND period_end <= DATE '9999-12-31'
      AND period_end - period_start BETWEEN 0 AND 3659
      AND (acquired_at AT TIME ZONE 'UTC')::date > period_end
      AND acquired_at <= available_at AND (available_at AT TIME ZONE 'UTC')::date <= DATE '9999-12-31'
      AND char_length(property_id) BETWEEN 1 AND 256 AND octet_length(payload) <= $5
"#;

async fn read(input: &[u8]) -> Result<Value, ErrorCode> {
    let request = Lookup::parse(input)?;
    let ctx = Context::load(Entry::Web)?;
    if request.scope.purpose != Purpose::Acquisition || request.scope != ctx.scope {
        return Err(Denied);
    }
    let mut client = connect().await?;
    let tx = client.transaction().await.map_err(|_| Unavailable)?;
    if !authorized(&tx, &ctx, request.scope, Operation::ReadWork).await? {
        tx.commit().await.map_err(|_| Unavailable)?;
        return Err(Denied);
    }
    let (medium, key) = request.medium.settings();
    let Some((source_id, permission)) = env::var(key).ok().and_then(|value| binding(&value)) else {
        tx.commit().await.map_err(|_| Unavailable)?;
        return Err(Unavailable);
    };
    let revision = request.revision.map(i32::from);
    let row = tx
        .query_opt(
            READ,
            &[
                &uuid(source_id),
                &permission,
                &revision,
                &medium,
                &document::MAX_BYTES,
            ],
        )
        .await
        .map_err(|_| Unavailable)?;
    tx.commit().await.map_err(|_| Unavailable)?;
    let row = row.ok_or(Unavailable)?;
    let version = document::Version {
        source_id,
        medium: request.medium,
        revision: row.try_get("revision").map_err(|_| Unavailable)?,
        property_id: row.try_get("property_id").map_err(|_| Unavailable)?,
        period_start: row.try_get("period_start").map_err(|_| Unavailable)?,
        period_end: row.try_get("period_end").map_err(|_| Unavailable)?,
    };
    let payload: &[u8] = row.try_get("payload").map_err(|_| Unavailable)?;
    let report = version.check(payload).ok_or(Unavailable)?;
    let acquired_at: &str = row.try_get("acquired_at").map_err(|_| Unavailable)?;
    let available_at: &str = row.try_get("available_at").map_err(|_| Unavailable)?;
    Ok(json!({"status":"ok","result":{
        "operation":"read_file_report","scope":request.scope,"report":report,
        "acquired_at":acquired_at,"available_at":available_at
    }}))
}

pub async fn web_file_report(input: &[u8]) -> Value {
    tokio::time::timeout(Duration::from_secs(12), read(input))
        .await
        .unwrap_or(Err(Unavailable))
        .unwrap_or_else(|code| json!(Response::Error { code }))
}

#[cfg(test)]
mod tests {
    use super::*;

    const SOURCE: &str = "00000000-0000-4000-8000-00000000000a";

    #[test]
    fn only_owner_settings_supply_the_binding() {
        assert_eq!(binding(&format!("{SOURCE}:1")).unwrap().1, 1);
        for number in ["", "0", "+1", "01", "-1", "1:2", "9223372036854775808"] {
            assert!(binding(&format!("{SOURCE}:{number}")).is_none());
        }
        assert!(binding(&format!("{}:1", SOURCE.to_uppercase())).is_none());
        assert!(binding("00000000-0000-0000-0000-000000000000:1").is_none());
    }

    #[test]
    fn omission_selects_latest_but_null_and_extra_fields_are_invalid() {
        let mut body = json!({"operation":"read_file_report","medium":"ga4",
            "scope":{"business_id":SOURCE,"purpose":"acquisition","work_id":SOURCE}});
        let parse = |v: &Value| Lookup::parse(&serde_json::to_vec(v).unwrap());
        assert!(parse(&body).unwrap().revision.is_none());
        for invalid in [json!(null), json!(0), json!(2147483648_i64), json!("1")] {
            body["revision"] = invalid;
            assert!(parse(&body).is_err());
        }
        body["revision"] = json!(1);
        assert_eq!(parse(&body).unwrap().revision.map(i32::from), Some(1));
        body["permission_id"] = json!(1);
        assert!(parse(&body).is_err());
    }
}
