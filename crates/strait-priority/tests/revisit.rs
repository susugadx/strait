mod fixtures;

use fixtures::{action, grant, id, revision, session};
use strait_policy::{Entry, Purpose};
use strait_priority::{WaitingKind, revisit::*};

fn waiting(
    work_id: u128,
    action_id: u128,
    kind: WaitingKind,
    due_at: Option<i64>,
) -> CurrentReview {
    let action = action(work_id, action_id, 1);
    CurrentReview {
        action,
        waiting: Some(Wait {
            kind,
            started_revision: action.revision,
            due_at,
            condition: None,
        }),
        current_grant: Some(grant(session(), action.scope)),
    }
}

fn run(
    current: CurrentReview,
    now: i64,
    observation: Option<Observation>,
    previous: Option<Checkpoint>,
) -> Result<Review, ReviewError> {
    check(
        session(),
        Purpose::Sales,
        current,
        now,
        observation.as_slice(),
        previous,
    )
}

fn key(position: u64, outcome: u128, rev: u32) -> ObservationKey {
    ObservationKey {
        position: position.try_into().unwrap(),
        outcome_id: id(outcome),
        revision: revision(rev),
    }
}

fn observed(rev: u32, value: Option<i64>) -> Option<Observation> {
    Some(Observation {
        key: key(1, 100, rev),
        value,
    })
}

#[test]
fn waiting_actions_in_one_work_reappear_independently_when_due() {
    let hold = waiting(1, 1, WaitingKind::OnHold, Some(100));
    let unfinished = waiting(1, 2, WaitingKind::Unfinished, Some(200));
    let mut measurement = waiting(3, 1, WaitingKind::AwaitingMeasurement, None);
    measurement.waiting.as_mut().unwrap().condition = Some(Condition {
        baseline: Measured {
            key: key(1, 100, 1),
            value: 50,
        },
        worse_when: WorseWhen::Higher,
    });
    let completed = CurrentReview {
        waiting: None,
        ..waiting(4, 1, WaitingKind::OnHold, Some(10))
    };
    let reviews = [hold, unfinished, measurement, completed];
    let before: Vec<_> = reviews
        .iter()
        .map(|&current| run(current, 99, None, None).unwrap())
        .collect();
    assert!(before.iter().all(|result| result.reminder.is_none()));

    let changes = [None, None, observed(2, Some(60)), None];
    let at_due: Vec<_> = reviews
        .iter()
        .zip(changes)
        .zip(before)
        .map(|((&current, observation), result)| {
            run(current, 100, observation, Some(result.checkpoint)).unwrap()
        })
        .collect();
    let reminders: Vec<_> = at_due
        .iter()
        .filter_map(|result| result.reminder.as_ref())
        .collect();
    assert_eq!(reminders.len(), 2);
    assert_eq!(reminders[0].action, hold.action);
    assert_eq!(reminders[0].kind, WaitingKind::OnHold);
    assert_eq!(reminders[0].due_at, Some(100));
    assert_eq!(reminders[1].action, measurement.action);
    assert_eq!(reminders[1].kind, WaitingKind::AwaitingMeasurement);
    assert_eq!(reminders[1].worsenings[0].after.value, 60);

    let resumed: Vec<_> = reviews
        .iter()
        .zip(changes)
        .zip(at_due)
        .map(|((&current, observation), result)| {
            let saved = Checkpoint {
                action: result.checkpoint.action,
                progress: result.checkpoint.progress,
            };
            run(current, 200, observation, Some(saved)).unwrap()
        })
        .filter_map(|result| result.reminder)
        .collect();
    assert_eq!(resumed.len(), 1);
    assert_eq!(
        (resumed[0].action, resumed[0].kind, resumed[0].due_at),
        (unfinished.action, WaitingKind::Unfinished, Some(200))
    );
}

#[test]
fn stable_missing_and_out_of_order_observations_do_not_repeat_worsening() {
    let mut report = waiting(1, 1, WaitingKind::AwaitingMeasurement, None);
    report.waiting.as_mut().unwrap().condition = Some(Condition {
        baseline: Measured {
            key: key(1, 100, 1),
            value: 10,
        },
        worse_when: WorseWhen::Lower,
    });
    let first = run(report, 100, observed(2, Some(9)), None).unwrap();
    assert_eq!(first.reminder.unwrap().worsenings[0].before.value, 10);
    let mut previous = Some(first.checkpoint);
    for (rev, value) in [(2, Some(9)), (3, Some(9)), (5, None), (4, Some(4))] {
        let result = run(report, 100, observed(rev, value), previous).unwrap();
        assert_eq!(result.reminder, None, "revision {rev}");
        previous = Some(result.checkpoint);
    }
    let diminished = run(report, 100, observed(6, Some(0)), previous).unwrap();
    let change = diminished.reminder.unwrap().worsenings[0];
    assert_eq!(
        change.before,
        Measured {
            key: key(1, 100, 3),
            value: 9
        }
    );
    assert_eq!(
        change.after,
        Measured {
            key: key(1, 100, 6),
            value: 0
        }
    );
    let recovered = run(
        report,
        100,
        observed(7, Some(10)),
        Some(diminished.checkpoint),
    )
    .unwrap();
    assert_eq!(recovered.reminder, None);
    let again = run(
        report,
        100,
        observed(8, Some(9)),
        Some(recovered.checkpoint),
    )
    .unwrap();
    assert_eq!(
        again.reminder.unwrap().worsenings[0].after.key.revision,
        revision(8)
    );
}

#[test]
fn separate_measurements_start_at_revision_one_and_keep_their_own_corrections() {
    let mut item = waiting(1, 1, WaitingKind::AwaitingMeasurement, None);
    let baseline = Measured {
        key: key(1, 100, 1),
        value: 10,
    };
    item.waiting.as_mut().unwrap().condition = Some(Condition {
        baseline,
        worse_when: WorseWhen::Lower,
    });
    let sample = |key, value| Some(Observation { key, value });
    let second = key(2, 90, 1);
    let first = run(item, 100, sample(second, Some(8)), None).unwrap();
    let change = first.reminder.unwrap().worsenings[0];
    assert_eq!(change.before, baseline);
    assert_eq!(change.after.key, second);

    let corrected = key(2, 90, 2);
    let update = run(
        item,
        100,
        sample(corrected, Some(7)),
        Some(first.checkpoint),
    )
    .unwrap();
    let correction = update.reminder.unwrap().worsenings[0];
    assert_eq!(correction.before, change.after);
    assert_eq!(correction.after.key, corrected);
    let saved = Some(update.checkpoint);
    for stale in [
        sample(corrected, Some(7)),
        sample(second, Some(8)),
        sample(key(1, 100, 3), Some(1)),
    ] {
        let replay = run(item, 100, stale, saved).unwrap();
        assert_eq!(replay.reminder, None);
        assert_eq!(replay.checkpoint, update.checkpoint);
    }

    let missing = run(item, 100, sample(key(3, 99, 1), None), saved).unwrap();
    assert_eq!(missing.reminder, None);
    for invalid in [key(3, 95, 1), key(4, 99, 2), key(2, 95, 1), key(4, 90, 3)] {
        assert_eq!(
            run(
                item,
                100,
                sample(invalid, Some(0)),
                Some(missing.checkpoint)
            ),
            Err(ReviewError::ConflictingObservation)
        );
    }
    let zero = key(4, 101, 1);
    let last = run(item, 100, sample(zero, Some(0)), Some(missing.checkpoint)).unwrap();
    let drop = last.reminder.unwrap().worsenings[0];
    assert_eq!(drop.before, correction.after);
    assert_eq!(
        drop.after,
        Measured {
            key: zero,
            value: 0
        }
    );
}

#[test]
fn replay_preserves_an_intermediate_improvement_and_a_subsecond_deadline() {
    let due = 1_800_000_000_500_000;
    let mut item = waiting(1, 1, WaitingKind::OnHold, Some(due));
    item.waiting.as_mut().unwrap().condition = Some(Condition {
        baseline: Measured {
            key: key(1, 100, 1),
            value: 10,
        },
        worse_when: WorseWhen::Lower,
    });
    let first = run(item, due - 1, observed(2, Some(20)), None).unwrap();
    assert!(first.reminder.is_none());
    let resumed = run(item, due, observed(3, Some(15)), Some(first.checkpoint)).unwrap();
    let reminder = resumed.reminder.unwrap();
    assert_eq!(reminder.due_at, Some(due));
    let change = reminder.worsenings[0];
    assert_eq!((change.before.value, change.after.value), (20, 15));
    let replay = run(item, due, observed(3, Some(15)), Some(resumed.checkpoint)).unwrap();
    assert!(replay.reminder.is_none());
    assert_eq!(replay.checkpoint, resumed.checkpoint);
}

#[test]
fn one_resume_keeps_due_and_all_changes_without_partial_progress() {
    let mut item = waiting(1, 1, WaitingKind::AwaitingMeasurement, Some(100));
    item.waiting.as_mut().unwrap().condition = Some(Condition {
        baseline: Measured {
            key: key(1, 100, 1),
            value: 10,
        },
        worse_when: WorseWhen::Lower,
    });
    let pending = |position, value| Observation {
        key: key(position, u128::from(position), 1),
        value,
    };
    let resume = |batch: &[Observation], previous| {
        check(session(), Purpose::Sales, item, 100, batch, previous)
    };
    let before = run(item, 99, None, None).unwrap().checkpoint;
    let interrupted = [pending(3, Some(15)), pending(2, Some(20))];
    let once = resume(&interrupted, Some(before)).unwrap();
    let notice = once.reminder.unwrap();
    assert_eq!(notice.due_at, Some(100));
    assert_eq!(notice.worsenings.len(), 1);
    let change = notice.worsenings[0];
    assert_eq!((change.before.value, change.after.value), (20, 15));
    let replay = resume(&interrupted, Some(once.checkpoint)).unwrap();
    assert_eq!(replay.reminder, None);
    assert_eq!(replay.checkpoint, once.checkpoint);

    let mut batch = [
        pending(2, Some(8)),
        pending(3, None),
        pending(4, Some(7)),
        pending(5, Some(12)),
    ];
    batch[2].key.outcome_id = id(3);
    assert_eq!(
        resume(&batch, Some(before)),
        Err(ReviewError::ConflictingObservation)
    );
    batch[2].key.outcome_id = id(4);
    let recovered = resume(&batch, Some(before)).unwrap();
    let notice = recovered.reminder.unwrap();
    assert_eq!(notice.due_at, Some(100));
    let changes: Vec<_> = notice
        .worsenings
        .iter()
        .map(|w| (w.before.value, w.after.value))
        .collect();
    assert_eq!(changes, [(10, 8), (8, 7)]);
    let next = resume(&[pending(6, Some(11))], Some(recovered.checkpoint)).unwrap();
    assert_eq!(next.reminder.unwrap().worsenings[0].before.value, 12);
}

#[test]
fn wait_for_a_late_position_but_never_delay_the_deadline_or_skip_a_decline() {
    let mut item = waiting(1, 1, WaitingKind::OnHold, Some(100));
    item.waiting.as_mut().unwrap().condition = Some(Condition {
        baseline: Measured {
            key: key(1, 100, 1),
            value: 10,
        },
        worse_when: WorseWhen::Lower,
    });
    let resume = |batch: &[Observation], prior| {
        check(session(), Purpose::Sales, item, 100, batch, prior).unwrap()
    };
    for (middle, last, expected) in [
        (Some(8), None, Some((10, 8))),
        (Some(20), Some(15), Some((20, 15))),
        (None, Some(15), None),
    ] {
        let third = Observation {
            key: key(3, 300, 1),
            value: last,
        };
        let blocked = resume(&[third], None);
        assert_eq!(blocked.missing_position.unwrap().get(), 2);
        let due = blocked.reminder.unwrap();
        assert_eq!(due.due_at, Some(100));
        assert!(due.worsenings.is_empty());
        let retry = resume(&[third], Some(blocked.checkpoint));
        assert_eq!(retry.reminder, None);
        assert_eq!(retry.checkpoint, blocked.checkpoint);

        let all = [
            third,
            Observation {
                key: key(2, 200, 1),
                value: middle,
            },
        ];
        let caught_up = resume(&all, Some(retry.checkpoint));
        assert_eq!(caught_up.missing_position, None);
        assert_eq!(caught_up.checkpoint, resume(&all, None).checkpoint);
        let changes = caught_up.reminder.map(|notice| {
            assert_eq!(notice.due_at, None);
            assert_eq!(notice.worsenings.len(), 1);
            let w = notice.worsenings[0];
            (w.before.value, w.after.value)
        });
        assert_eq!(changes, expected);
        assert_eq!(resume(&all, Some(caught_up.checkpoint)).reminder, None);
    }
}

#[test]
fn two_reasons_in_one_evaluation_produce_one_reminder() {
    let mut item = waiting(1, 1, WaitingKind::Unfinished, Some(100));
    item.waiting.as_mut().unwrap().condition = Some(Condition {
        baseline: Measured {
            key: key(1, 100, 1),
            value: 1,
        },
        worse_when: WorseWhen::Lower,
    });
    let current_observation = observed(2, Some(0));
    let first = run(item, 100, current_observation, None).unwrap();
    let reminder = first.reminder.unwrap();
    assert_eq!(reminder.due_at, Some(100));
    assert_eq!(reminder.worsenings[0].after.value, 0);
    let replay = run(item, 101, current_observation, Some(first.checkpoint)).unwrap();
    assert_eq!(replay.reminder, None);
    assert_eq!(replay.checkpoint, first.checkpoint);
}

#[test]
fn a_new_wait_can_be_due_and_previous_waits_cannot_undo_its_checkpoint() {
    let first = waiting(1, 1, WaitingKind::OnHold, Some(100));
    let initial = run(first, 100, None, None).unwrap();
    assert!(initial.reminder.is_some());

    let mut version_two = first;
    version_two.action.revision = revision(2);
    version_two.waiting.as_mut().unwrap().due_at = Some(150);
    assert_eq!(
        run(version_two, 151, None, Some(initial.checkpoint)),
        Err(ReviewError::StaleOrConflictingAction)
    );
    version_two.waiting.as_mut().unwrap().started_revision = revision(2);
    let second = run(version_two, 150, None, Some(initial.checkpoint)).unwrap();
    assert_eq!(second.reminder.unwrap().started_revision, revision(2));
    assert_eq!(
        run(first, 150, None, Some(second.checkpoint)),
        Err(ReviewError::StaleOrConflictingAction)
    );

    let mut later_with_old_wait = first;
    later_with_old_wait.action.revision = revision(3);
    assert_eq!(
        run(later_with_old_wait, 151, None, Some(second.checkpoint)),
        Err(ReviewError::StaleOrConflictingAction)
    );
    let complete = CurrentReview {
        waiting: None,
        ..later_with_old_wait
    };
    let completed = run(complete, 151, None, Some(second.checkpoint)).unwrap();
    assert_eq!(completed.checkpoint.progress, None);
    assert_eq!(completed.reminder, None);
    assert_eq!(
        run(version_two, 151, None, Some(completed.checkpoint)),
        Err(ReviewError::StaleOrConflictingAction)
    );
}

#[test]
fn checkpoints_cannot_be_swapped_between_actions_in_the_same_work() {
    let first = waiting(1, 1, WaitingKind::OnHold, Some(100));
    let second = waiting(1, 2, WaitingKind::OnHold, Some(100));
    let first_done = run(first, 100, None, None).unwrap();
    let second_pending = run(second, 99, None, None).unwrap();

    assert_eq!(
        run(second, 100, None, Some(first_done.checkpoint)),
        Err(ReviewError::CheckpointTarget)
    );
    assert_eq!(
        run(first, 100, None, Some(second_pending.checkpoint)),
        Err(ReviewError::CheckpointTarget)
    );
    let first_replayed = run(first, 100, None, Some(first_done.checkpoint)).unwrap();
    assert_eq!(first_replayed.reminder, None);
    let second_due = run(second, 100, None, Some(second_pending.checkpoint)).unwrap();
    assert_eq!(second_due.reminder.unwrap().action, second.action);
}

#[test]
fn a_checkpoint_cannot_bypass_current_scope_and_read_permission() {
    let item = waiting(1, 1, WaitingKind::OnHold, Some(100));
    let prior = run(item, 99, None, None).unwrap().checkpoint;
    assert_eq!(
        run(
            CurrentReview {
                current_grant: None,
                ..item
            },
            100,
            None,
            Some(prior)
        ),
        Err(ReviewError::Denied)
    );
    let other_work = waiting(2, 1, WaitingKind::OnHold, Some(100));
    assert_eq!(
        run(other_work, 100, None, Some(prior)),
        Err(ReviewError::CheckpointTarget)
    );

    let mut other_business = item;
    other_business.action.scope.business_id = id(21);
    other_business.current_grant = Some(grant(session(), other_business.action.scope));
    assert_eq!(
        run(other_business, 100, None, Some(prior)),
        Err(ReviewError::Denied)
    );
    let mut other_purpose = item;
    other_purpose.action.scope.purpose = Purpose::ClientOperations;
    other_purpose.current_grant = Some(grant(session(), other_purpose.action.scope));
    assert_eq!(
        run(other_purpose, 100, None, Some(prior)),
        Err(ReviewError::Denied)
    );

    let worker = strait_policy::Session {
        entry: Entry::Worker,
        ..session()
    };
    assert_eq!(
        check(worker, Purpose::Sales, item, 100, &[], Some(prior)),
        Err(ReviewError::Denied)
    );
    let current = CurrentReview {
        current_grant: Some(grant(worker, item.action.scope)),
        ..item
    };
    let restored = check(worker, Purpose::Sales, current, 100, &[], Some(prior)).unwrap();
    assert_eq!(restored.reminder.unwrap().action, item.action);
}
