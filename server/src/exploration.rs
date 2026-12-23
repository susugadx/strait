//! 隔離した Web の仕事に、事業を決める前の比較と試験結果を追記する。
use crate::{
    access::{authorized, key_used, uuid},
    local::{Context, connect},
};
use serde::Deserialize;
use serde_json::{Value, json};
use strait_contract::{
    ErrorCode::{self, Conflict, Denied, InvalidInput, Unavailable},
    Id, Purpose, Request, Revision, WorkScope,
    exploration::{Record, SourceRevision, Update},
};
use strait_policy::{Entry, Operation};
use tokio_postgres::{Transaction, error::SqlState};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Save {
    operation: String,
    scope: WorkScope,
    request_id: Id,
    record: Record,
}

fn parse(scope: WorkScope, input: &[u8]) -> Result<Option<Save>, ErrorCode> {
    // 形だけを先に確認する。重複キーを検出するため、契約型には元の入力を渡す。
    let raw: Value = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
    if raw["operation"] == "read_work" {
        if Request::from_json(input)?.scope() != scope {
            return Err(Denied);
        }
        return Ok(None);
    }
    if !raw["scope"].is_object() {
        return Err(InvalidInput);
    }
    let edit: Save = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
    if edit.operation != "save_draft" {
        return Err(InvalidInput);
    }
    if edit.scope != scope || edit.record.scope() != scope {
        return Err(Denied);
    }
    Ok(Some(edit))
}

#[derive(Deserialize)]
struct Snapshot {
    revision: Revision,
    record: Record,
}

#[derive(Deserialize)]
struct Receipt {
    revision: Revision,
    original: Record,
    confirmed: Record,
}

#[derive(Deserialize)]
struct State {
    latest: Option<Snapshot>,
    receipt: Option<Receipt>,
    sources: Vec<SourceRevision>,
}

impl State {
    async fn load(
        tx: &Transaction<'_>,
        edit: Option<&Save>,
        incoming: &Option<Value>,
    ) -> Result<Self, ErrorCode> {
        let request_id = edit.map(|e| uuid(e.request_id));
        let value: Option<Value> = tx
            .query_one(
                "SELECT strait_lab.exploration_state($1,$2)",
                &[&request_id, incoming],
            )
            .await
            .and_then(|row| row.try_get(0))
            .map_err(|_| Unavailable)?;
        serde_json::from_value(value.ok_or(Denied)?).map_err(|_| Denied)
    }

    fn read(self, scope: WorkScope) -> Result<Value, ErrorCode> {
        let mut revision = None;
        let mut record = None;
        if let Some(saved) = self.latest {
            saved
                .record
                .validate_for_work(scope, self.sources.iter().map(|s| (scope, s)))?;
            revision = Some(saved.revision);
            record = Some(saved.record);
        }
        Ok(json!({
            "operation":"read_work", "scope":scope, "revision":revision, "record":record
        }))
    }

    async fn save(
        self,
        tx: &Transaction<'_>,
        edit: Save,
        incoming: Value,
    ) -> Result<Revision, ErrorCode> {
        let scope = edit.scope;
        let allowed = || self.sources.iter().map(|s| (scope, s));
        if let Some(mut receipt) = self.receipt {
            // 同じ要求だけは、追記済みの最新版ではなく当時の確定版と照合する。
            let latest = self.latest.ok_or(Denied)?;
            latest.record.validate_for_work(scope, allowed())?;
            edit.record.validate_for_work(scope, allowed())?;
            // 同じ瞬間でも保存済みの時差を変えた再送は別の記録になる。
            if serde_json::to_value(&receipt.original).map_err(|_| Unavailable)? != incoming {
                return Err(Conflict);
            }
            if receipt
                .confirmed
                .append_snapshot(scope, allowed(), receipt.original)?
                != Update::Unchanged
            {
                return Err(Denied);
            }
            return Ok(receipt.revision);
        }
        if key_used(tx, edit.request_id).await? {
            return Err(Conflict);
        }

        let (base, appended) = if let Some(mut latest) = self.latest {
            let update = latest
                .record
                .append_snapshot(scope, allowed(), edit.record)?;
            let changed = (update == Update::Appended).then_some(latest.record);
            (i32::from(latest.revision), changed)
        } else {
            edit.record.validate_for_work(scope, allowed())?;
            (0, Some(edit.record))
        };
        let expected = base
            .checked_add(i32::from(appended.is_some()))
            .ok_or(Conflict)?;
        let appended = appended
            .map(serde_json::to_value)
            .transpose()
            .map_err(|_| Unavailable)?;
        let revision: Option<i32> = tx
            .query_one(
                "SELECT strait_lab.save_exploration($1,$2,$3,$4)",
                &[&uuid(edit.request_id), &incoming, &base, &appended],
            )
            .await
            .and_then(|row| row.try_get(0))
            .map_err(|e| match e.code() {
                Some(&SqlState::UNIQUE_VIOLATION) | Some(&SqlState::RAISE_EXCEPTION) => Conflict,
                _ => Unavailable,
            })?;
        if revision != Some(expected) {
            return Err(Denied);
        }
        Revision::try_from(expected).map_err(|_| Unavailable)
    }
}

pub(super) async fn execute(ctx: &Context, input: &[u8]) -> Result<Value, ErrorCode> {
    let scope = ctx.scope;
    if ctx.session.entry != Entry::Web || scope.purpose != Purpose::Exploration {
        return Err(Denied);
    }
    let edit = parse(scope, input)?;
    let incoming = edit
        .as_ref()
        .map(|e| serde_json::to_value(&e.record))
        .transpose()
        .map_err(|_| Unavailable)?;
    let mut client = connect().await?;
    let tx = client.transaction().await.map_err(|_| Unavailable)?;
    if !authorized(&tx, ctx, scope, Operation::ReadWork).await?
        || (edit.is_some() && !authorized(&tx, ctx, scope, Operation::SaveDraft).await?)
    {
        tx.commit().await.map_err(|_| Unavailable)?;
        return Err(Denied);
    }
    let state = State::load(&tx, edit.as_ref(), &incoming).await?;
    let result = if let Some(edit) = edit {
        let request_id = edit.request_id;
        let revision = state.save(&tx, edit, incoming.ok_or(Unavailable)?).await?;
        json!({
            "operation":"save_draft", "scope":scope, "request_id":request_id, "revision":revision
        })
    } else {
        state.read(scope)?
    };
    tx.commit().await.map_err(|_| Unavailable)?;
    Ok(json!({"status":"ok","result":result}))
}
