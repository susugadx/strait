mod fixtures;

use fixtures::{action, grant, id, revision, session};
use strait_policy::Purpose;
use strait_priority::{ActionStatus, ActionVersion, priority::*};
use strait_profit::{Attribution, Basis, Detail, DirectCost, Entry, Event, Fraction, Query, Work};

fn revenue_query() -> Query {
    Query {
        business_id: session().selected_business_id,
        basis: Basis::Revenue,
        attribution: Attribution::First,
        start_day: 0,
        end_day: 1,
        utc_offset_minutes: 0,
        minutes_per_day: None,
    }
}

fn ledger_entry(order_id: u128, version: u32, revenue_yen: u64, minutes: Option<u32>) -> Entry {
    Entry {
        business_id: revenue_query().business_id,
        order_id: id(order_id),
        revision: revision(version),
        prospect: Event::NotApplicable,
        order: Event::NotApplicable,
        revenue: Event::Recorded {
            at_us: 0,
            yen: revenue_yen,
        },
        payment: Event::NotApplicable,
        touches: Vec::new(),
        direct: Some(DirectCost {
            materials: 5_000,
            purchases: 0,
            subcontracting: 0,
            expenses: 0,
        }),
        work: minutes.map(|proposal| {
            [(
                id(10),
                Work {
                    sales: 0,
                    estimate: 0,
                    proposal,
                    production: 0,
                    revision: 0,
                    maintenance: 0,
                    hourly_yen: None,
                },
            )]
            .into()
        }),
    }
}

fn recorded_effort(detail: &Detail<'_>) -> Option<PreviousEffort> {
    PreviousEffort::proposal(session(), detail).unwrap()
}

fn candidate(
    action: ActionVersion,
    planned_minutes: Option<u32>,
    expected_profit: i64,
) -> Candidate {
    Candidate {
        action,
        status: ActionStatus::Ready,
        current_grant: Some(grant(session(), action.scope)),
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
    }
}

fn priorities(available_minutes: u32, candidates: &[Candidate]) -> Vec<Priority> {
    use Criterion::*;
    rank(
        session(),
        Purpose::Sales,
        Goal {
            target: 10,
            actual: Some(2),
        },
        available_minutes,
        PriorityOrder::new([
            ExpectedProfit,
            GoalContribution,
            WinLikelihood,
            Continuity,
            Confidence,
            RequiredTime,
        ])
        .unwrap(),
        candidates,
    )
}

#[test]
fn proposal_effort_excludes_production_and_keeps_the_selected_order_version() {
    let mut entry = ledger_entry(101, 2, 15_000, Some(15));
    let work = entry.work.as_mut().unwrap();
    work.get_mut(&id(10)).unwrap().production = 70;
    work.insert(
        id(11),
        Work {
            proposal: 5,
            production: 0,
            ..work[&id(10)]
        },
    );
    let entries = [entry];
    let report = strait_profit::calculate(revenue_query(), &entries).unwrap();
    let detail = &report.details[0];
    assert_eq!(
        detail
            .metrics
            .as_ref()
            .unwrap()
            .minutes
            .value()
            .unwrap()
            .numerator,
        90
    );
    let mut proposal = candidate(action(1, 1, 7), Some(120), 30_000);
    proposal.history.previous_effort = recorded_effort(detail);
    let ranked = priorities(60, &[proposal]);
    assert_eq!(ranked[0].required_minutes, Some(20));
    assert_eq!(ranked[0].capacity, Capacity::Fits);
    let mut switched = session();
    switched.selected_business_id = id(21);
    assert_eq!(
        PreviousEffort::proposal(switched, detail),
        Err(strait_profit::Error::BusinessMismatch)
    );

    let mut overflow = entries;
    overflow[0]
        .work
        .as_mut()
        .unwrap()
        .get_mut(&id(11))
        .unwrap()
        .proposal = u32::MAX;
    let report = strait_profit::calculate(revenue_query(), &overflow).unwrap();
    assert_eq!(
        PreviousEffort::proposal(session(), &report.details[0]),
        Err(strait_profit::Error::Overflow)
    );
}

#[test]
fn correcting_recorded_effort_changes_priority_and_the_old_source_replays_it() {
    let mut proposal = candidate(action(1, 1, 7), Some(20), 30_000);
    let review = candidate(action(1, 2, 7), Some(35), 20_000);

    // この仕事で提案と比較できる許可済みの案件は、試験データで先に選んでいる。
    let old = [ledger_entry(101, 1, 15_000, Some(60))];
    let current = [ledger_entry(101, 2, 15_000, Some(90)), old[0].clone()];
    let at_decision = strait_profit::calculate(revenue_query(), &old).unwrap();
    let corrected = strait_profit::calculate(revenue_query(), &current).unwrap();
    let old_effort = recorded_effort(&at_decision.details[0]);
    let corrected_effort = recorded_effort(&corrected.details[0]);

    let metrics = corrected.details[0].metrics.as_ref().unwrap();
    assert_eq!(
        metrics.gross_profit.value(),
        Some(Fraction {
            numerator: 10_000,
            denominator: 1,
        })
    );
    proposal.history.previous_effort = old_effort;
    let initial = priorities(60, &[review, proposal]);
    assert_eq!(
        [initial[0].action, initial[1].action],
        [proposal.action, review.action]
    );
    assert_eq!(
        (initial[0].required_minutes, initial[0].capacity),
        (Some(60), Capacity::Fits)
    );
    assert_eq!(
        initial[0].history.previous_effort,
        Some(PreviousEffort {
            effort_record_id: id(101),
            effort_record_revision: revision(1),
            minutes: 60,
        })
    );
    assert_eq!(initial[0].outlook.profit_minor, Some(30_000));

    proposal.history.previous_effort = corrected_effort;
    let latest = priorities(60, &[review, proposal]);
    assert_eq!(
        [latest[0].action, latest[1].action],
        [review.action, proposal.action]
    );
    assert_eq!(
        (latest[0].required_minutes, latest[0].capacity),
        (Some(35), Capacity::Fits)
    );
    let over_budget = &latest[1];
    assert_eq!(over_budget.available_minutes, 60);
    assert_eq!(over_budget.required_minutes, Some(90));
    assert_eq!(over_budget.capacity, Capacity::OverAvailableTime);
    assert_eq!(over_budget.history.planned_minutes, Some(20));
    assert_eq!(over_budget.outlook.profit_minor, Some(30_000));
    assert_eq!(
        over_budget.history.previous_effort,
        Some(PreviousEffort {
            effort_record_id: id(101),
            effort_record_revision: revision(2),
            minutes: 90,
        })
    );

    let replay = strait_profit::calculate(revenue_query(), &old).unwrap();
    proposal.history.previous_effort = recorded_effort(&replay.details[0]);
    assert_eq!(priorities(60, &[proposal, review]), initial);
}

#[test]
fn measured_zero_reaches_rank_while_unknown_effort_keeps_the_plan_or_stays_unknown() {
    let entries = [
        ledger_entry(101, 1, 15_000, Some(0)),
        ledger_entry(102, 1, 15_000, None),
    ];
    let report = strait_profit::calculate(revenue_query(), &entries).unwrap();
    let [zero, missing] = report.details.as_slice() else {
        panic!("選択済み案件は2件");
    };

    let mut measured = candidate(action(1, 1, 7), Some(15), 1_000);
    measured.history.previous_effort = recorded_effort(zero);
    let mut planned = candidate(action(1, 2, 7), Some(15), 30_000);
    planned.history.previous_effort = recorded_effort(missing);
    let mut unknown = candidate(action(1, 3, 7), None, 30_000);
    unknown.history.previous_effort = recorded_effort(missing);

    let ranked = priorities(0, &[planned, unknown, measured]);
    assert_eq!(
        ranked
            .iter()
            .map(|item| (item.action, item.required_minutes, item.capacity))
            .collect::<Vec<_>>(),
        [
            (measured.action, Some(0), Capacity::Fits),
            (unknown.action, None, Capacity::TimeUnknown),
            (planned.action, Some(15), Capacity::OverAvailableTime),
        ]
    );
    assert_eq!(
        ranked[0].history.previous_effort,
        Some(PreviousEffort {
            effort_record_id: id(101),
            effort_record_revision: revision(1),
            minutes: 0,
        })
    );
    assert_eq!(ranked[1].history.previous_effort, None);
    assert_eq!(ranked[2].history.previous_effort, None);
}

#[test]
fn mixed_business_is_rejected_and_ranking_drops_candidates_without_current_work_permission() {
    let mut proposal = candidate(action(1, 1, 7), Some(50), 30_000);
    let review = candidate(action(1, 2, 7), Some(40), 10_000);
    let allowed_entries = [ledger_entry(101, 1, 15_000, Some(30))];
    let allowed_report = strait_profit::calculate(revenue_query(), &allowed_entries).unwrap();
    proposal.history.previous_effort = recorded_effort(&allowed_report.details[0]);
    let initial = priorities(60, &[review, proposal]);
    assert_eq!(initial.len(), 2);
    assert_eq!(
        (initial[0].action, initial[0].required_minutes),
        (proposal.action, Some(30))
    );

    let foreign_entry = Entry {
        business_id: id(21),
        ..allowed_entries[0].clone()
    };
    assert_eq!(
        strait_profit::calculate(
            revenue_query(),
            &[allowed_entries[0].clone(), foreign_entry]
        ),
        Err(strait_profit::Error::BusinessMismatch)
    );

    let mut other_work = candidate(action(2, 3, 7), Some(5), 99_000);
    other_work.current_grant = proposal.current_grant;
    let mut foreign_action = action(1, 4, 7);
    foreign_action.scope.business_id = id(21);
    let foreign = candidate(foreign_action, Some(5), 99_000);
    assert_eq!(
        priorities(60, &[proposal, other_work, review, foreign]),
        initial
    );

    proposal.current_grant = None;
    assert_eq!(
        priorities(60, &[proposal, other_work, review, foreign]),
        initial[1..]
    );
}
