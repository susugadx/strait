//! 事業が決まる前に比較した案、試験計画と判断を、当時の版のまま復元する。

use std::collections::{HashMap, HashSet};

use serde::{Deserialize, Deserializer, Serialize, de::Error};

use crate::{
    Decimal, ErrorCode, Evidence, Id, Period, Purpose, Revision, SourceRef, Text, Timestamp,
    WorkScope, value,
};

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Record(RecordFields);

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct RecordFields {
    #[serde(deserialize_with = "value::object")]
    scope: WorkScope,
    question: Text,
    #[serde(deserialize_with = "value::objects")]
    options: Vec<OptionRevision>,
    #[serde(deserialize_with = "value::objects")]
    sources: Vec<SourceRevision>,
    #[serde(deserialize_with = "value::objects")]
    results: Vec<TestResult>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OptionRef {
    pub option_id: Id,
    pub revision: Revision,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OptionRevision {
    #[serde(deserialize_with = "value::object")]
    pub option: OptionRef,
    pub name: Text,
    pub proposal: Text,
    pub demand_hypothesis: Text,
    #[serde(deserialize_with = "value::optional_object")]
    pub estimated_cost: Option<Estimate>,
    #[serde(deserialize_with = "value::optional_object")]
    pub expected_gross_profit: Option<Estimate>,
    #[serde(deserialize_with = "value::optional_object")]
    pub estimated_work_time: Option<Estimate>,
    #[serde(deserialize_with = "Deserialize::deserialize")]
    pub recurring_burden: Option<Text>,
    pub complaints: Finding,
    pub willingness_to_pay: Finding,
    #[serde(deserialize_with = "value::unique_objects")]
    pub source_versions: Vec<SourceRef>,
    #[serde(deserialize_with = "value::optional_object")]
    pub test_plan: Option<TestPlan>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Estimate {
    pub value: Decimal,
    pub unit: Text,
    #[serde(deserialize_with = "value::object")]
    pub period: Period,
    pub basis: Text,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    remote = "Self",
    tag = "state",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum Finding {
    Unchecked {},
    Observed {
        detail: Text,
        #[serde(deserialize_with = "observed_sources")]
        source_versions: Vec<SourceRef>,
    },
}

tagged_object!(Finding);

fn observed_sources<'de, D: Deserializer<'de>>(
    deserializer: D,
) -> Result<Vec<SourceRef>, D::Error> {
    let sources = value::unique_objects(deserializer)?;
    if sources.is_empty() {
        return Err(D::Error::custom("an observation needs a source"));
    }
    Ok(sources)
}

impl Finding {
    fn source_versions(&self) -> &[SourceRef] {
        match self {
            Self::Unchecked {} => &[],
            Self::Observed {
                source_versions, ..
            } => source_versions,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SourceRevision {
    #[serde(deserialize_with = "recorded_evidence")]
    pub evidence: Evidence,
    pub region: Text,
    pub observed_at: Timestamp,
}

// 既存の応答形式と異なり、復元時に項目の欠落を未確認に置き換えない。
fn recorded_evidence<'de, D: Deserializer<'de>>(deserializer: D) -> Result<Evidence, D::Error> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Recorded {
        #[serde(deserialize_with = "value::object")]
        source: SourceRef,
        acquired_at: Timestamp,
        locator: Text,
        #[serde(deserialize_with = "Deserialize::deserialize")]
        published_at: Option<Timestamp>,
        #[serde(deserialize_with = "value::optional_object")]
        period: Option<Period>,
        usage_terms: Text,
    }

    let saved: Recorded = value::object(deserializer)?;
    Ok(Evidence {
        source: saved.source,
        acquired_at: saved.acquired_at,
        locator: saved.locator,
        published_at: saved.published_at,
        period: saved.period,
        usage_terms: saved.usage_terms,
    })
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TestPlan {
    pub method: Text,
    pub criteria: Text,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TestResult {
    pub result_id: Id,
    #[serde(deserialize_with = "value::object")]
    pub option: OptionRef,
    #[serde(deserialize_with = "value::object")]
    pub period: Period,
    pub observed: Text,
    #[serde(deserialize_with = "value::unique_objects")]
    pub source_versions: Vec<SourceRef>,
    #[serde(deserialize_with = "value::string_enum")]
    pub decision: Decision,
    pub reason: Text,
    pub decided_at: Timestamp,
    pub reevaluate_at: Timestamp,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    Continue,
    Change,
    Decline,
}

impl<'de> Deserialize<'de> for Record {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let fields: RecordFields = value::object(deserializer)?;
        fields.validate().map_err(D::Error::custom)?;
        Ok(Self(fields))
    }
}

impl OptionRevision {
    fn citations(&self) -> impl Iterator<Item = &SourceRef> {
        self.source_versions
            .iter()
            .chain(self.complaints.source_versions())
            .chain(self.willingness_to_pay.source_versions())
    }
}

impl RecordFields {
    fn validate(&self) -> Result<(), &'static str> {
        if self.scope.purpose != Purpose::Exploration {
            return Err("expected an exploration scope");
        }

        let mut options = HashMap::new();
        let mut option_ids = HashSet::new();
        for option in &self.options {
            if option
                .estimated_work_time
                .as_ref()
                .is_some_and(|estimate| estimate.value.as_str().starts_with('-'))
            {
                return Err("expected unsigned work time");
            }
            option_ids.insert(option.option.option_id);
            if options.insert(option.option, option).is_some() {
                return Err("duplicate option revision");
            }
        }
        if option_ids.len() < 2 {
            return Err("expected two distinct options");
        }

        // 案は全履歴を受け取る。入力順を問わず各版の直前が同じ案に存在するかを確かめる。
        for option in options.keys() {
            let revision = i32::from(option.revision);
            if revision > 1
                && !options.contains_key(&OptionRef {
                    revision: Revision::try_from(revision - 1)?,
                    ..*option
                })
            {
                return Err("missing option revision");
            }
        }

        let mut result_ids = HashSet::new();
        for result in &self.results {
            if !result_ids.insert(result.result_id) {
                return Err("duplicate test result");
            }
            if !options
                .get(&result.option)
                .is_some_and(|option| option.test_plan.is_some())
            {
                return Err("test result needs the plan for that option revision");
            }
            if result.period.end_at().as_datetime() > result.decided_at.as_datetime()
                || result.decided_at.as_datetime() > result.reevaluate_at.as_datetime()
            {
                return Err("invalid test result chronology");
            }
        }

        let cited: HashSet<_> = self
            .options
            .iter()
            .flat_map(OptionRevision::citations)
            .chain(
                self.results
                    .iter()
                    .flat_map(|result| &result.source_versions),
            )
            .copied()
            .collect();
        let available_at: HashMap<_, _> = self
            .sources
            .iter()
            .map(|s| {
                (
                    s.evidence.source,
                    s.evidence
                        .acquired_at
                        .as_datetime()
                        .max(s.observed_at.as_datetime()),
                )
            })
            .collect();
        if available_at.len() != self.sources.len()
            || available_at.len() != cited.len()
            || !cited.iter().all(|key| available_at.contains_key(key))
        {
            return Err("source versions must match citations");
        }

        // 同じ版を何度試しても、案に付いた資料の取得と観測の遅い方を一度だけ集計する。
        let latest: HashMap<_, _> = self
            .options
            .iter()
            .map(|row| {
                (
                    row.option,
                    row.citations().map(|key| available_at[key]).max(),
                )
            })
            .collect();
        for result in &self.results {
            let decided = result.decided_at.as_datetime();
            if latest[&result.option].is_some_and(|time| time > decided)
                || result
                    .source_versions
                    .iter()
                    .any(|key| available_at[key] > decided)
            {
                return Err("source unavailable at decision");
            }
        }

        Ok(())
    }
}

/// 全履歴の再送と、承認した新しい記録の追加を区別する。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Update {
    Unchanged,
    Appended,
}

// 時系列の比較では同じ瞬間でも、保存した記録では当時の時差を維持する。
impl SourceRevision {
    fn matches_record(&self, other: &Self) -> bool {
        let published_offset = |source: &Self| {
            source
                .evidence
                .published_at
                .map(|t| t.as_datetime().offset())
        };
        self == other
            && self.observed_at.as_datetime().offset() == other.observed_at.as_datetime().offset()
            && self.evidence.acquired_at.as_datetime().offset()
                == other.evidence.acquired_at.as_datetime().offset()
            && published_offset(self) == published_offset(other)
    }
}

impl TestResult {
    fn matches_record(&self, other: &Self) -> bool {
        self == other
            && self.decided_at.as_datetime().offset() == other.decided_at.as_datetime().offset()
            && self.reevaluate_at.as_datetime().offset()
                == other.reevaluate_at.as_datetime().offset()
    }
}

// 両方の Record で、同じキーの重複は復元時に拒否済み。
fn additions<T, K: Eq + std::hash::Hash>(
    stored: &[T],
    incoming: Vec<T>,
    key: impl Fn(&T) -> K,
    same_record: impl Fn(&T, &T) -> bool,
) -> Result<Vec<T>, ErrorCode> {
    let mut remaining: HashMap<_, _> = stored.iter().map(|row| (key(row), row)).collect();
    let mut new = Vec::new();
    for row in incoming {
        match remaining.remove(&key(&row)) {
            Some(previous) if !same_record(previous, &row) => return Err(ErrorCode::Conflict),
            Some(_) => {}
            None => new.push(row),
        }
    }
    if !remaining.is_empty() {
        return Err(ErrorCode::Conflict);
    }
    Ok(new)
}

impl Record {
    /// 現在の仕事の書込許可を確認した呼出側から、更新後の全履歴を受け取る。
    /// 確認がすべて終わるまで保存済みの記録は変更しない。
    pub fn append_snapshot<'a>(
        &mut self,
        scope: WorkScope,
        allowed_sources: impl IntoIterator<Item = (WorkScope, &'a SourceRevision)>,
        incoming: Record,
    ) -> Result<Update, ErrorCode> {
        if self.scope() != scope || incoming.scope() != scope {
            return Err(ErrorCode::Denied);
        }
        let allowed: Vec<_> = allowed_sources.into_iter().collect();
        self.validate_for_work(scope, allowed.iter().copied())?;
        incoming.validate_for_work(scope, allowed)?;
        if self.question() != incoming.question() {
            return Err(ErrorCode::Conflict);
        }

        let options = additions(
            self.options(),
            incoming.0.options,
            |row| row.option,
            PartialEq::eq,
        )?;
        let sources = additions(
            self.sources(),
            incoming.0.sources,
            |row| row.evidence.source,
            SourceRevision::matches_record,
        )?;
        let results = additions(
            self.results(),
            incoming.0.results,
            |row| row.result_id,
            TestResult::matches_record,
        )?;
        if options.is_empty() && sources.is_empty() && results.is_empty() {
            return Ok(Update::Unchanged);
        }
        self.0.options.extend(options);
        self.0.sources.extend(sources);
        self.0.results.extend(results);
        Ok(Update::Appended)
    }

    pub fn scope(&self) -> WorkScope {
        self.0.scope
    }

    pub fn question(&self) -> &Text {
        &self.0.question
    }

    pub fn options(&self) -> &[OptionRevision] {
        &self.0.options
    }

    pub fn sources(&self) -> &[SourceRevision] {
        &self.0.sources
    }

    pub fn results(&self) -> &[TestResult] {
        &self.0.results
    }

    /// 呼び出し元で認可した仕事と、その時点で利用を許された出典版を照合する。
    /// 認可した仕事と出典の情報は、復元する JSON から取り出した値を使わない。
    pub fn validate_for_work<'a>(
        &self,
        scope: WorkScope,
        allowed_sources: impl IntoIterator<Item = (WorkScope, &'a SourceRevision)>,
    ) -> Result<(), ErrorCode> {
        if scope != self.scope() {
            return Err(ErrorCode::Denied);
        }

        let cited: HashMap<_, _> = self
            .sources()
            .iter()
            .map(|source| (source.evidence.source, source))
            .collect();
        let mut matched = HashSet::new();
        for (source_scope, source) in allowed_sources {
            if source_scope == scope
                && let Some(expected) = cited.get(&source.evidence.source)
            {
                if !source.matches_record(expected) || !matched.insert(source.evidence.source) {
                    return Err(ErrorCode::Denied);
                }
            }
        }
        if matched.len() != cited.len() {
            return Err(ErrorCode::Denied);
        }
        Ok(())
    }
}
