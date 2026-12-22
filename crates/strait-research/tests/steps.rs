use std::num::NonZeroU128;

use strait_contract::{Request, SourceRef, Text};
use strait_policy::{self as policy, Denied, Entry, Grant, Operation, Session};
use strait_research::{State::*, *};

fn text(value: &str) -> Text {
    value.to_owned().try_into().unwrap()
}

struct Adapter {
    request: Request,
    versions: Vec<SourceRef>,
    grant: Grant,
    revoked: bool,
    read_revoked: bool,
    model: Model,
    model_allowed: bool,
    remaining: u32,
    limit: u32,
    revoke_on_summary: bool,
    calls: Usage,
}

impl Adapter {
    fn new() -> Self {
        let request = Request::from_json(include_bytes!(
            "../../strait-contract/tests/fixtures/request_research.request.json"
        ))
        .unwrap();
        let key = |n| NonZeroU128::new(n).unwrap();
        Self {
            request,
            versions: vec![SourceRef {
                source_id: "00000000-0000-4000-8000-000000000007"
                    .to_owned()
                    .try_into()
                    .unwrap(),
                revision: 1.try_into().unwrap(),
            }],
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
            model: Model {
                name: text("架空"),
                speed: text("標準"),
                effort: text("高"),
                paid: false,
            },
            model_allowed: true,
            remaining: 1,
            limit: 3,
            revoke_on_summary: false,
            calls: Usage::default(),
        }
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

    fn receipt(&self) -> Receipt {
        Receipt {
            scope: self.request.scope(),
            request_id: self.request.request_id().unwrap(),
            check: Check::Original,
            versions: self.versions.clone(),
            conflict: false,
        }
    }

    fn summary(&self) -> Summary {
        Summary {
            scope: self.request.scope(),
            request_id: self.request.request_id().unwrap(),
            citations: self.versions.clone(),
            body: text("模擬受領"),
        }
    }

    fn reserve_summary(&mut self) -> (Run, Step) {
        let mut run = self.issue();
        let check = run.prepare(self).unwrap().unwrap();
        assert_eq!(run.execute(self, check), Ok(Ready));
        let step = run.prepare(self).unwrap().unwrap();
        (run, step)
    }
}

impl Local for Adapter {
    fn access(&self) -> Option<Access<'_>> {
        Some(Access {
            session: Session {
                actor_id: self.grant.actor_id,
                selected_business_id: self.grant.scope.business_id,
                entry: self.grant.entry,
            },
            grant: (!self.revoked).then_some(self.grant),
            read_grant: (!self.read_revoked).then_some(Grant {
                operation: Operation::ReadWork,
                ..self.grant
            }),
            request: &self.request,
            versions: &self.versions,
            checks: &[Check::Original],
            model_allowed: self.model_allowed,
            supported: std::slice::from_ref(&self.model),
            remaining: Some(self.remaining),
            limit: self.limit,
        })
    }

    fn check(&mut self, _: &Request, _: &Pending) -> Result<Receipt, Interrupted> {
        self.calls.checks += 1;
        Ok(self.receipt())
    }

    fn summarize(&mut self, _: &Request, _: &Model, _: &[Receipt]) -> Reply {
        self.calls.model_calls += 1;
        self.remaining = 0;
        if self.revoke_on_summary {
            self.revoked = true;
            Reply::Finished(Summary {
                body: text("発行時にだけ返る要約"),
                ..self.summary()
            })
        } else {
            Reply::Unknown
        }
    }
}

#[test]
fn reserving_a_step_spends_once_before_running_and_blocks_both_entry_points() {
    let mut local = Adapter::new();
    let mut run = local.issue();
    let check = run.prepare(&local).unwrap().unwrap();
    assert_eq!(
        check.ticket().command(),
        &Command::Check(Pending {
            check: Check::Original,
            versions: local.versions.clone(),
        })
    );
    assert_eq!(
        check.ticket().usage(),
        Usage {
            checks: 1,
            model_calls: 0
        }
    );
    assert!(run.prepare(&local).unwrap().is_none());
    assert_eq!(
        run.advance(&mut local).unwrap().usage,
        check.ticket().usage()
    );
    assert_eq!(local.calls, Usage::default());
    assert_eq!(run.execute(&mut local, check), Ok(Ready));

    let step = run.prepare(&local).unwrap().unwrap();
    assert_eq!(
        step.ticket().command(),
        &Command::Summarize {
            model: local.model.clone(),
            versions: local.versions.clone(),
        }
    );
    let expected = Usage {
        checks: 1,
        model_calls: 1,
    };
    assert_eq!(step.ticket().usage(), expected);
    let report = run.report(&local).unwrap();
    assert_eq!(report.state, Paused(Stop::ResultUnknown));
    assert_eq!(report.usage, expected);
    assert!(run.prepare(&local).unwrap().is_none());
    assert_eq!(run.advance(&mut local).unwrap().usage, expected);
    assert_eq!(local.calls.model_calls, 0);
    assert_eq!(
        run.execute(&mut local, step),
        Ok(Paused(Stop::ResultUnknown))
    );
    assert_eq!(run.advance(&mut local).unwrap().usage, expected);
    assert_eq!(local.calls, expected);
}

#[test]
fn only_the_current_check_can_progress_even_on_an_identical_retry() {
    let mut local = Adapter::new();
    let mut run = local.issue();
    let first = run.prepare(&local).unwrap().unwrap();
    assert_eq!(
        run.record_check(&local, first.ticket(), Err(Interrupted)),
        Ok(Paused(Stop::Interrupted))
    );
    let next = run.prepare(&local).unwrap().unwrap();
    assert_eq!(next.ticket().command(), first.ticket().command());
    assert_eq!(next.ticket().usage().checks, 2);
    let other = local.issue().prepare(&local).unwrap().unwrap();
    for stale in [first, other] {
        assert_eq!(
            run.record_check(&local, stale.ticket(), Ok(local.receipt())),
            Err(Denied)
        );
        assert_eq!(run.execute(&mut local, stale), Err(Denied));
    }
    assert_eq!(local.calls.checks, 0);
    assert!(run.report(&local).unwrap().receipts.is_empty());
    let ticket = run.dispatch(&local, next).unwrap();
    assert_eq!(
        run.confirm_summary(&local, &ticket, &local.model, local.summary()),
        Err(Denied)
    );
    assert_eq!(
        run.record_check(&local, &ticket, Ok(local.receipt())),
        Ok(Ready)
    );
    assert_eq!(
        run.record_check(&local, &ticket, Ok(local.receipt())),
        Err(Denied)
    );
    assert_eq!(run.report(&local).unwrap().receipts, [local.receipt()]);
}

#[test]
fn dispatched_check_waits_for_the_receipt_without_spending_twice() {
    let mut local = Adapter::new();
    local.limit = 1;
    let mut run = local.issue();
    let step = run.prepare(&local).unwrap().unwrap();
    let ticket = run.dispatch(&local, step).unwrap();
    let Command::Check(next) = ticket.command() else {
        panic!("expected a check")
    };
    let request = local.request.clone();
    let receipt = local.check(&request, next);
    assert!(run.prepare(&local).unwrap().is_none());
    let report = run.advance(&mut local).unwrap();
    assert!(report.awaiting.is_some());
    assert!(report.receipts.is_empty());
    assert_eq!(report.usage.checks, 1);
    assert_eq!(local.calls, report.usage);
    assert_eq!(run.record_check(&local, &ticket, receipt), Ok(Ready));
    assert_eq!(run.advance(&mut local).unwrap().state, Paused(Stop::Limit));
    assert_eq!(local.calls.checks, 1);
}

#[test]
fn dispatch_rechecks_the_limit_and_charges_each_interrupted_attempt() {
    let mut local = Adapter::new();
    let mut run = local.issue();
    let first = run.prepare(&local).unwrap().unwrap();
    local.limit = 0;
    assert!(run.dispatch(&local, first).is_err());
    assert!(run.prepare(&local).unwrap().is_none());
    assert_eq!(local.calls.checks, 0);
    local.limit = 2;
    let next = run.prepare(&local).unwrap().unwrap();
    let ticket = run.dispatch(&local, next).unwrap();
    assert_eq!(
        run.record_check(&local, &ticket, Err(Interrupted)),
        Ok(Paused(Stop::Interrupted))
    );
    assert!(run.prepare(&local).unwrap().is_none());
    assert_eq!(run.report(&local).unwrap().usage.checks, 2);
    local.limit = 3;
    let retry = run.prepare(&local).unwrap().unwrap();
    assert_eq!(run.execute(&mut local, retry), Ok(Ready));
    assert_eq!(local.calls.checks, 1);
    assert_eq!(run.report(&local).unwrap().usage.checks, 3);
}

#[test]
fn only_matching_authority_and_input_can_apply_the_reserved_result() {
    let local = Adapter::new();
    let mut run = local.issue();
    let step = run.prepare(&local).unwrap().unwrap();
    let mut actor = Adapter::new();
    actor.grant.actor_id = NonZeroU128::new(42).unwrap();
    let mut changed = Adapter::new();
    if let Request::RequestResearch { target, .. } = &mut changed.request {
        target.region = text("別の架空市");
    }
    let mut replaced = Adapter::new();
    replaced.versions[0].revision = 2.try_into().unwrap();
    let mut revoked = Adapter::new();
    revoked.revoked = true;
    let denied = [actor, changed, replaced, revoked];
    assert_eq!(
        run.record_check(&local, step.ticket(), Ok(local.receipt())),
        Err(Denied)
    );
    let ticket = run.dispatch(&local, step).unwrap();
    for invalid in &denied {
        assert!(run.prepare(invalid).is_err());
        assert_eq!(
            run.record_check(invalid, &ticket, Ok(local.receipt())),
            Err(Denied)
        );
        assert!(run.report(invalid).is_err());
    }
    assert_eq!(
        run.record_check(&local, &ticket, Ok(local.receipt())),
        Ok(Ready)
    );
    let summary = run.prepare(&local).unwrap().unwrap();
    assert_eq!(
        run.confirm_summary(&local, summary.ticket(), &local.model, local.summary()),
        Err(Denied)
    );
    let summary_ticket = run.dispatch(&local, summary).unwrap();
    for invalid in &denied {
        assert_eq!(
            run.confirm_summary(invalid, &summary_ticket, &local.model, local.summary()),
            Err(Denied)
        );
        assert!(run.report(invalid).is_err());
    }
    assert!(run.report(&local).unwrap().summary.is_none());
    assert_eq!(
        run.confirm_summary(&local, &summary_ticket, &local.model, local.summary()),
        Ok(Complete)
    );
    for invalid in &denied {
        assert!(run.report(invalid).is_err());
    }
}

#[test]
fn a_lost_reply_is_resolved_by_a_matching_receipt_without_more_quota() {
    let mut local = Adapter::new();
    let mut run = local.issue();
    let report = run.advance(&mut local).unwrap();
    let ticket = report.awaiting.unwrap().clone();
    let spent = report.usage;
    assert_eq!(local.remaining, 0);
    let (_, other) = Adapter::new().reserve_summary();
    assert_eq!(other.ticket().command(), ticket.command());
    assert_eq!(
        run.confirm_summary(&local, other.ticket(), &local.model, local.summary()),
        Err(Denied)
    );
    assert_eq!(
        run.record_check(&local, &ticket, Ok(local.receipt())),
        Err(Denied)
    );
    local.model_allowed = false;
    assert_eq!(
        run.confirm_summary(&local, &ticket, &local.model, local.summary()),
        Err(Denied)
    );
    local.model_allowed = true;
    let mut wrong_model = local.model.clone();
    wrong_model.effort = text("別設定");
    let mut wrong_version = local.summary();
    wrong_version.citations[0].revision = 2.try_into().unwrap();
    for (model, summary) in [
        (wrong_model, local.summary()),
        (local.model.clone(), wrong_version),
    ] {
        assert_eq!(
            run.confirm_summary(&local, &ticket, &model, summary),
            Ok(Paused(Stop::InvalidSummary))
        );
        let report = run.advance(&mut local).unwrap();
        assert!(report.summary.is_none());
        assert_eq!(report.usage, spent);
    }
    assert_eq!(
        run.confirm_summary(&local, &ticket, &local.model, local.summary()),
        Ok(Complete)
    );
    assert_eq!(
        run.confirm_summary(&local, &ticket, &local.model, local.summary()),
        Err(Denied)
    );
    let report = run.advance(&mut local).unwrap();
    assert!(report.awaiting.is_none());
    assert_eq!(report.summary, Some(&local.summary()));
    assert_eq!(report.usage, spent);
    assert_eq!(local.calls, spent);
}

#[test]
fn only_the_issuing_entry_can_advance_or_confirm_the_same_run() {
    for (start, other) in [(Entry::Worker, Entry::Web), (Entry::Web, Entry::Worker)] {
        let mut local = Adapter::new();
        local.grant.entry = start;
        let mut alternate = Adapter::new();
        alternate.grant.entry = other;
        // それぞれ独立に発行できても、別の入口の実行にはアクセスできない。
        let own = alternate.issue();
        assert!(own.report(&alternate).is_ok());
        let (mut run, step) = local.reserve_summary();
        assert!(run.report(&alternate).is_err());
        assert!(run.advance(&mut alternate).is_err());
        let ticket = run.dispatch(&local, step).unwrap();
        assert_eq!(
            run.confirm_summary(&alternate, &ticket, &local.model, local.summary()),
            Err(Denied)
        );
        assert_eq!(alternate.calls, Usage::default());
        assert_eq!(
            run.confirm_summary(&local, &ticket, &local.model, local.summary()),
            Ok(Complete)
        );
        assert!(run.report(&alternate).is_err());
        assert!(run.report(&local).unwrap().summary.is_some());
    }
}

#[test]
fn withdrawing_read_permission_blocks_dispatch_and_receipts() {
    let mut local = Adapter::new();
    let mut run = local.issue();
    let check = run.prepare(&local).unwrap().unwrap();
    local.read_revoked = true;
    assert_eq!(run.execute(&mut local, check), Err(Denied));
    assert_eq!(local.calls, Usage::default());

    local.read_revoked = false;
    let (mut run, step) = local.reserve_summary();
    let ticket = run.dispatch(&local, step).unwrap();
    local.read_revoked = true;
    assert_eq!(
        run.confirm_summary(&local, &ticket, &local.model, local.summary()),
        Err(Denied)
    );
    local.read_revoked = false;
    assert_eq!(
        run.report(&local).unwrap().state,
        Paused(Stop::ResultUnknown)
    );
    assert_eq!(
        run.confirm_summary(&local, &ticket, &local.model, local.summary()),
        Ok(Complete)
    );
}

#[test]
fn a_different_connection_cannot_spend_or_discard_the_prepared_command() {
    for summary in [false, true] {
        let mut local = Adapter::new();
        let (mut run, step) = if summary {
            local.reserve_summary()
        } else {
            let mut run = local.issue();
            let step = run.prepare(&local).unwrap().unwrap();
            (run, step)
        };
        let original = step.ticket().clone();
        let mut other = Adapter::new();
        other.grant.entry = Entry::Web;
        assert!(run.dispatch(&other, step).is_err());
        assert!(run.prepare(&other).is_err());
        let returned = run.prepare(&local).unwrap().unwrap();
        assert!(run.prepare(&local).unwrap().is_none());
        other.grant.entry = local.grant.entry;
        other.grant.actor_id = NonZeroU128::new(99).unwrap();
        assert_eq!(run.execute(&mut other, returned), Err(Denied));
        assert_eq!(other.calls, Usage::default());
        assert_eq!(run.report(&local).unwrap().usage, original.usage());

        let returned = run.prepare(&local).unwrap().unwrap();
        assert_eq!(returned.ticket().usage(), original.usage());
        run.dispatch(&local, returned).unwrap();
        assert!(run.prepare(&local).unwrap().is_none());
        // 初めに確保した命令の受領が通る。内容が同じ別命令では通らない。
        if summary {
            assert_eq!(
                run.confirm_summary(&local, &original, &local.model, local.summary()),
                Ok(Complete)
            );
        } else {
            assert_eq!(
                run.record_check(&local, &original, Ok(local.receipt())),
                Ok(Ready)
            );
        }
    }
}

#[test]
fn withdrawal_before_dispatch_never_calls_the_tool_or_model() {
    let mut local = Adapter::new();
    let mut run = local.issue();
    let check = run.prepare(&local).unwrap().unwrap();
    local.revoked = true;
    assert_eq!(run.execute(&mut local, check), Err(Denied));
    assert_eq!(local.calls, Usage::default());
    local.revoked = false;
    let retry = run.prepare(&local).unwrap().unwrap();
    assert_eq!(retry.ticket().usage().checks, 2);
    assert_eq!(run.execute(&mut local, retry), Ok(Ready));
    let summary = run.prepare(&local).unwrap().unwrap();
    local.model_allowed = false;
    assert_eq!(run.execute(&mut local, summary), Err(Denied));
    local.model_allowed = true;
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.state, Paused(Stop::ResultUnknown));
    assert_eq!(report.usage.model_calls, 1);
    assert_eq!(local.calls.model_calls, 0);
}

#[test]
fn withdrawal_during_dispatch_withholds_the_reply_and_never_reissues() {
    let mut local = Adapter::new();
    local.revoke_on_summary = true;
    let mut run = local.issue();
    assert!(run.advance(&mut local).is_err());
    assert!(run.report(&local).is_err());
    local.revoked = false;
    let report = run.advance(&mut local).unwrap();
    assert!(report.summary.is_none());
    assert_eq!(report.state, Paused(Stop::ResultUnknown));
    assert_eq!(report.usage.model_calls, 1);
    assert_eq!(local.calls.model_calls, 1);
    let ticket = report.awaiting.unwrap().clone();
    assert!(
        run.confirm_summary(&local, &ticket, &local.model, local.summary())
            .is_err()
    );
    local.model_allowed = false;
    assert_eq!(run.reconcile(&local, &ticket), Err(Denied));
    assert!(run.report(&local).unwrap().summary.is_none());
    local.model_allowed = true;
    assert_eq!(local.remaining, 0);
    assert_eq!(run.reconcile(&local, &ticket), Ok(Complete));
    assert_eq!(run.reconcile(&local, &ticket), Err(Denied));
    let report = run.advance(&mut local).unwrap();
    assert_eq!(report.summary.unwrap().body, text("発行時にだけ返る要約"));
    assert_eq!(report.usage, local.calls);
    assert_eq!(local.calls.model_calls, 1);
}
