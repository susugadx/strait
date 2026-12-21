use strait_contract::{ErrorCode, Id, Request};
use tokio_postgres::{Transaction, error::SqlState};
use uuid::Uuid;

use super::{Conflict, Denied, Unavailable};

// 受付だけを行う。入力は共通契約を通した値に限り、接続側の主体や設定を含めない。
pub(super) async fn submit(tx: &Transaction<'_>, request: &Request) -> Result<Id, ErrorCode> {
    let input = serde_json::to_value(request).map_err(|_| Unavailable)?;
    let accepted: Option<Uuid> = tx
        .query_one("SELECT strait_lab.request_research($1)", &[&input])
        .await
        .and_then(|row| row.try_get(0))
        .map_err(|error| match error.code() {
            Some(&SqlState::RAISE_EXCEPTION) => Conflict,
            Some(&SqlState::INSUFFICIENT_PRIVILEGE)
            | Some(&SqlState::UNDEFINED_FUNCTION)
            | Some(&SqlState::INVALID_SCHEMA_NAME) => Denied,
            _ => Unavailable,
        })?;
    Id::try_from(accepted.ok_or(Denied)?.to_string()).map_err(|_| Denied)
}
