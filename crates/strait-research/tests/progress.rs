use std::num::NonZeroU128;

use strait_contract::{Evidence, Purpose, Request, SourceRef, Text};
use strait_policy::{self as policy, Denied, Entry, Grant, Operation, Session};
use strait_ranking::{self as ranking, Document, Kind, Query};
use strait_research::{
    State::*,
    progress::{Frozen, SearchResumeError},
    sources::SearchTrail,
    *,
};

fn text(s: &str) -> Text {
    s.to_owned().try_into().unwrap()
}

#[derive(Clone)]
struct Fixture {
    request: Request,
    versions: Vec<SourceRef>,
    model: Model,
    grant: Grant,
    revoked: bool,
    read_revoked: bool,
    limit: u32,
    checked: Vec<Pending>,
}

impl Fixture {
    fn sales() -> Self {
        let key = |n| NonZeroU128::new(n).unwrap();
        Self {
            request: Request::from_json(include_bytes!(
                "../../strait-contract/tests/fixtures/request_research.request.json"
            ))
            .unwrap(),
            versions: (1..=2)
                .map(|n| SourceRef {
                    source_id: format!("00000000-0000-4000-8000-{n:012}")
                        .try_into()
                        .unwrap(),
                    revision: 1.try_into().unwrap(),
                })
                .collect(),
            model: Model {
                name: text("架空"),
                speed: text("標準"),
                effort: text("高"),
                paid: false,
            },
            grant: Grant {
                actor_id: key(8),
                entry: Entry::Worker,
                operation: Operation::RequestResearch,
                scope: policy::WorkScope {
                    business_id: key(0x4000_8000_0000_0000_0001),
                    work_id: key(0x4000_8000_0000_0000_0003),
                    purpose: policy::Purpose::Sales,
                },
            },
            revoked: false,
            read_revoked: false,
            limit: 10,
            checked: vec![],
        }
    }

    fn client() -> Self {
        let mut client = Self::sales();
        let Request::RequestResearch { scope, .. } = &mut client.request else {
            unreachable!()
        };
        scope.purpose = Purpose::ClientOperations;
        client.grant.scope.purpose = policy::Purpose::ClientOperations;
        client
    }

    fn issue(&self) -> Run {
        Run::issue(
            self.request.clone(),
            self.versions.clone(),
            Settings {
                request: None,
                business: None,
                default: self.model.clone(),
            },
            self,
        )
        .unwrap()
    }

    fn original(&self, index: usize) -> Receipt {
        Receipt {
            scope: self.request.scope(),
            request_id: self.request.request_id().unwrap(),
            check: Check::Original,
            versions: vec![self.versions[index]],
            conflict: false,
        }
    }

    fn dispatch(&self, run: &mut Run) -> Ticket {
        let step = run.prepare(self).unwrap().unwrap();
        run.dispatch(self, step).unwrap()
    }

    fn record(&self, run: &mut Run, reply: Result<Receipt, Interrupted>) -> State {
        let ticket = self.dispatch(run);
        run.record_check(self, &ticket, reply).unwrap()
    }

    fn session(&self) -> Session {
        Session {
            actor_id: self.grant.actor_id,
            selected_business_id: self.grant.scope.business_id,
            entry: self.grant.entry,
        }
    }

    fn frozen<'a>(
        &'a self,
        checks: u32,
        receipts: &'a [Receipt],
        history: &'a [Observation],
    ) -> Frozen<'a> {
        Frozen {
            session: self.session(),
            request: &self.request,
            versions: &self.versions,
            model: &self.model,
            usage: Usage {
                checks,
                model_calls: 0,
            },
            receipts,
            history,
        }
    }
}

impl Local for Fixture {
    fn access(&self) -> Option<Access<'_>> {
        Some(Access {
            session: self.session(),
            grant: (!self.revoked).then_some(self.grant),
            read_grant: (!self.read_revoked).then_some(Grant {
                operation: Operation::ReadWork,
                ..self.grant
            }),
            request: &self.request,
            versions: &self.versions,
            checks: match self.request.scope().purpose {
                Purpose::ClientOperations => &[Check::Search, Check::Original],
                _ => &[Check::Original, Check::FollowUp],
            },
            model_allowed: true,
            supported: std::slice::from_ref(&self.model),
            remaining: Some(1),
            limit: self.limit,
        })
    }

    fn check(&mut self, _: &Request, pending: &Pending) -> Result<Receipt, Interrupted> {
        assert_eq!(self.request.scope().purpose, Purpose::Sales);
        self.checked.push(pending.clone());
        Ok(Receipt {
            versions: pending.versions.clone(),
            check: pending.check,
            ..self.original(0)
        })
    }

    fn summarize(&mut self, _: &Request, _: &Model, _: &[Receipt]) -> Reply {
        panic!("再開の照合や上限での停止でモデルを呼ばない")
    }
}

const FIRST: Observation = Observation::Recorded { receipt_index: 0 };

mod bound {
    use super::*;
    use std::cell::Cell;
    use strait_ranking::rerank::{Provenance::Primary, SourceProvenance};
    use strait_research::sources::{
        HandoffError, SearchIndex, SearchMarker, SearchRun, SearchSource,
    };

    struct Source {
        local: Fixture,
        term: &'static str,
        current: ranking::Access,
        docs: Vec<Document>,
        vectors: Option<ranking::Vectors>,
        checks: &'static [Check],
        reads: Cell<usize>,
        offline: Cell<bool>,
        offline_after: Option<Check>,
        revoke_after: Option<Check>,
        revoked_once: Cell<bool>,
    }

    impl Source {
        fn new(saved: &Fixture, term: &'static str) -> Self {
            let a = saved.versions[0];
            let b = saved.versions[1];
            Self {
                local: saved.clone(),
                term,
                current: ranking::Access {
                    scope: saved.request.scope(),
                    current: [(a.source_id, a.revision)].into(),
                },
                docs: vec![
                    document(saved, a, "先月の受付は減少していない"),
                    document(saved, b, "別の受付は減少した"),
                ],
                vectors: None,
                checks: &[Check::Search, Check::Original, Check::Aggregate],
                reads: Cell::new(0),
                offline: Cell::new(false),
                offline_after: None,
                revoke_after: None,
                revoked_once: Cell::new(false),
            }
        }

        fn settings(&self) -> Settings {
            Settings {
                request: None,
                business: None,
                default: self.local.model.clone(),
            }
        }

        fn issue(&self) -> (SearchRun, SearchMarker) {
            SearchRun::issue(
                self.local.request.clone(),
                self.local.versions.clone(),
                self.settings(),
                self,
            )
            .unwrap()
        }

        fn prefer_primary(&self, provenance: SourceProvenance) -> (SearchRun, SearchMarker) {
            SearchRun::issue_with_preference(
                self.local.request.clone(),
                self.local.versions.clone(),
                self.settings(),
                self,
                &[Primary],
                provenance,
            )
            .unwrap()
        }

        fn after(&self, check: Check) {
            self.offline.set(self.offline_after == Some(check));
            self.revoked_once.set(self.revoke_after == Some(check));
        }

        fn include_b(&mut self) {
            let b = self.local.versions[1];
            self.current.current.insert(b.source_id, b.revision);
        }
    }

    impl Local for Source {
        fn access(&self) -> Option<Access<'_>> {
            if self.offline.get() {
                return None;
            }
            let mut access = self.local.access()?;
            access.checks = self.checks;
            if self.revoked_once.replace(false) {
                access.read_grant = None;
            }
            Some(access)
        }

        fn check(&mut self, _: &Request, _: &Pending) -> Result<Receipt, Interrupted> {
            panic!("接続側から検索や原文の受領を渡さない")
        }

        fn summarize(&mut self, _: &Request, _: &Model, _: &[Receipt]) -> Reply {
            panic!("原文確認からモデルへ進まない")
        }
    }

    impl SearchSource for Source {
        fn index(
            &mut self,
            request: &Request,
            pending: &Pending,
        ) -> Result<SearchIndex<'_>, Interrupted> {
            assert_eq!(request, &self.local.request);
            self.local.checked.push(pending.clone());
            self.after(Check::Search);
            Ok(SearchIndex {
                query: Query {
                    scope: request.scope(),
                    terms: vec![text(self.term)],
                    region: Some(text("架空市")),
                    exclude: vec![],
                },
                current: &self.current,
                documents: &self.docs,
                vectors: self.vectors.as_ref(),
            })
        }

        fn archive(
            &self,
            request: &Request,
            pending: &Pending,
        ) -> Result<&[Document], Interrupted> {
            assert_eq!(request, &self.local.request);
            assert_eq!(pending.check, Check::Original);
            self.reads.set(self.reads.get() + 1);
            self.after(Check::Original);
            Ok(&self.docs)
        }
    }

    fn retained<T, U>(result: Result<T, HandoffError<U>>) -> U {
        let Err(HandoffError::Retained(value)) = result else {
            panic!("元の実行か退避を維持する")
        };
        *value
    }

    #[test]
    fn preference_survives_a_handoff_only_for_the_matching_work_and_revision() {
        let mut saved = Fixture::client();
        saved.limit = 1;
        let (a, b) = (saved.versions[0], saved.versions[1]);
        let scope = saved.request.scope();
        let mut other = scope;
        other.work_id = a.source_id;
        let corrected = SourceRef {
            revision: 2.try_into().unwrap(),
            ..b
        };
        for (label, order) in [
            (None, [a, b]),
            (Some((other, b)), [a, b]),
            (Some((scope, corrected)), [a, b]),
            (Some((scope, b)), [b, a]),
        ] {
            let mut source = Source::new(&saved, "受付");
            source.include_b();
            let (mut run, marker) = match label {
                None => source.issue(),
                Some(key) => source.prefer_primary([(key, vec![Primary])].into()),
            };
            assert_eq!(run.advance(&mut source), Ok(Paused(Stop::Limit)));
            let receipts = [Receipt {
                check: Check::Search,
                versions: order.to_vec(),
                ..saved.original(0)
            }];
            let report = run.report(&mut source).unwrap();
            assert_eq!(report.receipts, receipts);
            assert_eq!(report.pending[0].check, Check::Original);
            assert_eq!(report.pending[0].versions, [a, b]);
            let paused = run.into_progress(&source).ok().unwrap();
            let history = [FIRST];
            let frozen = saved.frozen(1, &receipts, &history);
            let mut run = paused.resume(&marker, &frozen, &source).ok().unwrap();
            assert_eq!(run.advance(&mut source), Ok(Paused(Stop::Limit)));
            assert_eq!(source.reads.get(), 0);
            source.local.limit = 3;
            assert_eq!(run.advance(&mut source), Ok(Paused(Stop::CheckNotAllowed)));
            let report = run.report(&mut source).unwrap();
            assert_eq!(report.receipts[1].check, Check::Original);
            assert_eq!(report.receipts[1].versions, order);
            assert_eq!((report.usage.checks, report.usage.model_calls), (2, 0));
            assert_eq!(source.local.checked.len(), 1);
            source.local.versions.remove(0);
            assert!(run.originals(&mut source).is_err());
            source.local.versions.push(a);
            assert!(run.originals(&mut source).is_err());
            assert_eq!(source.reads.get(), 1);
        }
    }

    #[test]
    fn rereading_across_receipts_preserves_receipt_order_unless_prioritized() {
        let saved = Fixture::client();
        let (a, b) = (saved.versions[0], saved.versions[1]);
        for prefer_a in [false, true] {
            let mut source = Source::new(&saved, "受付");
            source.include_b();
            source.local.limit = 1;
            let (mut run, _) = if prefer_a {
                source.prefer_primary([((saved.request.scope(), a), vec![Primary])].into())
            } else {
                source.issue()
            };
            assert_eq!(run.advance(&mut source), Ok(Paused(Stop::Limit)));
            // A の照合ができない間は、優先指定していても B だけを受領する。
            let first = source.docs.remove(0);
            source.local.limit = 2;
            assert_eq!(run.advance(&mut source), Ok(Paused(Stop::Limit)));
            assert_eq!(run.originals(&mut source).unwrap().len(), 1);
            source.docs.push(first);
            source.local.limit = 4;
            assert_eq!(run.advance(&mut source), Ok(Paused(Stop::CheckNotAllowed)));
            let report = run.report(&mut source).unwrap();
            assert_eq!(report.receipts[1].versions, [b]);
            assert_eq!(report.receipts[2].versions, [a]);
            let reread: Vec<_> = run
                .originals(&mut source)
                .unwrap()
                .iter()
                .map(|entry| entry.document.evidence.source)
                .collect();
            assert_eq!(reread, if prefer_a { [a, b] } else { [b, a] });
        }
    }

    #[test]
    fn identical_requests_keep_their_own_spans_through_interleaved_handoffs() {
        const BODY: &str = "📝先月の「受付」は減少していない！";
        let mut saved = Fixture::client();
        saved.limit = 1;
        let mut left = Source::new(&saved, "受付");
        let mut right = Source::new(&saved, "減少");
        left.docs[0].original = text(BODY);
        right.docs[0].original = text(BODY);
        let (mut one, left_marker) = left.issue();
        let (mut two, right_marker) = right.issue();
        assert_eq!(one.advance(&mut left), Ok(Paused(Stop::Limit)));
        let first = one.into_progress(&left).ok().unwrap();
        assert_eq!(two.advance(&mut right), Ok(Paused(Stop::Limit)));
        let second = two.into_progress(&right).ok().unwrap();
        let receipts = [Receipt {
            check: Check::Search,
            ..saved.original(0)
        }];
        let history = [FIRST];
        let frozen = saved.frozen(1, &receipts, &history);
        let wrong = saved.frozen(2, &receipts, &history);
        // 依頼・受領・消費・履歴まで同じでも、退避を丸ごと逆に渡せば止まる。
        let second = retained(second.resume(&left_marker, &frozen, &left));
        let first = retained(first.resume(&right_marker, &frozen, &right));
        let first = retained(first.resume(&left_marker, &wrong, &left));
        let missing_history = saved.frozen(1, &receipts, &[]);
        let first = retained(first.resume(&left_marker, &missing_history, &left));
        let two = second.resume(&right_marker, &frozen, &right).ok().unwrap();
        let one = first.resume(&left_marker, &frozen, &left).ok().unwrap();
        let first = one.into_progress(&left).ok().unwrap();
        let first = retained(first.resume(&right_marker, &frozen, &right));
        let one = first.resume(&left_marker, &frozen, &left).ok().unwrap();
        assert_eq!(left.local.checked.len(), 1);
        assert_eq!(right.local.checked.len(), 1);

        for (run, source, word, excerpt) in [
            (one, &mut left, "受付", "「受付」は"),
            (two, &mut right, "減少", "は減少して"),
        ] {
            let mut run = retained(run.into_run(source));
            let a_version = saved.versions[0];
            let start = BODY.find(word).unwrap();
            let matched = start..start + word.len();
            assert!(run.originals(source).unwrap().is_empty());
            assert!(
                run.original_context(source, a_version, matched.clone(), 1, 2)
                    .unwrap()
                    .is_none()
            );
            assert_eq!(source.reads.get(), 0);
            source.local.limit = 5;
            source.include_b();
            let corrected = SourceRef {
                revision: 2.try_into().unwrap(),
                ..saved.versions[0]
            };
            source
                .current
                .current
                .insert(corrected.source_id, corrected.revision);
            source
                .docs
                .push(document(&saved, corrected, "訂正後の受付は減少した"));
            // 二度目の検索は両実行とも同じ条件。A には各実行の最初の一致箇所を使う。
            source.term = "受付";
            assert_eq!(run.advance(source), Ok(Paused(Stop::CheckNotAllowed)));
            assert_eq!(source.local.checked.len(), 2);
            assert_eq!(source.local.checked[1].versions, [saved.versions[1]]);
            let originals = run.originals(source).unwrap();
            assert_eq!(originals.len(), 2);
            let a = &originals[0];
            assert_eq!(a.document.evidence.source, saved.versions[0]);
            assert_eq!(a.document.original.as_str(), BODY);
            assert_eq!(a.spans, std::slice::from_ref(&matched));
            let evidence = a.document.evidence.clone();

            for (before, after, expected) in [
                (1, 2, excerpt),
                (0, 0, word),
                (usize::MAX, 0, &BODY[..matched.end]),
                (0, usize::MAX, &BODY[matched.start..]),
            ] {
                let context = run
                    .original_context(source, a_version, matched.clone(), before, after)
                    .unwrap()
                    .unwrap();
                let start = BODY.find(expected).unwrap();
                assert_eq!(context.evidence, &evidence);
                assert_eq!(context.text, expected);
                assert_eq!(context.range, start..start + expected.len());
                assert_eq!(context.matched, matched);
            }
            for invalid in [
                0.."📝".len(),
                matched.start + 1..matched.end,
                matched.end..matched.start,
                matched.start..matched.start,
                BODY.len()..usize::MAX,
            ] {
                assert!(
                    run.original_context(source, a_version, invalid, 1, 2)
                        .unwrap()
                        .is_none()
                );
            }

            source.docs[0].original = text("同じ版で異なる本文");
            let originals = run.originals(source).unwrap();
            assert_eq!(originals.len(), 1);
            assert_eq!(originals[0].document.evidence.source, saved.versions[1]);
            assert!(
                run.original_context(source, a_version, matched, 1, 2)
                    .unwrap()
                    .is_none()
            );
            let run = retained(run.into_run(source));
            source.docs[0].original = text(BODY);
            let mut next = run.into_run(source).ok().unwrap();
            let report = next.report(source).unwrap();
            assert_eq!(report.receipts.len(), 3);
            assert_eq!((report.usage.checks, report.usage.model_calls), (3, 0));
            let step = next.prepare(source).unwrap().unwrap();
            assert_eq!(pending(step.ticket()).check, Check::Aggregate);
            assert_eq!(step.ticket().usage().checks, 4);
        }
    }

    #[test]
    fn retried_search_distinguishes_full_text_matches_from_semantic_only_hits() {
        let saved = Fixture::client();
        let mut source = Source::new(&saved, "該当なし");
        let a = saved.versions[0];
        let b = saved.versions[1];
        source.docs[0].original = text("受付");
        source.docs[1].original = text("「入電」");
        source.include_b();
        let (mut run, marker) = source.issue();
        assert_eq!(run.advance(&mut source), Ok(Paused(Stop::NoProgress)));
        let paused = run.into_progress(&source).ok().unwrap();
        let mut run = paused
            .resume(&marker, &saved.frozen(1, &[], &[]), &source)
            .ok()
            .unwrap();

        source.term = "受付";
        let vector = ranking::Embedding {
            model: ranking::Model {
                name: text("架空"),
                version: text("初版"),
                dimensions: 1,
            },
            values: vec![1.0],
        };
        source.vectors = Some(ranking::Vectors {
            query: vector.clone(),
            sources: [((saved.request.scope(), b), vector)].into(),
        });
        assert_eq!(run.advance(&mut source), Ok(Paused(Stop::CheckNotAllowed)));
        assert_eq!(source.local.checked.len(), 2);
        assert_eq!(source.local.checked[0], source.local.checked[1]);
        let matched = 0.."受付".len();
        let context = run
            .original_context(&mut source, a, matched.clone(), 2, 2)
            .unwrap()
            .unwrap();
        assert_eq!(context.text, "受付");
        assert_eq!(context.range, matched);
        assert_eq!(context.matched, matched);

        let semantic = 0.."「入電」".len();
        let originals = run.originals(&mut source).unwrap();
        assert_eq!(originals.len(), 2);
        assert_eq!(originals[1].document.evidence.source, b);
        assert_eq!(originals[1].document.original.as_str(), "「入電」");
        assert_eq!(originals[1].spans, std::slice::from_ref(&semantic));
        assert!(
            run.original_context(&mut source, b, semantic.clone(), 2, 2)
                .unwrap()
                .is_none()
        );

        source.revoke_after = Some(Check::Original);
        let reads = source.reads.get();
        assert!(matches!(
            run.original_context(&mut source, a, matched, 2, 2),
            Err(Denied)
        ));
        assert_eq!(source.reads.get(), reads + 1);
        source.revoke_after = None;
        assert!(source.access().unwrap().read_grant.is_some());
        assert!(matches!(
            run.original_context(&mut source, b, semantic, 2, 2),
            Err(Denied)
        ));
    }

    #[test]
    fn only_the_held_reply_can_be_reconciled_after_a_temporary_outage() {
        let saved = Fixture::client();
        let mut source = Source::new(&saved, "受付");
        source.include_b();
        source.offline_after = Some(Check::Original);
        let (mut run, marker) = source.issue();
        assert_eq!(run.advance(&mut source), Err(Denied));
        assert!(run.report(&mut source).is_err());
        assert_eq!(run.advance(&mut source), Err(Denied));
        source.offline.set(false);
        source.offline_after = None;
        let run = retained(run.into_progress(&source));
        let mut run = retained(run.into_run(&mut source));
        let report = run.report(&mut source).unwrap();
        assert_eq!(report.receipts.len(), 1);
        let ticket = report.awaiting.unwrap().clone();
        assert!(run.originals(&mut source).unwrap().is_empty());
        let (mut other, other_marker) = source.issue();
        assert_eq!(other.reconcile(&mut source, &ticket), Err(Denied));
        assert_eq!(run.reconcile(&mut source, &ticket), Ok(Ready));
        assert_eq!(run.reconcile(&mut source, &ticket), Err(Denied));
        assert_eq!(run.report(&mut source).unwrap().usage.checks, 2);
        // 応答待ちで一度退避を拒否されても、発行時の印で引き継ぐ。
        let receipts = [Check::Search, Check::Original].map(|check| Receipt {
            check,
            versions: saved.versions.clone(),
            ..saved.original(0)
        });
        let history = [FIRST, Observation::Recorded { receipt_index: 1 }];
        let frozen = saved.frozen(2, &receipts, &history);
        let paused = run.into_progress(&source).ok().unwrap();
        let paused = retained(paused.resume(&other_marker, &frozen, &source));
        let mut run = paused.resume(&marker, &frozen, &source).ok().unwrap();
        assert_eq!(source.local.checked.len(), 1);
        assert_eq!(source.reads.get(), 1);
        assert_eq!(run.originals(&mut source).unwrap().len(), 2);
    }

    #[test]
    fn observed_revocation_ends_the_run_even_if_access_is_immediately_reissued() {
        let saved = Fixture::client();
        for check in [Check::Search, Check::Original] {
            let mut source = Source::new(&saved, "受付");
            source.include_b();
            source.revoke_after = Some(check);
            let (mut run, _) = source.issue();
            assert_eq!(run.advance(&mut source), Err(Denied));
            source.revoke_after = None;
            assert!(source.access().unwrap().read_grant.is_some());
            assert_eq!(run.advance(&mut source), Err(Denied));
            assert!(run.report(&mut source).is_err());
            assert!(run.originals(&mut source).is_err());
            assert!(matches!(
                run.into_run(&mut source),
                Err(HandoffError::Unavailable)
            ));
            assert_eq!(source.local.checked.len(), 1);
            assert_eq!(source.reads.get(), usize::from(check == Check::Original));
        }
    }

    #[test]
    fn a_different_connection_or_check_limit_pauses_but_does_not_replace_the_run() {
        let saved = Fixture::client();
        let mut source = Source::new(&saved, "受付");
        let (mut run, marker) = source.issue();
        let mut other = Source::new(&saved, "受付");
        other.local.grant.actor_id = NonZeroU128::new(9).unwrap();
        assert_eq!(run.advance(&mut other), Err(Denied));
        assert!(other.local.checked.is_empty());
        source.checks = &[Check::Original];
        assert_eq!(run.advance(&mut source), Ok(Paused(Stop::CheckNotAllowed)));
        assert_eq!(run.report(&mut source).unwrap().usage, Usage::default());
        assert!(source.local.checked.is_empty());
        source.checks = &[Check::Search];
        source.local.limit = 1;
        assert_eq!(run.advance(&mut source), Ok(Paused(Stop::Limit)));
        let paused = run.into_progress(&source).ok().unwrap();
        let receipts = [Receipt {
            check: Check::Search,
            ..saved.original(0)
        }];
        let history = [FIRST];
        let frozen = saved.frozen(1, &receipts, &history);
        source.local.versions.remove(0);
        assert!(matches!(
            paused.resume(&marker, &frozen, &source),
            Err(HandoffError::Unavailable)
        ));
        assert_eq!(source.local.checked.len(), 1);
        assert_eq!(source.reads.get(), 0);
    }

    #[test]
    fn denied_access_discards_the_pause_even_when_the_marker_is_wrong() {
        let mut saved = Fixture::client();
        saved.limit = 1;
        let mut source = Source::new(&saved, "受付");
        let (_, other_marker) = source.issue();
        let (mut run, _) = source.issue();
        assert_eq!(run.advance(&mut source), Ok(Paused(Stop::Limit)));
        let paused = run.into_progress(&source).ok().unwrap();
        let receipts = [Receipt {
            check: Check::Search,
            ..saved.original(0)
        }];
        let history = [FIRST];
        let frozen = saved.frozen(1, &receipts, &history);
        source.local.revoked = true;
        assert!(matches!(
            paused.resume(&other_marker, &frozen, &source),
            Err(HandoffError::Unavailable)
        ));
        assert_eq!(source.local.checked.len(), 1);
        assert_eq!(source.reads.get(), 0);
    }
}

fn document(local: &Fixture, source: SourceRef, body: &str) -> Document {
    Document {
        scope: local.request.scope(),
        evidence: Evidence {
            source,
            acquired_at: "2027-01-02T09:00:00+09:00".to_owned().try_into().unwrap(),
            locator: text("架空の受付台帳"),
            published_at: None,
            period: None,
            usage_terms: text("架空の調査用"),
        },
        kind: Kind::Original,
        region: text("架空市"),
        original: text(body),
    }
}

fn pending(ticket: &Ticket) -> &Pending {
    let Command::Check(next) = ticket.command() else {
        panic!("モデルの命令は発行しない")
    };
    next
}

fn locate(
    local: &Fixture,
    trail: &mut SearchTrail,
    next: &Pending,
    docs: &[Document],
    term: &str,
) -> Result<Receipt, Interrupted> {
    let scope = local.request.scope();
    let query = Query {
        scope,
        terms: vec![text(term)],
        region: Some(text("架空市")),
        exclude: vec![],
    };
    let current = ranking::Access {
        scope,
        current: docs
            .iter()
            .map(|doc| doc.evidence.source)
            .map(|v| (v.source_id, v.revision))
            .collect(),
    };
    Ok(Receipt {
        check: Check::Search,
        versions: trail.locate(&local.request, next, &query, &current, docs, None)?,
        ..local.original(0)
    })
}

fn first_search(local: &Fixture) -> (Run, SearchTrail, Receipt) {
    let mut run = local.issue();
    let mut trail = SearchTrail::new(&local.request).unwrap();
    let ticket = local.dispatch(&mut run);
    assert_eq!(pending(&ticket).versions, local.versions);
    let docs = [document(local, local.versions[0], "受付は減少していない")];
    let first = locate(local, &mut trail, pending(&ticket), &docs, "減少").unwrap();
    assert_eq!(first.versions, [local.versions[0]]);
    assert_eq!(
        run.record_check(local, &ticket, Ok(first.clone())),
        Ok(Ready)
    );
    (run, trail, first)
}

#[test]
fn resume_searching_only_b_then_read_the_original_a_after_correction() {
    let saved = Fixture::client();
    let (run, trail, first) = first_search(&saved);
    let receipts = [first];
    let progress = run.into_search_progress(trail, &saved).ok().unwrap();
    let mut current = saved.clone();
    let a = saved.versions[0];
    let b = saved.versions[1];
    let corrected = SourceRef {
        revision: 2.try_into().unwrap(),
        ..a
    };
    current.versions.push(corrected);
    current.limit = 1;
    let history = [FIRST];
    let wrong = saved.frozen(0, &receipts, &history);
    let Err(SearchResumeError::Mismatch(kept)) = progress.resume(&wrong, &current) else {
        panic!("累積消費の不一致では組を保持する")
    };
    let frozen = saved.frozen(1, &receipts, &history);
    let (mut run, mut trail) = kept.resume(&frozen, &current).ok().unwrap();
    assert_eq!(
        run.advance(&mut current).unwrap().state,
        Paused(Stop::Limit)
    );
    current.limit = 4;
    let ticket = current.dispatch(&mut run);
    assert_eq!(pending(&ticket).versions, [b]);
    let index = [
        document(&current, corrected, "受付は減少した"),
        document(&current, b, "先月の受付件数"),
    ];
    let second = locate(&current, &mut trail, pending(&ticket), &index, "受付").unwrap();
    assert_eq!(second.versions, [b]);
    let receipts = [receipts[0].clone(), second.clone()];
    assert_eq!(run.record_check(&current, &ticket, Ok(second)), Ok(Ready));
    let progress = run.into_search_progress(trail, &current).ok().unwrap();
    let history = [FIRST, Observation::Recorded { receipt_index: 1 }];
    let frozen = saved.frozen(2, &receipts, &history);
    let (mut run, trail) = progress.resume(&frozen, &current).ok().unwrap();
    let ticket = current.dispatch(&mut run);
    let next = pending(&ticket);
    assert_eq!(next.check, Check::Original);
    assert_eq!(next.versions, [a, b]);
    // 再開できても、同じ版の本文が変わった A は確認済みにしない。
    let mut archive = index.to_vec();
    archive.push(document(&current, a, "受付は減少した"));
    let verified = trail
        .originals(&current.request, next, &current.versions, &archive)
        .unwrap();
    assert_eq!(verified.len(), 1);
    assert_eq!(verified[0].document, &index[1]);
    let found = Receipt {
        versions: vec![verified[0].document.evidence.source],
        ..saved.original(1)
    };
    assert_eq!(run.record_check(&current, &ticket, Ok(found)), Ok(Ready));
    let ticket = current.dispatch(&mut run);
    assert_eq!(pending(&ticket).versions, [a]);
    archive[2].original = text("受付は減少していない");
    let verified = trail
        .originals(
            &current.request,
            pending(&ticket),
            &current.versions,
            &archive,
        )
        .unwrap();
    assert_eq!(verified.len(), 1);
    assert_eq!(verified[0].document, &archive[2]);
    assert_eq!(verified[0].spans.len(), 1);
    let span = verified[0].spans[0].clone();
    assert_eq!(&archive[2].original.as_str()[span], "減少");
    assert_eq!(
        run.record_check(&current, &ticket, Ok(saved.original(0))),
        Ok(Ready)
    );
    let report = run.report(&current).unwrap();
    assert_eq!(report.pending[0].check, Check::Aggregate);
    assert_eq!((report.usage.checks, report.usage.model_calls), (4, 0));
}

#[test]
fn an_interrupted_hit_is_not_a_receipt_and_still_detects_a_changed_body() {
    let local = Fixture::client();
    let (mut run, mut trail, first) = first_search(&local);
    let ticket = local.dispatch(&mut run);
    let b = local.versions[1];
    let doc = document(&local, b, "先月の受付");
    let next = pending(&ticket);
    let found = locate(&local, &mut trail, next, std::slice::from_ref(&doc), "先月").unwrap();
    assert_eq!(found.versions, [b]);
    let (mut run, trail) = *run.into_search_progress(trail, &local).err().unwrap();
    assert!(run.prepare(&local).unwrap().is_none());
    assert_eq!(
        run.record_check(&local, &ticket, Err(Interrupted)),
        Ok(Paused(Stop::Interrupted))
    );
    let progress = run
        .into_search_progress(trail.unwrap(), &local)
        .ok()
        .unwrap();
    let receipts = [first];
    let history = [FIRST, Observation::Interrupted(next.clone())];
    let frozen = local.frozen(2, &receipts, &history);
    let (mut run, mut trail) = progress.resume(&frozen, &local).ok().unwrap();
    let retry = local.dispatch(&mut run);
    assert_eq!(pending(&retry), next);
    let changed = [document(&local, b, "今月の受付")];
    let result = locate(&local, &mut trail, pending(&retry), &changed, "受付");
    assert!(result.is_err());
    assert_eq!(
        run.record_check(&local, &retry, result),
        Ok(Paused(Stop::Interrupted))
    );
    let retry = local.dispatch(&mut run);
    assert_eq!(pending(&retry), next);
    let archive = [doc];
    let result = locate(&local, &mut trail, pending(&retry), &archive, "受付");
    assert_eq!(run.record_check(&local, &retry, result), Ok(Ready));
    let original = local.dispatch(&mut run);
    let verified = trail
        .originals(
            &local.request,
            pending(&original),
            &local.versions,
            &archive,
        )
        .unwrap();
    assert_eq!(verified.len(), 1);
    assert_eq!(verified[0].spans.len(), 1);
    assert_eq!(&"先月の受付"[verified[0].spans[0].clone()], "受付");
}

#[test]
fn a_different_hit_cannot_cover_a_receipt_or_extend_the_accepted_versions() {
    let local = Fixture::client();
    let (run, trail, _) = first_search(&local);
    let b = local.versions[1];
    let mut other = SearchTrail::new(&local.request).unwrap();
    let next = Pending {
        check: Check::Search,
        versions: vec![b],
    };
    let docs = [document(&local, b, "受付")];
    assert_eq!(
        locate(&local, &mut other, &next, &docs, "受付")
            .unwrap()
            .versions,
        [b]
    );
    let (run, kept) = *run.into_search_progress(other, &local).err().unwrap();
    assert!(kept.is_some());
    assert!(run.into_search_progress(trail, &local).is_ok());

    let (run, mut trail, _) = first_search(&local);
    let corrected = SourceRef {
        revision: 2.try_into().unwrap(),
        ..b
    };
    let next = Pending {
        check: Check::Search,
        versions: vec![corrected],
    };
    let docs = [document(&local, corrected, "受付")];
    let hit = locate(&local, &mut trail, &next, &docs, "受付").unwrap();
    assert_eq!(hit.versions, [corrected]);
    let mut current = local.clone();
    current.versions.push(corrected);
    let (_, discarded) = *run.into_search_progress(trail, &current).err().unwrap();
    assert!(discarded.is_none());

    let sales = Fixture::sales();
    let trail = SearchTrail::new(&sales.request).unwrap();
    assert!(sales.issue().into_search_progress(trail, &sales).is_err());
}

#[test]
fn an_unverified_request_or_permission_drops_the_trail_even_if_frozen_is_wrong() {
    let local = Fixture::client();
    let mut other_target = local.clone();
    if let Request::RequestResearch { target, .. } = &mut other_target.request {
        target.industry = text("別の架空業種");
    }
    let mut other_work = local.clone();
    if let Request::RequestResearch { scope, .. } = &mut other_work.request {
        scope.work_id = local.versions[0].source_id;
    }
    for other in [&other_target, &other_work] {
        let wrong_trail = SearchTrail::new(&other.request).unwrap();
        let (_, discarded) = *local
            .issue()
            .into_search_progress(wrong_trail, &local)
            .err()
            .unwrap();
        assert!(discarded.is_none());
    }
    let mut revoked = local.clone();
    revoked.revoked = true;
    let mut unreadable = local.clone();
    unreadable.read_revoked = true;
    let mut lost_a = local.clone();
    lost_a.versions.remove(0);
    for denied in [&other_target, &other_work, &revoked, &unreadable, &lost_a] {
        let (run, trail, _) = first_search(&local);
        let (_, discarded) = *run.into_search_progress(trail, denied).err().unwrap();
        assert!(discarded.is_none());
        for checks in [0, 1] {
            let (run, trail, first) = first_search(&local);
            let progress = run.into_search_progress(trail, &local).ok().unwrap();
            let receipts = [first];
            let history = [FIRST];
            let frozen = local.frozen(checks, &receipts, &history);
            let Err(SearchResumeError::Unavailable(progress)) = progress.resume(&frozen, denied)
            else {
                panic!("許可を確認できないときに検索記録を残さない")
            };
            let frozen = local.frozen(1, &receipts, &history);
            let run = progress.resume(&frozen, &local).ok().unwrap();
            assert_eq!(run.report(&local).unwrap().usage.checks, 1);
            let empty = SearchTrail::new(&local.request).unwrap();
            assert!(run.into_search_progress(empty, &local).is_err());
        }
    }
}

#[test]
fn resume_only_b_even_after_a_failed_call_that_did_not_enter_history() {
    let saved = Fixture::sales();
    let mut run = saved.issue();
    assert_eq!(saved.record(&mut run, Ok(saved.original(0))), Ready);
    assert_eq!(
        saved.record(&mut run, Ok(saved.original(0))),
        Paused(Stop::NoProgress)
    );
    let progress = run.into_progress(&saved).ok().unwrap();

    let receipts = [saved.original(0)];
    let history = [FIRST];
    let frozen = saved.frozen(2, &receipts, &history);
    let mut current = saved.clone();
    current.versions.reverse();
    current.limit = 2;
    let mut run = progress.resume(&frozen, &current).ok().unwrap();
    assert_eq!(
        run.report(&current).unwrap().state,
        Paused(Stop::NoProgress)
    );
    assert_eq!(
        run.advance(&mut current).unwrap().state,
        Paused(Stop::Limit)
    );
    assert!(current.checked.is_empty());
    current.limit = 3;
    let report = run.advance(&mut current).unwrap();
    assert_eq!(report.state, Paused(Stop::Limit));
    assert_eq!(report.usage.checks, 3);
    assert_eq!(report.receipts, [saved.original(0), saved.original(1)]);
    assert_eq!(
        current.checked,
        [Pending {
            check: Check::Original,
            versions: vec![saved.versions[1]],
        }]
    );
}

#[test]
fn check_both_the_independent_record_and_current_authority_before_resuming() {
    let saved = Fixture::sales();
    let mut run = saved.issue();
    let receipts = [saved.original(0)];
    saved.record(&mut run, Ok(receipts[0].clone()));
    let mut revoked = saved.clone();
    revoked.revoked = true;
    let kept = run.into_progress(&revoked).err().unwrap();
    let mut cannot_read = saved.clone();
    cannot_read.read_revoked = true;
    let kept = kept.into_progress(&cannot_read).err().unwrap();
    let mut progress = kept.into_progress(&saved).ok().unwrap();

    let mut other_entry = saved.clone();
    other_entry.grant.entry = Entry::Web;
    let mut other_actor = saved.clone();
    other_actor.grant.actor_id = NonZeroU128::new(9).unwrap();
    let mut other_request = saved.clone();
    if let Request::RequestResearch { target, .. } = &mut other_request.request {
        target.industry = text("別の架空業種");
    }
    let mut corrected = saved.clone();
    corrected.versions[0].revision = 2.try_into().unwrap();
    let mut reordered = saved.clone();
    reordered.versions.reverse();
    let mut other_model = saved.clone();
    other_model.model.effort = text("低");

    let history = [FIRST];
    let frozen = saved.frozen(1, &receipts, &history);
    for denied in [
        &revoked,
        &cannot_read,
        &other_actor,
        &other_entry,
        &other_request,
        &corrected,
    ] {
        progress = *progress.resume(&frozen, denied).err().unwrap();
    }
    for changed in [
        &other_actor,
        &other_entry,
        &other_request,
        &corrected,
        &reordered,
        &other_model,
    ] {
        let wrong = changed.frozen(1, &receipts, &history);
        progress = *progress.resume(&wrong, &saved).err().unwrap();
    }
    let wrong_receipts = [saved.original(1)];
    for wrong in [
        saved.frozen(0, &receipts, &history),
        saved.frozen(2, &receipts, &history),
        saved.frozen(1, &wrong_receipts, &history),
        saved.frozen(1, &receipts, &[]),
    ] {
        progress = *progress.resume(&wrong, &saved).err().unwrap();
    }
    let restored = progress.resume(&frozen, &saved).ok().unwrap();
    assert_eq!(restored.report(&saved).unwrap().receipts, receipts);
}

#[test]
fn conflict_and_interruption_survive_in_order_and_require_follow_up_for_both() {
    let saved = Fixture::sales();
    let mut run = saved.issue();
    let receipts = [saved.original(0)];
    let conflict = Receipt {
        conflict: true,
        ..saved.original(0)
    };
    saved.record(&mut run, Ok(receipts[0].clone()));
    assert_eq!(
        saved.record(&mut run, Ok(conflict.clone())),
        Paused(Stop::UnresolvedConflict)
    );
    assert_eq!(
        saved.record(&mut run, Err(Interrupted)),
        Paused(Stop::Interrupted)
    );
    let mut history = [
        FIRST,
        Observation::Unresolved(conflict),
        Observation::Interrupted(Pending {
            check: Check::Original,
            versions: vec![saved.versions[1]],
        }),
    ];
    let progress = run.into_progress(&saved).ok().unwrap();
    history.swap(1, 2);
    let kept = progress
        .resume(&saved.frozen(3, &receipts, &history), &saved)
        .err()
        .unwrap();
    history.swap(1, 2);
    let mut run = kept
        .resume(&saved.frozen(3, &receipts, &history), &saved)
        .ok()
        .unwrap();
    let report = run.report(&saved).unwrap();
    assert_eq!(report.state, Paused(Stop::Interrupted));
    assert_eq!(report.history, history);
    assert_eq!(saved.record(&mut run, Ok(saved.original(1))), Ready);
    assert_eq!(
        run.report(&saved).unwrap().pending,
        [Pending {
            check: Check::FollowUp,
            versions: saved.versions.clone(),
        }]
    );
}

#[test]
fn resume_after_partial_receipts_keeps_their_overlap_and_the_order_of_the_rest() {
    let mut local = Fixture::sales();
    let mut first = local.versions[0];
    for revision in (2..=128).rev() {
        first.revision = revision.try_into().unwrap();
        local.versions.push(first);
    }
    local.limit = 200;
    let mut run = local.issue();
    let mut history = Vec::new();
    let mut receipts = Vec::new();
    for index in 0..124 {
        let mut receipt = local.original(index);
        if index > 0 {
            receipt.versions.push(local.versions[0]);
        }
        assert_eq!(local.record(&mut run, Ok(receipt.clone())), Ready);
        history.push(Observation::Recorded {
            receipt_index: index,
        });
        receipts.push(receipt);
    }
    let rest = Pending {
        check: Check::Original,
        versions: local.versions[124..].to_vec(),
    };
    assert_eq!(
        local.record(&mut run, Err(Interrupted)),
        Paused(Stop::Interrupted)
    );
    history.push(Observation::Interrupted(rest.clone()));
    let saved = run.into_progress(&local).ok().unwrap();
    let mut resumed = saved
        .resume(&local.frozen(125, &receipts, &history), &local)
        .ok()
        .unwrap();
    let report = resumed.report(&local).unwrap();
    assert_eq!(report.receipts, receipts);
    assert_eq!(report.pending, [rest.clone()]);
    let next = resumed.prepare(&local).unwrap().unwrap();
    assert_eq!(next.ticket().command(), &Command::Check(rest));
}

#[test]
fn resume_after_repeated_interruptions_keeps_only_the_unresolved_version() {
    let mut local = Fixture::sales();
    local.limit = 4100;
    let mut run = local.issue();
    let conflict = Receipt {
        versions: local.versions.clone(),
        conflict: true,
        ..local.original(0)
    };
    let resolved = Receipt {
        check: Check::FollowUp,
        ..local.original(0)
    };
    let receipts = [conflict, resolved];
    for receipt in &receipts {
        assert_eq!(local.record(&mut run, Ok(receipt.clone())), Ready);
    }
    let remaining = Pending {
        check: Check::FollowUp,
        versions: vec![local.versions[1]],
    };
    let mut history = vec![FIRST, Observation::Recorded { receipt_index: 1 }];
    for _ in 0..4096 {
        assert_eq!(
            local.record(&mut run, Err(Interrupted)),
            Paused(Stop::Interrupted)
        );
        history.push(Observation::Interrupted(remaining.clone()));
    }
    let saved = run.into_progress(&local).ok().unwrap();
    let resumed = saved
        .resume(&local.frozen(4098, &receipts, &history), &local)
        .ok()
        .unwrap();
    let report = resumed.report(&local).unwrap();
    assert_eq!(report.history, history);
    assert_eq!(report.pending, [remaining]);
    assert_eq!(report.usage.checks, 4098);
}

#[test]
fn initial_and_limit_stops_preserve_usage_and_do_not_reactivate_old_steps() {
    let mut local = Fixture::sales();
    let initial = local.issue().into_progress(&local).ok().unwrap();
    let mut run = initial
        .resume(&local.frozen(0, &[], &[]), &local)
        .ok()
        .unwrap();
    let first = run.prepare(&local).unwrap().unwrap();
    let mut run = run.into_progress(&local).err().unwrap();
    assert_eq!(
        run.record_check(&local, first.ticket(), Err(Interrupted)),
        Ok(Paused(Stop::Interrupted))
    );
    local.limit = 1;
    assert!(run.prepare(&local).unwrap().is_none());
    let progress = run.into_progress(&local).ok().unwrap();
    let interrupted = [Observation::Interrupted(Pending {
        check: Check::Original,
        versions: local.versions.clone(),
    })];
    let mut run = progress
        .resume(&local.frozen(1, &[], &interrupted), &local)
        .ok()
        .unwrap();
    assert_eq!(run.report(&local).unwrap().state, Paused(Stop::Limit));
    local.limit = 2;
    let next = run.prepare(&local).unwrap().unwrap();
    assert_eq!(next.ticket().command(), first.ticket().command());
    assert_eq!(next.ticket().usage().checks, 2);
    assert_eq!(
        run.record_check(&local, first.ticket(), Ok(local.original(0))),
        Err(Denied)
    );
    assert_eq!(run.execute(&mut local, first), Err(Denied));
    assert!(local.checked.is_empty());
    assert_eq!(run.execute(&mut local, next), Ok(Ready));
}

#[test]
fn dispatched_check_cannot_be_set_aside_or_reissued() {
    let mut local = Fixture::sales();
    let mut run = local.issue();
    let step = run.prepare(&local).unwrap().unwrap();
    let ticket = run.dispatch(&local, step).unwrap();
    let mut run = run.into_progress(&local).err().unwrap();
    assert!(run.prepare(&local).unwrap().is_none());
    assert_eq!(run.advance(&mut local).unwrap().usage.checks, 1);
    assert!(local.checked.is_empty());
    assert_eq!(
        run.record_check(&local, &ticket, Ok(local.original(0))),
        Ok(State::Ready)
    );
    assert!(run.into_progress(&local).is_ok());
}

#[test]
fn cannot_set_aside_an_unknown_invalid_or_finished_summary() {
    let local = Fixture::sales();
    let mut run = local.issue();
    local.record(&mut run, Ok(local.original(0)));
    local.record(&mut run, Ok(local.original(1)));
    let step = run.prepare(&local).unwrap().unwrap();
    let mut run = run.into_progress(&local).err().unwrap();
    assert_eq!(
        run.report(&local).unwrap().state,
        Paused(Stop::ResultUnknown)
    );
    let ticket = run.dispatch(&local, step).unwrap();
    let mut run = run.into_progress(&local).err().unwrap();
    let mut summary = Summary {
        scope: local.request.scope(),
        request_id: local.request.request_id().unwrap(),
        citations: vec![],
        body: text("架空の要約"),
    };
    assert_eq!(
        run.confirm_summary(&local, &ticket, &local.model, summary.clone()),
        Ok(Paused(Stop::InvalidSummary))
    );
    let mut run = run.into_progress(&local).err().unwrap();
    assert!(run.prepare(&local).unwrap().is_none());
    summary.citations = local.versions.clone();
    assert_eq!(
        run.confirm_summary(&local, &ticket, &local.model, summary),
        Ok(Complete)
    );
    let mut run = run.into_progress(&local).err().unwrap();
    assert!(run.prepare(&local).unwrap().is_none());
    assert_eq!(run.report(&local).unwrap().usage.model_calls, 1);
}
