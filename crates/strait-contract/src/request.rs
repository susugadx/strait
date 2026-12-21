use serde::{Deserialize, Serialize};

use crate::{ErrorCode, Id, OutcomeRef, Period, Revision, SourceRef, Text, WorkScope, value};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    remote = "Self",
    tag = "operation",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum Request {
    ReadWork {
        #[serde(deserialize_with = "value::object")]
        scope: WorkScope,
    },
    SaveDraft {
        #[serde(deserialize_with = "value::object")]
        scope: WorkScope,
        request_id: Id,
        target: DraftTarget,
        #[serde(deserialize_with = "value::object")]
        draft: DraftContent,
    },
    RequestResearch {
        #[serde(deserialize_with = "value::object")]
        scope: WorkScope,
        request_id: Id,
        #[serde(deserialize_with = "value::object")]
        target: ResearchTarget,
        #[serde(deserialize_with = "value::object")]
        period: Period,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    remote = "Self",
    tag = "mode",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum DraftTarget {
    Create {},
    Revise { artifact_id: Id, revision: Revision },
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DraftContent {
    pub candidate_id: Id,
    pub proposal: Text,
    pub outreach: Text,
    #[serde(deserialize_with = "value::unique_objects")]
    pub source_versions: Vec<SourceRef>,
    #[serde(deserialize_with = "value::unique_objects")]
    pub outcome_versions: Vec<OutcomeRef>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ResearchTarget {
    pub region: Text,
    pub industry: Text,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Submission {
    New,
    Replay,
    Conflict,
}

impl Request {
    /// Web と専用 MCP は生の JSON から同じ検証を行う。詳細な解析エラーは返さない。
    pub fn from_json(input: &[u8]) -> Result<Self, ErrorCode> {
        serde_json::from_slice(input).map_err(|_| ErrorCode::InvalidInput)
    }

    pub fn scope(&self) -> WorkScope {
        match self {
            Self::ReadWork { scope }
            | Self::SaveDraft { scope, .. }
            | Self::RequestResearch { scope, .. } => *scope,
        }
    }

    pub fn request_id(&self) -> Option<Id> {
        match self {
            Self::ReadWork { .. } => None,
            Self::SaveDraft { request_id, .. } | Self::RequestResearch { request_id, .. } => {
                Some(*request_id)
            }
        }
    }

    /// 認可後、同じ主体・事業の request_id で検索した元の要求と照合する。
    /// 読取は変更要求の照合対象外。結果の保存と同時実行の制御は呼出側が行う。
    pub fn classify_submission(&self, previous: Option<&Self>) -> Option<Submission> {
        let request_id = self.request_id()?;
        let matching_id = previous.filter(|prior| {
            prior.scope().business_id == self.scope().business_id
                && prior.request_id() == Some(request_id)
        });

        Some(match matching_id {
            None => Submission::New,
            Some(prior) if prior == self => Submission::Replay,
            Some(_) => Submission::Conflict,
        })
    }
}

tagged_object!(Request);

tagged_object!(DraftTarget);
