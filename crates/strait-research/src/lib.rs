//! 受け付けた一実行をメモリ上で進める。接続、永続化、再送の受付は行わない。
mod access;
pub mod aggregate;
mod evidence;
pub mod progress;
pub mod sources;
mod step;

use strait_contract::{Id, Request, SourceRef, Text, WorkScope};
use strait_policy::{Denied, Session};

pub use access::Access;
pub use evidence::{Check, Observation, Pending, Receipt};
pub use step::{Command, Step, Ticket};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Model {
    pub name: Text,
    pub speed: Text,
    pub effort: Text,
    pub paid: bool,
}

/// 業務設定は対象の業務のものだけを渡す。設定一組で解決し、他の層から補わない。
pub struct Settings {
    pub request: Option<Model>,
    pub business: Option<Model>,
    pub default: Model,
}

/// モデルの記述は未検証。道具の実施記録としては採用しない。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Summary {
    pub scope: WorkScope,
    pub request_id: Id,
    pub citations: Vec<SourceRef>,
    pub body: Text,
}

pub enum Reply {
    Finished(Summary),
    Unknown,
}

#[derive(Debug)]
pub struct Interrupted;

/// 同一プロセス内の架空の道具。認可と実施記録はモデルから独立して取得する。
pub trait Local {
    fn access(&self) -> Option<Access<'_>>;
    /// 検索対象の組合せを受付時に判定する。現行検索は出典ごとに一版のみ。
    /// 利用許可や索引の状態はここで固定せず、検索時に確認する。
    fn accepts_search(&self, versions: &[SourceRef]) -> bool {
        let mut ids = std::collections::HashSet::new();
        versions.iter().all(|v| ids.insert(v.source_id))
    }

    fn check(&mut self, request: &Request, pending: &Pending) -> Result<Receipt, Interrupted>;
    fn summarize(&mut self, request: &Request, model: &Model, receipts: &[Receipt]) -> Reply;
}

/// 再開したときにもう一度照合する条件を示す。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Stop {
    Limit,
    CheckNotAllowed,
    Interrupted,
    InvalidReceipt,
    NoProgress,
    UnresolvedConflict,
    ModelNotAllowed,
    PaidRoute,
    Unsupported,
    QuotaUnknown,
    QuotaExhausted,
    ResultUnknown,
    InvalidSummary,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Ready,
    Paused(Stop),
    Complete,
}

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub struct Usage {
    pub checks: u32,
    pub model_calls: u32,
}

#[derive(Debug)]
pub struct Report<'a> {
    pub request: &'a Request,
    pub model: &'a Model,
    pub usage: Usage,
    pub receipts: &'a [Receipt],
    pub history: &'a [Observation],
    pub pending: Vec<Pending>,
    pub state: State,
    /// 反映待ちの命令。照合には使えるが、再実行はできない。
    pub awaiting: Option<&'a Ticket>,
    pub summary: Option<&'a Summary>,
}

pub struct Run {
    session: Session,
    request: Request,
    versions: Vec<SourceRef>,
    model: Model,
    usage: Usage,
    evidence: evidence::Evidence,
    state: State,
    awaiting: Option<step::Awaiting>,
    summary: Option<Summary>,
}

impl Run {
    /// 認可済みの追加調査に対して一度だけ生成する。同じ依頼の再開には同じ Run を使う。
    pub fn issue(
        request: Request,
        versions: Vec<SourceRef>,
        settings: Settings,
        local: &impl Local,
    ) -> Result<Self, Denied> {
        if !matches!(request, Request::RequestResearch { .. })
            || versions.is_empty()
            || !evidence::unique(&versions)
        {
            return Err(Denied);
        }
        let access = local.access().ok_or(Denied)?;
        access.verify(&request, &versions)?;
        if evidence::required(&request).contains(&Check::Search) && !local.accepts_search(&versions)
        {
            return Err(Denied);
        }
        Ok(Self {
            session: access.session,
            evidence: evidence::Evidence::new(&request, &versions),
            request,
            versions,
            model: settings
                .request
                .or(settings.business)
                .unwrap_or(settings.default),
            usage: Usage::default(),
            state: State::Ready,
            awaiting: None,
            summary: None,
        })
    }

    fn connection<'a>(&self, local: &'a impl Local) -> Result<Access<'a>, Denied> {
        local
            .access()
            .filter(|access| access.session == self.session && access.request == &self.request)
            .ok_or(Denied)
    }

    fn current<'a>(&self, local: &'a impl Local) -> Result<Access<'a>, Denied> {
        let access = self.connection(local)?;
        access.verify(&self.request, &self.versions)?;
        Ok(access)
    }

    /// 内部の進捗確認。実行を起動せず、撤回や照合不能なら内容を返さない。
    pub fn report(&self, local: &impl Local) -> Result<Report<'_>, Denied> {
        self.current(local)?;
        Ok(Report {
            request: &self.request,
            model: &self.model,
            usage: self.usage,
            receipts: &self.evidence.receipts,
            history: &self.evidence.history,
            pending: self.evidence.pending(&self.versions).collect(),
            state: self.state,
            awaiting: self.awaiting.as_ref().map(|pending| &pending.ticket),
            summary: self.summary.as_ref(),
        })
    }

    /// 最初の未確認から実行。呼出しの直前、反映前、返却時に許可と当時の版を照合する。
    pub fn advance(&mut self, local: &mut impl Local) -> Result<Report<'_>, Denied> {
        while let Some(step) = self.prepare(local)? {
            if self.execute(local, step)? != State::Ready {
                break;
            }
        }
        self.report(local)
    }
}
