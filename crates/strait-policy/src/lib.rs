//! 認証された入口と選択中の事業を、要求の対象および現在の許諾と照合する。
//! ID は検証済みの非ゼロ UUID を 128 ビット整数として渡す。

use std::num::NonZeroU128;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Entry {
    Web,
    Mcp,
    Worker,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Purpose {
    Sales,
    Acquisition,
    ClientOperations,
    Exploration,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Operation {
    ReadWork,
    SaveDraft,
    RequestResearch,
    ExternalSend,
    CrossBusinessAggregate,
    SharedTraining,
    Other,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Session {
    pub actor_id: NonZeroU128,
    pub selected_business_id: NonZeroU128,
    pub entry: Entry,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct WorkScope {
    pub business_id: NonZeroU128,
    pub purpose: Purpose,
    pub work_id: NonZeroU128,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Grant {
    pub actor_id: NonZeroU128,
    pub entry: Entry,
    pub scope: WorkScope,
    pub operation: Operation,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Denied;

/// 実行・再開・返却のたびに現在の許諾を渡す。許諾の取得失敗も None とする。
/// 返却値に処理対象の存在や拒否理由の詳細を含めない。
pub fn authorize(
    session: Session,
    scope: WorkScope,
    operation: Operation,
    current: Option<Grant>,
) -> Result<(), Denied> {
    let supported = matches!(
        (session.entry, operation),
        (Entry::Web | Entry::Worker | Entry::Mcp, Operation::ReadWork)
            | (
                Entry::Web | Entry::Worker,
                Operation::SaveDraft | Operation::RequestResearch
            )
    );
    if !supported {
        return Err(Denied);
    }
    authorize_matching_grant(session, scope, operation, current)
}

/// 同じ取引の `begin_mcp` で接続別の資格、対象、操作を照合した結果を渡す。
/// 許可が確認できた場合だけ `Some` とし、確認できなかった場合は `None` とする。
/// 返却値に処理対象の存在や拒否理由の詳細を含めない。
pub fn authorize_issued_mcp(
    session: Session,
    scope: WorkScope,
    operation: Operation,
    current: Option<Grant>,
) -> Result<(), Denied> {
    if !matches!(
        (session.entry, scope.purpose, operation),
        (
            Entry::Mcp,
            Purpose::Sales | Purpose::Acquisition | Purpose::ClientOperations,
            Operation::ReadWork | Operation::SaveDraft
        )
    ) {
        return Err(Denied);
    }
    authorize_matching_grant(session, scope, operation, current)
}

fn authorize_matching_grant(
    session: Session,
    scope: WorkScope,
    operation: Operation,
    current: Option<Grant>,
) -> Result<(), Denied> {
    let requested = Grant {
        actor_id: session.actor_id,
        entry: session.entry,
        scope,
        operation,
    };
    if scope.business_id == session.selected_business_id && current == Some(requested) {
        Ok(())
    } else {
        Err(Denied)
    }
}
