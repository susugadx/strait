//! 手元の明細を受領する。集計の発行には追加の許可が必要になる。
mod periods;
mod publication;

use crate::{
    access::{authorized, uuid},
    local::{Context, connect},
};
use serde::Deserialize;
use serde_json::{Value, json, value::RawValue};
use strait_contract::{
    ErrorCode::{self, Conflict, Denied, InvalidInput, Unavailable},
    Id, Period, Purpose, WorkScope,
};
use strait_intake::{Current, Decision, Definition, Error, Intake, Metric, checkpoint, history};
use strait_policy::{Entry, Operation};
use tokio_postgres::error::SqlState;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Import<'a> {
    #[serde(rename = "operation")]
    _operation: String,
    #[serde(borrow)]
    scope: &'a RawValue,
    request_id: Id,
    expected: Expected,
    // 行の重複キーや不正な値を捨てず、正常な行と一緒に判定する。
    #[serde(borrow)]
    file: &'a RawValue,
}

#[derive(Deserialize)]
struct FileTarget<'a> {
    #[serde(borrow)]
    scope: &'a RawValue,
}

fn object<'a, T: Deserialize<'a>>(text: &'a str) -> Result<T, ErrorCode> {
    if !text.trim_start().starts_with('{') {
        return Err(InvalidInput);
    }
    serde_json::from_str(text).map_err(|_| InvalidInput)
}

// 専用の取込許可は、架空の後期報告に使うこの二つの出典だけを対象とする。
fn plan() -> Result<[Definition; 2], ErrorCode> {
    let id =
        |n: u16| Id::try_from(format!("00000000-0000-4000-8000-{n:012x}")).map_err(|_| Unavailable);
    let period: Period = serde_json::from_value(json!({
        "start_at": "2026-12-08T00:00:00+09:00",
        "end_at": "2026-12-15T00:00:00+09:00",
        "time_zone": "+09:00"
    }))
    .map_err(|_| Unavailable)?;
    let cost = Definition {
        source_id: id(0x304)?,
        subject_id: id(0x301)?,
        period,
        usage_terms_id: id(0x306)?,
        metric: Metric::Cost,
    };
    Ok([
        cost,
        Definition {
            source_id: id(0x305)?,
            metric: Metric::Receptions,
            ..cost
        },
    ])
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Expected {
    Report(String),
    History(Vec<Id>),
}

// 許可が選んだ定義の中から、今回届くはずの出典だけを対象にする。
// 実際に届いた行から期待件数を推測すると、欠落を見逃してしまう。
struct Selection {
    all: Vec<Definition>,
    expected: Vec<Definition>,
}

impl Selection {
    fn new(history_only: bool, expected: &Expected) -> Result<Self, ErrorCode> {
        match (history_only, expected) {
            (false, Expected::Report(kind)) => {
                let all = plan()?;
                let expected = match kind.as_str() {
                    "both" => all.to_vec(),
                    "cost" => vec![all[0]],
                    "receptions" => vec![all[1]],
                    _ => return Err(InvalidInput),
                };
                Ok(Self {
                    all: all.to_vec(),
                    expected,
                })
            }
            (true, Expected::History(ids)) => {
                let all = periods::plan()?;
                let expected: Vec<_> = all
                    .iter()
                    .copied()
                    .filter(|d| ids.contains(&d.source_id))
                    .collect();
                if ids.is_empty() || !expected.iter().map(|d| d.source_id).eq(ids.iter().copied()) {
                    return Err(InvalidInput);
                }
                Ok(Self { all, expected })
            }
            _ => Err(Denied),
        }
    }
}

#[derive(Deserialize)]
struct Decisions {
    rows: Vec<Decision>,
    absent: Vec<Id>,
    held: Vec<Id>,
}

fn response(scope: WorkScope, request_id: Id, generation: i64, decisions: Decisions) -> Value {
    json!({"status":"ok","result":{
        "operation":"import_details","scope":scope,"request_id":request_id,
        "generation":generation.to_string(),"rows":decisions.rows,
        "absent":decisions.absent,"held":decisions.held
    }})
}

fn in_order(ids: &[Id], allowed: &[Id]) -> bool {
    let mut remaining = allowed.iter();
    ids.iter().all(|id| remaining.any(|source| source == id))
}

fn checked_replay(
    scope: WorkScope,
    data: &Import<'_>,
    generation: i64,
    stored: Value,
    selection: &Selection,
) -> Result<Value, ErrorCode> {
    // 新たに取込を実行せず、要求から分かる範囲と保存時の出力形式を照合する。
    let sources: Vec<_> = selection.all.iter().map(|d| d.source_id).collect();
    let expected: Vec<_> = selection.expected.iter().map(|d| d.source_id).collect();
    let decisions = Decisions::deserialize(&stored["result"]).map_err(|_| Unavailable)?;
    if !strait_intake::matches_file(
        scope,
        data.file.get().as_bytes(),
        &expected,
        decisions.rows.len(),
        &decisions.absent,
    ) || !in_order(&decisions.absent, &decisions.held)
        || !in_order(&decisions.held, &sources)
    {
        return Err(Unavailable);
    }
    // 世代だけでなく、仕事、要求 ID、操作、余分な値の混入まで検査する。
    let verified = response(scope, data.request_id, generation, decisions);
    if stored != verified {
        return Err(Unavailable);
    }
    Ok(verified)
}

fn restore(
    scope: WorkScope,
    definitions: &[Definition],
    generation: i64,
    saved: Option<&[u8]>,
) -> Result<Intake, ErrorCode> {
    match (generation, saved) {
        (0, None) => Intake::new(scope, definitions),
        (1.., Some(bytes)) => checkpoint::restore(scope, definitions, bytes),
        _ => return Err(Unavailable),
    }
    .map_err(|_| Unavailable)
}

fn receive(
    scope: WorkScope,
    data: &Import<'_>,
    generation: i64,
    saved: Option<&[u8]>,
    selection: &Selection,
) -> Result<(Intake, Value), ErrorCode> {
    let mut intake = restore(scope, &selection.all, generation, saved)?;
    let receipt = history::import(
        &mut intake,
        scope,
        &selection.expected,
        data.file.get().as_bytes(),
    )
    .map_err(|e| match e {
        Error::Scope => Denied,
        Error::Format | Error::Limit => InvalidInput,
        Error::Plan | Error::Citation => Unavailable,
    })?;
    let mut held = Vec::new();
    for id in selection.all.iter().map(|d| d.source_id) {
        if let Current::Held { .. } = intake.current(scope, id).map_err(|_| Unavailable)? {
            held.push(id);
        }
    }
    let next = generation.checked_add(1).ok_or(Unavailable)?;
    let response = response(
        scope,
        data.request_id,
        next,
        Decisions {
            rows: receipt.rows,
            absent: receipt.absent,
            held,
        },
    );
    Ok((intake, response))
}

fn db_error(error: tokio_postgres::Error) -> ErrorCode {
    match error.code() {
        Some(&SqlState::INSUFFICIENT_PRIVILEGE) => Denied,
        Some(&SqlState::RAISE_EXCEPTION) => Conflict,
        _ => Unavailable,
    }
}

fn grant_error(error: tokio_postgres::Error) -> ErrorCode {
    match error.code() {
        // 閲覧だけを許した既存の例では取込用の関数自体を導入しない。
        Some(&SqlState::UNDEFINED_FUNCTION)
        | Some(&SqlState::INVALID_SCHEMA_NAME)
        | Some(&SqlState::INSUFFICIENT_PRIVILEGE) => Denied,
        _ => db_error(error),
    }
}

pub(super) async fn execute(ctx: &Context, input: &[u8]) -> Result<Value, ErrorCode> {
    #[derive(Deserialize)]
    struct OperationName {
        operation: String,
    }
    let text = std::str::from_utf8(input).map_err(|_| InvalidInput)?;
    let (scope, import) = match object::<OperationName>(text)?.operation.as_str() {
        "read_history" => (periods::read_scope(text)?, None),
        "import_details" => {
            let data: Import<'_> = object(text)?;
            let scope: WorkScope = object(data.scope.get())?;
            (scope, Some(data))
        }
        _ => return Err(InvalidInput),
    };
    if ctx.session.entry != Entry::Web
        || ctx.scope.purpose != Purpose::ClientOperations
        || scope != ctx.scope
    {
        return Err(Denied);
    }
    if let Some(data) = &import {
        let file: FileTarget<'_> = object(data.file.get())?;
        if object::<WorkScope>(file.scope.get())? != scope {
            return Err(Denied);
        }
    }
    let mut client = connect().await?;
    let tx = client.transaction().await.map_err(|_| Unavailable)?;
    if !authorized(&tx, ctx, ctx.scope, Operation::ReadWork).await? {
        tx.commit().await.map_err(|_| Unavailable)?;
        return Err(Denied);
    }
    let Some(data) = import else {
        let result = periods::read(&tx, scope).await?;
        tx.commit().await.map_err(db_error)?;
        return Ok(result);
    };
    let request = uuid(data.request_id);
    let fingerprint = crate::intake_fingerprint(input);
    let Some(row) = tx
        .query_opt(
            "SELECT generation, checkpoint, replay, history_only FROM strait_lab.intake_begin($1,$2)",
            &[&request, &fingerprint.as_slice()],
        )
        .await
        .map_err(grant_error)?
    else {
        tx.commit().await.map_err(|_| Unavailable)?;
        return Err(Denied);
    };
    let generation: i64 = row.try_get(0).map_err(db_error)?;
    let saved: Option<&[u8]> = row.try_get(1).map_err(db_error)?;
    let replay: Option<Value> = row.try_get(2).map_err(db_error)?;
    let history_only: bool = row.try_get(3).map_err(db_error)?;
    // 報告用の新規受付だけ、出典の判定より先に発行許可を照合する。
    // 再送は保存済みの応答を返すだけで、履歴用の取込と同じく発行しない。
    let publish = replay.is_none() && !history_only && publication::ready(&tx).await?;
    let selection = Selection::new(history_only, &data.expected)?;
    // 同じ要求には、このサーバーが初回に確定した応答だけを返す。
    // 再取込すると、後の要求で生じた保留を誤って解除し得る。
    if let Some(response) = replay {
        if saved.is_some() || generation <= 0 {
            return Err(Unavailable);
        }
        let response = checked_replay(scope, &data, generation, response, &selection)?;
        tx.commit().await.map_err(|_| Unavailable)?;
        return Ok(response);
    }
    let (mut intake, response) = receive(ctx.scope, &data, generation, saved, &selection)?;
    let change = if publish {
        Some(publication::prepare(&tx, ctx.scope, &mut intake).await?)
    } else {
        None
    };
    let bytes = checkpoint::save(&intake, ctx.scope, &selection.all).map_err(|_| Unavailable)?;
    let committed: Option<i64> = tx
        .query_one(
            "SELECT strait_lab.intake_commit($1,$2,$3,$4,$5)",
            &[
                &request,
                &fingerprint.as_slice(),
                &generation,
                &bytes,
                &response,
            ],
        )
        .await
        .and_then(|row| row.try_get(0))
        .map_err(db_error)?;
    if committed.ok_or(Denied)? != generation + 1 {
        return Err(Unavailable);
    }
    if let Some(change) = change {
        change.apply(&tx, request, generation + 1).await?;
    }
    tx.commit().await.map_err(db_error)?;
    Ok(response)
}
