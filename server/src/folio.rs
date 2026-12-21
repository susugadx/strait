//! 手元の出典を使う自社集客と顧客運用。公開・送信・計測の依頼は受け付けない。
mod snapshot;

use crate::{
    access::{Write, authorized, key_used, uuid},
    local::{Context, connect},
};
use serde::Deserialize;
use serde_json::{Value, json, value::RawValue};
use strait_contract::{
    DraftTarget,
    ErrorCode::{self, Conflict, Denied, InvalidInput, Unavailable},
    Id, Purpose, Request, Revision, SourceRef, WorkScope, acquisition, report,
};
use strait_policy::{Entry, Operation};

use snapshot::Snapshot;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Save<'a> {
    operation: String,
    scope: WorkScope,
    request_id: Id,
    target: DraftTarget,
    #[serde(borrow)]
    draft: &'a RawValue,
}

#[derive(PartialEq, Eq)]
enum Draft {
    Copy(acquisition::Draft),
    Report(report::Draft),
}

impl Draft {
    fn parse(purpose: Purpose, bytes: &[u8]) -> Result<Self, ErrorCode> {
        match purpose {
            Purpose::Acquisition => serde_json::from_slice(bytes).map(Self::Copy),
            Purpose::ClientOperations => serde_json::from_slice(bytes).map(Self::Report),
            _ => return Err(Denied),
        }
        .map_err(|_| InvalidInput)
    }

    fn kind(&self) -> &'static str {
        match self {
            Self::Copy(d) => d.kind(),
            Self::Report(_) => "report",
        }
    }

    fn article(&self) -> Option<(Id, Revision)> {
        match self {
            Self::Copy(d) => d.article(),
            Self::Report(_) => None,
        }
    }

    fn refs(&self) -> Vec<SourceRef> {
        match self {
            Self::Copy(d) => d.source_versions().to_vec(),
            Self::Report(d) => d.source_versions().to_vec(),
        }
    }

    fn content(&self) -> Result<Value, ErrorCode> {
        match self {
            Self::Copy(d) => serde_json::to_value(d),
            Self::Report(d) => serde_json::to_value(d),
        }
        .map_err(|_| Unavailable)
    }
}

struct Edit {
    id: Id,
    target: DraftTarget,
    draft: Draft,
}

fn parse(ctx: &Context, input: &[u8]) -> Result<Option<Edit>, ErrorCode> {
    // 形だけを先に検査し、重複キーの検出には受け取ったバイト列を使う。
    let raw: Value = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
    if raw["operation"] == "read_work" {
        let req = Request::from_json(input)?;
        if req.scope() != ctx.scope {
            return Err(Denied);
        }
        return Ok(None);
    }
    if ctx.session.entry != Entry::Web {
        return Err(Denied);
    }
    if !raw["scope"].is_object() || !raw["scope"]["purpose"].is_string() {
        return Err(InvalidInput);
    }
    let data: Save<'_> = serde_json::from_slice(input).map_err(|_| InvalidInput)?;
    if data.operation != "save_draft" {
        return Err(InvalidInput);
    }
    if data.scope != ctx.scope {
        return Err(Denied);
    }
    let draft = Draft::parse(ctx.scope.purpose, data.draft.get().as_bytes())?;
    Ok(Some(Edit {
        id: data.request_id,
        target: data.target,
        draft,
    }))
}

// 施策にも、原稿の読取と同じ出典・派生元・保存版の検査を適用する。
pub(super) async fn check_action_target(
    tx: &tokio_postgres::Transaction<'_>,
    scope: WorkScope,
    artifact_id: Id,
    revision: Revision,
) -> Result<(), ErrorCode> {
    let snapshot = Snapshot::load(tx, scope, None).await?;
    snapshot.check_version(artifact_id, revision)?;
    // 旧版だけが正常でも、現在の資料の比較を含む仕事全体を開けなければ確定しない。
    snapshot.read(scope)?;
    Ok(())
}

pub(super) async fn execute(ctx: &Context, input: &[u8]) -> Result<Value, ErrorCode> {
    let edit = parse(ctx, input)?;
    let mut client = connect().await?;
    let scope = ctx.scope;
    for retry in [false, true] {
        let tx = client.transaction().await.map_err(|_| Unavailable)?;
        if !authorized(&tx, ctx.session, scope, Operation::ReadWork).await? {
            tx.commit().await.map_err(|_| Unavailable)?;
            return Err(Denied);
        }
        let snapshot = Snapshot::load(&tx, scope, edit.as_ref().map(|e| uuid(e.id))).await?;
        let result = if let Some(edit) = &edit {
            if !authorized(&tx, ctx.session, scope, Operation::SaveDraft).await? {
                tx.commit().await.map_err(|_| Unavailable)?;
                return Err(Denied);
            }
            let (artifact_id, revision) = if let Some(saved) = snapshot.replay(edit)? {
                saved
            } else {
                if retry {
                    return Err(Conflict);
                }
                if key_used(&tx, edit.id).await? {
                    tx.rollback().await.map_err(|_| Unavailable)?;
                    continue;
                }
                let (artifact_id, revision, run) = snapshot.prepare(edit)?;
                let refs = edit.draft.refs();
                let write = Write {
                    scope,
                    request_id: edit.id,
                    artifact_id,
                    revision,
                    run,
                    kind: edit.draft.kind(),
                    content: edit.draft.content()?,
                    sources: &refs,
                };
                if !write.insert(&tx).await? {
                    tx.rollback().await.map_err(|_| Unavailable)?;
                    continue;
                }
                (artifact_id, revision)
            };
            json!({"operation":"save_draft","scope":scope,"request_id":edit.id,"artifact_id":artifact_id,"revision":revision})
        } else {
            snapshot.read(scope)?
        };
        tx.commit().await.map_err(|_| Unavailable)?;
        return Ok(json!({"status":"ok","result":result}));
    }
    Err(Conflict)
}
