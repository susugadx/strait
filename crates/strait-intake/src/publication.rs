//! 費用と実受付の出典版をそろえ、後期集計に反映する明細を選ぶ。

use crate::{Entry, Error, Intake, Metric, Observation, Series};
use strait_contract::{Id, Purpose, SourceRef, WorkScope, report::unit_cost::Sources};

#[derive(Debug, PartialEq, Eq)]
pub enum Plan {
    Waiting,
    Unchanged,
    /// 前回発行した版を除き、各出典の履歴を版の昇順で返す。
    Publish {
        cost: Vec<Entry>,
        receptions: Vec<Entry>,
    },
}

/// 呼出側で現在の許可を確認し、同じ計画で連続した履歴を発行済みなら
/// 最終集計が引用した2版を `previous` に渡す。取込状態や引用は変更しない。
pub fn plan(
    intake: &Intake,
    scope: WorkScope,
    cost_id: Id,
    receptions_id: Id,
    previous: Option<Sources>,
) -> Result<Plan, Error> {
    let cost = intake.series(scope, cost_id)?;
    let receptions = intake.series(scope, receptions_id)?;
    if scope.purpose != Purpose::ClientOperations
        || cost_id == receptions_id
        || cost.definition.metric != Metric::Cost
        || receptions.definition.metric != Metric::Receptions
        || cost.definition.subject_id != receptions.definition.subject_id
        || cost.definition.period != receptions.definition.period
        || cost.definition.usage_terms_id != receptions.definition.usage_terms_id
    {
        return Err(Error::Plan);
    }

    // 保留中でも前回の引用が正しいかを両方とも先に調べる。
    if let Some(last) = previous {
        if last.cost.source_id != cost_id || last.receptions.source_id != receptions_id {
            return Err(Error::Plan);
        }
        check_previous(cost, last.cost)?;
        check_previous(receptions, last.receptions)?;
    }
    if !ready(cost) || !ready(receptions) {
        return Ok(Plan::Waiting);
    }
    if previous.is_some_and(|last| {
        cost.head == Some(last.cost) && receptions.head == Some(last.receptions)
    }) {
        return Ok(Plan::Unchanged);
    }
    Ok(Plan::Publish {
        cost: additions(cost, previous.map(|last| last.cost)),
        receptions: additions(receptions, previous.map(|last| last.receptions)),
    })
}

fn eligible(entry: &Entry) -> bool {
    matches!(
        entry.observation,
        Observation::Measured { .. } | Observation::NotAcquired
    )
}

fn check_previous(series: &Series, last: SourceRef) -> Result<(), Error> {
    let head = series.head.ok_or(Error::Citation)?;
    if i32::from(last.revision) > i32::from(head.revision)
        || !series.versions.get(&last.revision).is_some_and(eligible)
    {
        return Err(Error::Citation);
    }
    Ok(())
}

fn ready(series: &Series) -> bool {
    let Some(head) = series.head else {
        return false;
    };
    // 保留がなければ現行版が最大。版は正の整数で重複しないため件数で欠番を判定できる。
    series.held_until.is_none()
        && series.versions.len() == i32::from(head.revision) as usize
        && eligible(&series.versions[&head.revision])
}

fn additions(series: &Series, previous: Option<SourceRef>) -> Vec<Entry> {
    let published = previous.map_or(0, |last| i32::from(last.revision));
    let mut entries: Vec<_> = series
        .versions
        .values()
        .filter(|entry| i32::from(entry.source.revision) > published)
        .copied()
        .collect();
    entries.sort_unstable_by_key(|entry| i32::from(entry.source.revision));
    entries
}
