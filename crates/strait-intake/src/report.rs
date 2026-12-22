//! 許可済みの同じ仕事の現行明細から、顧客向け報告の比較と単価を準備する。

use serde::Serialize;
use serde_json::{Value, json};
use strait_contract::{
    ErrorCode, Evidence, Id, Purpose, Text, WorkScope,
    report::{
        self, Comparison, Observation,
        unit_cost::{self, Input, UnitCost},
    },
};

use crate::{Current, Intake, Metric, Observation as Reading};

/// 呼出側が許可と定義を確認した後期の集計計画。受付件数は明細から決める。
#[derive(Debug, Clone)]
pub struct Plan {
    pub scope: WorkScope,
    pub subject_id: Id,
    pub usage_terms_id: Id,
    pub cost_id: Id,
    pub receptions_id: Id,
    pub cost_locator: Text,
    pub receptions_locator: Text,
    pub after: Evidence,
    pub event_definition: Text,
    pub reception_definition: Text,
    /// 後期の計測イベント数。未取得だけを None とする。
    pub events: Option<u64>,
}

#[derive(Debug, Serialize)]
pub struct Detail {
    pub evidence: Evidence,
    pub content: Input,
}

#[derive(Debug, Serialize)]
pub struct Prepared {
    pub after: Observation,
    pub cost: Detail,
    pub receptions: Detail,
    pub comparison: Comparison,
    pub unit_cost: UnitCost,
}

fn count(value: Option<u64>) -> Value {
    match value {
        Some(n) => json!({"state": "measured", "value": n.to_string()}),
        None => json!({"state": "not_acquired"}),
    }
}

// 報告の入力型は共通の JSON 契約を通して作る。明細だけにある確定度も残す。
fn detail(
    intake: &Intake,
    plan: &Plan,
    metric: Metric,
) -> Result<(Detail, Option<u64>), ErrorCode> {
    let (id, locator) = match metric {
        Metric::Cost => (plan.cost_id, &plan.cost_locator),
        Metric::Receptions => (plan.receptions_id, &plan.receptions_locator),
    };
    let definition = intake
        .definition(plan.scope, id)
        .map_err(|_| ErrorCode::InvalidInput)?;
    if definition.metric != metric
        || definition.subject_id != plan.subject_id
        || definition.usage_terms_id != plan.usage_terms_id
        || Some(definition.period) != plan.after.period
    {
        return Err(ErrorCode::InvalidInput);
    }
    let Current::Available(entry) = intake
        .current(plan.scope, id)
        .map_err(|_| ErrorCode::InvalidInput)?
    else {
        return Err(ErrorCode::Unavailable);
    };
    let (observation, value) = match entry.observation {
        Reading::Measured { value, finality } => (
            json!({"state": "measured", "value": value.to_string(), "finality": finality}),
            Some(value),
        ),
        Reading::NotAcquired => (count(None), None),
        Reading::Missing | Reading::Failed | Reading::Imputed { .. } => {
            return Err(ErrorCode::Unavailable);
        }
    };
    let evidence = Evidence {
        source: entry.source,
        acquired_at: entry.acquired_at,
        locator: locator.clone(),
        published_at: None,
        period: Some(definition.period),
        usage_terms: plan.after.usage_terms.clone(),
    };
    let content = serde_json::from_value(json!({
        "subject_id": definition.subject_id,
        "reception_definition": plan.reception_definition,
        "unit": metric.unit(),
        "observation": observation,
    }))
    .map_err(|_| ErrorCode::InvalidInput)?;
    Ok((Detail { evidence, content }, value))
}

/// 現行版を使った候補を返す。集計の採番・確定や引用登録は行わない。
pub fn compose(intake: &Intake, plan: &Plan, before: &Observation) -> Result<Prepared, ErrorCode> {
    if plan.scope.purpose != Purpose::ClientOperations || before.unit_cost_sources().is_some() {
        return Err(ErrorCode::InvalidInput);
    }
    let (cost, _) = detail(intake, plan, Metric::Cost)?;
    let (receptions, received) = detail(intake, plan, Metric::Receptions)?;
    let after = serde_json::from_value(json!({
        "subject_id": plan.subject_id,
        "period": plan.after.period,
        "event_definition": plan.event_definition,
        "reception_definition": plan.reception_definition,
        "unit": Metric::Receptions.unit(),
        "events": count(plan.events),
        "receptions": count(received),
        "unit_cost_sources": unit_cost::Sources {
            cost: cost.evidence.source,
            receptions: receptions.evidence.source,
        },
    }))
    .map_err(|_| ErrorCode::InvalidInput)?;
    let comparison = report::compare(before, &after)?;
    let unit_cost = unit_cost::calculate(
        &after,
        &plan.after,
        &cost.evidence,
        &cost.content,
        &receptions.evidence,
        &receptions.content,
    )?;
    Ok(Prepared {
        after,
        cost,
        receptions,
        comparison,
        unit_cost,
    })
}
