//! 本人が用意した架空名簿を、隔離した営業の仕事で最初に照合する。
mod directory;

use std::collections::HashMap;

use crate::{
    access::{current_permission, uuid},
    local::{Context, connect},
    sales::permitted,
};
use serde::{Deserialize, de::DeserializeOwned};
use serde_json::value::RawValue;
use strait_contract::{
    Candidate,
    ErrorCode::{self, Denied, InvalidInput, Unavailable},
    Evidence, Id, Purpose, ResearchTarget, Text,
};
use strait_discovery::{
    DiscoveryError,
    directory::{DirectoryCandidate, compare},
};
use strait_policy::{Entry, Operation};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Search {
    target: Box<RawValue>,
    registrations: Vec<Box<RawValue>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Row {
    registration_id: Id,
    company_id: Option<Id>,
    company_name: Option<Text>,
    establishment: Option<String>,
    head_office_id: Option<Id>,
    #[serde(default)]
    sites: Vec<Box<RawValue>>,
    candidate_id: Id,
    name: Text,
    industry: Text,
    location: Option<Text>,
    service_regions: Vec<Text>,
    excerpt: Text,
    evidence: Box<RawValue>,
}

// 配列を項目順で受け取らず、重複キーを消す前に検査する。
fn object<T: DeserializeOwned>(raw: &str) -> Result<T, ErrorCode> {
    if !raw.trim_start().starts_with('{') {
        return Err(InvalidInput);
    }
    serde_json::from_str(raw).map_err(|_| InvalidInput)
}

/// 入力は所有者の架空名簿・観測記録と地域・業種のみ。接続先と許可は起動側で決まる。
pub async fn find_sales(input: &str) -> Result<Vec<Candidate>, ErrorCode> {
    Ok(checked(input)
        .await?
        .into_iter()
        .map(|row| row.comparison)
        .collect())
}

/// 同じ候補を登録資料の関係と一緒に表示する。保存する出典は比較用の登録資料。
pub async fn inspect_sales(input: &str) -> Result<Vec<serde_json::Value>, ErrorCode> {
    Ok(checked(input)
        .await?
        .into_iter()
        .map(directory::preview)
        .collect())
}

async fn checked(input: &str) -> Result<Vec<DirectoryCandidate>, ErrorCode> {
    let ctx = Context::load(Entry::Web)?;
    if ctx.scope.purpose != Purpose::Sales {
        return Err(Denied);
    }
    let search: Search = object(input)?;
    let target: ResearchTarget = object(search.target.get())?;

    let mut client = connect().await?;
    let tx = client.transaction().await.map_err(|_| Unavailable)?;
    let Some(grant) = current_permission(&tx, &ctx, ctx.scope, Operation::ReadWork).await? else {
        tx.commit().await.map_err(|_| Unavailable)?;
        return Err(Denied);
    };

    let mut registrations = Vec::with_capacity(search.registrations.len());
    let mut observations = Vec::new();
    let mut candidate_ids = HashMap::with_capacity(search.registrations.len());
    for item in search.registrations {
        let row: Row = object(item.get())?;
        let evidence: Evidence = object(row.evidence.get())?;
        // 取得日時は候補の確認日時にも使い、保存後はどちらも UTC で返す。
        if evidence.acquired_at.checked_utc().is_none() {
            return Err(InvalidInput);
        }
        if !permitted(&evidence) {
            return Err(Denied);
        }
        if candidate_ids
            .insert(row.registration_id, row.candidate_id)
            .is_some_and(|existing| existing != row.candidate_id)
        {
            return Err(InvalidInput);
        }
        registrations.push(directory::registration(
            row,
            grant.scope,
            evidence,
            &mut observations,
        )?);
    }

    let directory = compare(
        ctx.session,
        grant.scope,
        Some(grant),
        &target,
        &registrations,
        &observations,
        &candidate_ids,
    )
    .map_err(|error| match error {
        DiscoveryError::Denied => Denied,
        DiscoveryError::ConflictingRegistration => InvalidInput,
    })?;
    // 架空取込では店舗ごとの抜粋を資料本文として保存する。絞り込みで
    // 比較から外れた店舗は、同じ資料版を引用していてもここでは扱わない。
    let candidates: Vec<_> = directory.iter().map(|row| &row.comparison).collect();
    let mut contents = HashMap::new();
    for candidate in &candidates {
        let [evidence] = candidate.evidence.as_slice() else {
            return Err(InvalidInput);
        };
        if contents
            .insert(evidence.source, &candidate.proposal_basis)
            .is_some_and(|previous| previous != &candidate.proposal_basis)
        {
            return Err(InvalidInput);
        }
    }
    let compatible: bool = tx
        .query_one(
            include_str!("discover.sql"),
            &[
                &uuid(ctx.scope.business_id),
                &uuid(ctx.scope.work_id),
                &serde_json::to_value(&candidates).map_err(|_| InvalidInput)?,
            ],
        )
        .await
        .and_then(|row| row.try_get(0))
        .map_err(|_| Unavailable)?;
    tx.commit().await.map_err(|_| Unavailable)?;
    if !compatible {
        return Err(InvalidInput);
    }
    Ok(directory)
}
