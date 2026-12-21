//! 後期の集計が指定した2資料から、実受付1件当たりの費用を求める。

use super::{Count, Observation, Quantity};
use crate::{ErrorCode, Evidence, Finality, Id, SourceRef, Text, value};
use serde::{Deserialize, Deserializer, Serialize, de::Error};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Sources {
    #[serde(deserialize_with = "value::object")]
    pub cost: SourceRef,
    #[serde(deserialize_with = "value::object")]
    pub receptions: SourceRef,
}

// キーの省略だけを旧形式として受け付ける。明示された null は拒否する。
pub(super) fn sources<'de, D: Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<Sources>, D::Error> {
    let sources: Sources = value::object(deserializer)?;
    if sources.cost.source_id == sources.receptions.source_id {
        return Err(D::Error::custom("duplicate unit cost source"));
    }
    Ok(Some(sources))
}

/// 費用または受付の資料の内容。版と対象期間は同じ資料の Evidence から読む。
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Input(#[serde(deserialize_with = "value::object")] InputFields);

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct InputFields {
    subject_id: Id,
    reception_definition: Text,
    unit: Text,
    observation: Reading,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    remote = "Self",
    tag = "state",
    rename_all = "snake_case",
    deny_unknown_fields
)]
enum Reading {
    Measured {
        value: Quantity,
        #[serde(deserialize_with = "value::string_enum")]
        finality: Finality,
    },
    NotAcquired {},
}

tagged_object!(Reading);

impl Reading {
    fn count(self) -> Count {
        match self {
            Self::Measured { value, .. } => Count::Measured { value },
            Self::NotAcquired {} => Count::NotAcquired {},
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
struct Basis {
    evidence: Evidence,
    content: Input,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(tag = "state", rename_all = "snake_case")]
enum Outcome {
    Calculated {
        quotient_yen: Quantity,
        remainder_yen: Quantity,
        finality: Finality,
    },
    ZeroReceptions,
    NotAcquired,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct UnitCost {
    cost: Basis,
    receptions: Basis,
    result: Outcome,
}

fn divide(cost: Reading, receptions: Reading) -> Outcome {
    let (
        Reading::Measured {
            value: yen,
            finality: cost_status,
        },
        Reading::Measured {
            value: count,
            finality: reception_status,
        },
    ) = (cost, receptions)
    else {
        return Outcome::NotAcquired;
    };
    if count.0 == 0 {
        return Outcome::ZeroReceptions;
    }
    Outcome::Calculated {
        quotient_yen: Quantity(yen.0 / count.0),
        remainder_yen: Quantity(yen.0 % count.0),
        finality: match (cost_status, reception_status) {
            (Finality::Final, Finality::Final) => Finality::Final,
            _ => Finality::Provisional,
        },
    }
}

/// 呼出側で現在の利用許可を確認し、同じ事業・目的・仕事・実行から各版の出典と内容を組で渡す。
/// 保留時にも2資料の照合を行い、未取得と実測ゼロを区別して返す。
pub fn calculate(
    after: &Observation,
    after_evidence: &Evidence,
    cost: &Evidence,
    cost_content: &Input,
    receptions: &Evidence,
    receptions_content: &Input,
) -> Result<UnitCost, ErrorCode> {
    let sources = after.unit_cost_sources().ok_or(ErrorCode::InvalidInput)?;
    if after_evidence.period != Some(after.period())
        || receptions_content.0.observation.count() != after.0.receptions
    {
        return Err(ErrorCode::InvalidInput);
    }
    for (expected, unit, evidence, content) in [
        (sources.cost, "円", cost, cost_content),
        (sources.receptions, "件", receptions, receptions_content),
    ] {
        if evidence.source != expected
            || evidence.source.source_id == after_evidence.source.source_id
            || evidence.period != after_evidence.period
            || evidence.usage_terms != after_evidence.usage_terms
            || content.0.subject_id != after.0.subject_id
            || content.0.reception_definition != after.0.reception_definition
            || content.0.unit.as_str() != unit
        {
            return Err(ErrorCode::InvalidInput);
        }
    }

    Ok(UnitCost {
        cost: Basis {
            evidence: cost.clone(),
            content: cost_content.clone(),
        },
        receptions: Basis {
            evidence: receptions.clone(),
            content: receptions_content.clone(),
        },
        result: divide(cost_content.0.observation, receptions_content.0.observation),
    })
}
