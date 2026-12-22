mod unit_cost;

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

#[derive(Deserialize, Serialize)]
struct Outcome {
    implementation_id: Id,
    outcome_id: Id,
    revision: Revision,
    kind: String,
    metric: String,
    unit: String,
    period: strait_contract::Period,
    observation_status: String,
    finality: Option<String>,
    value: Option<u32>,
    note: Text,
    observed_at: Timestamp,
    measurement_run_id: Id,
    source_id: Id,
    source_revision: Revision,
}

pub(super) struct Snapshot {
    purpose: Purpose,
    objective: Text,
    latest: Uuid,
    waiting: bool,
    materials: Vec<Material>,
    saved: Vec<Saved>,
    can_record_action: bool,
    actions: Vec<Event>,
    can_record_outcome: bool,
    outcomes: Vec<Outcome>,
}

struct Resolved<'a> {
    sources: Vec<&'a Material>,
    comparison: Option<report::Comparison>,
    unit_cost: Option<report::unit_cost::UnitCost>,
}

impl Resolved<'_> {
    fn attach(&self, target: &mut Value) {
        target["comparison"] = json!(self.comparison);
        if let Some(value) = &self.unit_cost {
            target["unit_cost"] = json!(value);
        }
    }
}

fn valid_memo(source: &Material) -> bool {
    source.evidence.locator.as_str() == "架空の相談メモ"
        && source.evidence.period.is_none()
        && serde_json::from_value::<Text>(source.content.clone()).is_ok()
}

// 発行済みの最後の実行は、待機中も内容を検査してから次の集計の基点に使う。
pub(crate) async fn report_basis(
    tx: &Transaction<'_>,
    scope: WorkScope,
) -> Result<(report::Observation, report::Observation, Evidence), ErrorCode> {
    let snapshot = Snapshot::load(tx, scope, None).await?;
    let basis = snapshot.resolve_report(snapshot.latest, None)?;
    let [before, after] = basis.sources.as_slice() else {
        return Err(Denied);
    };
    Ok((
        unit_cost::observation(before)?,
        unit_cost::observation(after)?,
        after.evidence.clone(),
    ))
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
            waiting: row.try_get("waiting").map_err(|_| Unavailable)?,
            materials,
            saved,
            can_record_action: row.try_get("can_record_action").map_err(|_| Unavailable)?,
            can_record_outcome: row.try_get("can_record_outcome").map_err(|_| Unavailable)?,
            outcomes: serde_json::from_value(row.try_get("outcomes").map_err(|_| Unavailable)?)
                .map_err(|_| Denied)?,
            actions: serde_json::from_value(row.try_get("actions").map_err(|_| Unavailable)?)
                .map_err(|_| Denied)?,
        };
        for event in &result.actions {
            result.check_version(event.artifact_id, event.revision)?;
        }
        // 施策とその結果は同じ SQL の時点から読む。実施版に戻れない観測は返さない。
        for outcome in &result.outcomes {
            if !result.actions.iter().any(|event| {
                event.disposition == "accepted"
                    && event.implementation_id == Some(outcome.implementation_id)
            }) {
                return Err(Denied);
            }
        }
        for item in &result.saved {
            result.check_parent(&item.draft)?;
            result
                .resolve(item.row.run_id, Some(&item.draft.refs()))
                .map_err(|_| Denied)?;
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

    fn resolve(&self, run: Uuid, refs: Option<&[SourceRef]>) -> Result<Resolved<'_>, ErrorCode> {
        if self.purpose == Purpose::ClientOperations {
            return self.resolve_report(run, refs);
        }
        let sources = match refs {
            Some(refs) => self.cited(run, refs).ok_or(Denied)?,
            None => self
                .materials
                .iter()
                .filter(|m| m.run_id == run && m.newest)
                .collect(),
        };
        if sources.is_empty() || !sources.iter().all(|m| valid_memo(m)) {
            return Err(Denied);
        }
        Ok(Resolved {
            sources,
            comparison: None,
            unit_cost: None,
        })
    }

    pub(super) fn read(&self, scope: WorkScope) -> Result<Value, ErrorCode> {
        let current = self.resolve(self.latest, None)?;
        let mut drafts = Vec::new();
        for item in &self.saved {
            let row = &item.row;
            let cited = self.resolve(row.run_id, Some(&item.draft.refs()))?;
            let mut draft = json!({
                "artifact_id":row.artifact_id,"revision":row.revision,"draft":row.content,
                "cited_sources":cited.sources.iter().map(|m|&m.evidence).collect::<Vec<_>>(),
                "cited_content":cited.sources.iter().map(|m|&m.content).collect::<Vec<_>>()
            });
            cited.attach(&mut draft);
            drafts.push(draft);
        }
        let mut result = json!({
            "operation":"read_work","scope":scope,"objective":self.objective,"sources":current.sources,
            "drafts":drafts,
            "can_record_action":self.can_record_action,"actions":self.actions,
            "can_record_outcome":self.can_record_outcome,"outcomes":self.outcomes
        });
        if self.waiting {
            result["current_status"] = json!("waiting");
            result["sources"] = json!([]);
            result["comparison"] = Value::Null;
        } else {
            current.attach(&mut result);
        }
        if self.purpose == Purpose::Acquisition {
            // 引用可能な旧版は今回の資料組だけから選ぶ。別の実行の履歴は混ぜない。
            let previous: Vec<_> = self
                .materials
                .iter()
                .filter(|m| m.run_id == self.latest && !m.newest)
                .filter(|m| valid_memo(m))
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
        // SQL は実行の新しい順。指定版が揃う最初の実行に決め、そこで明細が
        // 欠けていても古い実行で代用しない。再送の検査には保存済みの実行を使う。
        let refs = edit.draft.refs();
        let run = self
            .materials
            .iter()
            .filter(|m| Some(&m.evidence.source) == refs.first())
            .find(|m| self.cited(m.run_id, &refs).is_some())
            .map(|m| m.run_id)
            .ok_or(Denied)?;
        self.resolve(run, Some(&refs))?;
        Ok((
            artifact_id,
            Revision::try_from(next).map_err(|_| Conflict)?,
            run,
        ))
    }
}
