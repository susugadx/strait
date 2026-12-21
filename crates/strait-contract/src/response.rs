use serde::{Deserialize, Serialize};

use crate::{
    Decimal, DraftContent, DraftTarget, Id, Period, Request, ResearchTarget, Revision, SourceRef,
    Text, Timestamp, WorkScope, value,
};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ErrorCode {
    InvalidInput,
    Denied,
    Conflict,
    Unavailable,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    remote = "Self",
    tag = "status",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum Response {
    Ok {
        result: Reply,
    },
    Error {
        #[serde(deserialize_with = "value::string_enum")]
        code: ErrorCode,
    },
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    remote = "Self",
    tag = "operation",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum Reply {
    ReadWork {
        #[serde(deserialize_with = "value::object")]
        scope: WorkScope,
        #[serde(deserialize_with = "value::object")]
        target: ResearchTarget,
        #[serde(deserialize_with = "value::object")]
        period: Period,
        #[serde(deserialize_with = "value::objects")]
        candidates: Vec<Candidate>,
        #[serde(deserialize_with = "value::objects")]
        metrics: Vec<Metric>,
        #[serde(deserialize_with = "value::objects")]
        drafts: Vec<SavedDraft>,
    },
    SaveDraft {
        #[serde(deserialize_with = "value::object")]
        scope: WorkScope,
        request_id: Id,
        artifact_id: Id,
        revision: Revision,
    },
    RequestResearch {
        #[serde(deserialize_with = "value::object")]
        scope: WorkScope,
        request_id: Id,
        run_id: Id,
    },
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Candidate {
    pub candidate_id: Id,
    pub in_comparison: bool,
    pub region: Option<Text>,
    pub industry: Option<Text>,
    pub name: Text,
    pub checked_at: Timestamp,
    pub proposal_basis: Text,
    pub unverified: Vec<Text>,
    #[serde(deserialize_with = "value::objects")]
    pub evidence: Vec<Evidence>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Evidence {
    #[serde(deserialize_with = "value::object")]
    pub source: SourceRef,
    pub acquired_at: Timestamp,
    pub locator: Text,
    pub published_at: Option<Timestamp>,
    #[serde(default, deserialize_with = "value::optional_object")]
    pub period: Option<Period>,
    pub usage_terms: Text,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SavedDraft {
    pub artifact_id: Id,
    pub revision: Revision,
    #[serde(deserialize_with = "value::object")]
    pub draft: DraftContent,
    #[serde(deserialize_with = "value::objects")]
    pub cited_sources: Vec<Evidence>,
    #[serde(deserialize_with = "value::objects")]
    pub cited_metrics: Vec<CitedMetric>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CitedMetric {
    #[serde(deserialize_with = "value::object")]
    pub period: Period,
    #[serde(deserialize_with = "value::object")]
    pub metric: Metric,
}

impl SavedDraft {
    fn citations_match(&self) -> bool {
        let mut sources = std::collections::HashSet::new();
        if self.draft.source_versions.len() != self.cited_sources.len()
            || !self
                .draft
                .source_versions
                .iter()
                .zip(&self.cited_sources)
                .all(|(r, cited)| sources.insert(*r) && *r == cited.source)
        {
            return false;
        }
        let refs = &self.draft.outcome_versions;
        let mut seen = std::collections::HashSet::new();
        refs.len() == self.cited_metrics.len() && refs.iter().zip(&self.cited_metrics).all(|(r, cited)| {
            seen.insert((r.outcome_id, i32::from(r.revision))) &&
            matches!(&cited.metric.observation, Observation::Measured { outcome_id, revision, .. }
                if *outcome_id == r.outcome_id && *revision == r.revision)
        })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OutcomeKind {
    OwnOrder,
    SupportedBusinessResult,
    Other,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Metric {
    #[serde(deserialize_with = "value::string_enum")]
    pub kind: OutcomeKind,
    pub name: Text,
    pub unit: Text,
    pub observation: Observation,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Finality {
    Provisional,
    Final,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    remote = "Self",
    tag = "state",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum Observation {
    Measured {
        outcome_id: Id,
        revision: Revision,
        #[serde(deserialize_with = "value::string_enum")]
        finality: Finality,
        value: Decimal,
        #[serde(deserialize_with = "value::object")]
        evidence: Evidence,
    },
    NotAcquired {
        #[serde(
            default,
            skip_serializing_if = "Option::is_none",
            deserialize_with = "value::optional_object"
        )]
        record: Option<crate::OutcomeRef>,
    },
    Missing {
        #[serde(
            default,
            skip_serializing_if = "Option::is_none",
            deserialize_with = "value::optional_object"
        )]
        record: Option<crate::OutcomeRef>,
    },
    NotConnected {},
    Failed {
        #[serde(
            default,
            skip_serializing_if = "Option::is_none",
            deserialize_with = "value::optional_object"
        )]
        record: Option<crate::OutcomeRef>,
    },
    Denied {},
}

impl Response {
    /// 認可済みの結果を、操作・事業・目的・仕事・要求 ID が一致する入口だけに返す。
    /// 一致しない返却候補は詳細を含まない拒否に置き換える。
    pub fn for_request(request: &Request, result: Result<Reply, ErrorCode>) -> Self {
        match result {
            Ok(reply) if reply.matches(request) => Self::Ok { result: reply },
            Ok(_) => Self::Error {
                code: ErrorCode::Denied,
            },
            Err(code) => Self::Error { code },
        }
    }
}

// 一つの読取結果の中で、同じ ID・版に複数の内容を対応させない。
fn coherent_versions(
    period: &Period,
    candidates: &[Candidate],
    metrics: &[Metric],
    drafts: &[SavedDraft],
) -> bool {
    use std::collections::HashMap;
    let mut sources = HashMap::new();
    let mut record = |e: &Evidence| *sources.entry(e.source).or_insert_with(|| e.clone()) == *e;
    for evidence in candidates
        .iter()
        .flat_map(|c| &c.evidence)
        .chain(drafts.iter().flat_map(|d| &d.cited_sources))
    {
        if !record(evidence) {
            return false;
        }
    }

    let mut current = HashMap::new();
    let mut observations = HashMap::new();
    let latest = metrics.iter().map(|m| (period, m, true));
    let cited = drafts
        .iter()
        .flat_map(|d| &d.cited_metrics)
        .map(|c| (&c.period, &c.metric, false));
    for (period, metric, is_current) in latest.chain(cited) {
        let reference = match &metric.observation {
            Observation::Measured {
                outcome_id,
                revision,
                evidence,
                ..
            } => {
                if !record(evidence) {
                    return false;
                }
                Some(crate::OutcomeRef {
                    outcome_id: *outcome_id,
                    revision: *revision,
                })
            }
            Observation::NotAcquired { record }
            | Observation::Missing { record }
            | Observation::Failed { record } => *record,
            Observation::NotConnected {} | Observation::Denied {} => None,
        };
        if let Some(crate::OutcomeRef {
            outcome_id,
            revision,
        }) = reference.as_ref()
        {
            let number = i32::from(*revision);
            if is_current {
                if current.insert(*outcome_id, number).is_some() {
                    return false;
                }
            } else if current
                .get(outcome_id)
                .is_some_and(|latest| *latest < number)
            {
                return false;
            }
            let saved = observations
                .entry((*outcome_id, *revision))
                .or_insert((period, metric));
            if *saved != (period, metric) {
                return false;
            }
        }
    }
    true
}

impl Reply {
    fn matches(&self, request: &Request) -> bool {
        match (self, request) {
            (
                Self::ReadWork {
                    scope,
                    candidates,
                    drafts,
                    metrics,
                    period,
                    ..
                },
                Request::ReadWork { .. },
            ) => {
                let mut ids = std::collections::HashSet::new();
                let mut versions = std::collections::HashSet::new();
                *scope == request.scope()
                    && coherent_versions(period, candidates, metrics, drafts)
                    && candidates.iter().all(|c| ids.insert(c.candidate_id))
                    && drafts.iter().all(|d| {
                        versions.insert((d.artifact_id, d.revision))
                            && ids.contains(&d.draft.candidate_id)
                            && d.citations_match()
                    })
            }
            (
                Self::SaveDraft {
                    scope,
                    request_id,
                    artifact_id,
                    revision,
                },
                Request::SaveDraft { target, .. },
            ) => {
                *scope == request.scope()
                    && Some(*request_id) == request.request_id()
                    && match target {
                        DraftTarget::Create {} => i32::from(*revision) == 1,
                        DraftTarget::Revise {
                            artifact_id: base_id,
                            revision: base_revision,
                        } => {
                            artifact_id == base_id
                                && i32::from(*base_revision).checked_add(1)
                                    == Some(i32::from(*revision))
                        }
                    }
            }
            (
                Self::RequestResearch {
                    scope, request_id, ..
                },
                Request::RequestResearch { .. },
            ) => *scope == request.scope() && Some(*request_id) == request.request_id(),
            _ => false,
        }
    }
}

tagged_object!(Response);

tagged_object!(Reply);

tagged_object!(Observation);
