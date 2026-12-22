use std::{collections::VecDeque, num::NonZeroU128};

use strait_contract::{Id, Purpose, Request, SourceRef, Text};
use strait_policy::{self as policy, Entry, Grant, Operation, Session};
use strait_research::{Check::*, State::*, Stop, *};

fn text(s: &str) -> Text {
    s.to_string().try_into().unwrap()
}

fn model(name: &str) -> Model {
    Model {
        name: text(name),
        speed: text("標準"),
        effort: text("高"),
        paid: false,
    }
}

fn settings() -> Settings {
    Settings {
        request: None,
        business: None,
        default: model("全体"),
    }
}

fn source(n: u32) -> SourceRef {
    SourceRef {
        source_id: Id::try_from(format!("00000000-0000-4000-8000-{n:012}")).unwrap(),
        revision: 1.try_into().unwrap(),
    }
}

struct Fake {
    request: Request,
    versions: Vec<SourceRef>,
    session: Session,
    grant: Option<Grant>,
    read_grant: Option<Grant>,
    allowed: Vec<Check>,
    model_allowed: bool,
    supported: Vec<Model>,
    remaining: Option<u32>,
    limit: u32,
    steps: VecDeque<Result<Receipt, Interrupted>>,
    response: Option<Reply>,
    revoke_on_check: bool,
    checks: Vec<Pending>,
    models: Vec<Model>,
}

impl Fake {
    fn new(purpose: Purpose) -> Self {
        let mut request = Request::from_json(include_bytes!(
            "../../strait-contract/tests/fixtures/request_research.request.json"
        ))
        .unwrap();
        if let Request::RequestResearch { scope, .. } = &mut request {
            scope.purpose = purpose;
        }
        let key = |n| NonZeroU128::new(n).unwrap();
        let session = Session {
            actor_id: key(8),
            selected_business_id: key(0x4000_8000_0000_0000_0001),
            entry: Entry::Worker,
        };
        let grant = Grant {
            actor_id: session.actor_id,
            entry: session.entry,
            scope: policy::WorkScope {
                business_id: session.selected_business_id,
                work_id: key(0x4000_8000_0000_0000_0003),
                purpose: match purpose {
                    Purpose::Sales => policy::Purpose::Sales,
                    Purpose::ClientOperations => policy::Purpose::ClientOperations,
                    _ => unreachable!(),
                },
            },
            operation: Operation::RequestResearch,
        };
        Self {
            request,
            session,
            grant: Some(grant),
            read_grant: Some(Grant {
                operation: Operation::ReadWork,
                ..grant
            }),
            versions: vec![source(1), source(2), source(3)],
            allowed: vec![Search, Original, Aggregate, Counterexample, FollowUp],
            model_allowed: true,
            supported: vec![model("全体"), model("業務"), model("依頼")],
            remaining: Some(1),
            limit: 10,
            steps: VecDeque::new(),
            response: None,
            revoke_on_check: false,
            checks: vec![],
            models: vec![],
        }
    }

    fn issue(&self) -> Run {
        Run::issue(
            self.request.clone(),
            self.versions.clone(),
            settings(),
            self,
        )
        .unwrap()
    }

    fn receipt(&self, check: Check) -> Receipt {
        Receipt {
            scope: self.request.scope(),
            request_id: self.request.request_id().unwrap(),
            check,
            versions: self.versions.clone(),
            conflict: false,
        }
    }

    fn summary(&self) -> Summary {
        Summary {
            scope: self.request.scope(),
            request_id: self.request.request_id().unwrap(),
            citations: self.versions.clone(),
            body: text("架空の要約"),
        }
    }

    fn executed(&self) -> Vec<Check> {
        self.checks.iter().map(|p| p.check).collect()
    }
}

impl Local for Fake {
    fn access(&self) -> Option<Access<'_>> {
        Some(Access {
            session: self.session,
            grant: self.grant,
            read_grant: self.read_grant,
            request: &self.request,
            versions: &self.versions,
            checks: &self.allowed,
            model_allowed: self.model_allowed,
            supported: &self.supported,
            remaining: self.remaining,
            limit: self.limit,
        })
    }

    fn check(&mut self, request: &Request, pending: &Pending) -> Result<Receipt, Interrupted> {
        assert_eq!(request, &self.request);
        self.checks.push(pending.clone());
        if self.revoke_on_check {
            self.grant = None;
        }
        self.steps.pop_front().unwrap_or_else(|| {
            Ok(Receipt {
                versions: pending.versions.clone(),
                ..self.receipt(pending.check)
            })
        })
    }

    fn summarize(&mut self, request: &Request, model: &Model, receipts: &[Receipt]) -> Reply {
        assert_eq!(request, &self.request);
        assert!(!receipts.is_empty());
        self.models.push(model.clone());
        self.response
            .take()
            .unwrap_or_else(|| Reply::Finished(self.summary()))
    }
}

#[test]
fn simple_lookup_reads_original_once_and_freezes_one_setting() {
    for (request, business, expected) in [
        (None, None, "全体"),
        (None, Some(model("業務")), "業務"),
        (Some(model("依頼")), Some(model("業務")), "依頼"),
    ] {
        let mut local = Fake::new(Purpose::Sales);
        let mut run = Run::issue(
            local.request.clone(),
            local.versions.clone(),
            Settings {
                request,
                business,
                ..settings()
            },
            &local,
        )
        .unwrap();
        assert_eq!(run.report(&local).unwrap().state, Ready);
        assert!(local.checks.is_empty());
        let report = run.advance(&mut local).unwrap();
        assert_eq!(report.state, Complete);
        assert_eq!(report.summary, Some(&local.summary()));
        assert_eq!(report.model, &model(expected));
        assert_eq!(
            report.usage,
            Usage {
                checks: 1,
                model_calls: 1
            }
        );
        local.remaining = Some(0);
        assert_eq!(run.advance(&mut local).unwrap().state, Complete);
        assert_eq!(local.executed(), [Original]);
        assert_eq!(local.models, [model(expected)]);
    }
}

#[test]
fn client_decision_requires_all_checks_and_follows_conflicts() {
    let mut local = Fake::new(Purpose::ClientOperations);
    let mut run = local.issue();
    local.steps.push_back(Ok(Receipt {
        conflict: true,
        ..local.receipt(Search)
    }));
    local.allowed.retain(|c| *c != FollowUp);
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::CheckNotAllowed));
    assert_eq!(
        local.executed(),
        [Search, Original, Aggregate, Counterexample]
    );
    assert_eq!(
        report.pending,
        [Pending {
            check: FollowUp,
            versions: local.versions.clone()
        }]
    );
    assert!(local.models.is_empty());
    local.allowed.push(FollowUp);
    local.steps.push_back(Ok(Receipt {
        conflict: true,
        ..local.receipt(FollowUp)
    }));
    assert_eq!(
        run.advance(&mut local).unwrap().state,
        Paused(Stop::UnresolvedConflict)
    );
    assert!(local.models.is_empty());
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Complete);
    assert_eq!(report.receipts.len(), 5);
    assert_eq!(
        local.executed(),
        [
            Search,
            Original,
            Aggregate,
            Counterexample,
            FollowUp,
            FollowUp
        ]
    );
}

#[test]
fn interruption_and_budget_resume_only_the_unfinished_work() {
    let mut local = Fake::new(Purpose::ClientOperations);
    let mut run = local.issue();
    local
        .steps
        .extend([Ok(local.receipt(Search)), Err(Interrupted)]);
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::Interrupted));
    assert_eq!(report.pending.len(), 3);
    assert_eq!(report.pending[0].check, Original);
    local.limit = 3;
    for _ in 0..2 {
        let report = run.advance(&mut local).unwrap();
        assert_eq!(report.state, Paused(Stop::Limit));
        assert_eq!(report.usage.checks, 3);
        assert_eq!(report.pending[0].check, Aggregate);
    }
    local.limit = 6;
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Complete);
    assert_eq!(
        report.usage,
        Usage {
            checks: 5,
            model_calls: 1
        }
    );
    assert_eq!(
        local.executed(),
        [Search, Original, Original, Aggregate, Counterexample]
    );
}

#[test]
fn a_reordered_subset_is_not_new_evidence() {
    let mut local = Fake::new(Purpose::Sales);
    let mut run = local.issue();
    for versions in [vec![source(1), source(2)], vec![source(2), source(1)]] {
        local.steps.push_back(Ok(Receipt {
            versions,
            ..local.receipt(Original)
        }));
    }
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::NoProgress));
    assert_eq!(report.receipts.len(), 1);
    assert_eq!(report.pending[0].versions, [source(3)]);
    assert!(local.models.is_empty());
    assert_eq!(run.advance(&mut local).unwrap().state, Complete);
    assert_eq!(local.checks[2].versions, [source(3)]);
}

#[test]
fn a_conflict_on_an_already_read_version_survives_resume() {
    let mut local = Fake::new(Purpose::Sales);
    local.versions.truncate(2);
    let mut run = local.issue();
    for conflict in [false, true] {
        local.steps.push_back(Ok(Receipt {
            versions: vec![source(1)],
            conflict,
            ..local.receipt(Original)
        }));
    }
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::UnresolvedConflict));
    assert_eq!(report.pending[0].versions, [source(2)]);
    local.allowed.retain(|c| *c != FollowUp);
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::CheckNotAllowed));
    assert_eq!(report.pending[0].check, FollowUp);
    assert_eq!(report.pending[0].versions, local.versions);
    assert!(local.models.is_empty());
    local.allowed.push(FollowUp);
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Complete);
    assert_eq!(local.executed(), [Original, Original, Original, FollowUp]);
}

#[test]
fn a_conflict_without_versions_requires_all_versions_before_summarizing() {
    let mut local = Fake::new(Purpose::Sales);
    let mut run = local.issue();
    let conflict = Receipt {
        versions: vec![],
        conflict: true,
        ..local.receipt(Original)
    };
    local.steps.push_back(Ok(conflict.clone()));
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::UnresolvedConflict));
    assert_eq!(report.history, [Observation::Unresolved(conflict)]);
    assert!(report.receipts.is_empty());
    assert_eq!(report.pending[0].check, Original);
    assert_eq!(report.pending[1].check, FollowUp);

    // 原文を再確認し、一部の追加確認も終えた後、該当版が不明な矛盾が再発。
    local.steps.extend([
        Ok(local.receipt(Original)),
        Ok(Receipt {
            versions: vec![source(1)],
            ..local.receipt(FollowUp)
        }),
        Ok(Receipt {
            versions: vec![],
            conflict: true,
            ..local.receipt(FollowUp)
        }),
    ]);
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::UnresolvedConflict));
    assert_eq!(report.pending[0].check, FollowUp);
    assert_eq!(report.pending[0].versions, local.versions);
    assert!(local.models.is_empty());

    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Complete);
    assert_eq!(local.checks[4].versions, local.versions);
    assert_eq!(report.usage.model_calls, 1);
}

#[test]
fn empty_receipt_without_a_conflict_does_not_create_a_follow_up() {
    let mut local = Fake::new(Purpose::Sales);
    let mut run = local.issue();
    local.steps.push_back(Ok(Receipt {
        versions: vec![],
        ..local.receipt(Original)
    }));
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::NoProgress));
    assert!(report.history.is_empty());
    assert_eq!(run.advance(&mut local).unwrap().state, Complete);
    assert_eq!(local.executed(), [Original, Original]);
}

#[test]
fn a_conflicting_follow_up_reopens_only_the_versions_it_covers() {
    let mut local = Fake::new(Purpose::Sales);
    let mut run = local.issue();
    local.steps.extend([
        Ok(Receipt {
            conflict: true,
            ..local.receipt(Original)
        }),
        Ok(Receipt {
            versions: vec![source(1), source(3)],
            ..local.receipt(FollowUp)
        }),
        Ok(Receipt {
            versions: vec![source(1), source(2)],
            conflict: true,
            ..local.receipt(FollowUp)
        }),
    ]);
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::UnresolvedConflict));
    assert_eq!(report.pending[0].versions, [source(1), source(2)]);
    local.steps.push_back(Ok(Receipt {
        versions: vec![source(2)],
        ..local.receipt(FollowUp)
    }));
    local.limit = 4;
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::Limit));
    assert_eq!(report.pending[0].versions, [source(1)]);
    assert!(local.models.is_empty());
    local.limit = 6;
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Complete);
    assert_eq!(local.checks[4].versions, [source(1)]);
    assert_eq!(report.usage.model_calls, 1);
}

#[test]
fn completed_history_distinguishes_interruption_conflict_and_resolution() {
    let mut local = Fake::new(Purpose::Sales);
    let mut run = local.issue();
    let conflict = Receipt {
        versions: vec![source(1)],
        conflict: true,
        ..local.receipt(FollowUp)
    };
    local.steps.extend([
        Ok(Receipt {
            conflict: true,
            ..local.receipt(Original)
        }),
        Ok(Receipt {
            conflict: false,
            ..conflict.clone()
        }),
        Ok(conflict.clone()),
        Err(Interrupted),
    ]);
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::UnresolvedConflict));
    assert_eq!(report.pending[0].versions, local.versions);
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::Interrupted));
    assert_eq!(report.pending[0].versions, local.versions);
    assert!(local.models.is_empty());
    assert_eq!(run.advance(&mut local).unwrap().state, Complete);
    let report = run.report(&local).unwrap();
    assert_eq!(
        report.history,
        [
            Observation::Recorded { receipt_index: 0 },
            Observation::Recorded { receipt_index: 1 },
            Observation::Unresolved(conflict),
            Observation::Interrupted(Pending {
                check: FollowUp,
                versions: local.versions.clone()
            }),
            Observation::Recorded { receipt_index: 2 }
        ]
    );
    assert_eq!(report.receipts[2], local.receipt(FollowUp));
    assert_eq!(report.usage.checks, 5);
    assert!(report.pending.is_empty());
}

#[test]
fn unrelated_conflicts_are_rejected_before_recording() {
    let mut local = Fake::new(Purpose::Sales);
    let mut run = local.issue();
    let mut other = local.receipt(Original);
    other.scope.work_id = source(23).source_id;
    for invalid in [
        other,
        Receipt {
            versions: vec![source(1), source(99)],
            ..local.receipt(Original)
        },
    ] {
        local.steps.push_back(Ok(Receipt {
            conflict: true,
            ..invalid
        }));
        let report = run.advance(&mut local).unwrap();
        assert_eq!(report.state, Paused(Stop::InvalidReceipt));
        assert!(report.history.is_empty());
        assert!(report.receipts.is_empty());
    }
    assert_eq!(run.advance(&mut local).unwrap().state, Complete);
    assert_eq!(local.executed(), [Original, Original, Original]);
}

#[test]
fn a_claim_cannot_replace_the_actual_tool_and_version() {
    let mut local = Fake::new(Purpose::ClientOperations);
    let mut run = local.issue();
    let valid = local.receipt(Search);
    let mut wrong_scope = valid.clone();
    wrong_scope.scope.business_id = source(23).source_id;
    let mut wrong_revision = valid.clone();
    wrong_revision.versions[0].revision = 2.try_into().unwrap();
    for bad in [
        wrong_scope,
        wrong_revision,
        local.receipt(Counterexample),
        Receipt {
            request_id: source(18).source_id,
            ..valid.clone()
        },
        Receipt {
            versions: vec![source(1), source(1)],
            ..valid
        },
    ] {
        local.steps.push_back(Ok(bad));
        let report = run.advance(&mut local).unwrap();
        assert_eq!(report.state, Paused(Stop::InvalidReceipt));
        assert!(report.receipts.is_empty());
        assert!(local.models.is_empty());
    }
    assert_eq!(run.advance(&mut local).unwrap().state, Complete);
}

#[test]
fn unsupported_settings_or_billing_never_fall_back() {
    for (value, reason) in [
        (model("未対応"), Stop::Unsupported),
        (
            Model {
                speed: text("未対応"),
                ..model("依頼")
            },
            Stop::Unsupported,
        ),
        (
            Model {
                effort: text("未対応"),
                ..model("依頼")
            },
            Stop::Unsupported,
        ),
        (
            Model {
                paid: true,
                ..model("依頼")
            },
            Stop::PaidRoute,
        ),
    ] {
        let mut local = Fake::new(Purpose::Sales);
        let mut run = Run::issue(
            local.request.clone(),
            local.versions.clone(),
            Settings {
                request: Some(value.clone()),
                business: Some(model("業務")),
                ..settings()
            },
            &local,
        )
        .unwrap();
        let report = run.advance(&mut local).unwrap();
        assert_eq!(report.state, Paused(reason));
        assert_eq!(report.model, &value);
        assert!(local.models.is_empty());
    }
}

#[test]
fn model_permission_and_quota_do_not_discard_successful_checks() {
    let mut local = Fake::new(Purpose::Sales);
    let mut run = local.issue();
    for (allowed, remaining, reason) in [
        (false, Some(1), Stop::ModelNotAllowed),
        (true, None, Stop::QuotaUnknown),
        (true, Some(0), Stop::QuotaExhausted),
    ] {
        local.model_allowed = allowed;
        local.remaining = remaining;
        let report = run.advance(&mut local).unwrap();
        assert_eq!(report.state, Paused(reason));
        assert!(report.pending.is_empty());
        assert_eq!(report.receipts.len(), 1);
        assert!(report.summary.is_none());
        assert!(local.models.is_empty());
    }
    local.remaining = Some(1);
    local.supported = vec![model("業務")];
    assert_eq!(
        run.advance(&mut local).unwrap().state,
        Paused(Stop::Unsupported)
    );
    local.supported.push(model("全体"));
    assert_eq!(run.advance(&mut local).unwrap().state, Complete);
    assert_eq!(local.executed(), [Original]);
    assert_eq!(local.models, [model("全体")]);
}

#[test]
fn lost_or_mismatched_reply_is_never_reissued() {
    let original = Fake::new(Purpose::Sales).summary();
    let mut wrong_revision = original.clone();
    wrong_revision.citations[0].revision = 2.try_into().unwrap();
    let mut wrong_scope = original.clone();
    wrong_scope.scope.work_id = source(41).source_id;
    for (reply, reason) in [
        (Reply::Unknown, Stop::ResultUnknown),
        (Reply::Finished(wrong_revision), Stop::InvalidSummary),
        (Reply::Finished(wrong_scope), Stop::InvalidSummary),
        (
            Reply::Finished(Summary {
                request_id: source(99).source_id,
                ..original.clone()
            }),
            Stop::InvalidSummary,
        ),
        (
            Reply::Finished(Summary {
                citations: vec![source(1); 3],
                ..original
            }),
            Stop::InvalidSummary,
        ),
    ] {
        let mut local = Fake::new(Purpose::Sales);
        let mut run = local.issue();
        local.response = Some(reply);
        for _ in 0..2 {
            let report = run.advance(&mut local).unwrap();
            assert_eq!(report.state, Paused(reason));
            assert!(report.summary.is_none());
            assert_eq!(report.usage.model_calls, 1);
        }
        assert_eq!(local.models.len(), 1);
        assert_eq!(local.executed(), [Original]);
    }
}

#[test]
fn issuance_requires_an_authorized_research_request_and_versions() {
    let mut local = Fake::new(Purpose::Sales);
    assert!(
        Run::issue(
            Request::ReadWork {
                scope: local.request.scope()
            },
            local.versions.clone(),
            settings(),
            &local
        )
        .is_err()
    );
    for versions in [vec![], vec![source(1); 2], vec![source(99)]] {
        assert!(Run::issue(local.request.clone(), versions, settings(), &local).is_err());
    }
    local.session.entry = Entry::Mcp;
    local.grant.as_mut().unwrap().entry = Entry::Mcp;
    local.read_grant.as_mut().unwrap().entry = Entry::Mcp;
    assert!(
        Run::issue(
            local.request.clone(),
            local.versions.clone(),
            settings(),
            &local
        )
        .is_err()
    );
}

#[test]
fn original_only_checks_can_use_two_revisions_of_the_same_source() {
    let mut local = Fake::new(Purpose::Sales);
    let mut updated = source(1);
    updated.revision = 2.try_into().unwrap();
    local.versions = vec![source(1), updated];
    let mut run = local.issue();
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Complete);
    assert_eq!(report.receipts[0].versions, local.versions);
    assert_eq!(report.summary.unwrap().citations, local.versions);
    assert_eq!(local.executed(), [Original]);
}

#[test]
fn research_requires_an_independent_read_grant_even_after_completion() {
    let mut local = Fake::new(Purpose::Sales);
    let read = local.read_grant.take().unwrap();
    let research = local.grant.unwrap();
    let issue = |local: &Fake| {
        Run::issue(
            local.request.clone(),
            local.versions.clone(),
            settings(),
            local,
        )
    };
    for invalid in [
        None,
        Some(research),
        Some(Grant {
            entry: Entry::Mcp,
            ..read
        }),
    ] {
        local.read_grant = invalid;
        assert!(issue(&local).is_err());
    }
    local.read_grant = Some(read);
    local.grant = None;
    assert!(issue(&local).is_err());
    local.grant = Some(research);
    let mut run = local.issue();
    local.read_grant = None;
    assert!(run.report(&local).is_err());
    assert!(run.advance(&mut local).is_err());
    assert!(local.checks.is_empty());
    local.read_grant = Some(read);
    assert_eq!(run.advance(&mut local).unwrap().state, Complete);
    local.read_grant = None;
    assert!(run.report(&local).is_err());
    assert!(run.advance(&mut local).is_err());
    local.read_grant = Some(read);
    assert!(run.report(&local).unwrap().summary.is_some());
    assert_eq!(local.models.len(), 1);
}

#[test]
fn recheck_actor_request_grant_and_original_revisions_before_resuming_and_reporting() {
    let mut good = Fake::new(Purpose::Sales);
    let mut run = good.issue();
    good.limit = 1;
    assert_eq!(run.advance(&mut good).unwrap().state, Paused(Stop::Limit));
    let mut other_actor = Fake::new(Purpose::Sales);
    other_actor.session.actor_id = NonZeroU128::new(20).unwrap();
    other_actor.grant.as_mut().unwrap().actor_id = other_actor.session.actor_id;
    other_actor.read_grant.as_mut().unwrap().actor_id = other_actor.session.actor_id;
    let mut other_business = Fake::new(Purpose::Sales);
    other_business.session.selected_business_id = NonZeroU128::new(30).unwrap();
    other_business.grant.as_mut().unwrap().scope.business_id =
        other_business.session.selected_business_id;
    other_business
        .read_grant
        .as_mut()
        .unwrap()
        .scope
        .business_id = other_business.session.selected_business_id;
    let mut changed = Fake::new(Purpose::Sales);
    if let Request::RequestResearch { target, .. } = &mut changed.request {
        target.region = text("別の架空市");
    }
    let mut replaced = Fake::new(Purpose::Sales);
    replaced.versions[2].revision = 2.try_into().unwrap();
    let mut revoked = Fake::new(Purpose::Sales);
    revoked.grant = None;
    for mut denied in [other_actor, other_business, changed, replaced, revoked] {
        assert!(run.report(&denied).is_err());
        assert!(run.advance(&mut denied).is_err());
        assert!(denied.checks.is_empty());
        assert!(denied.models.is_empty());
    }
    good.limit = 2;
    good.versions.push(source(4));
    let mut summary = good.summary();
    summary.citations.pop();
    good.response = Some(Reply::Finished(summary));
    assert_eq!(run.advance(&mut good).unwrap().state, Complete);
    assert_eq!(good.executed(), [Original]);
    good.grant = None;
    assert!(run.advance(&mut good).is_err());
    assert!(run.report(&good).is_err());
}

#[test]
fn revocation_during_a_check_blocks_the_result_and_next_call() {
    let mut local = Fake::new(Purpose::ClientOperations);
    let grant = local.grant;
    let mut run = local.issue();
    let mut actual = local.receipt(Search);
    actual.versions = vec![source(2)];
    actual.conflict = true;
    local.steps.push_back(Ok(actual.clone()));
    local.revoke_on_check = true;
    assert!(run.advance(&mut local).is_err());
    assert!(run.report(&local).is_err());
    assert_eq!(local.executed(), [Search]);
    assert!(local.models.is_empty());
    local.grant = grant;
    local.revoke_on_check = false;
    let waiting = run.advance(&mut local).unwrap();
    assert!(waiting.receipts.is_empty());
    assert_eq!(waiting.usage.checks, 1);
    let ticket = waiting.awaiting.unwrap().clone();
    assert_eq!(local.executed(), [Search]);
    // 実際に確認したのは1版だけ。全件成功や中断で置き換えてはならない。
    assert!(
        run.record_check(&local, &ticket, Ok(local.receipt(Search)))
            .is_err()
    );
    assert!(run.record_check(&local, &ticket, Err(Interrupted)).is_err());
    let read = local.read_grant.take();
    assert!(run.reconcile(&local, &ticket).is_err());
    local.read_grant = read;
    let mut other = Fake::new(Purpose::ClientOperations);
    let mut other_run = other.issue();
    let other_ticket = other_run.prepare(&other).unwrap().unwrap();
    assert!(run.reconcile(&local, other_ticket.ticket()).is_err());
    other.session.entry = Entry::Web;
    assert!(run.reconcile(&other, &ticket).is_err());
    assert_eq!(run.reconcile(&local, &ticket), Ok(Ready));
    assert!(run.reconcile(&local, &ticket).is_err());
    let report = run.report(&local).unwrap();
    assert_eq!(report.receipts, &[actual]);
    assert_eq!(report.pending[0].versions, [source(1), source(3)]);
    assert_eq!(report.pending.last().unwrap().check, FollowUp);
    assert_eq!(report.usage.checks, 1);
    assert_eq!(local.executed(), [Search]);
    assert_eq!(run.advance(&mut local).unwrap().state, Complete);
    assert_eq!(local.checks[1].versions, [source(1), source(3)]);
    assert_eq!(
        local.executed(),
        [
            Search,
            Search,
            Original,
            Aggregate,
            Counterexample,
            FollowUp
        ]
    );
}

#[test]
fn holding_an_interruption_does_not_reissue_a_check_on_restoration() {
    let mut local = Fake::new(Purpose::Sales);
    let grant = local.grant;
    let mut run = local.issue();
    local.steps.push_back(Err(Interrupted));
    local.revoke_on_check = true;
    assert!(run.advance(&mut local).is_err());
    local.grant = grant;
    local.revoke_on_check = false;
    let ticket = run.advance(&mut local).unwrap().awaiting.unwrap().clone();
    assert_eq!(
        run.reconcile(&local, &ticket),
        Ok(Paused(Stop::Interrupted))
    );
    assert_eq!(local.executed(), [Original]);
    assert_eq!(run.advance(&mut local).unwrap().state, Complete);
    assert_eq!(local.executed(), [Original, Original]);
}
