//! Web と専用 MCP が共有する業務操作の入出力。
//! 接続処理は共通の認可と業務処理を呼び、その結果をこの型で返す。

// Serde の内部タグ付き列挙型は位置指定の配列も読める。JSON 契約はオブジェクトだけを許す。
// 各型の remote derive にマップを直接渡し、重複キーを消さずに検査する。
macro_rules! tagged_object {
    ($ty:ident) => {
        impl serde::Serialize for $ty {
            fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
                $ty::serialize(self, serializer)
            }
        }

        impl<'de> serde::Deserialize<'de> for $ty {
            fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
                struct Object;
                impl<'de> serde::de::Visitor<'de> for Object {
                    type Value = $ty;

                    fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                        f.write_str("a tagged JSON object")
                    }

                    fn visit_map<M: serde::de::MapAccess<'de>>(
                        self,
                        map: M,
                    ) -> Result<$ty, M::Error> {
                        $ty::deserialize(serde::de::value::MapAccessDeserializer::new(map))
                    }
                }
                deserializer.deserialize_map(Object)
            }
        }
    };
}

pub mod acquisition;
pub mod exploration;
pub mod report;
mod request;
mod response;
mod value;

use serde::{Deserialize, Serialize};

pub use request::{DraftContent, DraftTarget, Request, ResearchTarget, Submission};
pub use response::{
    Candidate, CitedMetric, ErrorCode, Evidence, Finality, Metric, Observation, OutcomeKind, Reply,
    Response, SavedDraft,
};
pub use value::{Decimal, Id, Period, Revision, Text, TimeZone, Timestamp};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Purpose {
    Sales,
    Acquisition,
    ClientOperations,
    Exploration,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WorkScope {
    pub business_id: Id,
    #[serde(deserialize_with = "value::string_enum")]
    pub purpose: Purpose,
    pub work_id: Id,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SourceRef {
    pub source_id: Id,
    pub revision: Revision,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OutcomeRef {
    pub outcome_id: Id,
    pub revision: Revision,
}
