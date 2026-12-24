//! 顧客運用の一つの調査で、発行済みの一版に対する一つの主張を照合する。
use strait_contract::{
    Evidence, Id, Purpose, Request, SourceRef, WorkScope,
    report::claims::{Claim, PublishedObservation, Verification, verify, verify_with_original},
};
use strait_policy::Denied;

use crate::{
    Access, Check, Interrupted, Local, Model, Pending, Receipt, Reply, Report, Run, Settings,
    State, Ticket,
};

/// 接続側が許可を確認して発行元から取得した、同じ仕事・発行実行の行。
pub struct Publication<'a> {
    pub scope: WorkScope,
    pub run_id: Id,
    pub rows: &'a [PublishedObservation],
}

pub trait CountSource: Local {
    /// この依頼で発行済みの資料を今も使えるかを、行の再取得なしで確認する。
    /// 新規発行・道具の呼出許可とは別。照合できない場合も拒否する。
    fn authorize_publication(
        &self,
        request: &Request,
        run_id: Id,
        source: SourceRef,
    ) -> Result<(), Denied>;

    /// 発行元の実行 ID は調査の要求 ID とは別。取得した行とその由来を一緒に返す。
    fn publication(
        &mut self,
        request: &Request,
        run_id: Id,
        source: SourceRef,
    ) -> Result<Publication<'_>, Interrupted>;
}

/// 受領が版単位なので、一実行で照合する主張を途中で入れ替えない。
pub struct CountRun {
    run: Run,
    count: CountCheck,
}

/// 一つの実行に固定する照合条件と応答。検索記録を持つ実行も同じ判定を使う。
pub(super) struct CountCheck {
    claim: Claim,
    publication_run_id: Id,
    checked: Option<Confirmation>,
}

#[derive(Debug)]
pub struct Confirmation {
    pub claim: Claim,
    pub publication_run_id: Id,
    /// 実測値の一致時だけ所在などを参照できる。未取得の一致は claim.value で区別する。
    pub evidence: Option<Evidence>,
}

#[derive(Debug)]
pub struct CountReport<'a> {
    pub progress: Report<'a>,
    pub confirmed: Option<&'a Confirmation>,
}

impl CountRun {
    pub fn issue(
        request: Request,
        claim: Claim,
        publication_run_id: Id,
        settings: Settings,
        local: &impl CountSource,
    ) -> Result<Self, Denied> {
        let (run, count) = CountCheck::issue(request, claim, publication_run_id, settings, local)?;
        Ok(Self { run, count })
    }

    /// 消費・中断・応答の反映は内部の同じ Run に任せる。
    pub fn advance(&mut self, local: &mut impl CountSource) -> Result<State, Denied> {
        let mut connection = self.count.connect(local, None);
        Ok(self.run.advance(&mut connection)?.state)
    }

    pub fn reconcile(
        &mut self,
        local: &impl CountSource,
        ticket: &Ticket,
    ) -> Result<State, Denied> {
        let access = self.run.current(local)?;
        self.count.authorize(access.request, local)?;
        self.run.reconcile(local, ticket)
    }

    pub fn report(&self, local: &impl CountSource) -> Result<CountReport<'_>, Denied> {
        self.count.report(self.run.report(local)?, local)
    }
}

impl CountCheck {
    pub(super) fn issue(
        request: Request,
        claim: Claim,
        publication_run_id: Id,
        settings: Settings,
        local: &impl CountSource,
    ) -> Result<(Run, Self), Denied> {
        let Request::RequestResearch { scope, period, .. } = &request else {
            return Err(Denied);
        };
        if scope.purpose != Purpose::ClientOperations
            || *scope != claim.scope
            || *period != claim.period
        {
            return Err(Denied);
        }
        let run = Run::issue(request, vec![claim.source], settings, local)?;
        let count = Self {
            claim,
            publication_run_id,
            checked: None,
        };
        count.authorize(&run.request, local)?;
        Ok((run, count))
    }

    pub(super) fn connect<'a>(
        &'a mut self,
        local: &'a mut impl CountSource,
        original: Option<Evidence>,
    ) -> impl Local + 'a {
        Connection {
            local,
            count: self,
            original,
        }
    }

    pub(super) fn authorize(
        &self,
        request: &Request,
        local: &impl CountSource,
    ) -> Result<(), Denied> {
        local.authorize_publication(request, self.publication_run_id, self.claim.source)
    }

    pub(super) fn report<'a>(
        &'a self,
        progress: Report<'a>,
        local: &impl CountSource,
    ) -> Result<CountReport<'a>, Denied> {
        self.authorize(progress.request, local)?;
        // 実行直後に許可を失うと、復帰後も受領を反映するまで照合結果は未公開。
        let confirmed = self.checked.as_ref().filter(|_| {
            progress
                .receipts
                .iter()
                .any(|receipt| receipt.check == Check::Aggregate)
        });
        Ok(CountReport {
            progress,
            confirmed,
        })
    }
}

struct Connection<'a, L> {
    local: &'a mut L,
    count: &'a mut CountCheck,
    original: Option<Evidence>,
}

impl<L: CountSource> Local for Connection<'_, L> {
    fn access(&self) -> Option<Access<'_>> {
        let mut access = self.local.access()?;
        self.count.authorize(access.request, self.local).ok()?;
        access.model_allowed = false;
        if self.count.checked.is_some() {
            access.checks = &[];
        }
        Some(access)
    }

    fn check(&mut self, request: &Request, pending: &Pending) -> Result<Receipt, Interrupted> {
        match pending.check {
            Check::Search | Check::Original => return self.local.check(request, pending),
            Check::Aggregate => {}
            Check::Counterexample | Check::FollowUp => return Err(Interrupted),
        }
        let CountCheck {
            claim,
            publication_run_id,
            checked,
        } = &mut *self.count;
        let publication = self
            .local
            .publication(request, *publication_run_id, claim.source)?;
        let result = if publication.run_id != *publication_run_id {
            Verification::Unverified
        } else if let Some(original) = &self.original {
            verify_with_original(claim, publication.scope, publication.rows, original)
        } else {
            verify(claim, publication.scope, publication.rows)
        };
        let mut receipt = Receipt {
            scope: request.scope(),
            request_id: request.request_id().ok_or(Interrupted)?,
            check: Check::Aggregate,
            versions: vec![],
            conflict: false,
        };
        let evidence = match result {
            Verification::CountMatched(evidence) => Some(evidence.clone()),
            Verification::NotAcquired => None,
            Verification::Unverified => return Ok(receipt),
        };
        *checked = Some(Confirmation {
            claim: claim.clone(),
            publication_run_id: *publication_run_id,
            evidence,
        });
        receipt.versions.push(claim.source);
        Ok(receipt)
    }

    fn summarize(&mut self, _: &Request, _: &Model, _: &[Receipt]) -> Reply {
        Reply::Unknown
    }
}
