use std::{num::NonZeroU128, slice};

use strait_contract::{
    Evidence, Id, Purpose, Request, SourceRef, Text, WorkScope,
    report::{
        Observation,
        claims::{
            Claim, ClaimValue,
            ClaimValue::{Measured, NotAcquired},
            Metric, PublishedObservation,
        },
    },
};
use strait_policy::{self as policy, Denied, Entry, Grant, Operation, Session};
use strait_ranking::{self as ranking, Document, Kind, Query};
use strait_research::{
    Access,
    Check::{Aggregate, Counterexample, FollowUp, Original, Search},
    Interrupted, Local, Model, Pending, Receipt, Reply, Settings, State, Stop, Usage,
    aggregate::{CountRun, CountSource, Publication},
    sources::SearchTrail,
};

const BEFORE: &str = include_str!("../../strait-contract/tests/fixtures/report/before.json");
const AFTER: &str = include_str!("../../strait-contract/tests/fixtures/report/after.json");
const CORRECTED: &str = include_str!("../../strait-contract/tests/fixtures/report/corrected.json");
const ZERO: &str = include_str!("../../strait-contract/tests/fixtures/report/zero.json");
const MISSING: &str = include_str!("../../strait-contract/tests/fixtures/report/unavailable.json");

fn id(number: u32) -> Id {
    format!("00000000-0000-4000-8000-{number:012}")
        .try_into()
        .unwrap()
}

fn text(value: &str) -> Text {
    value.to_owned().try_into().unwrap()
}

fn request() -> Request {
    Request::from_json(include_bytes!(
        "../../strait-contract/tests/fixtures/request_research.request.json"
    ))
    .unwrap()
}

struct Fixture {
    request: Request,
    trail: Option<SearchTrail>,
    document: Document,
    readable: Vec<SourceRef>,
    publication_scope: WorkScope,
    requested_run_id: Id,
    publication_run_id: Id,
    rows: Vec<PublishedObservation>,
    limit: u32,
    attempts: Vec<strait_research::Check>,
    interrupt: bool,
    revoke_on_return: bool,
    revoke_publication_on_return: bool,
    blocked_publication: Option<Id>,
    read_allowed: bool,
}

impl Fixture {
    fn new(contents: &str, revision: i32) -> Self {
        let mut request = request();
        let Request::RequestResearch {
            scope,
            target,
            period,
            ..
        } = &mut request
        else {
            panic!("追加調査の依頼が必要");
        };
        let observation: Observation = serde_json::from_str(contents).unwrap();
        scope.purpose = Purpose::ClientOperations;
        *period = observation.period();
        let source = SourceRef {
            source_id: id(320),
            revision: revision.try_into().unwrap(),
        };
        let document = Document {
            scope: *scope,
            region: target.region.clone(),
            kind: Kind::Original,
            original: text(contents),
            evidence: Evidence {
                source,
                period: Some(*period),
                acquired_at: "2026-12-16T12:00:00+09:00".to_owned().try_into().unwrap(),
                published_at: None,
                locator: text("架空市の週別受付台帳"),
                usage_terms: text("この仕事の報告に利用"),
            },
        };
        let row = serde_json::from_value(serde_json::json!({
            "evidence": document.evidence, "content": observation
        }))
        .unwrap();
        Self {
            publication_scope: *scope,
            requested_run_id: id(410),
            publication_run_id: id(410),
            rows: vec![row],
            trail: Some(SearchTrail::new(&request).unwrap()),
            request,
            document,
            readable: vec![source],
            limit: 10,
            attempts: vec![],
            interrupt: false,
            revoke_on_return: false,
            revoke_publication_on_return: false,
            blocked_publication: None,
            read_allowed: true,
        }
    }

    fn receptions(&self, value: ClaimValue) -> Claim {
        Claim {
            scope: self.document.scope,
            subject_id: id(301),
            metric: Metric::Receptions,
            definition: text("受付台帳に登録した問い合わせ件数"),
            period: self.document.evidence.period.unwrap(),
            unit: text("件"),
            source: self.document.evidence.source,
            value,
        }
    }

    fn issue(&self, claim: Claim) -> Result<CountRun, Denied> {
        let settings = Settings {
            request: None,
            business: None,
            default: Model {
                name: text("架空"),
                speed: text("標準"),
                effort: text("標準"),
                paid: false,
            },
        };
        CountRun::issue(
            self.request.clone(),
            claim,
            self.requested_run_id,
            settings,
            self,
        )
    }
}

impl Local for Fixture {
    fn access(&self) -> Option<Access<'_>> {
        let session = Session {
            actor_id: NonZeroU128::new(8).unwrap(),
            selected_business_id: NonZeroU128::new(0x4000_8000_0000_0000_0001).unwrap(),
            entry: Entry::Worker,
        };
        let grant = Grant {
            actor_id: session.actor_id,
            entry: session.entry,
            scope: policy::WorkScope {
                business_id: session.selected_business_id,
                work_id: NonZeroU128::new(0x4000_8000_0000_0000_0003).unwrap(),
                purpose: policy::Purpose::ClientOperations,
            },
            operation: Operation::RequestResearch,
        };
        Some(Access {
            session,
            grant: Some(grant),
            read_grant: self.read_allowed.then_some(Grant {
                operation: Operation::ReadWork,
                ..grant
            }),
            request: &self.request,
            versions: &self.readable,
            checks: &[Search, Original, Aggregate, Counterexample, FollowUp],
            model_allowed: true,
            supported: &[],
            remaining: Some(1),
            limit: self.limit,
        })
    }

    fn check(&mut self, request: &Request, pending: &Pending) -> Result<Receipt, Interrupted> {
        self.attempts.push(pending.check);
        let docs = slice::from_ref(&self.document);
        let versions = match pending.check {
            Search => {
                let query = Query {
                    scope: request.scope(),
                    region: Some(self.document.region.clone()),
                    terms: vec![text("受付")],
                    exclude: vec![],
                };
                let source = self.document.evidence.source;
                let current = ranking::Access {
                    scope: self.document.scope,
                    current: [(source.source_id, source.revision)].into(),
                };
                self.trail
                    .as_mut()
                    .unwrap()
                    .locate(request, pending, &query, &current, docs, None)?
            }
            // この実行の原文は一版のみ。照合後の検索記録は集計の再開に使わない。
            Original => self
                .trail
                .take()
                .unwrap()
                .originals(request, pending, &self.readable, docs)?
                .iter()
                .map(|hit| hit.document.evidence.source)
                .collect(),
            _ => panic!("集計の素通しや反証の自動実行はしない"),
        };
        Ok(Receipt {
            scope: request.scope(),
            request_id: request.request_id().unwrap(),
            check: pending.check,
            versions,
            conflict: false,
        })
    }

    fn summarize(&mut self, _: &Request, _: &Model, _: &[Receipt]) -> Reply {
        panic!("モデルは呼ばない")
    }
}

impl CountSource for Fixture {
    fn authorize_publication(
        &self,
        request: &Request,
        run_id: Id,
        source: SourceRef,
    ) -> Result<(), Denied> {
        if request != &self.request
            || source != self.document.evidence.source
            || run_id != self.requested_run_id
            || self.blocked_publication == Some(run_id)
        {
            return Err(Denied);
        }
        Ok(())
    }

    fn publication(
        &mut self,
        request: &Request,
        run_id: Id,
        source: SourceRef,
    ) -> Result<Publication<'_>, Interrupted> {
        self.attempts.push(Aggregate);
        assert_eq!(request, &self.request);
        self.authorize_publication(request, run_id, source).unwrap();
        assert_eq!(source, self.document.evidence.source);
        if self.interrupt {
            return Err(Interrupted);
        }
        if self.revoke_on_return {
            self.read_allowed = false;
        }
        if self.revoke_publication_on_return {
            self.blocked_publication = Some(run_id);
        }
        Ok(Publication {
            scope: self.publication_scope,
            run_id: self.publication_run_id,
            rows: &self.rows,
        })
    }
}

fn unverified(mut local: Fixture, claim: Claim) {
    let mut run = local.issue(claim).unwrap();
    assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::NoProgress)));
    let result = run.report(&local).unwrap();
    assert!(result.confirmed.is_none());
    assert_eq!(result.progress.receipts.len(), 2);
    assert_eq!(
        result
            .progress
            .pending
            .iter()
            .map(|p| p.check)
            .collect::<Vec<_>>(),
        [Aggregate, Counterexample]
    );
    assert_eq!(
        result.progress.usage,
        Usage {
            checks: 3,
            model_calls: 0
        }
    );
}

#[test]
fn one_claim_per_run_even_for_the_same_request_and_revision() {
    let mut local = Fixture::new(BEFORE, 1);
    let eight = local.receptions(Measured(8));
    let mut run = local.issue(eight.clone()).unwrap();
    let mut same = Fixture::new(BEFORE, 1);
    let mut another = same.issue(eight.clone()).unwrap();
    assert_eq!(
        run.advance(&mut local),
        Ok(State::Paused(Stop::CheckNotAllowed))
    );
    let result = run.report(&local).unwrap();
    let confirmed = result.confirmed.unwrap();
    assert_eq!(confirmed.claim, eight);
    assert_eq!(confirmed.publication_run_id, id(410));
    assert_eq!(confirmed.evidence.as_ref(), Some(&local.document.evidence));
    assert_eq!(result.progress.receipts[2].versions, [eight.source]);
    assert_eq!(result.progress.pending[0].check, Counterexample);
    assert_eq!(result.progress.usage.model_calls, 0);
    assert!(another.report(&same).unwrap().confirmed.is_none());

    let mut events = eight.clone();
    events.metric = Metric::Events;
    events.definition = text("問い合わせフォームの送信完了イベント数");
    events.value = Measured(20);
    let mut event_source = Fixture::new(BEFORE, 1);
    let mut event_run = event_source.issue(events.clone()).unwrap();
    assert!(event_run.report(&event_source).unwrap().confirmed.is_none());
    event_run.advance(&mut event_source).unwrap();
    assert_eq!(
        event_run
            .report(&event_source)
            .unwrap()
            .confirmed
            .unwrap()
            .claim,
        events
    );
    assert_eq!(run.report(&local).unwrap().confirmed.unwrap().claim, eight);
    same.rows.clear();
    assert_eq!(
        another.advance(&mut same),
        Ok(State::Paused(Stop::NoProgress))
    );
    assert!(another.report(&same).unwrap().confirmed.is_none());
}

#[test]
fn wrong_count_subject_definition_and_origin_do_not_imply_a_conflict() {
    let mut local = Fixture::new(BEFORE, 1);
    let claim = local.receptions(Measured(8));
    for changed in [
        Claim {
            value: Measured(18),
            ..claim.clone()
        },
        Claim {
            subject_id: id(302),
            ..claim.clone()
        },
        Claim {
            definition: text("別の受付定義"),
            ..claim.clone()
        },
    ] {
        unverified(Fixture::new(BEFORE, 1), changed);
    }
    local.publication_run_id = local.request.request_id().unwrap();
    unverified(local, claim.clone());
    let mut other = Fixture::new(BEFORE, 1);
    other.publication_scope.work_id = id(4);
    unverified(other, claim);
}

#[test]
fn matching_values_from_another_revision_cannot_confirm_the_cited_revision() {
    let mut local = Fixture::new(AFTER, 1);
    let claim = local.receptions(Measured(4));
    let same_value = Fixture::new(AFTER, 2);
    local.readable.push(same_value.document.evidence.source);
    local.rows = same_value.rows;
    unverified(local, claim);
}

#[test]
fn a_weekly_count_cannot_answer_a_monthly_request_or_a_different_work() {
    let mut local = Fixture::new(BEFORE, 1);
    let mut other = local.receptions(Measured(8));
    other.scope.work_id = id(4);
    assert!(matches!(local.issue(other), Err(Denied)));
    let claim = local.receptions(Measured(8));
    let mut run = local.issue(claim.clone()).unwrap();
    let Request::RequestResearch { period: month, .. } = request() else {
        unreachable!()
    };
    let Request::RequestResearch { period, .. } = &mut local.request else {
        unreachable!()
    };
    *period = month;
    assert!(matches!(local.issue(claim), Err(Denied)));
    assert_eq!(run.advance(&mut local), Err(Denied));
    assert!(local.attempts.is_empty());
}

#[test]
fn recorded_absence_and_measured_zero_are_distinct() {
    for (contents, correct, wrong) in [
        (ZERO, Measured(0), NotAcquired),
        (MISSING, NotAcquired, Measured(0)),
    ] {
        let mut local = Fixture::new(contents, 1);
        let claim = local.receptions(correct);
        let mut run = local.issue(claim.clone()).unwrap();
        run.advance(&mut local).unwrap();
        let result = run.report(&local).unwrap();
        let confirmed = result.confirmed.unwrap();
        assert_eq!(confirmed.claim, claim);
        assert_eq!(confirmed.evidence.is_some(), correct == Measured(0));
        let wrong_claim = local.receptions(wrong);
        unverified(Fixture::new(contents, 1), wrong_claim);
    }
}

#[test]
fn resume_only_the_interrupted_aggregate_after_a_limit_and_correction() {
    let mut local = Fixture::new(AFTER, 1);
    let mut run = local.issue(local.receptions(Measured(4))).unwrap();
    local.interrupt = true;
    local.limit = 3;
    assert_eq!(
        run.advance(&mut local),
        Ok(State::Paused(Stop::Interrupted))
    );
    local.interrupt = false;
    assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::Limit)));
    assert_eq!(local.attempts, [Search, Original, Aggregate]);
    assert!(run.report(&local).unwrap().confirmed.is_none());

    let corrected = Fixture::new(CORRECTED, 2);
    local.readable.push(corrected.document.evidence.source);
    let old_run = std::mem::replace(&mut local.publication_run_id, id(411));
    let old_rows = std::mem::replace(&mut local.rows, corrected.rows);
    local.limit = 10;
    assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::NoProgress)));
    assert!(run.report(&local).unwrap().confirmed.is_none());
    local.publication_run_id = old_run;
    local.rows = old_rows;
    assert_eq!(
        run.advance(&mut local),
        Ok(State::Paused(Stop::CheckNotAllowed))
    );
    let report = run.report(&local).unwrap();
    let confirmed = report.confirmed.unwrap();
    assert_eq!(confirmed.publication_run_id, old_run);
    assert_eq!(confirmed.evidence.as_ref(), Some(&local.document.evidence));
    assert_eq!(
        report.progress.usage,
        Usage {
            checks: 5,
            model_calls: 0
        }
    );
    assert_eq!(
        local.attempts,
        [Search, Original, Aggregate, Aggregate, Aggregate]
    );
    local.readable.remove(0);
    assert!(matches!(run.report(&local), Err(Denied)));
    assert_eq!(run.advance(&mut local), Err(Denied));
}

#[test]
fn revoked_publication_hides_progress_and_preserves_the_pending_response() {
    let mut local = Fixture::new(BEFORE, 1);
    let claim = local.receptions(Measured(8));
    let mut run = local.issue(claim.clone()).unwrap();
    local.blocked_publication = Some(id(410));
    assert!(matches!(local.issue(claim.clone()), Err(Denied)));
    assert_eq!(run.advance(&mut local), Err(Denied));
    assert!(local.attempts.is_empty());

    local.blocked_publication = None;
    local.revoke_publication_on_return = true;
    assert_eq!(run.advance(&mut local), Err(Denied));
    assert!(matches!(run.report(&local), Err(Denied)));
    local.blocked_publication = None;
    let waiting = run.report(&local).unwrap();
    assert!(waiting.confirmed.is_none());
    let ticket = waiting.progress.awaiting.unwrap().clone();
    local.blocked_publication = Some(id(410));
    assert_eq!(run.reconcile(&local, &ticket), Err(Denied));

    // 同じ版を使う別の発行の許可には影響しない。
    let mut other = Fixture::new(BEFORE, 1);
    other.requested_run_id = id(411);
    other.publication_run_id = id(411);
    other.blocked_publication = local.blocked_publication;
    let mut other_run = other.issue(claim).unwrap();
    other_run.advance(&mut other).unwrap();
    assert!(other_run.report(&other).unwrap().confirmed.is_some());

    local.rows.clear();
    local.blocked_publication = None;
    assert_eq!(run.reconcile(&local, &ticket), Ok(State::Ready));
    assert_eq!(run.reconcile(&local, &ticket), Err(Denied));
    assert_eq!(run.report(&local).unwrap().progress.usage.checks, 3);
    assert_eq!(local.attempts, [Search, Original, Aggregate]);
    local.blocked_publication = Some(id(410));
    assert!(matches!(run.report(&local), Err(Denied)));
    assert_eq!(run.advance(&mut local), Err(Denied));
    local.blocked_publication = None;
    let confirmed = run.report(&local).unwrap().confirmed.unwrap();
    assert_eq!(confirmed.publication_run_id, id(410));
    assert_eq!(confirmed.claim.value, Measured(8));
}

#[test]
fn a_returned_count_is_hidden_until_the_same_run_reconciles_it_once() {
    let mut local = Fixture::new(BEFORE, 1);
    let mut run = local.issue(local.receptions(Measured(8))).unwrap();
    local.revoke_on_return = true;
    assert_eq!(run.advance(&mut local), Err(Denied));
    assert!(matches!(run.report(&local), Err(Denied)));
    local.read_allowed = true;
    let waiting = run.report(&local).unwrap();
    assert!(waiting.confirmed.is_none());
    assert_eq!(waiting.progress.receipts.len(), 2);
    let ticket = waiting.progress.awaiting.unwrap().clone();

    let mut same = Fixture::new(BEFORE, 1);
    same.revoke_on_return = true;
    let mut other = same.issue(same.receptions(Measured(8))).unwrap();
    assert_eq!(other.advance(&mut same), Err(Denied));
    local.read_allowed = false;
    assert_eq!(run.reconcile(&local, &ticket), Err(Denied));
    local.read_allowed = true;
    same.read_allowed = true;
    assert_eq!(other.reconcile(&same, &ticket), Err(Denied));
    local.rows.clear();
    assert_eq!(run.reconcile(&local, &ticket), Ok(State::Ready));
    assert_eq!(run.reconcile(&local, &ticket), Err(Denied));
    assert_eq!(
        run.advance(&mut local),
        Ok(State::Paused(Stop::CheckNotAllowed))
    );
    let result = run.report(&local).unwrap();
    assert_eq!(result.confirmed.unwrap().claim.value, Measured(8));
    assert_eq!(
        result.progress.usage,
        Usage {
            checks: 3,
            model_calls: 0
        }
    );
    assert!(other.report(&same).unwrap().confirmed.is_none());
    local.read_allowed = false;
    assert!(matches!(run.report(&local), Err(Denied)));
}
