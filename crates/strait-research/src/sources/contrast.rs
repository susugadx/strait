//! 計測イベントの減少を、同じ発行の前後2期の実受付と照らす。
use std::{cmp::Ordering, ops::Range};

use strait_contract::{
    Evidence, Id, Request, SourceRef,
    report::claims::{MissingCount, PairDecision, VerifiedPair, verify_pair},
};
use strait_policy::Denied;

use super::{
    Connection, HandoffError, Original, OriginalContext, PausedSearch, SearchMarker, SearchRun,
    SearchSource,
};
use crate::{
    Access, Check, Command, Interrupted, Local, Model, Pending, Receipt, Reply, Report, Settings,
    State, Ticket, aggregate::Publication, progress::Frozen,
};

pub trait ContrastSource: SearchSource {
    /// この依頼で指定した発行の両版を今も使えるか、行を取得せずに確認する。
    fn authorize_pair(
        &self,
        request: &Request,
        run_id: Id,
        sources: [SourceRef; 2],
    ) -> Result<(), Denied>;

    /// 許可を確認した同じ発行から前後の行を一緒に取得する。
    fn publication_pair(
        &mut self,
        request: &Request,
        run_id: Id,
        sources: [SourceRef; 2],
    ) -> Result<Publication<'_>, Interrupted>;
}

pub struct ContrastSearch<T = SearchRun> {
    search: T,
    contrast: Contrast,
}

struct Contrast {
    subject_id: Id,
    publication_run_id: Id,
    sources: [SourceRef; 2],
    pair: Option<VerifiedPair>,
    decision: Option<PairDecision>,
}

#[derive(Debug)]
pub struct Changes<'a> {
    pub subject_id: Id,
    pub publication_run_id: Id,
    pub evidence: &'a [Evidence; 2],
    pub events: Option<Ordering>,
    pub receptions: Option<Ordering>,
}

#[derive(Debug)]
pub struct ContrastReport<'a> {
    pub progress: Report<'a>,
    pub changes: Option<Changes<'a>>,
    /// 反証の命令を反映するまで None。未取得なら Pending で反証の受領は残さない。
    pub decision: Option<PairDecision>,
    /// 反証を試みて Pending になった場合だけ、未取得の出典版と指標を示す。
    pub missing: &'a [MissingCount],
}

impl Contrast {
    fn authorize(&self, request: &Request, local: &impl ContrastSource) -> Result<(), Denied> {
        local.authorize_pair(request, self.publication_run_id, self.sources)
    }
}

impl ContrastSearch {
    /// 受付順は前期、後期。期間の両端は集計で発行資料と照合する。
    pub fn issue(
        request: Request,
        subject_id: Id,
        sources: [SourceRef; 2],
        publication_run_id: Id,
        settings: Settings,
        local: &impl ContrastSource,
    ) -> Result<(Self, SearchMarker), Denied> {
        if sources[0].source_id == sources[1].source_id {
            return Err(Denied);
        }
        let (search, marker) = SearchRun::issue(request, sources.to_vec(), settings, local)?;
        let contrast = Contrast {
            subject_id,
            publication_run_id,
            sources,
            pair: None,
            decision: None,
        };
        contrast.authorize(&search.run.request, local)?;
        Ok((Self { search, contrast }, marker))
    }

    pub fn report(
        &mut self,
        local: &mut impl ContrastSource,
    ) -> Result<ContrastReport<'_>, Denied> {
        let progress = self.search.report(local)?;
        let contrast = &self.contrast;
        contrast.authorize(progress.request, local)?;
        let received = |check| progress.receipts.iter().any(|r| r.check == check);
        let pair = contrast
            .pair
            .as_ref()
            .filter(|_| received(Check::Aggregate));
        let changes = pair.map(|pair| Changes {
            subject_id: contrast.subject_id,
            publication_run_id: contrast.publication_run_id,
            evidence: pair.evidence(),
            events: pair.events(),
            receptions: pair.receptions(),
        });
        let decision = contrast.decision.filter(|outcome| {
            progress.awaiting.is_none()
                && (*outcome == PairDecision::Pending || received(Check::Counterexample))
        });
        let missing = pair
            .filter(|_| decision == Some(PairDecision::Pending))
            .map(VerifiedPair::missing)
            .unwrap_or_default();
        Ok(ContrastReport {
            progress,
            changes,
            decision,
            missing,
        })
    }

    pub fn originals<'a>(
        &'a mut self,
        local: &'a mut impl ContrastSource,
    ) -> Result<Vec<Original<'a>>, Denied> {
        self.search.read_originals(local, |request, source| {
            self.contrast.authorize(request, source)
        })
    }

    /// 一方の原文だけを抜粋するときも、同じ発行の両版の利用許可を再確認する。
    pub fn original_context<'a>(
        &'a mut self,
        local: &'a mut impl ContrastSource,
        source: SourceRef,
        matched: Range<usize>,
        before: usize,
        after: usize,
    ) -> Result<Option<OriginalContext<'a>>, Denied> {
        self.search
            .read_context(local, source, matched, before, after, |request, local| {
                self.contrast.authorize(request, local)
            })
    }

    fn needs_originals(check: Check) -> bool {
        matches!(check, Check::Aggregate | Check::Counterexample)
    }

    fn require_originals(&mut self, local: &mut impl ContrastSource) -> Result<(), Denied> {
        if self.originals(local)?.len() != 2 {
            return Err(Denied);
        }
        Ok(())
    }

    pub fn advance(&mut self, local: &mut impl ContrastSource) -> Result<State, Denied> {
        let next = self
            .report(local)?
            .progress
            .pending
            .first()
            .map(|p| p.check);
        if next.is_some_and(Self::needs_originals) {
            let ready = self.search.connected(local, |run, source| {
                run.can_prepare(&PairConnection {
                    source,
                    contrast: &mut self.contrast,
                })
            })?;
            if !ready {
                return Ok(self.report(local)?.progress.state);
            }
            self.require_originals(local)?;
        }
        self.search.connected(local, |run, source| {
            let mut connection = PairConnection {
                source,
                contrast: &mut self.contrast,
            };
            if let Some(step) = run.prepare(&connection)? {
                run.execute(&mut connection, step)?;
            }
            Ok(run.report(&connection)?.state)
        })
    }

    pub fn reconcile(
        &mut self,
        local: &mut impl ContrastSource,
        ticket: &Ticket,
    ) -> Result<State, Denied> {
        if matches!(ticket.command(), Command::Check(p) if Self::needs_originals(p.check)) {
            self.require_originals(local)?;
        }
        self.search.connected(local, |run, source| {
            let connection = PairConnection {
                source,
                contrast: &mut self.contrast,
            };
            run.reconcile(&connection, ticket)
        })
    }

    pub fn into_progress(
        self,
        local: &impl ContrastSource,
    ) -> Result<ContrastSearch<PausedSearch>, HandoffError<Self>> {
        if self.search.trail.is_none() || self.search.run.current(local).is_err() {
            return Err(HandoffError::Unavailable);
        }
        if self
            .contrast
            .authorize(&self.search.run.request, local)
            .is_err()
        {
            return Err(HandoffError::Retained(Box::new(self)));
        }
        self.handoff(|search, _| search.into_progress(local))
    }
}

impl<T> ContrastSearch<T> {
    fn handoff<U>(
        self,
        change: impl FnOnce(T, &Contrast) -> Result<U, HandoffError<T>>,
    ) -> Result<ContrastSearch<U>, HandoffError<Self>> {
        let contrast = self.contrast;
        match change(self.search, &contrast) {
            Ok(search) => Ok(ContrastSearch { search, contrast }),
            Err(error) => Err(error.map_retained(|search| Self { search, contrast })),
        }
    }
}

impl ContrastSearch<PausedSearch> {
    pub fn resume(
        self,
        marker: &SearchMarker,
        frozen: &Frozen<'_>,
        local: &impl ContrastSource,
    ) -> Result<ContrastSearch, HandoffError<Self>> {
        self.handoff(|paused, contrast| {
            paused.resume_if(marker, frozen, local, |request| {
                contrast.authorize(request, local).is_ok()
            })
        })
    }
}

struct PairConnection<'a, 'b, L> {
    source: &'a mut Connection<'b, L>,
    contrast: &'a mut Contrast,
}

impl<L: ContrastSource> Local for PairConnection<'_, '_, L> {
    fn access(&self) -> Option<Access<'_>> {
        let mut access = self.source.verified_access()?;
        self.contrast
            .authorize(access.request, self.source.local)
            .ok()?;
        // 未取得の組を再判定したり、矛盾に対して追加確認を自動実行したりしない。
        if self.contrast.decision.is_some() {
            access.checks = &[];
        }
        Some(access)
    }

    fn check(&mut self, request: &Request, pending: &Pending) -> Result<Receipt, Interrupted> {
        let mut receipt = Receipt {
            scope: request.scope(),
            request_id: request.request_id().ok_or(Interrupted)?,
            check: pending.check,
            versions: vec![],
            conflict: false,
        };
        let contrast = &mut *self.contrast;
        match pending.check {
            Check::Search | Check::Original => return self.source.check(request, pending),
            Check::Aggregate => {
                let Request::RequestResearch { period, .. } = request else {
                    return Err(Interrupted);
                };
                let publication = self.source.local.publication_pair(
                    request,
                    contrast.publication_run_id,
                    contrast.sources,
                )?;
                if publication.run_id != contrast.publication_run_id {
                    return Ok(receipt);
                }
                let Some(pair) = verify_pair(
                    request.scope(),
                    contrast.subject_id,
                    *period,
                    contrast.sources,
                    publication.scope,
                    publication.rows,
                ) else {
                    return Ok(receipt);
                };
                for evidence in pair.evidence() {
                    let original = self.source.trail.located.get(&evidence.source);
                    if original.map(|hit| &hit.evidence) != Some(evidence) {
                        return Ok(receipt);
                    }
                }
                contrast.pair = Some(pair);
            }
            Check::Counterexample => {
                // Run は集計を反映した後でだけ、この命令を発行する。
                let decision = contrast.pair.as_ref().ok_or(Interrupted)?.decision();
                contrast.decision = Some(decision);
                if decision == PairDecision::Pending {
                    return Ok(receipt);
                }
                receipt.conflict = decision == PairDecision::Counterexample;
            }
            Check::FollowUp => return Err(Interrupted),
        }
        receipt.versions = contrast.sources.to_vec();
        Ok(receipt)
    }

    fn summarize(&mut self, _: &Request, _: &Model, _: &[Receipt]) -> Reply {
        Reply::Unknown
    }
}
