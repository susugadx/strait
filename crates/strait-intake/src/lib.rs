//! 許可済みの一つの仕事の明細を検査する。認可、ファイル操作、永続化は行わない。
pub mod checkpoint;
mod file;
pub mod history;
pub mod improvement;
pub mod publication;
pub mod qualification;
pub mod report;

use std::collections::{BTreeSet, HashMap, HashSet};
use strait_contract::{Finality, Id, Period, Revision, SourceRef, Timestamp, WorkScope};

pub const MAX_ROWS: usize = 1024;

/// 再送された明細の行数と、期待した順での欠落出典を照合する。
/// 行の識別は初回と同じ規則を使う。受領や保留の状態は変更しない。
pub fn matches_file(
    scope: WorkScope,
    bytes: &[u8],
    expected: &[Id],
    row_count: usize,
    absent: &[Id],
) -> bool {
    let Ok(raw) = file::rows(scope, bytes) else {
        return false;
    };
    if raw.len() != row_count {
        return false;
    }
    let seen: HashSet<_> = raw
        .iter()
        .filter_map(|row| file::key(row).map(|(id, _)| id))
        .collect();
    expected.iter().filter(|id| !seen.contains(*id)).eq(absent)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Metric {
    Cost,
    Receptions,
}

impl Metric {
    pub fn unit(self) -> &'static str {
        match self {
            Self::Cost => "円",
            Self::Receptions => "件",
        }
    }
}

/// 取込元の許可を確認した側が定める。定義・期間が変われば別の出典を使う。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Definition {
    pub source_id: Id,
    pub subject_id: Id,
    pub period: Period,
    pub usage_terms_id: Id,
    pub metric: Metric,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Observation {
    Measured { value: u64, finality: Finality },
    Imputed { value: u64, finality: Finality },
    Missing,
    NotAcquired,
    Failed,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Entry {
    pub source: SourceRef,
    pub acquired_at: Timestamp,
    pub observation: Observation,
}

impl Entry {
    /// 取得日時が指定した境界より古いか。値の有無や確定状態とは独立して判定する。
    pub fn is_older_than(self, cutoff: Timestamp) -> bool {
        self.acquired_at.as_datetime() < cutoff.as_datetime()
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Current {
    Empty,
    Held { last: Option<SourceRef> },
    Available(Entry),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Target {
    Aggregate { id: Id, revision: Revision },
    Report { id: Id, revision: Revision },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    Scope,
    Plan,
    Limit,
    Format,
    Citation,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    First,
    Updated,
    Replay,
    Late,
    Conflict,
    Invalid,
    WrongUnit,
    Duplicate,
    Unexpected,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Receipt {
    /// 入力順に各行の判定を返す。原文・解析例外・未知の ID は返さない。
    pub rows: Vec<Decision>,
    /// 期待した順で、対応する行がなかった出典だけを返す。
    pub absent: Vec<Id>,
    /// 引用登録後に初めて現行版が進んだ出典に関係する集計・報告。引用登録順で重複を除く。
    pub recheck: Vec<Target>,
}

struct Series {
    definition: Definition,
    versions: HashMap<Revision, Entry>,
    head: Option<SourceRef>,
    held_until: Option<i32>,
    // この出典を直接引用した対象の登録位置。遅着版の引用も次の現行更新で一度見直す。
    pending: BTreeSet<usize>,
}

impl Series {
    fn hold(&mut self, revision: Option<Revision>) {
        let latest = self.head.map_or(0, |s| i32::from(s.revision));
        let required = revision.map_or(latest, i32::from);
        if required >= latest {
            self.held_until = Some(required.max(self.held_until.unwrap_or(0)));
        }
    }

    fn is_late(&self, revision: Revision) -> bool {
        let number = i32::from(revision);
        self.head.is_some_and(|s| number < i32::from(s.revision))
            || self.held_until.is_some_and(|min| number < min)
    }

    fn receive(&mut self, entry: Entry, affected: &mut BTreeSet<usize>) -> Decision {
        let revision = entry.source.revision;
        let number = i32::from(revision);
        let prior = self.versions.get(&revision);
        if let Some(saved) = prior {
            if saved.observation != entry.observation {
                self.hold(Some(revision));
                return Decision::Conflict;
            }
            // 同じ版を取り直しても初回の取得日時は動かさない。
            if self.head == Some(entry.source) && self.held_until.is_none_or(|min| number >= min) {
                self.held_until = None;
            }
            return Decision::Replay;
        }
        self.versions.insert(revision, entry);
        if self.is_late(revision) {
            return Decision::Late;
        }
        self.held_until = None;
        affected.append(&mut self.pending);
        if self.head.replace(entry.source).is_some() {
            Decision::Updated
        } else {
            Decision::First
        }
    }
}

/// 許可範囲ごとに独立して保持する。呼出しのたびに現在の許可を別途確認すること。
pub struct Intake {
    scope: WorkScope,
    series: HashMap<Id, Series>,
    citations: Vec<(Target, HashSet<SourceRef>)>,
}

impl Intake {
    pub fn new(scope: WorkScope, definitions: &[Definition]) -> Result<Self, Error> {
        let mut series = HashMap::new();
        for &definition in definitions {
            let source = Series {
                definition,
                versions: HashMap::new(),
                head: None,
                held_until: None,
                pending: BTreeSet::new(),
            };
            if series.insert(definition.source_id, source).is_some() {
                return Err(Error::Plan);
            }
        }
        if series.is_empty() {
            return Err(Error::Plan);
        }
        Ok(Self {
            scope,
            series,
            citations: Vec::new(),
        })
    }

    fn check(&self, scope: WorkScope) -> Result<(), Error> {
        if scope != self.scope {
            return Err(Error::Scope);
        }
        Ok(())
    }

    fn series(&self, scope: WorkScope, id: Id) -> Result<&Series, Error> {
        self.check(scope)?;
        self.series.get(&id).ok_or(Error::Plan)
    }

    pub fn definition(&self, scope: WorkScope, id: Id) -> Result<Definition, Error> {
        Ok(self.series(scope, id)?.definition)
    }

    pub fn current(&self, scope: WorkScope, id: Id) -> Result<Current, Error> {
        let source = self.series(scope, id)?;
        Ok(match source.head {
            last if source.held_until.is_some() => Current::Held { last },
            Some(version) => Current::Available(source.versions[&version.revision]),
            None => Current::Empty,
        })
    }

    pub fn cited(&self, scope: WorkScope, version: SourceRef) -> Result<Entry, Error> {
        self.series(scope, version.source_id)?
            .versions
            .get(&version.revision)
            .copied()
            .ok_or(Error::Citation)
    }

    /// 同じ版の参照先は後から差し替えない。
    pub fn track(
        &mut self,
        scope: WorkScope,
        target: Target,
        refs: &[SourceRef],
    ) -> Result<(), Error> {
        self.check(scope)?;
        let sources: HashSet<_> = refs.iter().copied().collect();
        if refs.is_empty()
            || sources.len() != refs.len()
            || refs.iter().any(|&s| self.cited(scope, s).is_err())
        {
            return Err(Error::Citation);
        }
        if let Some((_, saved)) = self.citations.iter().find(|(t, _)| *t == target) {
            return if *saved == sources {
                Ok(())
            } else {
                Err(Error::Citation)
            };
        }
        for source in &sources {
            self.series
                .get_mut(&source.source_id)
                .expect("照合済みの出典")
                .pending
                .insert(self.citations.len());
        }
        self.citations.push((target, sources));
        Ok(())
    }

    /// 期待する出典に各1行を取り込む。ファイル全体の拒否では履歴を変更しない。
    pub fn import(
        &mut self,
        scope: WorkScope,
        expected: &[Id],
        bytes: &[u8],
    ) -> Result<Receipt, Error> {
        self.check(scope)?;
        if expected.is_empty() || expected.len() > MAX_ROWS {
            return Err(Error::Plan);
        }
        let mut groups = HashMap::new();
        for &id in expected {
            if !self.series.contains_key(&id) || groups.insert(id, Vec::new()).is_some() {
                return Err(Error::Plan);
            }
        }

        let raw = file::rows(scope, bytes)?;
        let mut rows = vec![Decision::Invalid; raw.len()];
        for (index, row) in raw.iter().enumerate() {
            if let Some((id, revision)) = file::key(row) {
                if let Some(group) = groups.get_mut(&id) {
                    group.push((index, revision));
                } else {
                    rows[index] = Decision::Unexpected;
                }
            }
        }

        // 先着行を確定してから重複に気付くことがないよう、出典ごとの件数を先に確定する。
        let mut affected = BTreeSet::new();
        let mut absent = Vec::new();
        for &id in expected {
            let source = self.series.get_mut(&id).expect("照合済みの出典");
            match groups[&id].as_slice() {
                [] => {
                    source.hold(None);
                    absent.push(id);
                }
                &[(index, revision)] => {
                    rows[index] = match file::parse(raw[index], source.definition.metric) {
                        Ok(entry) => source.receive(entry, &mut affected),
                        Err(reason) => {
                            source.hold(revision);
                            reason
                        }
                    };
                }
                duplicates => {
                    for &(index, revision) in duplicates {
                        source.hold(revision);
                        rows[index] = Decision::Duplicate;
                    }
                }
            }
        }
        Ok(self.receipt(rows, absent, affected))
    }

    fn receipt(&self, rows: Vec<Decision>, absent: Vec<Id>, affected: BTreeSet<usize>) -> Receipt {
        let recheck = affected
            .into_iter()
            .map(|index| self.citations[index].0)
            .collect();
        Receipt {
            rows,
            absent,
            recheck,
        }
    }
}
