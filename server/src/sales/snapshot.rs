use serde::{Deserialize, de::DeserializeOwned};
use strait_contract::{
    Candidate, DraftContent, DraftTarget, ErrorCode, Evidence, Id, Period, Reply, Request,
    ResearchTarget, Revision, SavedDraft, SourceRef, Submission, WorkScope,
};
use tokio_postgres::{Row, Transaction};
use uuid::Uuid;

use super::{Denied, Unavailable, uuid};

#[derive(Deserialize)]
struct Recipient {
    run_id: Uuid,
    source_count: usize,
    candidate: Candidate,
}

#[derive(Deserialize)]
struct Proposal {
    artifact_id: Id,
    revision: Revision,
    draft: serde_json::Value,
    citations: Vec<SourceRef>,
    has_metrics: bool,
    replay: bool,
}

pub(super) struct Snapshot {
    target: ResearchTarget,
    period: Period,
    recipients: Vec<Recipient>,
    drafts: Vec<SavedDraft>,
    replay: Option<usize>,
}

fn decode<T: DeserializeOwned>(row: &Row, key: &str) -> Result<T, ErrorCode> {
    serde_json::from_value(row.try_get(key).map_err(|_| Unavailable)?).map_err(|_| Denied)
}

// 旧版の content は任意の JSON。配列をフィールド順で原稿に変換しない。
fn restore_draft(value: serde_json::Value) -> Result<DraftContent, ErrorCode> {
    if !value.is_object() {
        return Err(Denied);
    }
    serde_json::from_value(value).map_err(|_| Denied)
}

pub(crate) fn permitted(source: &Evidence) -> bool {
    source.published_at.is_none()
        && source.period.is_none()
        && source.usage_terms.as_str() == "架空資料の比較用"
        && permitted_locator(source.locator.as_str())
}

pub(crate) fn permitted_locator(locator: &str) -> bool {
    matches!(
        locator,
        "https://blue.example.invalid/contact"
            | "https://green.example.invalid/contact"
            | "https://blue.example.invalid/registry"
            | "https://green.example.invalid/registry"
    )
}

fn citations<'a>(
    recipients: &'a [Recipient],
    draft: &DraftContent,
) -> Result<(&'a Recipient, Vec<&'a Evidence>), ErrorCode> {
    let recipient = recipients
        .iter()
        .find(|r| r.candidate.candidate_id == draft.candidate_id)
        .ok_or(Denied)?;
    let evidence = &recipient.candidate.evidence;
    if !draft.outcome_versions.is_empty() || draft.source_versions.is_empty() != evidence.is_empty()
    {
        return Err(Denied);
    }
    let mut cited = Vec::new();
    for source in &draft.source_versions {
        cited.push(
            evidence
                .iter()
                .find(|e| e.source == *source)
                .ok_or(Denied)?,
        );
    }
    Ok((recipient, cited))
}

impl Snapshot {
    pub(super) async fn load(tx: &Transaction<'_>, request: &Request) -> Result<Self, ErrorCode> {
        let scope = request.scope();
        let row = tx
            .query_opt(
                include_str!("snapshot.sql"),
                &[
                    &uuid(scope.business_id),
                    &uuid(scope.work_id),
                    &request.request_id().map(uuid),
                ],
            )
            .await
            .map_err(|_| Unavailable)?
            .ok_or(Denied)?;

        let Request::RequestResearch {
            scope: input_scope,
            target,
            period,
            request_id,
        } = decode(&row, "input")?
        else {
            return Err(Denied);
        };
        if input_scope != scope
            || uuid(request_id)
                != row
                    .try_get::<_, Uuid>("request_id")
                    .map_err(|_| Unavailable)?
        {
            return Err(Denied);
        }
        let recipients: Vec<Recipient> = decode(&row, "candidates")?;
        if recipients.iter().any(|r| {
            r.source_count != r.candidate.evidence.len()
                || !r.candidate.evidence.iter().all(permitted)
        }) {
            return Err(Denied);
        }
        let mut drafts = Vec::new();
        let mut replay = None;
        for p in decode::<Vec<Proposal>>(&row, "drafts")? {
            let draft = restore_draft(p.draft)?;
            // 発見と作成の実行は異なってもよい。作成時の実行と資料版は複合外部キーが照合する。
            let (_, cited) = citations(&recipients, &draft)?;
            // 保存済みの紐付けも本文と照合し、返却順は本文の参照順で固定する。
            if p.has_metrics
                || p.citations.len() != cited.len()
                || !cited.iter().all(|e| p.citations.contains(&e.source))
            {
                return Err(Denied);
            }
            if p.replay {
                replay = Some(drafts.len());
            }
            drafts.push(SavedDraft {
                artifact_id: p.artifact_id,
                revision: p.revision,
                draft,
                cited_sources: cited.into_iter().cloned().collect(),
                cited_metrics: vec![],
            });
        }
        Ok(Self {
            target,
            period,
            recipients,
            drafts,
            replay,
        })
    }

    pub(super) fn has_receipt(&self) -> bool {
        self.replay.is_some()
    }

    pub(super) fn read(self, scope: WorkScope) -> Reply {
        Reply::ReadWork {
            scope,
            target: self.target,
            period: self.period,
            candidates: self.recipients.into_iter().map(|r| r.candidate).collect(),
            drafts: self.drafts,
            metrics: vec![],
        }
    }

    // 版1は新規、それ以降の基点は必ず直前の版。再送は現在の最新版と比べない。
    pub(super) fn prepare(&self, request: &Request) -> Result<(Reply, Option<Uuid>), ErrorCode> {
        let Request::SaveDraft {
            scope,
            request_id,
            target,
            ref draft,
        } = *request
        else {
            return Err(Denied);
        };
        let (artifact_id, revision, new_run) = if let Some(index) = self.replay {
            let saved = &self.drafts[index];
            let previous = Request::SaveDraft {
                scope,
                request_id,
                draft: saved.draft.clone(),
                target: match i32::from(saved.revision) {
                    1 => DraftTarget::Create {},
                    n => DraftTarget::Revise {
                        artifact_id: saved.artifact_id,
                        revision: Revision::try_from(n - 1).map_err(|_| Denied)?,
                    },
                },
            };
            if request.classify_submission(Some(&previous)) != Some(Submission::Replay) {
                return Err(ErrorCode::Conflict);
            }
            (saved.artifact_id, saved.revision, None)
        } else {
            let (recipient, _) = citations(&self.recipients, draft)?;
            let (artifact, next) = match target {
                // 過去の下書きのために復元した候補は、新しい原稿の宛先にしない。
                DraftTarget::Create {} if !recipient.candidate.in_comparison => {
                    return Err(ErrorCode::Conflict);
                }
                DraftTarget::Create {} => (
                    Id::try_from(Uuid::new_v4().to_string()).map_err(|_| Unavailable)?,
                    1,
                ),
                DraftTarget::Revise {
                    artifact_id,
                    revision,
                } => {
                    let latest = self
                        .drafts
                        .iter()
                        .rev()
                        .find(|d| d.artifact_id == artifact_id)
                        .ok_or(Denied)?;
                    if latest.revision != revision {
                        return Err(ErrorCode::Conflict);
                    }
                    if latest.draft.candidate_id != draft.candidate_id {
                        return Err(Denied);
                    }
                    (
                        artifact_id,
                        i32::from(revision)
                            .checked_add(1)
                            .ok_or(ErrorCode::Conflict)?,
                    )
                }
            };
            (
                artifact,
                Revision::try_from(next).map_err(|_| Denied)?,
                Some(recipient.run_id),
            )
        };
        Ok((
            Reply::SaveDraft {
                scope,
                request_id,
                artifact_id,
                revision,
            },
            new_run,
        ))
    }
}

#[test]
fn restores_only_complete_draft_objects() {
    use serde_json::json;
    let raw =
        include_bytes!("../../../crates/strait-contract/tests/fixtures/save_draft.request.json");
    let Request::SaveDraft { draft, .. } = Request::from_json(raw).unwrap() else {
        panic!("下書き保存の例が必要");
    };
    let mut content = json!(draft);
    assert_eq!(restore_draft(content.clone()), Ok(draft.clone()));
    let array = json!([
        draft.candidate_id,
        draft.proposal,
        draft.outreach,
        draft.source_versions,
        draft.outcome_versions
    ]);
    assert_eq!(restore_draft(array), Err(Denied));
    content["proposal"] = json!(false);
    assert_eq!(restore_draft(content), Err(Denied));
    let mut missing = json!(draft);
    missing.as_object_mut().unwrap().remove("outreach");
    assert_eq!(restore_draft(missing), Err(Denied));
}
