//! 原文と解析例外をここで止める。行を JSON 値に変換して重複キーを失わない。
use serde::Deserialize;
use serde_json::value::RawValue;
use strait_contract::{Finality, Id, Revision, Timestamp, WorkScope};

use crate::{Decision, Error, MAX_ROWS, Metric, Observation};

const MAX_BYTES: usize = 1024 * 1024;
const MAX_DEPTH: usize = 8;

// RawValue は入れ子を読み飛ばすため、未知の項目を含めて解析前に深さを制限する。
// 構文や括弧の対応は JSON パーサーで検査する。
fn exceeds_depth(bytes: &[u8]) -> bool {
    let mut depth = 0usize;
    let mut quoted = false;
    let mut escaped = false;
    for &b in bytes {
        if escaped {
            escaped = false;
        } else if b == b'"' {
            quoted = !quoted;
        } else if quoted {
            escaped = b == b'\\';
        } else if matches!(b, b'[' | b'{') {
            depth += 1;
            if depth > MAX_DEPTH {
                return true;
            }
        } else if matches!(b, b']' | b'}') {
            depth = depth.saturating_sub(1);
        }
    }
    false
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct File<'a> {
    #[serde(borrow)]
    scope: &'a RawValue,
    #[serde(borrow)]
    rows: Vec<&'a RawValue>,
}

fn object<'a, T: Deserialize<'a>>(raw: &'a str) -> Option<T> {
    if !raw.trim_start().starts_with('{') {
        return None;
    }
    serde_json::from_str(raw).ok()
}

pub(crate) fn rows(scope: WorkScope, bytes: &[u8]) -> Result<Vec<&RawValue>, Error> {
    if bytes.len() > MAX_BYTES || exceeds_depth(bytes) {
        return Err(Error::Limit);
    }
    let json = std::str::from_utf8(bytes).map_err(|_| Error::Format)?;
    let file: File = object(json).ok_or(Error::Format)?;
    if object::<WorkScope>(file.scope.get()).ok_or(Error::Format)? != scope {
        return Err(Error::Scope);
    }
    if file.rows.len() > MAX_ROWS {
        return Err(Error::Limit);
    }
    Ok(file.rows)
}

// 形式異常の行も出典を特定できれば件数と保留に含める。受理時には全項目を検証する。
pub(crate) fn key(row: &RawValue) -> Option<(Id, Option<Revision>)> {
    #[derive(Deserialize)]
    struct Identity {
        source_id: Id,
    }
    #[derive(Deserialize)]
    struct Version {
        revision: Revision,
    }
    let id = object::<Identity>(row.get())?.source_id;
    Some((id, object::<Version>(row.get()).map(|v| v.revision)))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Row<'a> {
    source_id: Id,
    revision: Revision,
    #[serde(deserialize_with = "acquired_at")]
    acquired_at: Timestamp,
    unit: String,
    #[serde(borrow)]
    observation: &'a RawValue,
}

// 取得日時をUTCで読み戻せることを確認し、元の時差は保存時に維持する。
pub(crate) fn acquired_at<'de, D: serde::Deserializer<'de>>(
    input: D,
) -> Result<Timestamp, D::Error> {
    let stamp = Timestamp::deserialize(input)?;
    stamp
        .checked_utc()
        .ok_or_else(|| serde::de::Error::custom("invalid acquisition time"))?;
    Ok(stamp)
}

#[derive(Deserialize)]
#[serde(tag = "state", rename_all = "snake_case", deny_unknown_fields)]
enum Reading {
    Measured { value: String, finality: String },
    Imputed { value: String, finality: String },
    Missing {},
    NotAcquired {},
    Failed {},
}

impl Reading {
    fn parse(self) -> Option<Observation> {
        let number = |value: String, finality: String| {
            let amount = value.parse::<u64>().ok()?;
            if value != amount.to_string() {
                return None;
            }
            let status = Finality::deserialize(serde_json::Value::String(finality)).ok()?;
            Some((amount, status))
        };
        Some(match self {
            Self::Measured { value, finality } => {
                let (value, finality) = number(value, finality)?;
                Observation::Measured { value, finality }
            }
            Self::Imputed { value, finality } => {
                let (value, finality) = number(value, finality)?;
                Observation::Imputed { value, finality }
            }
            Self::Missing {} => Observation::Missing,
            Self::NotAcquired {} => Observation::NotAcquired,
            Self::Failed {} => Observation::Failed,
        })
    }
}

pub(crate) fn parse(row: &RawValue, metric: Metric) -> Result<crate::Entry, Decision> {
    let row: Row = object(row.get()).ok_or(Decision::Invalid)?;
    if row.unit != metric.unit() {
        return Err(Decision::WrongUnit);
    }
    let observation = object::<Reading>(row.observation.get())
        .and_then(Reading::parse)
        .ok_or(Decision::Invalid)?;
    Ok(crate::Entry {
        source: strait_contract::SourceRef {
            source_id: row.source_id,
            revision: row.revision,
        },
        acquired_at: row.acquired_at,
        observation,
    })
}
