use std::num::NonZeroU128;

use strait_contract::{Request, SourceRef, Text};
use strait_policy::{self as policy, Denied, Entry, Grant, Operation, Session};
use strait_research::{State::*, progress::Frozen, *};

fn text(s: &str) -> Text {
    s.to_owned().try_into().unwrap()
}

#[derive(Clone)]
struct Sales {
    request: Request,
    versions: Vec<SourceRef>,
    model: Model,
    grant: Grant,
    revoked: bool,
    read_revoked: bool,
    limit: u32,
    checked: Vec<Pending>,
}

impl Sales {
    fn new() -> Self {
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

    fn record(&self, run: &mut Run, reply: Result<Receipt, Interrupted>) -> State {
        let step = run.prepare(self).unwrap().unwrap();
        let ticket = run.dispatch(self, step).unwrap();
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

impl Local for Sales {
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
            checks: &[Check::Original, Check::FollowUp],
            model_allowed: true,
            supported: std::slice::from_ref(&self.model),
            remaining: Some(1),
            limit: self.limit,
        })
    }

    fn check(&mut self, _: &Request, pending: &Pending) -> Result<Receipt, Interrupted> {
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

#[test]
fn resume_only_b_even_after_a_failed_call_that_did_not_enter_history() {
    let saved = Sales::new();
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
    let saved = Sales::new();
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
    let saved = Sales::new();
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
    let mut local = Sales::new();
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
    let mut local = Sales::new();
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
    let mut local = Sales::new();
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
    let mut local = Sales::new();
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
    let local = Sales::new();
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
