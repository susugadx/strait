use super::*;
use crate::access::purpose;
use serde::Serialize;
use strait_contract::{Evidence, Text, Timestamp};
use tokio_postgres::Transaction;
use uuid::Uuid;

#[derive(Deserialize, Serialize)]
struct Material {
    #[serde(skip_serializing)]
    newest: bool,
    #[serde(skip_serializing)]
    run_id: Uuid,
    evidence: Evidence,
    content: Value,
}

#[derive(Deserialize)]
struct Version {
    artifact_id: Id,
    revision: Revision,
    kind: String,
    content: Value,
    run_id: Uuid,
    citations: Vec<SourceRef>,
    has_outcomes: bool,
    replay: bool,
}

struct Saved {
    row: Version,
    draft: Draft,
}

#[derive(Deserialize, Serialize)]
struct Event {
    action_id: Id,
    artifact_id: Id,
    revision: Revision,
    disposition: String,
    note: Text,
    recorded_at: Timestamp,
    implementation_id: Option<Id>,
    performed_at: Option<Timestamp>,
    review_at: Option<Timestamp>,
}

pub(super) struct Snapshot {
    purpose: Purpose,
    objective: Text,
    latest: Uuid,
    materials: Vec<Material>,
    saved: Vec<Saved>,
    can_record_action: bool,
    actions: Vec<Event>,
}

fn comparison(
    purpose: Purpose,
    sources: &[&Material],
) -> Result<Option<report::Comparison>, ErrorCode> {
    if sources.is_empty() {
        return Err(Denied);
    }
    if purpose == Purpose::Acquisition {
        for source in sources {
            if source.evidence.locator.as_str() != "架空の相談メモ"
                || source.evidence.period.is_some()
                || serde_json::from_value::<Text>(source.content.clone()).is_err()
            {
                return Err(Denied);
            }
        }
        return Ok(None);
    }
    let [first, second] = sources else {
        return Err(Denied);
    };
    let observation = |m: &Material| -> Result<report::Observation, ErrorCode> {
        let value: report::Observation =
            serde_json::from_value(m.content.clone()).map_err(|_| Denied)?;
        if m.evidence.locator.as_str() != "架空の受付集計"
            || Some(value.period()) != m.evidence.period
        {
            return Err(Denied);
        }
        Ok(value)
    };
    report::compare(&observation(first)?, &observation(second)?).map(Some)
}

impl Snapshot {
    pub(super) async fn load(
        tx: &Transaction<'_>,
        scope: WorkScope,
        request: Option<Uuid>,
    ) -> Result<Self, ErrorCode> {
        let row = tx
            .query_opt(
                include_str!("snapshot.sql"),
                &[
                    &uuid(scope.business_id),
                    &purpose(scope.purpose)?.0,
                    &uuid(scope.work_id),
                    &request,
                ],
            )
            .await
            .map_err(|_| Unavailable)?
            .ok_or(Denied)?;
        let objective = Text::try_from(
            row.try_get::<_, String>("objective")
                .map_err(|_| Unavailable)?,
        )
        .map_err(|_| Denied)?;
        let materials: Vec<Material> =
            serde_json::from_value(row.try_get("materials").map_err(|_| Unavailable)?)
                .map_err(|_| Denied)?;
        if materials
            .iter()
            .any(|m| m.evidence.usage_terms.as_str() != "架空資料の比較用")
        {
            return Err(Denied);
        }
        let versions: Vec<Version> =
            serde_json::from_value(row.try_get("drafts").map_err(|_| Unavailable)?)
                .map_err(|_| Denied)?;
        let mut saved = Vec::new();
        for row in versions {
            let bytes = serde_json::to_vec(&row.content).map_err(|_| Unavailable)?;
            let draft = Draft::parse(scope.purpose, &bytes).map_err(|_| Denied)?;
            let refs = draft.refs();
            if row.has_outcomes
                || row.kind != draft.kind()
                || row.citations.len() != refs.len()
                || !refs.iter().all(|s| row.citations.contains(s))
            {
                return Err(Denied);
            }
            saved.push(Saved { row, draft });
        }
        let result = Self {
            purpose: scope.purpose,
            objective,
            latest: row.try_get("run_id").map_err(|_| Unavailable)?,
            materials,
            saved,
            can_record_action: row.try_get("can_record_action").map_err(|_| Unavailable)?,
            actions: serde_json::from_value(row.try_get("actions").map_err(|_| Unavailable)?)
                .map_err(|_| Denied)?,
        };
        for event in &result.actions {
            result.check_version(event.artifact_id, event.revision)?;
        }
        for item in &result.saved {
            result.check_parent(&item.draft)?;
            let cited = result
                .cited(item.row.run_id, &item.draft.refs())
                .ok_or(Denied)?;
            comparison(scope.purpose, &cited).map_err(|_| Denied)?;
        }
        Ok(result)
    }

    pub(super) fn check_version(
        &self,
        artifact_id: Id,
        revision: Revision,
    ) -> Result<(), ErrorCode> {
        self.saved
            .iter()
            .any(|item| item.row.artifact_id == artifact_id && item.row.revision == revision)
            .then_some(())
            .ok_or(Denied)
    }

    fn check_parent(&self, draft: &Draft) -> Result<(), ErrorCode> {
        if let Some((id, revision)) = draft.article()
            && !self.saved.iter().any(|item| {
                item.row.artifact_id == id
                    && item.row.revision == revision
                    && item.row.kind == "article"
            })
        {
            return Err(Denied);
        }
        Ok(())
    }

    fn cited(&self, run: Uuid, refs: &[SourceRef]) -> Option<Vec<&Material>> {
        refs.iter()
            .map(|r| {
                self.materials
                    .iter()
                    .find(|m| m.run_id == run && m.evidence.source == *r)
            })
            .collect()
    }

    pub(super) fn read(&self, scope: WorkScope) -> Result<Value, ErrorCode> {
        let current: Vec<_> = self
            .materials
            .iter()
            .filter(|m| {
                m.run_id == self.latest && (self.purpose != Purpose::Acquisition || m.newest)
            })
            .collect();
        let mut drafts = Vec::new();
        for item in &self.saved {
            let row = &item.row;
            let sources = self.cited(row.run_id, &item.draft.refs()).ok_or(Denied)?;
            drafts.push(json!({
                "artifact_id":row.artifact_id,"revision":row.revision,"draft":row.content,
                "cited_sources":sources.iter().map(|m|&m.evidence).collect::<Vec<_>>(),
                "cited_content":sources.iter().map(|m|&m.content).collect::<Vec<_>>(),
                "comparison":comparison(self.purpose,&sources)?
            }));
        }
        let mut result = json!({
            "operation":"read_work","scope":scope,"objective":self.objective,"sources":current,
            "comparison":comparison(self.purpose,&current)?,"drafts":drafts,
            "can_record_action":self.can_record_action,"actions":self.actions
        });
        if self.purpose == Purpose::Acquisition {
            // 引用可能な旧版は今回の資料組だけから選ぶ。別の実行の履歴は混ぜない。
            let previous: Vec<_> = self
                .materials
                .iter()
                .filter(|m| m.run_id == self.latest && !m.newest)
                .filter(|m| comparison(self.purpose, &[m]).is_ok())
                .collect();
            result["previous_sources"] = json!(previous);
        }
        Ok(result)
    }

    pub(super) fn replay(&self, edit: &Edit) -> Result<Option<(Id, Revision)>, ErrorCode> {
        let Some(saved) = self.saved.iter().find(|v| v.row.replay) else {
            return Ok(None);
        };
        let row = &saved.row;
        let same_target = match edit.target {
            DraftTarget::Create {} => i32::from(row.revision) == 1,
            DraftTarget::Revise {
                artifact_id,
                revision,
            } => {
                artifact_id == row.artifact_id && i32::from(revision) == i32::from(row.revision) - 1
            }
        };
        if !same_target || saved.draft != edit.draft {
            return Err(Conflict);
        }
        Ok(Some((row.artifact_id, row.revision)))
    }

    pub(super) fn prepare(&self, edit: &Edit) -> Result<(Id, Revision, Uuid), ErrorCode> {
        self.check_parent(&edit.draft)?;
        let (artifact_id, next) = match edit.target {
            DraftTarget::Create {} => (
                Id::try_from(Uuid::new_v4().to_string()).map_err(|_| Unavailable)?,
                1,
            ),
            DraftTarget::Revise {
                artifact_id,
                revision,
            } => {
                let previous = self
                    .saved
                    .iter()
                    .rev()
                    .find(|v| v.row.artifact_id == artifact_id)
                    .ok_or(Denied)?;
                if previous.row.revision != revision {
                    return Err(Conflict);
                }
                if previous.draft.kind() != edit.draft.kind()
                    || previous.draft.article() != edit.draft.article()
                {
                    return Err(Denied);
                }
                (
                    artifact_id,
                    i32::from(revision).checked_add(1).ok_or(Conflict)?,
                )
            }
        };
        // 訂正前の資料も参照できる。異なる実行の資料をつないで比較しない。
        let refs = edit.draft.refs();
        let (run, materials) = self
            .materials
            .iter()
            .filter(|m| Some(&m.evidence.source) == refs.first())
            .find_map(|m| {
                self.cited(m.run_id, &refs)
                    .map(|sources| (m.run_id, sources))
            })
            .ok_or(Denied)?;
        comparison(self.purpose, &materials)?;
        Ok((
            artifact_id,
            Revision::try_from(next).map_err(|_| Conflict)?,
            run,
        ))
    }
}
