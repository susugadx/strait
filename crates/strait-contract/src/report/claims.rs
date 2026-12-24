//! 発行済みの顧客向け集計資料から、一つの件数や前後2期間の変化を照合する。

use std::cmp::Ordering;

use super::{Change, Comparison, Count, Observation, compare};
use crate::{Evidence, Id, Period, Purpose, SourceRef, Text, WorkScope, value};
use serde::Deserialize;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Metric {
    /// 計測イベントの件数。
    Events,
    /// 実際に受け付けた件数。
    Receptions,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ClaimValue {
    Measured(u64),
    NotAcquired,
}

/// 照合する対象、指標、期間、出典版と値。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Claim {
    pub scope: WorkScope,
    pub subject_id: Id,
    pub metric: Metric,
    pub definition: Text,
    pub period: Period,
    pub unit: Text,
    pub source: SourceRef,
    pub value: ClaimValue,
}

/// 読取を許可された発行元が返す一行。出典と内容を別の配列から再構成しない。
#[derive(Debug, Deserialize)]
pub struct PublishedObservation(#[serde(deserialize_with = "value::object")] Material);

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Material {
    #[serde(deserialize_with = "value::object")]
    evidence: Evidence,
    content: Observation,
}

fn cited_row(source: SourceRef, published: &[PublishedObservation]) -> Option<&Material> {
    let mut rows = published
        .iter()
        .filter(|row| row.0.evidence.source == source);
    let row = &rows.next()?.0;
    (rows.next().is_none() && row.evidence.period == Some(row.content.period())).then_some(row)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Verification<'a> {
    /// 件数が一致した。明細の確定状態や回答全体の正しさは示さない。
    CountMatched(&'a Evidence),
    /// 指標と出典は一致したが、資料に実測値がない。
    NotAcquired,
    /// 一致を確認できなかった。
    Unverified,
}

/// 現在の読取許可を確認し、一つの仕事の対象実行から取得した集計行を渡す。
/// 引用した版が一意に特定できない場合も、資料の値や所在は返さない。
pub fn verify<'a>(
    claim: &Claim,
    scope: WorkScope,
    published: &'a [PublishedObservation],
) -> Verification<'a> {
    verify_count(claim, scope, published, None)
}

/// 保存原文を確認した場合は、未取得の主張でも発行行の出典情報全体を照合する。
pub fn verify_with_original<'a>(
    claim: &Claim,
    scope: WorkScope,
    published: &'a [PublishedObservation],
    original: &Evidence,
) -> Verification<'a> {
    verify_count(claim, scope, published, Some(original))
}

fn verify_count<'a>(
    claim: &Claim,
    scope: WorkScope,
    published: &'a [PublishedObservation],
    original: Option<&Evidence>,
) -> Verification<'a> {
    if scope != claim.scope || scope.purpose != Purpose::ClientOperations {
        return Verification::Unverified;
    }
    let Some(row) = cited_row(claim.source, published) else {
        return Verification::Unverified;
    };
    let observation = &row.content.0;
    if original.is_some_and(|evidence| evidence != &row.evidence)
        || claim.period != observation.period
        || claim.subject_id != observation.subject_id
        || claim.unit != observation.unit
    {
        return Verification::Unverified;
    }

    let (definition, count) = match claim.metric {
        Metric::Events => (&observation.event_definition, observation.events),
        Metric::Receptions => (&observation.reception_definition, observation.receptions),
    };
    if &claim.definition != definition {
        return Verification::Unverified;
    }

    match (claim.value, count) {
        (ClaimValue::Measured(claimed), Count::Measured { value }) if claimed == value.0 => {
            Verification::CountMatched(&row.evidence)
        }
        (ClaimValue::NotAcquired, Count::NotAcquired {}) => Verification::NotAcquired,
        _ => Verification::Unverified,
    }
}

/// 計測イベントが減ったとき、実際の受付も減ったという見方を確かめる。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PairDecision {
    /// 未取得の指標があるため、反証の確認は終わっていない。
    Pending,
    BothDecreasedCauseUnknown,
    /// イベントが減った一方で、実受付は同数または増加。
    Counterexample,
    /// イベントが減っていない。
    PremiseNotMet,
}

/// 比較に必要な件数が未取得の出典版と指標。期間は同じ版の根拠を参照する。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MissingCount {
    pub source: SourceRef,
    pub metric: Metric,
}

/// 同じ発行から照合した前期・後期の根拠と、その組の比較結果。
#[derive(Debug)]
pub struct VerifiedPair {
    evidence: [Evidence; 2],
    comparison: Comparison,
    missing: Vec<MissingCount>,
}

impl VerifiedPair {
    pub fn evidence(&self) -> &[Evidence; 2] {
        &self.evidence
    }

    /// 前期、後期の順に、各期で未取得の指標だけを返す。
    pub fn missing(&self) -> &[MissingCount] {
        &self.missing
    }

    /// 前期に対する後期のイベント数。どちらかが未取得なら不明。
    pub fn events(&self) -> Option<Ordering> {
        ordering(self.comparison.events)
    }

    /// 前期に対する後期の実受付数。どちらかが未取得なら不明。
    pub fn receptions(&self) -> Option<Ordering> {
        ordering(self.comparison.receptions)
    }

    pub fn decision(&self) -> PairDecision {
        match (self.events(), self.receptions()) {
            (None, _) | (_, None) => PairDecision::Pending,
            (Some(Ordering::Less), Some(Ordering::Less)) => PairDecision::BothDecreasedCauseUnknown,
            (Some(Ordering::Less), _) => PairDecision::Counterexample,
            _ => PairDecision::PremiseNotMet,
        }
    }
}

fn ordering(change: Change) -> Option<Ordering> {
    match change {
        Change::Decreased => Some(Ordering::Less),
        Change::Unchanged => Some(Ordering::Equal),
        Change::Increased => Some(Ordering::Greater),
        Change::Unknown => None,
    }
}

/// 呼出側は発行実行と両版の利用許可を確認し、同じ発行から取得した行を渡す。
/// 指定順で比較できなければ根拠も不一致理由も返さない。
pub fn verify_pair(
    request_scope: WorkScope,
    subject_id: Id,
    period: Period,
    sources: [SourceRef; 2],
    publication_scope: WorkScope,
    published: &[PublishedObservation],
) -> Option<VerifiedPair> {
    if request_scope != publication_scope
        || request_scope.purpose != Purpose::ClientOperations
        || sources[0] == sources[1]
    {
        return None;
    }
    let before = cited_row(sources[0], published)?;
    let after = cited_row(sources[1], published)?;
    if before.content.0.subject_id != subject_id
        || before.content.period().time_zone() != period.time_zone()
        || before.content.period().start_at() != period.start_at()
        || after.content.period().end_at() != period.end_at()
    {
        return None;
    }
    let comparison = compare(&before.content, &after.content).ok()?;
    let mut missing = Vec::new();
    for row in [before, after] {
        let observation = &row.content.0;
        for (metric, count) in [
            (Metric::Events, observation.events),
            (Metric::Receptions, observation.receptions),
        ] {
            if let Count::NotAcquired {} = count {
                missing.push(MissingCount {
                    source: row.evidence.source,
                    metric,
                });
            }
        }
    }
    Some(VerifiedPair {
        evidence: [before.evidence.clone(), after.evidence.clone()],
        comparison,
        missing,
    })
}
