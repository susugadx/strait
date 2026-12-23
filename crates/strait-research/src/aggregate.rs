//! 顧客運用の一つの調査で、発行済みの一版に対する一つの主張を照合する。
use strait_contract::{
    Evidence, Id, Purpose, Request, SourceRef, WorkScope,
    report::claims::{Claim, PublishedObservation, Verification, verify},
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
        local.authorize_publication(&run.request, publication_run_id, claim.source)?;
        Ok(Self {
            run,
            claim,
            publication_run_id,
            checked: None,
        })
    }

    /// 消費・中断・応答の反映は内部の同じ Run に任せる。
    pub fn advance(&mut self, local: &mut impl CountSource) -> Result<State, Denied> {
        let mut connection = Connection {
            local,
            claim: &self.claim,
            publication_run_id: self.publication_run_id,
            checked: &mut self.checked,
        };
        Ok(self.run.advance(&mut connection)?.state)
    }

    pub fn reconcile(
        &mut self,
        local: &impl CountSource,
        ticket: &Ticket,
    ) -> Result<State, Denied> {
        let access = self.run.current(local)?;
        local.authorize_publication(access.request, self.publication_run_id, self.claim.source)?;
        self.run.reconcile(local, ticket)
    }

    pub fn report(&self, local: &impl CountSource) -> Result<CountReport<'_>, Denied> {
        let progress = self.run.report(local)?;
        local.authorize_publication(
            progress.request,
            self.publication_run_id,
            self.claim.source,
        )?;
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
    claim: &'a Claim,
    publication_run_id: Id,
    checked: &'a mut Option<Confirmation>,
}

impl<L: CountSource> Local for Connection<'_, L> {
    fn access(&self) -> Option<Access<'_>> {
        let mut access = self.local.access()?;
        self.local
            .authorize_publication(access.request, self.publication_run_id, self.claim.source)
            .ok()?;
        access.model_allowed = false;
        if self.checked.is_some() {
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
        let publication =
            self.local
                .publication(request, self.publication_run_id, self.claim.source)?;
        let result = if publication.run_id == self.publication_run_id {
            verify(self.claim, publication.scope, publication.rows)
        } else {
            Verification::Unverified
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
        *self.checked = Some(Confirmation {
            claim: self.claim.clone(),
            publication_run_id: self.publication_run_id,
            evidence,
        });
        receipt.versions.push(self.claim.source);
        Ok(receipt)
    }

    fn summarize(&mut self, _: &Request, _: &Model, _: &[Receipt]) -> Reply {
        Reply::Unknown
    }
}
