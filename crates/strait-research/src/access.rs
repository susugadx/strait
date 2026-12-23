use std::num::NonZeroU128;
use strait_contract::{Id, Purpose, Request, SourceRef};
use strait_policy::{self as policy, Denied, Grant, Operation, Session};
use uuid::Uuid;

use crate::{Check, Model};

/// 信頼する接続側が現在の主体・仕事について照合した許可と能力。
/// versions はこの仕事で利用できる当時の版。最新の版で置き換えない。
pub struct Access<'a> {
    pub session: Session,
    /// 追加調査と仕事の閲覧は、現在の許可を別々に取得する。
    pub grant: Option<Grant>,
    pub read_grant: Option<Grant>,
    pub request: &'a Request,
    pub versions: &'a [SourceRef],
    pub checks: &'a [Check],
    pub model_allowed: bool,
    pub supported: &'a [Model],
    pub remaining: Option<u32>,
    /// この実行に許された累積回数。再開しても消費分は戻らない。
    pub limit: u32,
}

fn key(id: Id) -> NonZeroU128 {
    let uuid = Uuid::parse_str(&String::from(id)).expect("共通契約で検証したUUID");
    NonZeroU128::new(uuid.as_u128()).expect("共通契約で検証した非ゼロID")
}

impl Access<'_> {
    pub(super) fn verify(&self, request: &Request, versions: &[SourceRef]) -> Result<(), Denied> {
        let scope = request.scope();
        let requested = policy::WorkScope {
            business_id: key(scope.business_id),
            work_id: key(scope.work_id),
            purpose: match scope.purpose {
                Purpose::Sales => policy::Purpose::Sales,
                Purpose::Acquisition => policy::Purpose::Acquisition,
                Purpose::ClientOperations => policy::Purpose::ClientOperations,
                Purpose::Exploration => policy::Purpose::Exploration,
            },
        };
        policy::authorize(
            self.session,
            requested,
            Operation::ReadWork,
            self.read_grant,
        )?;
        policy::authorize(
            self.session,
            requested,
            Operation::RequestResearch,
            self.grant,
        )?;
        // 許可はこの照合で取得した版だけを使い、再開をまたいで保持しない。
        let allowed: std::collections::HashSet<_> = self.versions.iter().copied().collect();
        if self.request != request || !versions.iter().all(|v| allowed.contains(v)) {
            return Err(Denied);
        }
        Ok(())
    }
}
