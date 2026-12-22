//! 取込の確定と同じ取引で、許可のある顧客報告だけに新しい資料を結び付ける。
use super::{db_error, plan};
use serde_json::{Value, json};
use strait_contract::{
    ErrorCode::{self, Denied, Unavailable},
    Revision, WorkScope,
};
use strait_intake::{
    Entry, Intake, Observation, Target,
    publication::{self, Plan},
    report,
};
use tokio_postgres::Transaction;
use uuid::Uuid;

pub(super) enum Change {
    Waiting,
    Unchanged,
    Publish(Value),
}

impl Change {
    pub(super) async fn apply(
        self,
        tx: &Transaction<'_>,
        request: Uuid,
        generation: i64,
    ) -> Result<(), ErrorCode> {
        let (mode, details) = match self {
            Self::Waiting => ("waiting", None),
            Self::Unchanged => ("unchanged", None),
            Self::Publish(details) => ("publish", Some(details)),
        };
        let applied: bool = tx
            .query_one(
                "SELECT strait_lab.publish_intake($1,$2,$3,$4)",
                &[&request, &generation, &mode, &details],
            )
            .await
            .and_then(|row| row.try_get(0))
            .map_err(db_error)?;
        applied.then_some(()).ok_or(Denied)
    }
}

// 欠番が埋まった時には中間版も出典の履歴になる。未取得・欠測・補完を実測に変えない。
pub(super) fn detail(entry: Entry) -> Value {
    let observation = match entry.observation {
        Observation::Measured { value, finality } => {
            json!({"state":"measured","value":value.to_string(),"finality":finality})
        }
        Observation::Imputed { value, finality } => {
            json!({"state":"imputed","value":value.to_string(),"finality":finality})
        }
        Observation::Missing => json!({"state":"missing"}),
        Observation::Failed => json!({"state":"failed"}),
        Observation::NotAcquired => json!({"state":"not_acquired"}),
    };
    json!({"revision":entry.source.revision,"acquired_at":entry.acquired_at,"observation":observation})
}

pub(super) async fn ready(tx: &Transaction<'_>) -> Result<bool, ErrorCode> {
    // 受付だけを導入した隔離 DB には発行用 SQL がない。
    let installed: bool = tx
        .query_one(
            "SELECT to_regprocedure('strait_lab.publication_ready()') IS NOT NULL",
            &[],
        )
        .await
        .and_then(|row| row.try_get(0))
        .map_err(db_error)?;
    if !installed {
        return Ok(false);
    }
    tx.query_one("SELECT strait_lab.publication_ready()", &[])
        .await
        .and_then(|row| row.try_get(0))
        .map_err(db_error)
}

pub(super) async fn prepare(
    tx: &Transaction<'_>,
    scope: WorkScope,
    intake: &mut Intake,
) -> Result<Change, ErrorCode> {
    let (before, after, mut evidence) = crate::folio::report_basis(tx, scope).await?;
    let [cost, receptions] = plan()?;
    let selection = publication::plan(
        intake,
        scope,
        cost.source_id,
        receptions.source_id,
        after.unit_cost_sources(),
    )
    .map_err(|_| Unavailable)?;
    let (costs, counts) = match selection {
        Plan::Waiting => return Ok(Change::Waiting),
        Plan::Unchanged => return Ok(Change::Unchanged),
        Plan::Publish { cost, receptions } => (cost, receptions),
    };

    let revision = i32::from(evidence.source.revision)
        .checked_add(1)
        .ok_or(Unavailable)?;
    evidence.source.revision = Revision::try_from(revision).map_err(|_| Unavailable)?;
    let target = Target::Aggregate {
        id: evidence.source.source_id,
        revision: evidence.source.revision,
    };
    // 期間と定義は既存の資料から継承する。発行時刻は DB が新しい版に付ける。
    let basis = report::Plan {
        scope,
        subject_id: cost.subject_id,
        usage_terms_id: cost.usage_terms_id,
        cost_id: cost.source_id,
        receptions_id: receptions.source_id,
        cost_locator: "架空の費用明細"
            .to_owned()
            .try_into()
            .map_err(|_| Unavailable)?,
        receptions_locator: "架空の実受付明細"
            .to_owned()
            .try_into()
            .map_err(|_| Unavailable)?,
        after: evidence,
        event_definition: after.event_definition().clone(),
        reception_definition: after.reception_definition().clone(),
        events: after.events(),
    };
    let summary = report::compose(intake, &basis, &before).map_err(|_| Unavailable)?;
    intake
        .track(
            scope,
            target,
            &[
                summary.cost.evidence.source,
                summary.receptions.evidence.source,
            ],
        )
        .map_err(|_| Unavailable)?;
    Ok(Change::Publish(json!({
        "revision":revision,
        "after":summary.after,
        "cost":costs.into_iter().map(detail).collect::<Vec<_>>(),
        "receptions":counts.into_iter().map(detail).collect::<Vec<_>>(),
    })))
}
