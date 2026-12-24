use std::{num::NonZeroU128, ops::Range};

use strait_contract::{Evidence, Id, Purpose, Request, SourceRef, Text};
use strait_policy::{self as policy, Entry, Grant, Operation, Session};
use strait_ranking::rerank::Provenance::Primary;
use strait_ranking::{self as ranking, Candidates, Document, Kind, Query, search};
use strait_research::sources::SearchTrail;
use strait_research::{
    Access, Check, Interrupted, Local, Model, Observation, Pending, Receipt, Reply, Run, Settings,
    State, Stop,
};

const BEFORE: &str = "先月分。受付は減少していない。ただし休業日は未集計。";
const AFTER: &str = "先月分。受付は減少した。休業日も集計済み。";

fn text(value: &str) -> Text {
    value.to_owned().try_into().unwrap()
}

fn id(number: u32) -> Id {
    format!("00000000-0000-4000-8000-{number:012}")
        .try_into()
        .unwrap()
}

struct SearchFixture {
    request: Request,
    session: Session,
    grant: Option<Grant>,
    read_grant: Option<Grant>,
    current: ranking::Access,
    readable: Vec<SourceRef>,
    index: Vec<Document>,
    archived: Vec<Document>,
    trail: SearchTrail,
    verified_spans: Vec<Vec<Range<usize>>>,
    originals: Vec<Document>,
    attempts: Vec<Pending>,
    limit: u32,
}

impl SearchFixture {
    fn new() -> Self {
        let mut request = Request::from_json(include_bytes!(
            "../../strait-contract/tests/fixtures/request_research.request.json"
        ))
        .unwrap();
        let Request::RequestResearch {
            scope,
            target,
            period,
            ..
        } = &mut request
        else {
            panic!("追加調査の架空例が必要");
        };
        scope.purpose = Purpose::ClientOperations;
        let document = |number, revision: i32, body, acquired_at: &str| Document {
            scope: *scope,
            evidence: Evidence {
                source: SourceRef {
                    source_id: id(number),
                    revision: revision.try_into().unwrap(),
                },
                acquired_at: acquired_at.to_owned().try_into().unwrap(),
                locator: text("架空市の受付台帳"),
                published_at: None,
                period: Some(period.clone()),
                usage_terms: text("架空の顧客運用の試験"),
            },
            region: target.region.clone(),
            kind: Kind::Original,
            original: text(body),
        };
        let before = document(10, 1, BEFORE, "2027-01-02T09:00:00+09:00");
        let after = document(10, 2, AFTER, "2027-01-03T09:00:00+09:00");
        let other = document(
            11,
            1,
            "受付の減少を伝える別資料。",
            "2027-01-02T09:00:00+09:00",
        );
        let fixed = before.evidence.source;
        let extra = other.evidence.source;
        let current = ranking::Access {
            scope: *scope,
            current: [
                (fixed.source_id, fixed.revision),
                (extra.source_id, extra.revision),
            ]
            .into(),
        };
        let business_id = NonZeroU128::new(0x4000_8000_0000_0000_0001).unwrap();
        let session = Session {
            actor_id: NonZeroU128::new(8).unwrap(),
            selected_business_id: business_id,
            entry: Entry::Worker,
        };
        let grant = Grant {
            actor_id: session.actor_id,
            entry: session.entry,
            scope: policy::WorkScope {
                business_id,
                work_id: NonZeroU128::new(0x4000_8000_0000_0000_0003).unwrap(),
                purpose: policy::Purpose::ClientOperations,
            },
            operation: Operation::RequestResearch,
        };
        let archived = vec![before, after, other];
        let trail = SearchTrail::new(&request).unwrap();
        Self {
            request,
            session,
            grant: Some(grant),
            read_grant: Some(Grant {
                operation: Operation::ReadWork,
                ..grant
            }),
            current,
            readable: vec![fixed, extra],
            index: archived.clone(),
            archived,
            trail,
            verified_spans: vec![],
            originals: vec![],
            attempts: vec![],
            limit: 1,
        }
    }

    fn fixed(&self) -> SourceRef {
        self.index[0].evidence.source
    }

    fn correct(&mut self) {
        let corrected = self.index[1].evidence.source;
        self.current
            .current
            .insert(corrected.source_id, corrected.revision);
        self.readable.push(corrected);
    }

    fn issue(&self) -> Run {
        self.issue_with_versions(vec![self.fixed()])
    }

    fn issue_with_versions(&self, versions: Vec<SourceRef>) -> Run {
        self.try_issue(versions).unwrap()
    }

    fn try_issue(&self, versions: Vec<SourceRef>) -> Result<Run, policy::Denied> {
        let settings = Settings {
            request: None,
            business: None,
            default: Model {
                name: text("試験用"),
                speed: text("標準"),
                effort: text("標準"),
                paid: false,
            },
        };
        Run::issue(self.request.clone(), versions, settings, self)
    }

    fn query(&self) -> Query {
        let Request::RequestResearch { target, .. } = &self.request else {
            panic!("追加調査の架空例が必要");
        };
        Query {
            scope: self.request.scope(),
            region: Some(target.region.clone()),
            terms: vec![text("受付"), text("減少")],
            exclude: vec![],
        }
    }

    // 入力の対照。未確認の版だけに絞る前の検索結果を、実行記録とは別に確かめる。
    fn matched_sources(&self) -> Vec<SourceRef> {
        let result = search(&self.query(), Some(&self.current), &self.index, None).unwrap();
        match result.candidates {
            Candidates::ForReview(hits) => hits.iter().map(|hit| hit.evidence.source).collect(),
            Candidates::Hold => vec![],
        }
    }
}

impl Local for SearchFixture {
    fn access(&self) -> Option<Access<'_>> {
        Some(Access {
            session: self.session,
            grant: self.grant,
            read_grant: self.read_grant,
            request: &self.request,
            versions: &self.readable,
            checks: &[Check::Search, Check::Original],
            model_allowed: false,
            supported: &[],
            remaining: None,
            limit: self.limit,
        })
    }

    fn check(&mut self, request: &Request, pending: &Pending) -> Result<Receipt, Interrupted> {
        assert_eq!(request, &self.request);
        self.attempts.push(pending.clone());
        let versions = match pending.check {
            Check::Search => {
                let query = self.query();
                self.trail
                    .locate(request, pending, &query, &self.current, &self.index, None)?
            }
            Check::Original => {
                let originals =
                    self.trail
                        .originals(request, pending, &self.readable, &self.archived)?;
                let mut verified = Vec::new();
                for entry in originals {
                    verified.push(entry.document.evidence.source);
                    self.verified_spans.push(entry.spans.to_vec());
                    self.originals.push(entry.document.clone());
                }
                verified
            }
            _ => panic!("試験で扱う確認は検索と原文のみ"),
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

fn pause_after_search(local: &mut SearchFixture) -> Run {
    let mut run = local.issue();
    let report = run.advance(local).unwrap();
    assert_eq!(report.state, State::Paused(Stop::Limit));
    assert_eq!((report.usage.checks, report.usage.model_calls), (1, 0));
    assert_eq!(report.request, &local.request);
    assert_eq!(
        report.receipts,
        [Receipt {
            scope: local.request.scope(),
            request_id: local.request.request_id().unwrap(),
            check: Check::Search,
            versions: vec![local.fixed()],
            conflict: false,
        }]
    );
    assert_eq!(report.history, [Observation::Recorded { receipt_index: 0 }]);
    assert_eq!(report.pending[0].check, Check::Original);
    let matched = local.matched_sources();
    assert_eq!(matched.len(), 2);
    assert!(matched.contains(&local.fixed()));
    assert!(local.originals.is_empty());
    run
}

#[test]
fn an_interrupted_search_does_not_choose_the_spans_for_its_retry() {
    let mut local = SearchFixture::new();
    local.trail = SearchTrail::with_preference(
        &local.request,
        &[Primary],
        [((local.request.scope(), local.fixed()), vec![Primary])].into(),
    )
    .unwrap();
    let mut run = local.issue();
    let step = run.prepare(&local).unwrap().unwrap();
    let ticket = run.dispatch(&local, step).unwrap();
    let strait_research::Command::Check(pending) = ticket.command() else {
        panic!("検索を先に実行する");
    };
    let mut query = local.query();
    query.terms = vec![text("休業日")];
    let found = local
        .trail
        .locate(
            &local.request,
            pending,
            &query,
            &local.current,
            &local.index,
            None,
        )
        .unwrap();
    assert_eq!(found, [local.fixed()]);
    assert_eq!(
        run.record_check(&local, &ticket, Err(Interrupted)).unwrap(),
        State::Paused(Stop::Interrupted)
    );
    assert!(run.report(&local).unwrap().receipts.is_empty());

    // 同じ版を「受付」「減少」で検索し直し、今度は受領して原文に戻る。
    local.limit = 3;
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.usage.checks, 3);
    assert_eq!(report.receipts.len(), 2);
    assert_eq!(report.receipts[0].check, Check::Search);
    assert_eq!(report.receipts[1].check, Check::Original);
    let [spans] = local.verified_spans.as_slice() else {
        panic!("受領した検索に対応する原文は1件");
    };
    let words: Vec<_> = spans.iter().map(|span| &BEFORE[span.clone()]).collect();
    assert_eq!(words, ["受付", "減少"]);
}

#[test]
fn resumes_with_the_full_original_from_the_searched_revision_after_correction() {
    let mut local = SearchFixture::new();
    let mut run = pause_after_search(&mut local);
    let fixed = local.fixed();
    local.correct();
    local.limit = 4;

    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, State::Paused(Stop::CheckNotAllowed));
    assert_eq!((report.usage.checks, report.usage.model_calls), (2, 0));
    assert_eq!(report.request, &local.request);
    assert!(report.summary.is_none());
    assert_eq!(report.pending[0].check, Check::Aggregate);
    assert_eq!(report.receipts.len(), 2);
    assert_eq!(
        report.receipts[1],
        Receipt {
            scope: local.request.scope(),
            request_id: local.request.request_id().unwrap(),
            check: Check::Original,
            versions: vec![fixed],
            conflict: false,
        }
    );
    assert_eq!(
        local.attempts,
        [Check::Search, Check::Original].map(|check| Pending {
            check,
            versions: vec![fixed],
        })
    );
    let [original] = local.originals.as_slice() else {
        panic!("再開後に保存時の原文を1件だけ確認する");
    };
    assert_eq!(original.scope, local.request.scope());
    assert_eq!(original.evidence, local.index[0].evidence);
    let body = original.original.as_str();
    assert_eq!(body, BEFORE);
    let [spans] = local.verified_spans.as_slice() else {
        panic!("原文の一致箇所を再読できること");
    };
    let words: Vec<_> = spans.iter().map(|span| &body[span.clone()]).collect();
    assert_eq!(words, ["受付", "減少"]);
    assert_eq!(&body[..spans[0].start], "先月分。");
    assert_eq!(&body[spans[1].end..], "していない。ただし休業日は未集計。");
}

#[test]
fn current_search_does_not_issue_two_revisions_of_one_source() {
    let mut local = SearchFixture::new();
    local.correct();
    let first = local.fixed();
    let second = local.index[1].evidence.source;
    assert!(local.readable.contains(&first) && local.readable.contains(&second));
    for versions in [vec![first, second], vec![second, first]] {
        assert!(local.try_issue(versions).is_err());
    }
    assert!(local.attempts.is_empty());
    let mut run = local.issue_with_versions(vec![second]);
    assert_eq!(
        run.advance(&mut local).unwrap().receipts[0].versions,
        [second]
    );
}

#[test]
fn restores_a_missing_index_entry_without_repeating_a_completed_search() {
    let mut local = SearchFixture::new();
    let absent = local.index.pop().unwrap();
    let other = absent.evidence.source;
    let fixed = local.fixed();
    local.limit = 5;
    let mut run = local.issue_with_versions(vec![fixed, other]);
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, State::Paused(Stop::NoProgress));
    assert_eq!(report.receipts[0].versions, [fixed]);
    assert_eq!(report.pending[0].versions, [other]);
    local.index.push(absent);
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, State::Paused(Stop::CheckNotAllowed));
    assert_eq!(report.receipts[1].versions, [other]);
    assert_eq!(report.receipts[2].versions, [fixed, other]);
    assert_eq!(local.attempts[2].versions, [other]);
    assert_eq!(report.usage.checks, 4);
}

#[test]
fn a_new_current_revision_cannot_confirm_the_frozen_revision() {
    let mut local = SearchFixture::new();
    let mut run = local.issue();
    local.correct();

    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, State::Paused(Stop::NoProgress));
    assert_eq!((report.usage.checks, report.usage.model_calls), (1, 0));
    assert!(report.receipts.is_empty());
    assert_eq!(report.pending[0], local.attempts[0]);
    assert_eq!(report.pending[0].check, Check::Search);
    let matched = local.matched_sources();
    assert_eq!(matched.len(), 2);
    assert!(matched.contains(&local.index[1].evidence.source));
    assert!(!matched.contains(&local.fixed()));
    assert!(local.originals.is_empty());
}

#[test]
fn mismatched_original_cannot_confirm_a_search_hit_even_with_the_same_ref() {
    let mut local = SearchFixture::new();
    let mut run = pause_after_search(&mut local);
    local.archived[0].original = text(AFTER);
    local.limit = 4;

    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, State::Paused(Stop::NoProgress));
    assert_eq!((report.usage.checks, report.usage.model_calls), (2, 0));
    assert_eq!(report.receipts.len(), 1);
    assert_eq!(report.receipts[0].check, Check::Search);
    assert_eq!(report.pending[0], local.attempts[1]);
    assert_eq!(report.pending[0].check, Check::Original);
    assert!(local.originals.is_empty());
}

#[test]
fn revoking_work_or_version_access_prevents_readout_and_resume() {
    for revoke_work in [true, false] {
        let mut local = SearchFixture::new();
        let mut run = pause_after_search(&mut local);
        let fixed = local.fixed();
        local.correct();
        local.limit = 4;
        if revoke_work {
            local.grant = None;
        } else {
            local.readable.retain(|source| *source != fixed);
        }

        assert!(matches!(run.report(&local), Err(policy::Denied)));
        assert!(matches!(run.advance(&mut local), Err(policy::Denied)));
        assert_eq!(local.attempts.len(), 1);
        assert!(local.originals.is_empty());
    }
}

#[test]
fn a_trail_only_accepts_its_own_request_and_region() {
    let mut local = SearchFixture::new();
    let fixed = local.fixed();
    let pending = Pending {
        check: Check::Search,
        versions: vec![fixed],
    };
    let original = Pending {
        check: Check::Original,
        versions: vec![fixed],
    };
    let mut another = local.request.clone();
    let Request::RequestResearch { request_id, .. } = &mut another else {
        unreachable!()
    };
    *request_id = id(99);
    let query = local.query();
    let mut outside = local.query();
    outside.region = None;
    for (request, filter) in [(&another, &query), (&local.request, &outside)] {
        assert!(
            local
                .trail
                .locate(
                    request,
                    &pending,
                    filter,
                    &local.current,
                    &local.index,
                    None
                )
                .is_err()
        );
    }
    assert!(
        local
            .trail
            .originals(&local.request, &original, &local.readable, &local.archived)
            .unwrap()
            .is_empty()
    );
    assert_eq!(
        local
            .trail
            .locate(
                &local.request,
                &pending,
                &query,
                &local.current,
                &local.index,
                None
            )
            .unwrap(),
        [fixed]
    );
    assert!(
        local
            .trail
            .originals(&another, &original, &local.readable, &local.archived)
            .is_err()
    );
    assert!(
        local
            .trail
            .originals(&local.request, &original, &[], &local.archived)
            .is_err()
    );
    // 同じ版名で異なる本文を検索し直しても、先の記録を書き換えない。
    local.index[0].original = text(AFTER);
    assert!(
        local
            .trail
            .locate(
                &local.request,
                &pending,
                &query,
                &local.current,
                &local.index,
                None
            )
            .is_err()
    );
    local.archived.push(local.archived[0].clone());
    let saved = local
        .trail
        .originals(&local.request, &original, &local.readable, &local.archived)
        .unwrap();
    let [entry] = saved.as_slice() else {
        panic!("同じ保存原文が重複しても結果は1件");
    };
    assert_eq!(entry.document.original.as_str(), BEFORE);
}

fn pause_between_searches(local: &mut SearchFixture) -> (Run, [SourceRef; 2]) {
    let fixed = local.fixed();
    let extra = local.index[2].evidence.source;
    let first_index = vec![local.index[0].clone()];
    let initial_index = std::mem::replace(&mut local.index, first_index);
    let mut run = local.issue_with_versions(vec![fixed, extra]);

    let report = run.advance(local).unwrap();
    assert_eq!(report.state, State::Paused(Stop::Limit));
    assert_eq!((report.usage.checks, report.usage.model_calls), (1, 0));
    assert_eq!(report.receipts.len(), 1);
    assert_eq!(report.receipts[0].check, Check::Search);
    assert_eq!(report.receipts[0].versions, [fixed]);
    assert_eq!(
        report.pending[0],
        Pending {
            check: Check::Search,
            versions: vec![extra],
        }
    );
    assert!(local.originals.is_empty());

    local.index = initial_index;
    local.correct();
    local.index = vec![local.index[2].clone()];
    local.limit = 4;
    (run, [fixed, extra])
}

#[test]
fn remaining_versions_are_ranked_before_the_search_cutoff() {
    let mut local = SearchFixture::new();
    for number in 12..=18 {
        let mut doc = local.index[0].clone();
        doc.evidence.source.source_id = id(number);
        let source = doc.evidence.source;
        local
            .current
            .current
            .insert(source.source_id, source.revision);
        local.readable.push(source);
        local.archived.push(doc.clone());
        local.index.push(doc);
    }
    let fixed = local.readable.clone();
    assert_eq!(fixed.len(), 9);
    assert_eq!(local.matched_sources(), fixed[..8]);
    let mut run = local.issue_with_versions(fixed.clone());
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, State::Paused(Stop::Limit));
    assert_eq!(report.pending[0].versions, fixed[8..]);

    // 当時の原文を読めても、検索できる版だけを未確認分に使う。
    let last = fixed[8];
    local.current.current.remove(&last.source_id);
    local.limit = 5;
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, State::Paused(Stop::NoProgress));
    assert_eq!(report.receipts.len(), 1);

    local.current.current.insert(last.source_id, last.revision);
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, State::Paused(Stop::CheckNotAllowed));
    assert_eq!(report.receipts[1].versions, [last]);
    assert_eq!(report.receipts[2].check, Check::Original);
    assert_eq!(report.receipts[2].versions, fixed);
    assert_eq!(local.originals.len(), 9);
}

#[test]
fn preference_orders_only_eligible_versions_and_keeps_each_tie_order() {
    let mut local = SearchFixture::new();
    let scope = local.request.scope();
    let fixed = local.fixed();
    let corrected = local.index[1].evidence.source;
    let extra = local.index[2].evidence.source;
    let [tied, restricted, unrequested] = [12, 13, 14].map(|number| {
        let mut doc = local.index[0].clone();
        doc.evidence.source.source_id = id(number);
        let source = doc.evidence.source;
        local.readable.push(source);
        local.archived.push(doc.clone());
        local.index.push(doc);
        source
    });
    for source in [tied, unrequested] {
        local
            .current
            .current
            .insert(source.source_id, source.revision);
    }
    let mut other_work = scope;
    other_work.work_id = id(99);
    local.trail = SearchTrail::with_preference(
        &local.request,
        &[Primary],
        [
            ((scope, extra), vec![Primary]),
            ((scope, tied), vec![Primary]),
            ((scope, restricted), vec![Primary]),
            ((scope, unrequested), vec![Primary]),
            ((scope, corrected), vec![Primary]),
            ((other_work, fixed), vec![Primary]),
        ]
        .into(),
    )
    .unwrap();

    assert_eq!(local.matched_sources(), [fixed, extra, tied, unrequested]);
    let mut run = local.issue_with_versions(vec![tied, fixed, restricted, extra]);
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, State::Paused(Stop::Limit));
    assert_eq!(report.receipts[0].versions, [extra, tied, fixed]);
    assert_eq!(
        report.pending[0],
        Pending {
            check: Check::Search,
            versions: vec![restricted],
        }
    );

    local
        .current
        .current
        .insert(restricted.source_id, restricted.revision);
    local.limit = 4;
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, State::Paused(Stop::CheckNotAllowed));
    assert_eq!(report.receipts[1].versions, [restricted]);
    assert_eq!(report.receipts[2].check, Check::Original);
    assert_eq!(
        report.receipts[2].versions,
        [tied, restricted, extra, fixed]
    );
}

#[test]
fn confirms_both_originals_after_separate_searches_and_a_correction() {
    for prefer_primary in [false, true] {
        let mut local = SearchFixture::new();
        let (fixed, extra) = (local.fixed(), local.index[2].evidence.source);
        if prefer_primary {
            local.trail = SearchTrail::with_preference(
                &local.request,
                &[Primary],
                [((local.request.scope(), extra), vec![Primary])].into(),
            )
            .unwrap();
        }
        let (mut run, _) = pause_between_searches(&mut local);
        let report = run.advance(&mut local).unwrap();
        assert_eq!(report.state, State::Paused(Stop::CheckNotAllowed));
        assert_eq!((report.usage.checks, report.usage.model_calls), (3, 0));
        assert_eq!(report.pending[0].check, Check::Aggregate);
        let [first, second, original] = report.receipts else {
            panic!("検索2件と原文確認1件の受領が必要");
        };
        assert_eq!(first.check, Check::Search);
        assert_eq!(first.versions, [fixed]);
        assert_eq!(second.check, Check::Search);
        assert_eq!(second.versions, [extra]);
        assert_eq!(original.check, Check::Original);
        let (versions, originals) = if prefer_primary {
            ([extra, fixed], [&local.archived[2], &local.archived[0]])
        } else {
            ([fixed, extra], [&local.archived[0], &local.archived[2]])
        };
        assert_eq!(original.versions, versions);
        assert!(local.originals.iter().eq(originals));
        assert_eq!(
            local.originals[usize::from(prefer_primary)]
                .original
                .as_str(),
            BEFORE
        );
    }
}

#[test]
fn revoking_the_first_search_revision_prevents_resuming_the_second_search() {
    let mut local = SearchFixture::new();
    let extra = local.index[2].evidence.source;
    local.trail = SearchTrail::with_preference(
        &local.request,
        &[Primary],
        [((local.request.scope(), extra), vec![Primary])].into(),
    )
    .unwrap();
    let (mut run, [fixed, extra]) = pause_between_searches(&mut local);
    local.readable.retain(|source| *source != fixed);
    assert!(local.readable.contains(&extra));

    assert!(matches!(run.report(&local), Err(policy::Denied)));
    assert!(matches!(run.advance(&mut local), Err(policy::Denied)));
    assert_eq!(local.attempts.len(), 1);
    assert!(local.originals.is_empty());
}

#[test]
fn rejected_or_conflicting_archived_copies_cannot_confirm_a_search_hit() {
    let fixed = SearchFixture::new().archived[0].clone();
    let mut reprint = fixed.clone();
    reprint.kind = Kind::Reprint;
    let mut hypothesis = fixed.clone();
    hypothesis.kind = Kind::Hypothesis;
    let mut other_region = fixed.clone();
    other_region.region = text("別の架空市");
    let mut conflicting = fixed.clone();
    conflicting.original = text(AFTER);

    for (case, archived) in [
        ("転載", vec![reprint]),
        ("仮説", vec![hypothesis]),
        ("別地域", vec![other_region]),
        ("一致する原文が先", vec![fixed.clone(), conflicting.clone()]),
        ("食い違う原文が先", vec![conflicting, fixed]),
    ] {
        let mut local = SearchFixture::new();
        let mut run = pause_after_search(&mut local);
        local.archived = archived;
        local.limit = 4;

        let report = run.advance(&mut local).unwrap();
        assert_eq!(report.receipts.len(), 1, "{case}");
        assert_eq!(report.receipts[0].check, Check::Search, "{case}");
        assert_eq!(local.attempts.len(), 2, "{case}");
        assert_eq!(local.attempts[1].check, Check::Original, "{case}");
        assert!(local.originals.is_empty(), "{case}");
    }
}
