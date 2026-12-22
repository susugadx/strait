//! 許可済みの同じ仕事から取得した、顧客向け報告の集計資料を比較する。

use std::cmp::Ordering;

use serde::{Deserialize, Deserializer, Serialize, de::Error};

use crate::{ErrorCode, Id, Period, SourceRef, Text, value};

pub mod claims;
pub mod unit_cost;

/// 本文を改訂しても、比較する値は選んだ出典版から読み直す。
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Draft(DraftFields);

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct DraftFields {
    body: Text,
    uncertainties: Text,
    next_steps: Text,
    #[serde(deserialize_with = "value::object")]
    before: SourceRef,
    #[serde(deserialize_with = "value::object")]
    after: SourceRef,
}

impl<'de> Deserialize<'de> for Draft {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let fields: DraftFields = value::object(deserializer)?;
        if fields.before == fields.after {
            return Err(D::Error::custom("duplicate report reference"));
        }
        Ok(Self(fields))
    }
}

impl Draft {
    pub fn source_versions(&self) -> [SourceRef; 2] {
        [self.0.before, self.0.after]
    }
}

/// 出典の一つの版に記録された、同一期間のイベントと受付の件数。
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Observation(ObservationFields);

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct ObservationFields {
    subject_id: Id,
    #[serde(deserialize_with = "value::object")]
    period: Period,
    event_definition: Text,
    reception_definition: Text,
    unit: Text,
    events: Count,
    receptions: Count,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "unit_cost::sources"
    )]
    unit_cost_sources: Option<unit_cost::Sources>,
}

impl<'de> Deserialize<'de> for Observation {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let fields: ObservationFields = value::object(deserializer)?;
        if fields.unit.as_str() != "件" {
            return Err(D::Error::custom("invalid count unit"));
        }
        Ok(Self(fields))
    }
}

impl Observation {
    pub fn period(&self) -> Period {
        self.0.period
    }

    pub fn event_definition(&self) -> &Text {
        &self.0.event_definition
    }

    pub fn reception_definition(&self) -> &Text {
        &self.0.reception_definition
    }

    pub fn events(&self) -> Option<u64> {
        match self.0.events {
            Count::Measured { value } => Some(value.0),
            Count::NotAcquired {} => None,
        }
    }

    /// 後期の集計版が指定する費用と受付の出典版。内容の照合には unit_cost::calculate を使う。
    pub fn unit_cost_sources(&self) -> Option<unit_cost::Sources> {
        self.0.unit_cost_sources
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    remote = "Self",
    tag = "state",
    rename_all = "snake_case",
    deny_unknown_fields
)]
enum Count {
    Measured { value: Quantity },
    NotAcquired {},
}

tagged_object!(Count);

// 他の指標と同じく十進文字列で受け渡し、件数の比較には整数を使う。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "String", into = "String")]
struct Quantity(u64);

impl TryFrom<String> for Quantity {
    type Error = &'static str;

    fn try_from(raw: String) -> Result<Self, Self::Error> {
        let value: u64 = raw.parse().map_err(|_| "invalid count")?;
        if raw != value.to_string() {
            return Err("invalid count");
        }
        Ok(Self(value))
    }
}

impl From<Quantity> for String {
    fn from(value: Quantity) -> Self {
        value.0.to_string()
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Change {
    Decreased,
    Unchanged,
    Increased,
    Unknown,
}

fn change(before: Count, after: Count) -> Change {
    match (before, after) {
        (Count::Measured { value: a }, Count::Measured { value: b }) => match b.0.cmp(&a.0) {
            Ordering::Less => Change::Decreased,
            Ordering::Equal => Change::Unchanged,
            Ordering::Greater => Change::Increased,
        },
        _ => Change::Unknown,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Assessment {
    BothDecreasedCauseUnknown,
    CheckMeasurement,
    Pending,
    Unchanged,
    OtherChanges,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct Comparison {
    events: Change,
    receptions: Change,
    assessment: Assessment,
}

/// 対象・定義が一致し、同じ UTC オフセットで重ならない同じ長さの期間だけを比較する。
/// 単価の参照先の検査や計算は行わない。
pub fn compare(before: &Observation, after: &Observation) -> Result<Comparison, ErrorCode> {
    let (a, b) = (&before.0, &after.0);
    let duration = |p: Period| p.end_at().as_datetime() - p.start_at().as_datetime();
    if a.subject_id != b.subject_id
        || a.event_definition != b.event_definition
        || a.reception_definition != b.reception_definition
        || a.period.time_zone() != b.period.time_zone()
        || a.period.end_at().as_datetime() > b.period.start_at().as_datetime()
        || duration(a.period) != duration(b.period)
    {
        return Err(ErrorCode::InvalidInput);
    }

    let events = change(a.events, b.events);
    let receptions = change(a.receptions, b.receptions);
    let assessment = match (events, receptions) {
        (Change::Unknown, _) | (_, Change::Unknown) => Assessment::Pending,
        (Change::Decreased, Change::Decreased) => Assessment::BothDecreasedCauseUnknown,
        (Change::Decreased, Change::Unchanged) => Assessment::CheckMeasurement,
        (Change::Unchanged, Change::Unchanged) => Assessment::Unchanged,
        _ => Assessment::OtherChanges,
    };
    Ok(Comparison {
        events,
        receptions,
        assessment,
    })
}
