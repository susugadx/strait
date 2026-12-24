mod fixtures;

use fixtures::{action, grant, id, revision, session};
use strait_policy::Purpose;
use strait_priority::priority::{
    Candidate, Capacity, Contact, Criterion, Goal, History, NextAction, Outlook, PreviousEffort,
    PriorityOrder, RankReason,
};
use strait_priority::revisit::{
    Condition, Measured, Observation, ObservationKey, ReviewError, Wait, WorseWhen,
};
use strait_priority::sales::{
    self, CurrentAction, EffortComparison, EffortComparisonError, EffortUse, PlanCriteria,
    PlanError, Ranked, SalesCandidate,
};
use strait_priority::{ActionStatus, WaitingKind};
use strait_profit::proposal::{
    Error, Link, OrderVersion, ProposalVersion, SalesWork, SavedProposal, Scope, SourceVersion,
};
use strait_profit::{Attribution, Basis, DirectCost, Entry, Event, Fraction, Query, Work};

fn scope() -> Scope {
    Scope {
        business_id: session().selected_business_id,
        work_id: id(1),
    }
}

fn query() -> Query {
    Query {
        business_id: scope().business_id,
        basis: Basis::Revenue,
        attribution: Attribution::First,
        start_day: 0,
        end_day: 1,
        utc_offset_minutes: 0,
        minutes_per_day: None,
    }
}

fn entry(order_id: u128, version: u32, yen: u64, minutes: Option<u32>) -> Entry {
    Entry {
        business_id: scope().business_id,
        order_id: id(order_id),
        revision: revision(version),
        prospect: Event::NotApplicable,
        order: Event::NotApplicable,
        revenue: Event::Recorded { at_us: 1, yen },
        payment: Event::NotApplicable,
        touches: vec![],
        direct: Some(DirectCost {
            materials: 5_000,
            purchases: 0,
            subcontracting: 0,
            expenses: 0,
        }),
        work: minutes.map(|minutes| {
            let first = Work {
                sales: 0,
                estimate: 0,
                proposal: minutes / 2,
                production: 200,
                revision: 0,
                maintenance: 0,
                hourly_yen: None,
            };
            [
                (id(30), first),
                (
                    id(31),
                    Work {
                        proposal: minutes - first.proposal,
                        production: 0,
                        ..first
                    },
                ),
            ]
            .into()
        }),
    }
}

fn proposal(proposal_id: u128, version: u32) -> SavedProposal {
    SavedProposal {
        scope: scope(),
        version: ProposalVersion {
            proposal_id: id(proposal_id),
            revision: revision(version),
        },
        candidate_id: id(proposal_id + 100),
        sources: vec![SourceVersion {
            source_id: id(proposal_id + 200),
            revision: revision(version + 1),
        }],
    }
}

fn link(entry: &Entry, proposal: &SavedProposal) -> Link {
    Link {
        scope: scope(),
        order: OrderVersion {
            order_id: entry.order_id,
            revision: entry.revision,
        },
        proposal: proposal.version,
    }
}

fn candidate(
    action_id: u128,
    planned_minutes: Option<u32>,
    expected_profit: i64,
    comparison: Option<Link>,
) -> SalesCandidate {
    let action = action(1, action_id, 3);
    SalesCandidate {
        candidate: Candidate {
            action,
            status: ActionStatus::Ready,
            outlook: Outlook {
                goal_contribution: Some(4),
                profit_minor: Some(expected_profit),
                win_likelihood: None,
                continuity: None,
                confidence: None,
            },
            history: History {
                planned_minutes,
                previous_effort: None,
                declined_decision_id: None,
                contact: Contact::NotContacted,
            },
            current_grant: Some(grant(session(), action.scope)),
        },
        comparison,
    }
}

const GOAL: Goal = Goal {
    target: 10,
    actual: Some(2),
};

fn profit_first() -> PriorityOrder {
    use Criterion::*;
    PriorityOrder::new([
        ExpectedProfit,
        GoalContribution,
        WinLikelihood,
        Continuity,
        Confidence,
        RequiredTime,
    ])
    .unwrap()
}

fn rank<'a>(
    work: &SalesWork<'a>,
    query: Query,
    available_minutes: u32,
    candidates: &[SalesCandidate],
) -> Result<Vec<Ranked<'a>>, Error> {
    sales::rank(
        session(),
        work,
        query,
        GOAL,
        available_minutes,
        profit_first(),
        candidates,
    )
}

fn assert_effort(ranked: &Ranked<'_>, minutes: u32, link: Link, proposal: &SavedProposal) {
    assert_eq!(ranked.priority.required_minutes, Some(minutes));
    assert_eq!(
        ranked.priority.history.previous_effort,
        Some(PreviousEffort {
            effort_record_id: link.order.order_id,
            effort_record_revision: link.order.revision,
            minutes,
        })
    );
    let source = ranked.effort_use.source().unwrap();
    assert_eq!(source.order, link.order);
    assert_eq!(source.proposal, proposal);
    assert_eq!(source.basis, Basis::Revenue);
}

#[test]
fn compares_capacity_using_only_proposal_minutes_and_keeps_both_kinds_of_profit() {
    let entries = [
        entry(101, 1, 50_000, Some(60)),
        entry(102, 2, 8_000, Some(160)),
    ];
    let proposals = [proposal(301, 2), proposal(302, 1)];
    let links = [
        link(&entries[0], &proposals[0]),
        link(&entries[1], &proposals[1]),
    ];
    let work = SalesWork {
        scope: scope(),
        entries: &entries,
        proposals: &proposals,
        links: &links,
    };
    let quick = candidate(1, Some(15), 9_000, Some(links[0]));
    let valuable = candidate(2, Some(30), 30_000, Some(links[1]));

    let hour = rank(&work, query(), 60, &[valuable, quick]).unwrap();
    assert_eq!(
        [hour[0].priority.action, hour[1].priority.action],
        [quick.candidate.action, valuable.candidate.action]
    );
    assert_eq!(hour[0].priority.capacity, Capacity::Fits);
    assert_eq!(hour[1].priority.capacity, Capacity::OverAvailableTime);
    assert_effort(&hour[0], 60, links[0], &proposals[0]);
    assert_effort(&hour[1], 160, links[1], &proposals[1]);

    let three_hours = rank(&work, query(), 180, &[quick, valuable]).unwrap();
    assert_eq!(
        [
            three_hours[0].priority.action,
            three_hours[1].priority.action
        ],
        [valuable.candidate.action, quick.candidate.action]
    );
    assert_eq!(three_hours[0].priority.available_minutes, 180);
    assert_eq!(three_hours[0].priority.capacity, Capacity::Fits);
    assert_eq!(three_hours[0].priority.outlook.profit_minor, Some(30_000));
    assert_eq!(
        three_hours[0].effort_use.source().unwrap().gross_profit_yen,
        Some(Fraction {
            numerator: 3_000,
            denominator: 1,
        })
    );
    assert_eq!(
        three_hours[1]
            .effort_use
            .source()
            .unwrap()
            .gross_profit_yen
            .unwrap()
            .numerator,
        45_000
    );

    for (minutes, expected, reason) in [
        (60, &hour, RankReason::Capacity),
        (
            180,
            &three_hours,
            RankReason::Criterion(Criterion::ExpectedProfit),
        ),
    ] {
        let rows = sales::rank_with_reasons(
            session(),
            &work,
            query(),
            GOAL,
            minutes,
            profit_first(),
            &[valuable, quick],
        )
        .unwrap();
        assert!(rows.iter().map(|row| &row.ranked).eq(expected));
        assert_eq!(rows[0].reason_vs_next, Some(reason));
        assert_eq!(rows[1].reason_vs_next, None);
    }
}

#[test]
fn never_falls_back_to_an_old_order_or_different_saved_proposal() {
    let entries = [
        entry(101, 1, 20_000, Some(60)),
        entry(101, 2, 20_000, Some(95)),
    ];
    let proposals = [proposal(301, 1), proposal(301, 2), proposal(302, 1)];
    let old = link(&entries[0], &proposals[0]);
    let corrected = link(&entries[1], &proposals[1]);
    let replacement = link(&entries[1], &proposals[2]);
    let original = SalesWork {
        scope: scope(),
        entries: &entries[..1],
        proposals: &proposals,
        links: &[old],
    };
    let previous = candidate(1, Some(20), 30_000, Some(old));
    let before = rank(&original, query(), 60, &[previous]).unwrap();
    assert_effort(&before[0], 60, old, &proposals[0]);

    let without_current_link = SalesWork {
        entries: &entries,
        ..original
    };
    let current = candidate(1, Some(20), 30_000, Some(corrected));
    let with_corrected_link = SalesWork {
        links: &[old, corrected],
        ..without_current_link
    };
    let after = rank(&with_corrected_link, query(), 60, &[current]).unwrap();
    assert_effort(&after[0], 95, corrected, &proposals[1]);
    assert_eq!(after[0].priority.capacity, Capacity::OverAvailableTime);

    let changed_proposal = SalesWork {
        links: &[old, replacement],
        ..with_corrected_link
    };
    let outside_period = Query {
        start_day: 1,
        end_day: 2,
        ..query()
    };
    for (work, query, input) in [
        (&without_current_link, query(), previous),
        (&without_current_link, query(), current),
        (&with_corrected_link, query(), previous),
        (&changed_proposal, query(), current),
    ] {
        let result = rank(work, query, 60, &[input]).unwrap();
        assert_eq!(result[0].priority.required_minutes, Some(20));
        assert_eq!(result[0].priority.capacity, Capacity::Fits);
        assert_eq!(result[0].priority.history.previous_effort, None);
        assert_eq!(result[0].effort_use, EffortUse::ComparisonUnconfirmed);
    }

    let outside = rank(&with_corrected_link, outside_period, 60, &[current]).unwrap();
    assert_eq!(outside[0].priority.required_minutes, Some(20));
    assert_eq!(outside[0].priority.capacity, Capacity::Fits);
    assert_eq!(outside[0].priority.history.previous_effort, None);
    assert_eq!(outside[0].effort_use, EffortUse::EffortUnavailable);

    let reselected = candidate(1, Some(20), 30_000, Some(replacement));
    let result = rank(&changed_proposal, query(), 60, &[reselected]).unwrap();
    assert_effort(&result[0], 95, replacement, &proposals[2]);
    assert_eq!(rank(&original, query(), 60, &[previous]).unwrap(), before);
}

#[test]
fn uses_measured_zero_and_discards_effort_without_the_selected_comparison() {
    let entries = [entry(101, 1, 20_000, Some(0)), entry(102, 1, 20_000, None)];
    let proposals = [proposal(301, 1), proposal(302, 1)];
    let zero_link = link(&entries[0], &proposals[0]);
    let missing_link = link(&entries[1], &proposals[1]);
    let work = SalesWork {
        scope: scope(),
        entries: &entries,
        proposals: &proposals,
        links: &[zero_link, missing_link],
    };
    let measured = candidate(1, Some(15), 10_000, Some(zero_link));
    let mut planned = candidate(2, Some(15), 20_000, Some(missing_link));
    let mut unknown = candidate(3, None, 30_000, None);
    let stale = Some(PreviousEffort {
        effort_record_id: zero_link.order.order_id,
        effort_record_revision: zero_link.order.revision,
        minutes: 0,
    });
    planned.candidate.history.previous_effort = stale;
    unknown.candidate.history.previous_effort = stale;

    let ranked = rank(&work, query(), 0, &[planned, unknown, measured]).unwrap();
    assert_eq!(
        ranked
            .iter()
            .map(|item| {
                (
                    item.priority.action,
                    item.priority.required_minutes,
                    item.priority.capacity,
                )
            })
            .collect::<Vec<_>>(),
        [
            (measured.candidate.action, Some(0), Capacity::Fits),
            (unknown.candidate.action, None, Capacity::TimeUnknown),
            (
                planned.candidate.action,
                Some(15),
                Capacity::OverAvailableTime
            ),
        ]
    );
    assert_effort(&ranked[0], 0, zero_link, &proposals[0]);
    assert_eq!(ranked[1].effort_use, EffortUse::NoComparison);
    assert_eq!(ranked[2].effort_use, EffortUse::EffortUnavailable);
    for result in &ranked[1..] {
        assert_eq!(result.priority.history.previous_effort, None);
        assert_eq!(result.effort_use.source(), None);
    }
}

#[test]
fn rank_keeps_each_effort_decision_when_the_actions_are_equal() {
    let entries = [entry(101, 1, 20_000, Some(0))];
    let proposals = [proposal(301, 1)];
    let selected = link(&entries[0], &proposals[0]);
    let work = SalesWork {
        scope: scope(),
        entries: &entries,
        proposals: &proposals,
        links: &[selected],
    };
    let measured = candidate(1, Some(20), 20_000, Some(selected));
    let unconfirmed = SalesCandidate {
        comparison: Some(Link {
            proposal: ProposalVersion {
                revision: revision(2),
                ..selected.proposal
            },
            ..selected
        }),
        ..measured
    };
    let unspecified = SalesCandidate {
        comparison: None,
        ..measured
    };
    let ranked = rank(&work, query(), 0, &[unconfirmed, measured, unspecified]).unwrap();
    let [measured, unconfirmed, unspecified] = ranked.as_slice() else {
        panic!("順位対象は3件");
    };
    assert_effort(measured, 0, selected, &proposals[0]);
    assert_eq!(measured.priority.action, unconfirmed.priority.action);
    assert_eq!(unconfirmed.priority, unspecified.priority);
    assert_eq!(unconfirmed.effort_use, EffortUse::ComparisonUnconfirmed);
    assert_eq!(unspecified.effort_use, EffortUse::NoComparison);
}

#[test]
fn permission_work_and_purpose_are_checked_before_an_explicit_comparison() {
    let entries = [entry(101, 1, 20_000, Some(60))];
    let proposals = [proposal(301, 1)];
    let valid_link = link(&entries[0], &proposals[0]);
    let work = SalesWork {
        scope: scope(),
        entries: &entries,
        proposals: &proposals,
        links: &[valid_link],
    };
    let allowed = candidate(1, Some(20), 9_000, Some(valid_link));
    let valid_result = rank(&work, query(), 60, &[allowed]).unwrap();
    assert_effort(&valid_result[0], 60, valid_link, &proposals[0]);

    let wrong_link = Link {
        scope: Scope {
            work_id: id(2),
            ..scope()
        },
        ..valid_link
    };
    let wrong_comparison = candidate(2, Some(20), 30_000, Some(wrong_link));
    assert_eq!(
        rank(&work, query(), 60, &[allowed, wrong_comparison]),
        Err(Error::ScopeMismatch)
    );

    let mut revoked = wrong_comparison;
    revoked.candidate.current_grant = None;
    let mut other_work = candidate(3, Some(20), 30_000, Some(wrong_link));
    other_work.candidate.action.scope.work_id = id(2);
    other_work.candidate.current_grant = Some(grant(session(), other_work.candidate.action.scope));
    let mut other_purpose = candidate(4, Some(20), 30_000, Some(wrong_link));
    other_purpose.candidate.action.scope.purpose = Purpose::Acquisition;
    other_purpose.candidate.current_grant =
        Some(grant(session(), other_purpose.candidate.action.scope));
    let mut other_business = candidate(5, Some(20), 30_000, Some(wrong_link));
    other_business.candidate.action.scope.business_id = id(88);
    other_business.candidate.current_grant =
        Some(grant(session(), other_business.candidate.action.scope));

    let foreign_query = Query {
        business_id: id(88),
        ..query()
    };
    assert_eq!(
        rank(
            &work,
            query(),
            60,
            &[allowed, revoked, other_work, other_purpose, other_business]
        )
        .unwrap(),
        valid_result
    );
    assert!(
        rank(&work, foreign_query, 60, &[revoked])
            .unwrap()
            .is_empty()
    );
    assert_eq!(
        rank(&work, foreign_query, 60, &[allowed]),
        Err(Error::ScopeMismatch)
    );
}

#[test]
fn irrelevant_candidates_with_unusable_history_cannot_fail_an_eligible_one() {
    let mut overflow = entry(102, 1, 20_000, Some(u32::MAX));
    overflow
        .work
        .as_mut()
        .unwrap()
        .get_mut(&id(31))
        .unwrap()
        .proposal += 1;
    let entries = [entry(101, 1, 20_000, Some(60)), overflow];
    let proposals = [proposal(301, 1), proposal(302, 1)];
    let links = [
        link(&entries[0], &proposals[0]),
        link(&entries[1], &proposals[1]),
    ];
    let work = SalesWork {
        scope: scope(),
        entries: &entries,
        proposals: &proposals,
        links: &links,
    };
    let ready = candidate(1, Some(20), 9_000, Some(links[0]));
    let overflow = candidate(2, Some(30), 30_000, Some(links[1]));
    assert_eq!(
        rank(&work, query(), 60, &[ready, overflow]),
        Err(Error::Profit(strait_profit::Error::Overflow))
    );

    let mut lost = overflow;
    lost.candidate.history.contact = Contact::Lost;
    let mut waiting = candidate(3, Some(20), 30_000, Some(links[1]));
    waiting.candidate.status = ActionStatus::Waiting(WaitingKind::OnHold);
    let mut completed = candidate(4, None, 30_000, Some(links[1]));
    completed.candidate.status = ActionStatus::Completed;
    let result = rank(&work, query(), 60, &[lost, ready, waiting, completed]).unwrap();
    assert_eq!(result.len(), 1);
    assert_eq!(result[0].priority.action, ready.candidate.action);
    assert_effort(&result[0], 60, links[0], &proposals[0]);
}

#[test]
fn explains_the_selected_criterion_even_when_another_criterion_disagrees() {
    use Criterion::*;
    let work = SalesWork {
        scope: scope(),
        entries: &[],
        proposals: &[],
        links: &[],
    };
    let mut slower = candidate(1, Some(90), 30_000, None);
    slower.candidate.outlook.goal_contribution = Some(2);
    let mut faster = candidate(2, Some(30), 9_000, None);
    faster.candidate.outlook.goal_contribution = Some(2);
    let goal_first_then_time = PriorityOrder::new([
        GoalContribution,
        RequiredTime,
        ExpectedProfit,
        WinLikelihood,
        Continuity,
        Confidence,
    ])
    .unwrap();

    for (order, expected_first, criterion) in [
        (profit_first(), slower, ExpectedProfit),
        (goal_first_then_time, faster, RequiredTime),
    ] {
        let ranked = sales::rank_with_reasons(
            session(),
            &work,
            query(),
            GOAL,
            180,
            order,
            &[slower, faster],
        )
        .unwrap();
        assert_eq!(
            ranked[0].ranked.priority.action,
            expected_first.candidate.action
        );
        assert_eq!(
            ranked[0].reason_vs_next,
            Some(RankReason::Criterion(criterion))
        );
        assert_eq!(ranked[1].reason_vs_next, None);
    }
}

#[test]
fn distinguishes_zero_missing_and_stable_order_among_visible_candidates() {
    let work = SalesWork {
        scope: scope(),
        entries: &[],
        proposals: &[],
        links: &[],
    };
    let zero = candidate(2, Some(30), 0, None);
    let same = candidate(3, Some(30), 0, None);
    let mut unknown = candidate(1, Some(30), 0, None);
    unknown.candidate.outlook.profit_minor = None;
    let mut revoked = candidate(4, Some(30), 1, None);
    revoked.candidate.current_grant = None;

    let ranked = sales::rank_with_reasons(
        session(),
        &work,
        query(),
        GOAL,
        60,
        profit_first(),
        &[unknown, same, revoked, zero],
    )
    .unwrap();
    assert_eq!(
        ranked
            .iter()
            .map(|row| (
                row.ranked.priority.action,
                row.ranked.priority.outlook.profit_minor,
                row.reason_vs_next,
            ))
            .collect::<Vec<_>>(),
        [
            (
                zero.candidate.action,
                Some(0),
                Some(RankReason::StableOrder)
            ),
            (
                same.candidate.action,
                Some(0),
                Some(RankReason::KnownValue(Criterion::ExpectedProfit)),
            ),
            (unknown.candidate.action, None, None),
        ],
    );
    assert!(
        sales::rank_with_reasons(
            session(),
            &work,
            query(),
            GOAL,
            60,
            profit_first(),
            &[revoked],
        )
        .unwrap()
        .is_empty()
    );
}

fn compare_effort<'a>(
    work: &SalesWork<'a>,
    candidates: &[SalesCandidate],
) -> Result<Vec<EffortComparison<'a>>, EffortComparisonError> {
    sales::compare_effort(
        session(),
        work,
        query(),
        GOAL,
        60,
        profit_first(),
        candidates,
    )
}

#[test]
fn compares_plan_and_effort_then_recovers_the_plan_order_after_correction() {
    use Criterion::ExpectedProfit;
    let entries = [
        entry(101, 1, 15_000, Some(90)),
        entry(102, 1, 20_000, Some(35)),
        entry(101, 2, 15_000, Some(20)),
    ];
    let proposals = [proposal(301, 1), proposal(302, 1), proposal(301, 2)];
    let old = link(&entries[0], &proposals[0]);
    let waiting = link(&entries[1], &proposals[1]);
    let corrected = link(&entries[2], &proposals[2]);
    let initial = SalesWork {
        scope: scope(),
        entries: &entries[..2],
        proposals: &proposals,
        links: &[old, waiting],
    };

    let mut reconsider = candidate(1, Some(30), 30_000, Some(old));
    reconsider.candidate.history.declined_decision_id = Some(id(401));
    let other = candidate(2, Some(40), 9_000, None);
    let mut awaiting = candidate(3, Some(35), 99_000, Some(waiting));
    awaiting.candidate.history.contact = Contact::AwaitingReply;
    awaiting.candidate.history.declined_decision_id = Some(id(402));
    let mut lost = candidate(4, Some(5), 1_000_000, None);
    lost.candidate.history.contact = Contact::Lost;
    let mut revoked = candidate(5, Some(1), 1_000_000, None);
    revoked.candidate.current_grant = None;
    let candidates = [awaiting, lost, other, revoked, reconsider];

    let compared = compare_effort(&initial, &candidates).unwrap();
    let [other_row, reconsider_row, awaiting_row] = compared.as_slice() else {
        panic!("順位対象は3件");
    };
    assert_eq!(other_row.planned.priority.action, other.candidate.action);
    assert_eq!(
        (other_row.planned.position, other_row.with_effort.position),
        (2, 1)
    );
    assert_eq!(
        other_row.with_effort.reason_vs_next,
        Some(RankReason::Capacity)
    );
    assert!(!other_row.own_time_changed());
    assert_eq!(other_row.effort_use, EffortUse::NoComparison);

    assert_eq!(
        reconsider_row.with_effort.priority.action,
        reconsider.candidate.action
    );
    assert_eq!(
        (
            reconsider_row.planned.position,
            reconsider_row.with_effort.position
        ),
        (1, 2)
    );
    assert_eq!(
        reconsider_row.planned.reason_vs_next,
        Some(RankReason::Criterion(ExpectedProfit))
    );
    for (standing, minutes, capacity) in [
        (reconsider_row.planned, 30, Capacity::Fits),
        (reconsider_row.with_effort, 90, Capacity::OverAvailableTime),
    ] {
        assert_eq!(standing.priority.required_minutes, Some(minutes));
        assert_eq!(standing.priority.capacity, capacity);
        assert_eq!(
            standing.priority.next_action,
            NextAction::ReassessDeclined {
                decision_id: id(401)
            }
        );
    }
    assert!(reconsider_row.own_time_changed());
    let source = reconsider_row.effort_use.source().unwrap();
    assert_eq!((source.order, source.proposal), (old.order, &proposals[0]));

    assert_eq!(
        awaiting_row.with_effort.priority.action,
        awaiting.candidate.action
    );
    assert_eq!(
        awaiting_row.effort_use.source().unwrap().order,
        waiting.order
    );
    assert!(!awaiting_row.own_time_changed());
    assert_eq!(awaiting_row.planned.priority, {
        let mut expected = awaiting_row.with_effort.priority;
        expected.history.previous_effort = None;
        expected
    });
    assert_eq!(
        awaiting_row.with_effort.priority.capacity,
        Capacity::WaitingForReply
    );
    assert_eq!(
        awaiting_row.with_effort.priority.next_action,
        NextAction::WaitForReply
    );

    let existing = sales::rank_with_reasons(
        session(),
        &initial,
        query(),
        GOAL,
        60,
        profit_first(),
        &candidates,
    )
    .unwrap();
    for (index, (row, original)) in compared.iter().zip(&existing).enumerate() {
        assert_eq!(row.with_effort.position, index + 1);
        assert_eq!(row.with_effort.priority, original.ranked.priority);
        assert_eq!(row.with_effort.reason_vs_next, original.reason_vs_next);
        assert_eq!(row.effort_use, original.ranked.effort_use);
    }

    let latest = SalesWork {
        entries: &entries,
        links: &[old, waiting, corrected],
        ..initial
    };
    let old_selection = compare_effort(&latest, &candidates).unwrap();
    assert_eq!(
        old_selection[0].with_effort.priority.action,
        reconsider.candidate.action
    );
    assert_eq!(
        old_selection[0].with_effort.priority.required_minutes,
        Some(30)
    );
    assert!(!old_selection[0].own_time_changed());
    assert_eq!(
        old_selection[0].effort_use,
        EffortUse::ComparisonUnconfirmed
    );

    reconsider.comparison = Some(corrected);
    let current = compare_effort(&latest, &[awaiting, lost, other, revoked, reconsider]).unwrap();
    assert_eq!(
        current[0].with_effort.priority.action,
        reconsider.candidate.action
    );
    assert_eq!(current[0].with_effort.priority.required_minutes, Some(20));
    assert_eq!(current[0].planned.position, current[0].with_effort.position);
    assert!(current[0].own_time_changed());
    let source = current[0].effort_use.source().unwrap();
    assert_eq!(
        (source.order, source.proposal),
        (corrected.order, &proposals[2])
    );
    assert_eq!(compare_effort(&initial, &candidates).unwrap(), compared);
}

#[test]
fn distinguishes_measured_zero_matching_the_plan_from_missing_effort() {
    let entries = [entry(101, 1, 10_000, Some(0)), entry(102, 1, 20_000, None)];
    let proposals = [proposal(301, 1), proposal(302, 1)];
    let zero = link(&entries[0], &proposals[0]);
    let missing = link(&entries[1], &proposals[1]);
    let work = SalesWork {
        scope: scope(),
        entries: &entries,
        proposals: &proposals,
        links: &[zero, missing],
    };
    let same_time = candidate(1, Some(0), 90_000, Some(zero));
    let no_measurement = candidate(2, Some(0), 20_000, Some(missing));
    let no_plan = candidate(3, None, 30_000, Some(zero));
    let compared = compare_effort(&work, &[same_time, no_measurement, no_plan]).unwrap();
    let [same_time, no_plan, no_measurement] = compared.as_slice() else {
        panic!("順位対象は3件");
    };
    assert_eq!(same_time.effort_use.source().unwrap().order, zero.order);
    assert!(!same_time.own_time_changed());
    assert_eq!(no_measurement.effort_use, EffortUse::EffortUnavailable);
    assert!(!no_measurement.own_time_changed());
    assert_eq!(no_plan.planned.priority.required_minutes, None);
    assert_eq!(no_plan.planned.priority.capacity, Capacity::TimeUnknown);
    assert_eq!(no_plan.with_effort.priority.required_minutes, Some(0));
    assert_eq!(no_plan.with_effort.priority.capacity, Capacity::Fits);
    assert!(no_plan.own_time_changed());
}

#[test]
fn rejects_repeated_action_versions_only_after_current_visibility_and_status_checks() {
    let work = SalesWork {
        scope: scope(),
        entries: &[],
        proposals: &[],
        links: &[],
    };
    let current = candidate(1, Some(20), 9_000, None);
    let mut repeated = current;
    repeated.candidate.action.revision = revision(99);
    assert_eq!(
        compare_effort(&work, &[repeated, current]),
        Err(EffortComparisonError::RepeatedAction)
    );
    assert_eq!(
        compare_effort(&work, &[current, current]),
        Err(EffortComparisonError::RepeatedAction)
    );

    let expected = compare_effort(&work, &[current]).unwrap();
    repeated.candidate.current_grant = None;
    assert_eq!(
        compare_effort(&work, &[repeated, current]).unwrap(),
        expected
    );
    repeated.candidate.current_grant = current.candidate.current_grant;
    repeated.candidate.history.contact = Contact::Lost;
    assert_eq!(
        compare_effort(&work, &[repeated, current]).unwrap(),
        expected
    );
}

fn criteria(now: i64) -> PlanCriteria {
    PlanCriteria {
        query: query(),
        goal: GOAL,
        available_minutes: 60,
        order: profit_first(),
        now,
    }
}

fn current(sales: SalesCandidate) -> CurrentAction<'static> {
    CurrentAction {
        sales,
        waiting: None,
        observations: &[],
        previous: None,
    }
}

fn waiting(mut sales: SalesCandidate, kind: WaitingKind) -> CurrentAction<'static> {
    sales.candidate.status = ActionStatus::Waiting(kind);
    CurrentAction {
        waiting: Some(Wait {
            kind,
            started_revision: sales.candidate.action.revision,
            due_at: Some(100),
            condition: None,
        }),
        ..current(sales)
    }
}

fn empty_work() -> SalesWork<'static> {
    SalesWork {
        scope: scope(),
        entries: &[],
        proposals: &[],
        links: &[],
    }
}

#[test]
fn a_due_proposal_only_enters_the_ranking_after_a_new_ready_revision() {
    let entries = [entry(101, 1, 15_000, Some(90))];
    let proposals = [proposal(301, 2)];
    let links = [link(&entries[0], &proposals[0])];
    let work = SalesWork {
        scope: scope(),
        entries: &entries,
        proposals: &proposals,
        links: &links,
    };
    let mut proposal = candidate(1, Some(30), 30_000, Some(links[0]));
    proposal.candidate.history.declined_decision_id = Some(id(401));
    let other = current(candidate(2, Some(40), 9_000, None));
    let mut hold = waiting(proposal, WaitingKind::OnHold);
    let before = sales::plan(session(), &work, criteria(99), &[hold, other]).unwrap();
    assert!(before.reviews[0].reminder.is_none());
    hold.previous = Some(before.reviews[0].checkpoint);
    let due = sales::plan(session(), &work, criteria(100), &[hold, other]).unwrap();
    assert_eq!(due.ranked.len(), 1);
    assert_eq!(
        due.ranked[0].ranked.priority.action,
        other.sales.candidate.action
    );
    assert_eq!(
        due.effort_comparisons,
        compare_effort(&work, &[other.sales]).unwrap()
    );
    assert_eq!(due.reviews.len(), 2);
    let reminder = due.reviews[0].reminder.as_ref().unwrap();
    assert_eq!(reminder.action, proposal.candidate.action);
    assert_eq!(reminder.due_at, Some(100));
    assert!(due.reviews[1].reminder.is_none());

    let mut ready = current(proposal);
    ready.previous = Some(due.reviews[0].checkpoint);
    let stale = Err(PlanError::Review(ReviewError::StaleOrConflictingAction));
    assert_eq!(
        sales::plan(session(), &work, criteria(101), &[ready]),
        stale
    );
    ready.sales.candidate.action.revision = revision(4);
    let next = sales::plan(session(), &work, criteria(101), &[ready, other]).unwrap();
    assert_eq!(
        next.reviews[0].checkpoint.action,
        ready.sales.candidate.action
    );
    assert_eq!(next.reviews[0].checkpoint.progress, None);
    assert_eq!(next.reviews[0].reminder, None);
    let [first, second] = next.ranked.as_slice() else {
        panic!("順位対象は2件");
    };
    assert_eq!(first.ranked.priority.action, other.sales.candidate.action);
    assert_eq!(first.ranked.effort_use, EffortUse::NoComparison);
    assert_eq!(first.reason_vs_next, Some(RankReason::Capacity));
    assert_eq!(second.ranked.priority.action, ready.sales.candidate.action);
    assert_effort(&second.ranked, 90, links[0], &proposals[0]);
    assert_eq!(
        second.ranked.effort_use.source().unwrap().gross_profit_yen,
        Some(Fraction {
            numerator: 10_000,
            denominator: 1,
        })
    );
    assert_eq!(
        second.ranked.priority.next_action,
        NextAction::ReassessDeclined {
            decision_id: id(401)
        }
    );
    let [check, proposal] = next.effort_comparisons.as_slice() else {
        panic!("比較対象は2件");
    };
    assert_eq!((check.planned.position, check.with_effort.position), (2, 1));
    assert!(!check.own_time_changed());
    assert_eq!(
        (proposal.planned.position, proposal.with_effort.position),
        (1, 2)
    );
    assert_eq!(proposal.planned.priority.capacity, Capacity::Fits);
    assert_eq!(
        proposal.planned.reason_vs_next,
        Some(RankReason::Criterion(Criterion::ExpectedProfit))
    );
    assert_eq!(
        proposal.with_effort.priority.capacity,
        Capacity::OverAvailableTime
    );
    assert!(proposal.own_time_changed());
    for (comparison, row) in next.effort_comparisons.iter().zip(&next.ranked) {
        assert_eq!(comparison.with_effort.priority, row.ranked.priority);
        assert_eq!(comparison.with_effort.reason_vs_next, row.reason_vs_next);
        assert_eq!(comparison.effort_use, row.ranked.effort_use);
    }
    assert_eq!(
        next.effort_comparisons,
        compare_effort(&work, &[ready.sales, other.sales]).unwrap()
    );

    let without_link = SalesWork { links: &[], ..work };
    let resumed = sales::plan(session(), &without_link, criteria(101), &[ready, other]).unwrap();
    assert_eq!(
        resumed.ranked[0].ranked.priority.action,
        ready.sales.candidate.action
    );
    assert_eq!(resumed.ranked[0].ranked.priority.required_minutes, Some(30));
    assert_eq!(
        resumed.ranked[0].ranked.effort_use,
        EffortUse::ComparisonUnconfirmed
    );
    assert_eq!(
        resumed.effort_comparisons[0].effort_use,
        EffortUse::ComparisonUnconfirmed
    );

    hold.previous = Some(next.reviews[0].checkpoint);
    assert_eq!(sales::plan(session(), &work, criteria(102), &[hold]), stale);
}

#[test]
fn lost_sales_can_review_measurements_without_recommending_contact() {
    let work = empty_work();
    let key = |position: u64| ObservationKey {
        position: position.try_into().unwrap(),
        outcome_id: id(position.into()),
        revision: revision(1),
    };
    let changes = [
        Observation {
            key: key(2),
            value: Some(8),
        },
        Observation {
            key: key(4),
            value: Some(7),
        },
    ];
    let mut lost = candidate(1, Some(1), 30_000, None);
    lost.candidate.history.contact = Contact::Lost;
    let mut measurement = CurrentAction {
        observations: &changes,
        ..waiting(lost, WaitingKind::AwaitingMeasurement)
    };
    assert_eq!(
        sales::plan(session(), &work, criteria(100), &[measurement]),
        Err(PlanError::InconsistentWait)
    );
    measurement.waiting.as_mut().unwrap().condition = Some(Condition {
        baseline: Measured {
            key: key(1),
            value: 10,
        },
        worse_when: WorseWhen::Lower,
    });
    let due = sales::plan(session(), &work, criteria(100), &[measurement]).unwrap();
    assert!(due.ranked.is_empty());
    assert!(due.effort_comparisons.is_empty());
    assert_eq!(due.reviews.len(), 1);
    let review = &due.reviews[0];
    let reminder = review.reminder.as_ref().unwrap();
    assert_eq!(reminder.kind, WaitingKind::AwaitingMeasurement);
    assert_eq!(reminder.due_at, Some(100));
    assert_eq!(reminder.worsenings.len(), 1);
    assert_eq!(reminder.worsenings[0].after.key, key(2));
    assert_eq!(review.missing_position, Some(key(3).position));
    measurement.previous = Some(review.checkpoint);
    let replay = sales::plan(session(), &work, criteria(101), &[measurement]).unwrap();
    assert!(replay.ranked.is_empty());
    assert!(replay.effort_comparisons.is_empty());
    assert_eq!(replay.reviews[0].reminder, None);
    assert_eq!(replay.reviews[0].checkpoint, review.checkpoint);
    assert_eq!(replay.reviews[0].missing_position, review.missing_position);

    let mut closed = current(lost);
    closed.previous = Some(review.checkpoint);
    closed.sales.candidate.action.revision = revision(4);
    closed.sales.candidate.status = ActionStatus::Completed;
    let closed_plan = sales::plan(session(), &work, criteria(102), &[closed]).unwrap();
    assert!(closed_plan.ranked.is_empty());
    assert_eq!(closed_plan.reviews[0].checkpoint.progress, None);
    assert_eq!(closed_plan.reviews[0].reminder, None);
    let mut completed = current(candidate(2, Some(10), 99_000, None));
    completed.sales.candidate.status = ActionStatus::Completed;
    let result = sales::plan(session(), &work, criteria(103), &[completed, current(lost)]).unwrap();
    assert!(result.ranked.is_empty());
    assert!(result.effort_comparisons.is_empty());
    assert!(result.reviews.iter().all(|r| r.reminder.is_none()));
}

#[test]
fn visibility_precedes_duplicates_wait_validation_and_checkpoint_checks() {
    let work = empty_work();
    let ready = current(candidate(1, Some(10), 9_000, None));
    let hold = waiting(candidate(2, None, 30_000, None), WaitingKind::Unfinished);
    let visible = sales::plan(session(), &work, criteria(100), &[ready, hold]).unwrap();
    assert_eq!(visible.ranked.len(), 1);
    assert_eq!(visible.reviews.len(), 2);
    assert!(visible.reviews[1].reminder.is_some());
    let mut revoked = hold;
    revoked.sales.candidate.current_grant = None;
    revoked.previous = Some(visible.reviews[0].checkpoint);
    let mut denied = ready;
    denied.sales.candidate.current_grant = None;
    denied.waiting = hold.waiting;
    let mut hidden = vec![denied, revoked];
    let scope = ready.sales.candidate.action.scope;
    let mut business = scope;
    business.business_id = id(88);
    let mut job = scope;
    job.work_id = id(2);
    let mut purpose = scope;
    purpose.purpose = Purpose::Acquisition;
    for outside in [business, job, purpose] {
        for mut other in [ready, hold] {
            other.sales.candidate.action.scope = outside;
            other.sales.candidate.current_grant = Some(grant(session(), outside));
            hidden.push(other);
        }
    }
    let empty = sales::plan(session(), &work, criteria(100), &hidden).unwrap();
    assert!(empty.ranked.is_empty());
    assert!(empty.effort_comparisons.is_empty());
    assert!(empty.reviews.is_empty());
    hidden.extend([ready, hold]);
    assert_eq!(
        sales::plan(session(), &work, criteria(100), &hidden),
        Ok(visible)
    );
}

#[test]
fn inconsistent_batches_never_return_partial_progress() {
    let work = empty_work();
    let ready = current(candidate(1, Some(10), 9_000, None));
    let hold = waiting(candidate(2, None, 30_000, None), WaitingKind::OnHold);
    let attempt = |other| sales::plan(session(), &work, criteria(100), &[hold, other]);
    let successful = attempt(ready).unwrap();
    let mut newer = current(hold.sales);
    newer.sales.candidate.status = ActionStatus::Ready;
    newer.sales.candidate.action.revision = revision(4);
    for duplicate in [hold, newer] {
        assert_eq!(attempt(duplicate), Err(PlanError::RepeatedAction));
    }
    let mut swapped = ready;
    swapped.previous = Some(successful.reviews[0].checkpoint);
    assert_eq!(
        attempt(swapped),
        Err(PlanError::Review(ReviewError::CheckpointTarget))
    );
    let mut wrong_kind = waiting(ready.sales, WaitingKind::Unfinished);
    wrong_kind.waiting = hold.waiting;
    let mut missing = wrong_kind;
    missing.waiting = None;
    let mut extra = ready;
    extra.waiting = hold.waiting;
    for invalid in [wrong_kind, missing, extra] {
        assert_eq!(attempt(invalid), Err(PlanError::InconsistentWait));
    }
    let mut foreign = criteria(100);
    foreign.query.business_id = id(88);
    assert_eq!(
        sales::plan(session(), &work, foreign, &[hold]),
        Err(PlanError::Sales(Error::ScopeMismatch))
    );
    let mut invalid = ready;
    let mut other_work = link(&entry(101, 1, 1, None), &proposal(301, 1));
    other_work.scope.work_id = id(2);
    invalid.sales.comparison = Some(other_work);
    assert_eq!(
        attempt(invalid),
        Err(PlanError::Sales(Error::ScopeMismatch))
    );
    assert_eq!(attempt(ready), Ok(successful));
}
