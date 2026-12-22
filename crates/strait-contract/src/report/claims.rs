//! 発行済みの顧客向け集計資料に対して、件数の主張を1件ずつ照合する。

use super::{Count, Observation};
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
    if scope != claim.scope || scope.purpose != Purpose::ClientOperations {
        return Verification::Unverified;
    }
    let mut rows = published
        .iter()
        .filter(|row| row.0.evidence.source == claim.source);
    let Some(row) = rows.next() else {
        return Verification::Unverified;
    };
    let observation = &row.0.content.0;
    let evidence = &row.0.evidence;
    if rows.next().is_some()
        || evidence.period != Some(observation.period)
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
            Verification::CountMatched(evidence)
        }
        (ClaimValue::NotAcquired, Count::NotAcquired {}) => Verification::NotAcquired,
        _ => Verification::Unverified,
    }
}
