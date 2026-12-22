//! 許可済みの取込状態を同じ版のライブラリで再開するための内部保存形式。
//! 呼出側は保存先を保護し、毎回、現在の許可から仕事と出典定義を指定する。
use super::{Definition, Entry, Error, Intake, Metric, Observation, Series, Target};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use strait_contract::{Finality, Id, Period, Revision, SourceRef, Timestamp, WorkScope};

const FORMAT: u8 = 1;

#[derive(Serialize, Deserialize)]
struct Checkpoint {
    format: u8,
    scope: WorkScope,
    series: Vec<SavedSeries>,
    citations: Vec<Citation>,
}

#[derive(Serialize, Deserialize)]
struct SavedSeries {
    #[serde(with = "SavedDefinition")]
    definition: Definition,
    versions: Vec<Version>,
    head: Option<Revision>,
    held_until: Option<i32>,
    first_pending: Option<usize>,
}

#[derive(Serialize, Deserialize)]
struct Version {
    revision: Revision,
    #[serde(deserialize_with = "crate::file::acquired_at")]
    acquired_at: Timestamp,
    #[serde(with = "SavedObservation")]
    observation: Observation,
}

#[derive(Serialize, Deserialize)]
struct Citation {
    #[serde(with = "SavedTarget")]
    target: Target,
    refs: Vec<SourceRef>,
}

// 業務型にこの保存形式の入出力を公開しない。
#[derive(Serialize, Deserialize)]
#[serde(remote = "Definition")]
struct SavedDefinition {
    source_id: Id,
    subject_id: Id,
    period: Period,
    usage_terms_id: Id,
    #[serde(with = "SavedMetric")]
    metric: Metric,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "Metric")]
enum SavedMetric {
    Cost,
    Receptions,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "Observation")]
enum SavedObservation {
    Measured { value: u64, finality: Finality },
    Imputed { value: u64, finality: Finality },
    Missing,
    NotAcquired,
    Failed,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "Target")]
enum SavedTarget {
    Aggregate { id: Id, revision: Revision },
    Report { id: Id, revision: Revision },
}

impl SavedSeries {
    fn capture(series: &Series) -> Self {
        let mut versions: Vec<_> = series
            .versions
            .values()
            .map(|entry| Version {
                revision: entry.source.revision,
                acquired_at: entry.acquired_at,
                observation: entry.observation,
            })
            .collect();
        versions.sort_unstable_by_key(|entry| i32::from(entry.revision));
        Self {
            definition: series.definition,
            versions,
            head: series.head.map(|s| s.revision),
            held_until: series.held_until,
            first_pending: series.pending.first().copied(),
        }
    }

    fn load(self, series: &mut Series) -> Result<(), Error> {
        if self.definition != series.definition {
            return Err(Error::Plan);
        }
        let source = |revision| SourceRef {
            source_id: self.definition.source_id,
            revision,
        };
        let head = self.head.map_or(0, i32::from);
        if self.held_until.is_some_and(|limit| limit < head) {
            return Err(Error::Format);
        }
        for version in self.versions {
            // 現行より先の受領済み版は、保留下限に届かなかった遅着版に限る。
            let number = i32::from(version.revision);
            if number > head && self.held_until.is_none_or(|limit| number >= limit) {
                return Err(Error::Format);
            }
            let entry = Entry {
                source: source(version.revision),
                acquired_at: version.acquired_at,
                observation: version.observation,
            };
            if series.versions.insert(version.revision, entry).is_some() {
                return Err(Error::Format);
            }
        }
        if self.head.is_some_and(|r| !series.versions.contains_key(&r)) {
            return Err(Error::Format);
        }
        series.head = self.head.map(source);
        series.held_until = self.held_until;
        Ok(())
    }
}

/// 取込前後の状態を保存する。出典定義の順序は問わない。
pub fn save(
    intake: &Intake,
    scope: WorkScope,
    definitions: &[Definition],
) -> Result<Vec<u8>, Error> {
    intake.check(scope)?;
    let mut plan = definitions.to_vec();
    plan.sort_by_cached_key(|d| String::from(d.source_id));
    if plan.len() != intake.series.len()
        || plan.windows(2).any(|d| d[0].source_id == d[1].source_id)
    {
        return Err(Error::Plan);
    }
    let mut series = Vec::with_capacity(plan.len());
    for definition in plan {
        let saved = intake.series(scope, definition.source_id)?;
        if saved.definition != definition {
            return Err(Error::Plan);
        }
        series.push(SavedSeries::capture(saved));
    }
    let citations = intake
        .citations
        .iter()
        .map(|&(target, ref sources)| {
            let mut refs: Vec<_> = sources.iter().copied().collect();
            refs.sort_by_cached_key(|r| (String::from(r.source_id), i32::from(r.revision)));
            Citation { target, refs }
        })
        .collect();
    serde_json::to_vec(&Checkpoint {
        format: FORMAT,
        scope,
        series,
        citations,
    })
    .map_err(|_| Error::Format)
}

/// 保存したバイト列をそのまま渡す。形式の検査は真正性や最新性を保証しない。
pub fn restore(
    scope: WorkScope,
    definitions: &[Definition],
    bytes: &[u8],
) -> Result<Intake, Error> {
    let mut intake = Intake::new(scope, definitions)?;
    let saved: Checkpoint = serde_json::from_slice(bytes).map_err(|_| Error::Format)?;
    intake.check(saved.scope)?;
    if saved.format != FORMAT {
        return Err(Error::Format);
    }
    if saved.series.len() != intake.series.len() {
        return Err(Error::Plan);
    }
    let mut first_pending = HashMap::new();
    for state in saved.series {
        let id = state.definition.source_id;
        if first_pending.insert(id, state.first_pending).is_some() {
            return Err(Error::Format);
        }
        state.load(intake.series.get_mut(&id).ok_or(Error::Plan)?)?;
    }

    // track は末尾に登録し、現行更新は当該出典の保留中の引用を全て消化する。
    // その出典の最初の未消化位置より前だけを、検証して見直し済みに戻す。
    for (index, citation) in saved.citations.into_iter().enumerate() {
        intake.track(scope, citation.target, &citation.refs)?;
        if intake.citations.len() != index + 1 {
            return Err(Error::Citation);
        }
        for source in citation.refs {
            if first_pending[&source.source_id].is_none_or(|first| index < first) {
                let series = intake
                    .series
                    .get_mut(&source.source_id)
                    .ok_or(Error::Plan)?;
                let head = series.head.ok_or(Error::Citation)?;
                if i32::from(source.revision) >= i32::from(head.revision) {
                    return Err(Error::Citation);
                }
                series.pending.remove(&index);
            }
        }
    }
    // 不在の未消化位置、項目の欠落、順序や表現の違いも受け付けない。
    if save(&intake, scope, definitions)? != bytes {
        return Err(Error::Format);
    }
    Ok(intake)
}
