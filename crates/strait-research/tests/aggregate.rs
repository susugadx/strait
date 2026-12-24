use std::{cell::Cell, num::NonZeroU128, slice};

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
    progress::Frozen,
    sources::{CountSearch, HandoffError, SearchIndex, SearchMarker, SearchSource, SearchTrail},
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
    research_allowed: bool,
    checks: &'static [strait_research::Check],
    current: ranking::Access,
    archive_reads: Cell<usize>,
    archive_unavailable: bool,
    publication_checks: Cell<usize>,
}

fn published(observation: &Observation, evidence: &Evidence) -> PublishedObservation {
    serde_json::from_value(serde_json::json!({
        "evidence": evidence, "content": observation
    }))
    .unwrap()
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
        Self {
            publication_scope: *scope,
            current: ranking::Access {
                scope: *scope,
                current: [(source.source_id, source.revision)].into(),
            },
            requested_run_id: id(410),
            publication_run_id: id(410),
            rows: vec![published(&observation, &document.evidence)],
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
            research_allowed: true,
            checks: &[Search, Original, Aggregate, Counterexample, FollowUp],
            archive_reads: Cell::new(0),
            archive_unavailable: false,
            publication_checks: Cell::new(0),
        }
    }

    fn read_archive<'a>(&self, documents: &'a [Document]) -> Result<&'a [Document], Interrupted> {
        self.archive_reads.set(self.archive_reads.get() + 1);
        if self.archive_unavailable {
            return Err(Interrupted);
        }
        Ok(documents)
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

    fn query(&self) -> Query {
        Query {
            scope: self.request.scope(),
            region: Some(self.document.region.clone()),
            terms: vec![text("受付")],
            exclude: vec![],
        }
    }

    fn settings() -> Settings {
        Settings {
            request: None,
            business: None,
            default: Model {
                name: text("架空"),
                speed: text("標準"),
                effort: text("標準"),
                paid: false,
            },
        }
    }

    fn issue(&self, claim: Claim) -> Result<CountRun, Denied> {
        CountRun::issue(
            self.request.clone(),
            claim,
            self.requested_run_id,
            Self::settings(),
            self,
        )
    }

    fn search(&self, claim: Claim) -> Result<(CountSearch, SearchMarker), Denied> {
        CountSearch::issue(
            self.request.clone(),
            claim,
            self.requested_run_id,
            Self::settings(),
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
            grant: self.research_allowed.then_some(grant),
            read_grant: self.read_allowed.then_some(Grant {
                operation: Operation::ReadWork,
                ..grant
            }),
            request: &self.request,
            versions: &self.readable,
            checks: self.checks,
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
                let query = self.query();
                self.trail.as_mut().unwrap().locate(
                    request,
                    pending,
                    &query,
                    &self.current,
                    docs,
                    None,
                )?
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

impl SearchSource for Fixture {
    fn index(
        &mut self,
        request: &Request,
        pending: &Pending,
    ) -> Result<SearchIndex<'_>, Interrupted> {
        assert_eq!(request, &self.request);
        assert_eq!(pending.check, Search);
        self.attempts.push(Search);
        Ok(SearchIndex {
            query: self.query(),
            current: &self.current,
            documents: slice::from_ref(&self.document),
            vectors: None,
        })
    }

    fn archive(&self, request: &Request, pending: &Pending) -> Result<&[Document], Interrupted> {
        assert_eq!(request, &self.request);
        assert_eq!(pending.check, Original);
        assert_eq!(pending.versions, [self.document.evidence.source]);
        self.read_archive(slice::from_ref(&self.document))
    }
}

impl CountSource for Fixture {
    fn authorize_publication(
        &self,
        request: &Request,
        run_id: Id,
        source: SourceRef,
    ) -> Result<(), Denied> {
        self.publication_checks
            .set(self.publication_checks.get() + 1);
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

// 実行から取り出した履歴を照合元にせず、架空の受付と期待する命令順から組み立てる。
struct Saved {
    session: Session,
    request: Request,
    versions: Vec<SourceRef>,
    model: Model,
    receipts: Vec<Receipt>,
    history: Vec<strait_research::Observation>,
}

impl Saved {
    fn new(local: &Fixture) -> Self {
        Self::for_sources(local, &[local.document.evidence.source])
    }

    fn for_sources(local: &Fixture, versions: &[SourceRef]) -> Self {
        Self {
            session: local.access().unwrap().session,
            request: local.request.clone(),
            versions: versions.to_vec(),
            model: Fixture::settings().default,
            receipts: [Search, Original, Aggregate]
                .map(|check| Receipt {
                    scope: local.request.scope(),
                    request_id: local.request.request_id().unwrap(),
                    check,
                    versions: versions.to_vec(),
                    conflict: false,
                })
                .into(),
            history: (0..3)
                .map(|receipt_index| strait_research::Observation::Recorded { receipt_index })
                .collect(),
        }
    }

    fn frozen(&self, steps: usize) -> Frozen<'_> {
        Frozen {
            session: self.session,
            request: &self.request,
            versions: &self.versions,
            model: &self.model,
            usage: Usage {
                checks: steps as u32,
                model_calls: 0,
            },
            receipts: &self.receipts[..steps],
            history: &self.history[..steps],
        }
    }
}

fn retained<T, U>(result: Result<T, HandoffError<U>>) -> U {
    let Err(HandoffError::Retained(value)) = result else {
        panic!("同じ実行を保持する")
    };
    *value
}

fn through_original(local: &mut Fixture, claim: Claim) -> (CountSearch, SearchMarker) {
    let (mut run, marker) = local.search(claim).unwrap();
    assert_eq!(run.advance(local), Ok(State::Ready));
    assert!(run.originals(local).unwrap().is_empty());
    assert_eq!(run.advance(local), Ok(State::Ready));
    assert!(run.report(local).unwrap().confirmed.is_none());
    (run, marker)
}

#[test]
fn resume_each_step_on_one_issue_and_return_to_the_cited_original_after_correction() {
    let mut local = Fixture::new(AFTER, 1);
    let four = local.receptions(Measured(4));
    let saved = Saved::new(&local);
    let (mut run, marker) = local.search(four.clone()).unwrap();
    let (_, other) = local.search(four.clone()).unwrap();
    local.limit = 1;
    assert_eq!(run.advance(&mut local), Ok(State::Ready));
    let pause = run.into_progress(&local).ok().unwrap();
    local.publication_checks.set(0);
    let pause = retained(pause.resume(&other, &saved.frozen(1), &local));
    let pause = retained(pause.resume(&marker, &saved.frozen(2), &local));
    let mut wrong = saved.frozen(1);
    let another_request = request();
    wrong.request = &another_request;
    let pause = retained(pause.resume(&marker, &wrong, &local));
    assert_eq!(local.publication_checks.get(), 0);
    let mut run = pause
        .resume(&marker, &saved.frozen(1), &local)
        .ok()
        .unwrap();
    assert_eq!(local.publication_checks.get(), 1);
    assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::Limit)));
    assert_eq!(local.archive_reads.get(), 0);
    let corrected = Fixture::new(CORRECTED, 2);
    local.current = corrected.current;
    local.readable.push(corrected.document.evidence.source);
    local.limit = 10;
    assert_eq!(run.advance(&mut local), Ok(State::Ready));
    assert_eq!(local.archive_reads.get(), 1);
    let pause = run.into_progress(&local).ok().unwrap();
    let mut run = pause
        .resume(&marker, &saved.frozen(2), &local)
        .ok()
        .unwrap();
    local.document.original = corrected.document.original;
    assert!(run.originals(&mut local).unwrap().is_empty());
    assert_eq!(run.advance(&mut local), Err(Denied));
    assert_eq!(local.attempts, [Search]);
    local.document.original = text(AFTER);
    local.checks = &[Search, Original];
    assert_eq!(
        run.advance(&mut local),
        Ok(State::Paused(Stop::CheckNotAllowed))
    );
    local.checks = &[Aggregate, Counterexample, FollowUp];
    assert_eq!(run.advance(&mut local), Ok(State::Ready));
    let pause = run.into_progress(&local).ok().unwrap();
    let mut run = pause
        .resume(&marker, &saved.frozen(3), &local)
        .ok()
        .unwrap();
    assert_eq!(
        run.advance(&mut local),
        Ok(State::Paused(Stop::CheckNotAllowed))
    );
    let result = run.report(&mut local).unwrap();
    assert_eq!(result.progress.usage, saved.frozen(3).usage);
    assert_eq!(result.progress.receipts, saved.receipts);
    assert_eq!(result.progress.pending[0].check, Counterexample);
    let matched = result.confirmed.unwrap();
    assert_eq!(matched.claim, four);
    assert_eq!(matched.publication_run_id, id(410));
    assert_eq!(matched.evidence.as_ref(), Some(&local.document.evidence));
    let docs = run.originals(&mut local).unwrap();
    assert_eq!(docs[0].document.original.as_str(), AFTER);
    let span = docs[0].spans[0].clone();
    assert_eq!(&AFTER[span.clone()], "受付");
    let corrected = corrected.document.evidence.source;
    assert!(
        run.original_context(&mut local, corrected, span.clone(), 0, 2)
            .unwrap()
            .is_none()
    );
    local.blocked_publication = Some(id(410));
    let reads = local.archive_reads.get();
    assert!(matches!(
        run.original_context(&mut local, four.source, span.clone(), 0, 2),
        Err(Denied)
    ));
    assert_eq!(local.archive_reads.get(), reads);
    local.blocked_publication = None;
    let expected = local.document.evidence.clone();
    let context = run
        .original_context(&mut local, four.source, span, 0, 2)
        .unwrap()
        .unwrap();
    assert_eq!(context.text, "受付台帳");
    assert_eq!(context.evidence, &expected);
    assert_eq!(
        run.report(&mut local).unwrap().progress.usage,
        saved.frozen(3).usage
    );
    assert_eq!(local.attempts, [Search, Aggregate]);
    assert!(local.trail.is_some());
}

#[test]
fn only_an_allowed_count_aggregate_rechecks_the_archive_before_spending() {
    let mut local = Fixture::new(BEFORE, 1);
    let claim = local.receptions(Measured(8));
    let (mut run, _) = through_original(&mut local, claim);
    let reads = local.archive_reads.get();
    local.archive_unavailable = true;
    local.limit = 2;
    assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::Limit)));
    local.limit = 3;
    local.checks = &[Original];
    assert_eq!(
        run.advance(&mut local),
        Ok(State::Paused(Stop::CheckNotAllowed))
    );
    assert_eq!(local.archive_reads.get(), reads);
    local.checks = &[Aggregate];
    assert_eq!(run.advance(&mut local), Err(Denied));
    local.archive_unavailable = false;
    local.document.original = text("保存原文の差し替え");
    assert_eq!(run.advance(&mut local), Err(Denied));
    assert_eq!(run.report(&mut local).unwrap().progress.usage.checks, 2);
    assert_eq!(local.attempts, [Search]);
    local.document.original = text(BEFORE);
    assert_eq!(run.advance(&mut local), Ok(State::Ready));
    let report = run.report(&mut local).unwrap();
    assert!(report.confirmed.is_some());
    assert_eq!(report.progress.usage.checks, 3);
    assert_eq!(local.archive_reads.get(), reads + 3);
    assert_eq!(local.attempts, [Search, Aggregate]);
}

#[test]
fn a_number_in_the_original_or_another_publication_cannot_confirm_the_claim() {
    let mut local = Fixture::new(BEFORE, 1);
    let eight = local.receptions(Measured(8));
    let (mut run, _) = through_original(&mut local, eight);
    local.publication_run_id = id(411);
    assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::NoProgress)));
    assert!(run.report(&mut local).unwrap().confirmed.is_none());
    local.publication_run_id = id(410);
    local.rows.clear();
    assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::NoProgress)));
    assert!(run.report(&mut local).unwrap().confirmed.is_none());
    assert_eq!(local.attempts, [Search, Aggregate, Aggregate]);
}

#[test]
fn count_search_requires_the_original_evidence_before_recording_an_aggregate() {
    for (contents, value) in [(ZERO, Measured(0)), (MISSING, NotAcquired)] {
        let mut local = Fixture::new(contents, 1);
        let claim = local.receptions(value);
        let saved = Saved::new(&local);
        let (mut run, _) = through_original(&mut local, claim.clone());
        let observation: Observation = serde_json::from_str(contents).unwrap();
        let original = &local.document.evidence;
        let mut relocated = original.clone();
        relocated.locator = text("同じ版を名乗る別の台帳");
        let mut later = original.clone();
        later.acquired_at = "2026-12-16T13:00:00+09:00".to_owned().try_into().unwrap();

        for changed in [relocated, later] {
            local.rows[0] = published(&observation, &changed);
            assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::NoProgress)));
            let report = run.report(&mut local).unwrap();
            assert!(report.confirmed.is_none());
            assert_eq!(report.progress.receipts, &saved.receipts[..2]);
            assert_eq!(report.progress.pending[0].check, Aggregate);
        }

        local.rows[0] = published(&observation, &local.document.evidence);
        assert_eq!(run.advance(&mut local), Ok(State::Ready));
        let report = run.report(&mut local).unwrap();
        assert_eq!(report.progress.receipts, saved.receipts);
        assert_eq!(report.progress.usage.checks, 5);
        let confirmed = report.confirmed.unwrap();
        assert_eq!(confirmed.claim, claim);
        assert_eq!(
            confirmed.evidence.as_ref(),
            (value == Measured(0)).then_some(&local.document.evidence)
        );
    }
}

#[test]
fn publication_denial_hides_the_handoff_and_only_the_original_ticket_can_apply() {
    let mut local = Fixture::new(BEFORE, 1);
    let claim = local.receptions(Measured(8));
    let saved = Saved::new(&local);
    local.blocked_publication = Some(id(410));
    assert!(matches!(local.search(claim.clone()), Err(Denied)));
    local.blocked_publication = None;
    let (mut run, marker) = through_original(&mut local, claim.clone());
    local.blocked_publication = Some(id(410));
    assert!(matches!(run.report(&mut local), Err(Denied)));
    assert!(matches!(run.originals(&mut local), Err(Denied)));
    assert_eq!(run.advance(&mut local), Err(Denied));
    let run = retained(run.into_progress(&local));
    local.blocked_publication = None;
    let pause = run.into_progress(&local).ok().unwrap();
    local.blocked_publication = Some(id(410));
    local.publication_checks.set(0);
    let pause = retained(pause.resume(&marker, &saved.frozen(2), &local));
    assert_eq!(local.publication_checks.get(), 1);
    local.blocked_publication = None;
    let mut run = pause
        .resume(&marker, &saved.frozen(2), &local)
        .ok()
        .unwrap();
    assert_eq!(local.publication_checks.get(), 2);
    local.revoke_publication_on_return = true;
    assert_eq!(run.advance(&mut local), Err(Denied));
    assert!(matches!(run.report(&mut local), Err(Denied)));
    assert!(matches!(run.originals(&mut local), Err(Denied)));
    local.blocked_publication = None;
    let mut run = retained(run.into_progress(&local));
    let waiting = run.report(&mut local).unwrap();
    assert!(waiting.confirmed.is_none());
    let ticket = waiting.progress.awaiting.unwrap().clone();
    local.rows.clear();
    let reads = local.archive_reads.get();
    assert_eq!(run.advance(&mut local), Ok(State::Ready));
    assert_eq!(local.archive_reads.get(), reads);
    assert!(run.report(&mut local).unwrap().confirmed.is_none());
    local.blocked_publication = Some(id(410));
    assert_eq!(run.reconcile(&mut local, &ticket), Err(Denied));
    let mut other = Fixture::new(BEFORE, 1);
    let (mut same, _) = through_original(&mut other, claim.clone());
    other.revoke_publication_on_return = true;
    assert_eq!(same.advance(&mut other), Err(Denied));
    other.blocked_publication = None;
    assert_eq!(same.reconcile(&mut other, &ticket), Err(Denied));
    local.blocked_publication = None;
    local.document.original = text("同じ版に見せかけた別の受付");
    assert_eq!(run.reconcile(&mut local, &ticket), Err(Denied));
    local.document.original = text(BEFORE);
    assert_eq!(run.reconcile(&mut local, &ticket), Ok(State::Ready));
    assert_eq!(run.reconcile(&mut local, &ticket), Err(Denied));
    let result = run.report(&mut local).unwrap();
    assert_eq!(result.confirmed.unwrap().claim, claim);
    assert_eq!(result.progress.usage, saved.frozen(3).usage);
    assert_eq!(local.attempts, [Search, Aggregate]);
    local.blocked_publication = Some(id(410));
    assert!(matches!(run.report(&mut local), Err(Denied)));
    assert!(matches!(run.originals(&mut local), Err(Denied)));
}

#[test]
fn a_revoked_base_grant_discards_the_search_even_when_publication_is_denied() {
    let mut local = Fixture::new(BEFORE, 1);
    let claim = local.receptions(Measured(8));
    let saved = Saved::new(&local);
    let (mut run, _) = through_original(&mut local, claim.clone());
    let (other, marker) = local.search(claim.clone()).unwrap();
    let pause = other.into_progress(&local).ok().unwrap();
    let (mut missing, _) = local.search(claim).unwrap();
    local.revoke_on_return = true;
    local.revoke_publication_on_return = true;
    assert_eq!(run.advance(&mut local), Err(Denied));
    local.read_allowed = true;
    local.research_allowed = false;
    local.publication_checks.set(0);
    assert!(matches!(
        pause.resume(&marker, &saved.frozen(0), &local),
        Err(HandoffError::Unavailable)
    ));
    local.research_allowed = true;
    local.readable.clear();
    assert!(matches!(missing.report(&mut local), Err(Denied)));
    assert_eq!(local.publication_checks.get(), 0);
    local.readable.extend(&saved.versions);
    local.blocked_publication = None;
    assert!(matches!(run.report(&mut local), Err(Denied)));
    assert!(matches!(run.originals(&mut local), Err(Denied)));
    assert_eq!(missing.advance(&mut local), Err(Denied));
    assert_eq!(local.attempts, [Search, Aggregate]);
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

mod contrast {
    use super::*;
    use std::cmp::Ordering::{Equal, Greater, Less};
    use strait_contract::report::claims::{
        MissingCount,
        PairDecision::{self, BothDecreasedCauseUnknown, PremiseNotMet},
    };
    use strait_research::sources::contrast::{ContrastSearch, ContrastSource};

    const STEADY: &str =
        include_str!("../../strait-contract/tests/fixtures/report/steady_receptions.json");

    struct Pair {
        base: Fixture,
        documents: [Document; 2],
        sources: [SourceRef; 2],
        denied: Option<SourceRef>,
        vectors: Option<ranking::Vectors>,
    }

    fn row(document: &Document) -> PublishedObservation {
        let content: Observation = serde_json::from_str(document.original.as_str()).unwrap();
        serde_json::from_value(serde_json::json!({
            "evidence": document.evidence, "content": content
        }))
        .unwrap()
    }

    impl Pair {
        fn new(before: &str, after: &str) -> Self {
            let mut base = Fixture::new(before, 1);
            let mut second = Fixture::new(after, 1).document;
            second.evidence.source.source_id = id(321);
            let sources = [base.document.evidence.source, second.evidence.source];
            let Request::RequestResearch { period, .. } = &mut base.request else {
                unreachable!()
            };
            *period = serde_json::from_value(serde_json::json!({
                "start_at": "2026-12-01T00:00:00+09:00",
                "end_at": "2026-12-15T00:00:00+09:00",
                "time_zone": "+09:00"
            }))
            .unwrap();
            base.current.current.insert(id(321), sources[1].revision);
            base.readable.push(sources[1]);
            // 発行元の行順には依存しない。
            base.rows.insert(0, row(&second));
            Self {
                documents: [base.document.clone(), second],
                base,
                sources,
                denied: None,
                vectors: None,
            }
        }

        fn issue(&self) -> Result<(ContrastSearch, SearchMarker), Denied> {
            ContrastSearch::issue(
                self.base.request.clone(),
                id(301),
                self.sources,
                self.base.requested_run_id,
                Fixture::settings(),
                self,
            )
        }

        fn through_original(&mut self) -> (ContrastSearch, SearchMarker) {
            let (mut run, marker) = self.issue().unwrap();
            assert_eq!(run.advance(self), Ok(State::Ready));
            assert!(run.originals(self).unwrap().is_empty());
            assert_eq!(run.advance(self), Ok(State::Ready));
            assert_eq!(run.originals(self).unwrap().len(), 2);
            assert!(run.report(self).unwrap().changes.is_none());
            (run, marker)
        }
    }

    impl Local for Pair {
        fn access(&self) -> Option<Access<'_>> {
            self.base.access()
        }

        fn check(&mut self, _: &Request, _: &Pending) -> Result<Receipt, Interrupted> {
            panic!("接続から任意の受領を渡さない")
        }

        fn summarize(&mut self, _: &Request, _: &Model, _: &[Receipt]) -> Reply {
            panic!("モデルは呼ばない")
        }
    }

    impl SearchSource for Pair {
        fn index(
            &mut self,
            request: &Request,
            pending: &Pending,
        ) -> Result<SearchIndex<'_>, Interrupted> {
            assert_eq!(request, &self.base.request);
            assert_eq!(pending.check, Search);
            self.base.attempts.push(Search);
            Ok(SearchIndex {
                query: self.base.query(),
                current: &self.base.current,
                documents: &self.documents,
                vectors: self.vectors.as_ref(),
            })
        }

        fn archive(
            &self,
            request: &Request,
            pending: &Pending,
        ) -> Result<&[Document], Interrupted> {
            assert_eq!(request, &self.base.request);
            assert_eq!(pending.check, Original);
            assert!(self.denied.is_none());
            self.base.read_archive(&self.documents)
        }
    }

    impl ContrastSource for Pair {
        fn authorize_pair(
            &self,
            request: &Request,
            run_id: Id,
            sources: [SourceRef; 2],
        ) -> Result<(), Denied> {
            let checks = &self.base.publication_checks;
            checks.set(checks.get() + 1);
            if request != &self.base.request
                || run_id != self.base.requested_run_id
                || sources != self.sources
                || self
                    .denied
                    .is_some_and(|version| sources.contains(&version))
            {
                return Err(Denied);
            }
            Ok(())
        }

        fn publication_pair(
            &mut self,
            request: &Request,
            run_id: Id,
            sources: [SourceRef; 2],
        ) -> Result<Publication<'_>, Interrupted> {
            self.authorize_pair(request, run_id, sources).unwrap();
            self.base.attempts.push(Aggregate);
            if self.base.interrupt {
                return Err(Interrupted);
            }
            if self.base.revoke_publication_on_return {
                self.denied = Some(sources[1]);
            }
            if self.base.revoke_on_return {
                self.base.read_allowed = false;
            }
            Ok(Publication {
                scope: self.base.publication_scope,
                run_id: self.base.publication_run_id,
                rows: &self.base.rows,
            })
        }
    }

    #[test]
    fn resumed_context_needs_both_grants_and_a_recorded_text_match() {
        let mut local = Pair::new(BEFORE, STEADY);
        let [first, second] = local.sources;
        local.documents[0].original = text("実受付は減少していない。");
        local.documents[1].original = text("入電");
        let vector = ranking::Embedding {
            model: ranking::Model {
                name: text("架空"),
                version: text("初版"),
                dimensions: 1,
            },
            values: vec![1.0],
        };
        local.vectors = Some(ranking::Vectors {
            query: vector.clone(),
            sources: [((local.base.request.scope(), second), vector)].into(),
        });
        let saved = Saved::for_sources(&local.base, &local.sources);
        let (run, marker) = local.through_original();
        let pause = run.into_progress(&local).ok().unwrap();
        let mut run = pause
            .resume(&marker, &saved.frozen(2), &local)
            .ok()
            .unwrap();
        let matched = "実".len().."実受付".len();
        let semantic = 0.."入電".len();
        let originals = run.originals(&mut local).unwrap();
        assert_eq!(originals[1].spans, slice::from_ref(&semantic));
        assert!(
            run.original_context(&mut local, second, semantic, 1, 8)
                .unwrap()
                .is_none()
        );
        local.denied = Some(second);
        assert!(matches!(
            run.original_context(&mut local, first, matched.clone(), 1, 8),
            Err(Denied)
        ));
        local.denied = None;
        local.base.publication_checks.set(0);
        let context = run
            .original_context(&mut local, first, matched.clone(), 1, 8)
            .unwrap()
            .unwrap();
        assert_eq!(context.text, "実受付は減少していない");
        assert_eq!(context.matched, matched);
        assert_eq!(context.evidence.source, first);
        assert_eq!(local.base.publication_checks.get(), 2);
        local.documents[0].original = text("実受付は減少した。");
        assert!(
            run.original_context(&mut local, first, matched.clone(), 1, 8)
                .unwrap()
                .is_none()
        );
        let progress = run.report(&mut local).unwrap().progress;
        assert_eq!(progress.usage, saved.frozen(2).usage);
        assert_eq!(progress.receipts, saved.frozen(2).receipts);
        assert_eq!(local.base.attempts, [Search]);
        local.base.readable.pop();
        assert!(matches!(
            run.original_context(&mut local, first, matched, 1, 8),
            Err(Denied)
        ));
        local.base.readable.push(second);
        assert!(matches!(run.report(&mut local), Err(Denied)));
    }

    #[test]
    fn blocked_pair_checks_do_not_reopen_the_archive() {
        for (next, spent) in [(Aggregate, 2), (Counterexample, 3)] {
            let mut local = Pair::new(BEFORE, AFTER);
            let (mut run, _) = local.through_original();
            if next == Counterexample {
                assert_eq!(run.advance(&mut local), Ok(State::Ready));
            }
            let reads = local.base.archive_reads.get();
            local.base.archive_unavailable = true;
            local.base.limit = spent;
            assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::Limit)));
            local.base.limit += 1;
            local.base.checks = &[Original];
            assert_eq!(
                run.advance(&mut local),
                Ok(State::Paused(Stop::CheckNotAllowed))
            );
            assert_eq!(local.base.archive_reads.get(), reads);
            local.base.checks = &[Aggregate, Counterexample];
            assert_eq!(run.advance(&mut local), Err(Denied));
            local.base.archive_unavailable = false;
            local.documents[1].original = text("別の後期資料");
            assert_eq!(run.advance(&mut local), Err(Denied));
            let report = run.report(&mut local).unwrap();
            assert_eq!(report.progress.usage.checks, spent);
            assert_eq!(report.progress.pending[0].check, next);
            assert_eq!(report.decision, None);
            local.documents[1].original = text(AFTER);
            assert_eq!(run.advance(&mut local), Ok(State::Ready));
            let report = run.report(&mut local).unwrap();
            assert_eq!(report.progress.usage.checks, spent + 1);
            assert_eq!(report.progress.receipts.last().unwrap().check, next);
            assert_eq!(local.base.archive_reads.get(), reads + 3);
            assert_eq!(local.base.attempts, [Search, Aggregate]);
        }
    }

    #[test]
    fn resume_with_one_check_left_and_use_the_received_pair_for_counterevidence() {
        let mut local = Pair::new(BEFORE, STEADY);
        let saved = Saved::for_sources(&local.base, &local.sources);
        local.base.limit = 3;
        let (mut run, marker) = local.through_original();
        assert_eq!(run.advance(&mut local), Ok(State::Ready));
        assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::Limit)));
        let result = run.report(&mut local).unwrap();
        assert_eq!(result.progress.receipts, saved.receipts);
        assert_eq!(result.progress.pending[0].check, Counterexample);
        assert_eq!(result.decision, None);
        let changes = result.changes.unwrap();
        assert_eq!(changes.subject_id, id(301));
        assert_eq!(changes.publication_run_id, id(410));
        assert_eq!(
            (changes.events, changes.receptions),
            (Some(Less), Some(Equal))
        );
        for (evidence, original) in changes.evidence.iter().zip(&local.documents) {
            assert_eq!(evidence, &original.evidence);
        }
        let pause = run.into_progress(&local).ok().unwrap();
        let (_, other) = local.issue().unwrap();
        local.base.publication_checks.set(0);
        let pause = retained(pause.resume(&other, &saved.frozen(3), &local));
        let pause = retained(pause.resume(&marker, &saved.frozen(2), &local));
        assert_eq!(local.base.publication_checks.get(), 0);
        local.denied = Some(local.sources[0]);
        let pause = retained(pause.resume(&marker, &saved.frozen(3), &local));
        assert_eq!(local.base.publication_checks.get(), 1);
        local.denied = None;
        let mut run = pause
            .resume(&marker, &saved.frozen(3), &local)
            .ok()
            .unwrap();
        local.base.rows.clear();
        assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::Limit)));
        local.base.limit = 4;
        local.base.checks = &[Aggregate];
        assert_eq!(
            run.advance(&mut local),
            Ok(State::Paused(Stop::CheckNotAllowed))
        );
        assert_eq!(run.report(&mut local).unwrap().decision, None);
        local.base.checks = &[Counterexample, FollowUp];
        for side in 0..2 {
            let saved = local.documents[side].original.clone();
            local.documents[side].original = text("集計後に差し替えた受付");
            assert_eq!(run.advance(&mut local), Err(Denied));
            let result = run.report(&mut local).unwrap();
            assert_eq!(result.decision, None);
            assert_eq!(result.progress.usage.checks, 3);
            assert_eq!(local.base.attempts, [Search, Aggregate]);
            local.documents[side].original = saved;
        }
        assert_eq!(run.advance(&mut local), Ok(State::Ready));
        local.base.limit = 8;
        assert_eq!(
            run.advance(&mut local),
            Ok(State::Paused(Stop::CheckNotAllowed))
        );
        let result = run.report(&mut local).unwrap();
        assert_eq!(result.decision, Some(PairDecision::Counterexample));
        assert!(result.missing.is_empty());
        let changes = result.changes.unwrap();
        assert_eq!(
            (changes.events, changes.receptions),
            (Some(Less), Some(Equal))
        );
        assert_eq!(changes.evidence.each_ref().map(|e| e.source), local.sources);
        assert_eq!(result.progress.receipts.len(), 4);
        assert!(result.progress.receipts[3].conflict);
        assert_eq!(result.progress.receipts[3].versions, local.sources);
        assert_eq!(
            result.progress.pending,
            [Pending {
                check: FollowUp,
                versions: local.sources.to_vec()
            }]
        );
        assert_eq!(
            result.progress.usage,
            Usage {
                checks: 4,
                model_calls: 0
            }
        );
        assert_eq!(local.base.attempts, [Search, Aggregate]);
        local.denied = Some(local.sources[1]);
        assert!(matches!(run.report(&mut local), Err(Denied)));
        assert!(matches!(run.originals(&mut local), Err(Denied)));
    }

    #[test]
    fn changing_only_the_first_week_changes_the_conclusion() {
        let lower = BEFORE.replace(r#""8""#, r#""3""#);
        let steady_events = BEFORE.replace(r#""20""#, r#""10""#);
        for (before, after, receptions, decision) in [
            (BEFORE, AFTER, Less, BothDecreasedCauseUnknown),
            (BEFORE, ZERO, Less, BothDecreasedCauseUnknown),
            (lower.as_str(), AFTER, Greater, PairDecision::Counterexample),
            (steady_events.as_str(), AFTER, Less, PremiseNotMet),
        ] {
            let mut local = Pair::new(before, after);
            let (mut run, _) = local.through_original();
            assert_eq!(run.advance(&mut local), Ok(State::Ready));
            assert_eq!(run.report(&mut local).unwrap().decision, None);
            assert_eq!(run.advance(&mut local), Ok(State::Ready));
            let result = run.report(&mut local).unwrap();
            assert_eq!(result.decision, Some(decision));
            assert!(result.missing.is_empty());
            assert_eq!(result.changes.unwrap().receptions, Some(receptions));
            let conflict = decision == PairDecision::Counterexample;
            assert_eq!(result.progress.receipts[3].conflict, conflict);
            assert_eq!(result.progress.pending.is_empty(), !conflict);
            if !conflict {
                assert_eq!(
                    run.advance(&mut local),
                    Ok(State::Paused(Stop::ModelNotAllowed))
                );
                assert_eq!(
                    run.report(&mut local).unwrap().progress.usage.model_calls,
                    0
                );
            }
        }
    }

    #[test]
    fn missing_counts_leave_counterevidence_open_without_another_attempt() {
        let mut missing: serde_json::Value = serde_json::from_str(BEFORE).unwrap();
        missing["events"] = serde_json::json!({"state":"not_acquired"});
        let missing = missing.to_string();
        for (before, after, events, receptions, side, metric) in [
            (BEFORE, MISSING, Some(Less), None, 1, Metric::Receptions),
            (missing.as_str(), ZERO, None, Some(Less), 0, Metric::Events),
        ] {
            let mut local = Pair::new(before, after);
            let (mut run, marker) = local.through_original();
            assert_eq!(run.advance(&mut local), Ok(State::Ready));
            let result = run.report(&mut local).unwrap();
            assert_eq!(result.decision, None);
            assert!(result.missing.is_empty());
            local.base.rows.clear();
            assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::NoProgress)));
            let expected = [MissingCount {
                source: local.sources[side],
                metric,
            }];
            assert_eq!(run.report(&mut local).unwrap().missing, expected);
            let saved = Saved::for_sources(&local.base, &local.sources);
            let mut frozen = saved.frozen(3);
            frozen.usage.checks = 4;
            let pause = run.into_progress(&local).ok().unwrap();
            let mut run = pause.resume(&marker, &frozen, &local).ok().unwrap();
            assert_eq!(
                run.advance(&mut local),
                Ok(State::Paused(Stop::CheckNotAllowed))
            );
            let result = run.report(&mut local).unwrap();
            assert_eq!(result.decision, Some(PairDecision::Pending));
            assert_eq!(result.missing, expected);
            let changes = result.changes.unwrap();
            assert_eq!((changes.events, changes.receptions), (events, receptions));
            assert_eq!(changes.evidence[side], local.documents[side].evidence);
            assert_eq!(result.progress.pending[0].check, Counterexample);
            assert_eq!(result.progress.receipts, saved.receipts);
            assert_eq!(result.progress.usage, frozen.usage);
            assert_eq!(local.base.attempts, [Search, Aggregate]);
            for source in local.sources {
                local.denied = Some(source);
                assert!(matches!(run.report(&mut local), Err(Denied)));
            }
        }
    }

    #[test]
    fn both_originals_and_publication_records_must_match_before_comparison() {
        for side in 0..2 {
            let mut local = Pair::new(BEFORE, AFTER);
            let (mut run, _) = local.through_original();
            let saved = local.documents[side].clone();
            local.documents[side].original = text("受付の別の保存原文");
            assert_eq!(run.advance(&mut local), Err(Denied));
            assert_eq!(run.report(&mut local).unwrap().progress.usage.checks, 2);
            assert_eq!(local.base.attempts, [Search]);
            local.documents[side] = saved.clone();
            let mut changed = saved.clone();
            changed.evidence.locator = text("同じ版を名乗る別の台帳");
            local.base.rows[1 - side] = row(&changed);
            assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::NoProgress)));
            local.base.rows[1 - side] = row(&saved);
            local.base.publication_run_id = id(411);
            assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::NoProgress)));
            let report = run.report(&mut local).unwrap();
            assert!(report.changes.is_none());
            assert_eq!(report.progress.pending[0].check, Aggregate);
            assert_eq!(report.progress.receipts.len(), 2);
            local.base.publication_run_id = id(410);
            assert_eq!(run.advance(&mut local), Ok(State::Ready));
            assert_eq!(run.report(&mut local).unwrap().progress.usage.checks, 5);
        }
    }

    #[test]
    fn the_fixed_pair_requires_distinct_sources_and_the_requested_subject_and_period() {
        let mut local = Pair::new(BEFORE, AFTER);
        let mut duplicate = local.sources;
        duplicate[1].source_id = duplicate[0].source_id;
        duplicate[1].revision = 2.try_into().unwrap();
        local.base.readable.push(duplicate[1]);
        assert!(matches!(
            ContrastSearch::issue(
                local.base.request.clone(),
                id(301),
                duplicate,
                id(410),
                Fixture::settings(),
                &local
            ),
            Err(Denied)
        ));
        assert_eq!(local.base.publication_checks.get(), 0);
        for invalid in ["subject", "period", "order"] {
            let mut local = Pair::new(BEFORE, AFTER);
            let mut subject = id(301);
            match invalid {
                "subject" => subject = id(302),
                "period" => {
                    let Request::RequestResearch { period, .. } = &mut local.base.request else {
                        unreachable!()
                    };
                    *period = local.documents[0].evidence.period.unwrap();
                }
                _ => local.sources.reverse(),
            }
            let (mut run, _) = ContrastSearch::issue(
                local.base.request.clone(),
                subject,
                local.sources,
                id(410),
                Fixture::settings(),
                &local,
            )
            .unwrap();
            assert_eq!(run.advance(&mut local), Ok(State::Ready));
            assert_eq!(run.advance(&mut local), Ok(State::Ready));
            assert_eq!(run.advance(&mut local), Ok(State::Paused(Stop::NoProgress)));
            assert!(run.report(&mut local).unwrap().changes.is_none());
        }
    }

    #[test]
    fn only_the_same_ticket_can_publish_a_delayed_pair_after_permission_returns() {
        let mut local = Pair::new(BEFORE, AFTER);
        for source in local.sources {
            local.denied = Some(source);
            assert!(matches!(local.issue(), Err(Denied)));
        }
        local.denied = None;
        let (mut run, _) = local.through_original();
        local.base.revoke_publication_on_return = true;
        assert_eq!(run.advance(&mut local), Err(Denied));
        assert!(matches!(run.report(&mut local), Err(Denied)));
        assert!(matches!(run.originals(&mut local), Err(Denied)));
        let mut run = retained(run.into_progress(&local));
        local.denied = None;
        let report = run.report(&mut local).unwrap();
        assert!(report.changes.is_none());
        assert_eq!(report.decision, None);
        let ticket = report.progress.awaiting.unwrap().clone();
        local.base.rows.clear();
        local.base.limit = 3;
        let reads = local.base.archive_reads.get();
        assert_eq!(run.advance(&mut local), Ok(State::Ready));
        assert_eq!(local.base.archive_reads.get(), reads);
        assert!(run.report(&mut local).unwrap().changes.is_none());
        let mut other = Pair::new(BEFORE, AFTER);
        let (mut other_run, _) = other.through_original();
        other.base.revoke_publication_on_return = true;
        assert_eq!(other_run.advance(&mut other), Err(Denied));
        other.denied = None;
        assert_eq!(other_run.reconcile(&mut other, &ticket), Err(Denied));
        local.denied = Some(local.sources[0]);
        assert_eq!(run.reconcile(&mut local, &ticket), Err(Denied));
        local.denied = None;
        local.documents[0].original = text("別の受付");
        assert_eq!(run.reconcile(&mut local, &ticket), Err(Denied));
        local.documents[0].original = text(BEFORE);
        assert_eq!(run.reconcile(&mut local, &ticket), Ok(State::Ready));
        assert_eq!(run.reconcile(&mut local, &ticket), Err(Denied));
        let report = run.report(&mut local).unwrap();
        assert_eq!(report.progress.usage.checks, 3);
        assert_eq!(report.changes.unwrap().receptions, Some(Less));
        assert_eq!(report.decision, None);
        assert_eq!(local.base.attempts, [Search, Aggregate]);
    }

    #[test]
    fn base_revocation_discards_the_search_before_asking_the_publisher() {
        let mut local = Pair::new(BEFORE, AFTER);
        let saved = Saved::for_sources(&local.base, &local.sources);
        let (resumable, marker) = local.issue().unwrap();
        let pause = resumable.into_progress(&local).ok().unwrap();
        let (mut missing, _) = local.issue().unwrap();
        let (mut run, _) = local.through_original();
        local.base.revoke_on_return = true;
        local.base.revoke_publication_on_return = true;
        assert_eq!(run.advance(&mut local), Err(Denied));
        local.base.publication_checks.set(0);
        assert!(matches!(
            pause.resume(&marker, &saved.frozen(0), &local),
            Err(HandoffError::Unavailable)
        ));
        local.base.read_allowed = true;
        local.denied = None;
        local.base.readable.pop();
        assert!(matches!(missing.report(&mut local), Err(Denied)));
        local.base.readable.push(local.sources[1]);
        assert_eq!(missing.advance(&mut local), Err(Denied));
        assert!(matches!(run.report(&mut local), Err(Denied)));
        assert!(matches!(run.originals(&mut local), Err(Denied)));
        assert_eq!(local.base.publication_checks.get(), 0);
    }
}
