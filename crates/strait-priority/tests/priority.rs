mod fixtures;

use fixtures::{action, grant, id, revision, session};
use strait_policy::{Entry, Operation, Purpose};
use strait_priority::{ActionStatus, WaitingKind, priority::*};

const GOAL: Goal = Goal {
    target: 10,
    actual: Some(2),
};

fn order(first: Criterion) -> PriorityOrder {
    use Criterion::*;
    let mut criteria = [
        GoalContribution,
        ExpectedProfit,
        WinLikelihood,
        Continuity,
        Confidence,
        RequiredTime,
    ];
    let index = criteria.iter().position(|&item| item == first).unwrap();
    criteria[..=index].rotate_right(1);
    PriorityOrder::new(criteria).unwrap()
}

fn candidate(work_id: u128, action_id: u128, planned_minutes: u32, profit_minor: i64) -> Candidate {
    let action = action(work_id, action_id, 7);
    Candidate {
        action,
        status: ActionStatus::Ready,
        current_grant: Some(grant(session(), action.scope)),
        outlook: Outlook {
            goal_contribution: Some(4),
            profit_minor: Some(profit_minor),
            win_likelihood: Some(Assessment::Medium),
            continuity: Some(Assessment::Medium),
            confidence: Some(Assessment::Medium),
        },
        history: History {
            planned_minutes: Some(planned_minutes),
            previous_effort: None,
            declined_decision_id: None,
            contact: Contact::NotContacted,
        },
    }
}

fn sorted(
    goal: Goal,
    available: u32,
    criterion: Criterion,
    candidates: &[Candidate],
) -> Vec<Priority> {
    rank(
        session(),
        Purpose::Sales,
        goal,
        available,
        order(criterion),
        candidates,
    )
}

#[test]
fn hour_and_three_hours_change_first_action_and_explanation() {
    let short = candidate(1, 1, 60, 9_000);
    let long = candidate(1, 2, 160, 30_000);
    let inputs = [long, short];

    let one_hour = sorted(GOAL, 60, Criterion::ExpectedProfit, &inputs);
    assert_eq!(
        one_hour.iter().map(|item| item.action).collect::<Vec<_>>(),
        [short.action, long.action]
    );
    assert_eq!(one_hour[0].capacity, Capacity::Fits);
    assert_eq!(one_hour[1].capacity, Capacity::OverAvailableTime);
    assert_eq!(
        (one_hour[1].required_minutes, one_hour[1].available_minutes),
        (Some(160), 60)
    );

    let three_hours = sorted(GOAL, 180, Criterion::ExpectedProfit, &inputs);
    assert_eq!(
        three_hours
            .iter()
            .map(|item| item.action)
            .collect::<Vec<_>>(),
        [long.action, short.action]
    );
    assert_eq!(three_hours[0].capacity, Capacity::Fits);
    assert_eq!(three_hours[0].outlook.profit_minor, Some(30_000));
    assert_eq!(three_hours[1].outlook.profit_minor, Some(9_000));
}

#[test]
fn target_actual_and_missing_change_how_goal_contribution_is_compared() {
    let mut more_profit = candidate(1, 1, 60, 25_000);
    more_profit.outlook.goal_contribution = None;
    let mut more_contribution = candidate(2, 1, 60, 10_000);
    more_contribution.outlook.goal_contribution = Some(12);
    let inputs = [more_profit, more_contribution];

    let unmet = sorted(GOAL, 60, Criterion::GoalContribution, &inputs);
    assert_eq!(unmet[0].action, more_contribution.action);
    assert_eq!(
        (
            unmet[0].remaining_goal,
            unmet[0].contribution_to_remaining_goal
        ),
        (Some(8), Some(8))
    );
    assert_eq!(unmet[1].contribution_to_remaining_goal, None);

    let achieved = sorted(
        Goal {
            actual: Some(11),
            ..GOAL
        },
        60,
        Criterion::GoalContribution,
        &inputs,
    );
    assert_eq!(achieved[0].action, more_profit.action);
    assert_eq!(achieved[0].remaining_goal, Some(0));
    assert_eq!(achieved[0].contribution_to_remaining_goal, Some(0));
    assert_eq!(achieved[0].outlook.goal_contribution, None);

    let unknown = sorted(
        Goal {
            actual: None,
            ..GOAL
        },
        60,
        Criterion::GoalContribution,
        &inputs,
    );
    assert_eq!(unknown[0].remaining_goal, None);
    assert_eq!(unknown[1].contribution_to_remaining_goal, None);
    let actual_zero = sorted(
        Goal {
            actual: Some(0),
            ..GOAL
        },
        60,
        Criterion::GoalContribution,
        &inputs,
    );
    assert_eq!(actual_zero[0].remaining_goal, Some(10));
}

#[test]
fn known_zero_is_not_missing_for_profit_or_required_minutes() {
    let zero = candidate(2, 1, 0, 0);
    let mut unknown_profit = candidate(1, 1, 0, 0);
    unknown_profit.outlook.profit_minor = None;
    let mut unknown_time = candidate(3, 1, 0, 500);
    unknown_time.history.planned_minutes = None;
    let mut previous_zero = candidate(4, 1, 90, 10);
    previous_zero.history.previous_effort = Some(PreviousEffort {
        effort_record_id: id(30),
        effort_record_revision: revision(4),
        minutes: 0,
    });
    let result = sorted(
        GOAL,
        0,
        Criterion::ExpectedProfit,
        &[unknown_time, unknown_profit, zero, previous_zero],
    );
    assert_eq!(
        result.iter().map(|item| item.action).collect::<Vec<_>>(),
        [
            previous_zero.action,
            zero.action,
            unknown_profit.action,
            unknown_time.action
        ]
    );
    assert_eq!(result[0].required_minutes, Some(0));
    assert_eq!(result[1].outlook.profit_minor, Some(0));
    assert_eq!(result[2].outlook.profit_minor, None);
    assert_eq!(result[3].capacity, Capacity::TimeUnknown);
}

#[test]
fn relevant_history_changes_effort_and_proposes_follow_up_instead_of_initial_contact() {
    let short = candidate(1, 1, 30, 1_000);
    let mut previous = candidate(2, 1, 30, 10_000);
    assert_eq!(
        sorted(GOAL, 60, Criterion::ExpectedProfit, &[short, previous])[0].action,
        previous.action
    );

    previous.history.previous_effort = Some(PreviousEffort {
        effort_record_id: id(31),
        effort_record_revision: revision(5),
        minutes: 65,
    });
    previous.history.declined_decision_id = Some(id(32));
    let revised = sorted(GOAL, 60, Criterion::ExpectedProfit, &[short, previous]);
    assert_eq!(revised[0].action, short.action);
    assert_eq!(revised[1].required_minutes, Some(65));
    assert_eq!(revised[1].capacity, Capacity::OverAvailableTime);
    assert_eq!(revised[1].history.planned_minutes, Some(30));
    assert_eq!(
        revised[1].history.previous_effort,
        Some(PreviousEffort {
            effort_record_id: id(31),
            effort_record_revision: revision(5),
            minutes: 65,
        })
    );
    assert_eq!(
        revised[1].next_action,
        NextAction::ReassessDeclined {
            decision_id: id(32)
        }
    );

    let mut awaiting = candidate(3, 1, 30, 99_000);
    awaiting.history.contact = Contact::AwaitingReply;
    let mut replied = candidate(4, 1, 30, 3_000);
    replied.history.contact = Contact::Replied;
    let mut missing = candidate(5, 1, 30, 2_000);
    missing.history.contact = Contact::Unknown;
    let contacted = sorted(
        GOAL,
        60,
        Criterion::ExpectedProfit,
        &[short, awaiting, replied, missing],
    );
    assert_eq!(
        contacted
            .iter()
            .map(|item| item.next_action)
            .collect::<Vec<_>>(),
        [
            NextAction::ReviewReply,
            NextAction::CheckContactHistory,
            NextAction::Start,
            NextAction::WaitForReply,
        ]
    );
    assert_eq!(contacted[3].capacity, Capacity::WaitingForReply);
}

#[test]
fn contact_result_overrides_an_earlier_decision_without_forgetting_it() {
    let mut item = candidate(1, 1, 5, 99_000);
    item.history.declined_decision_id = Some(id(32));
    let other = candidate(1, 2, 60, 3_000);
    for (contact, next_action) in [
        (Contact::NoReply, NextAction::ReviewNoReply),
        (Contact::Replied, NextAction::ReviewReply),
        (Contact::Unknown, NextAction::CheckContactHistory),
    ] {
        item.history.contact = contact;
        let ranked = sorted(GOAL, 60, Criterion::ExpectedProfit, &[item, other]);
        assert_eq!(ranked[0].next_action, next_action);
        assert_eq!(ranked[0].history.declined_decision_id, Some(id(32)));
    }
    item.history.contact = Contact::AwaitingReply;
    let waiting = sorted(GOAL, 60, Criterion::ExpectedProfit, &[item, other]);
    assert_eq!(waiting[0].action, other.action);
    assert_eq!(waiting[1].capacity, Capacity::WaitingForReply);
    item.history.contact = Contact::Lost;
    let remaining = sorted(GOAL, 60, Criterion::ExpectedProfit, &[item, other]);
    assert_eq!(remaining, waiting[..1]);
}

#[test]
fn each_criterion_can_decide_and_input_order_never_breaks_ties() {
    let baseline = candidate(1, 1, 50, 2_000);
    for criterion in [
        Criterion::WinLikelihood,
        Criterion::Continuity,
        Criterion::Confidence,
        Criterion::RequiredTime,
    ] {
        let mut better = candidate(2, 1, 50, 2_000);
        match criterion {
            Criterion::WinLikelihood => better.outlook.win_likelihood = Some(Assessment::High),
            Criterion::Continuity => better.outlook.continuity = Some(Assessment::High),
            Criterion::Confidence => better.outlook.confidence = Some(Assessment::High),
            Criterion::RequiredTime => better.history.planned_minutes = Some(35),
            _ => unreachable!(),
        }
        let result = sorted(GOAL, 60, criterion, &[baseline, better]);
        assert_eq!(result[0].action, better.action, "{criterion:?}");
    }
    let same_work = candidate(1, 2, 50, 2_000);
    let other_work = candidate(2, 1, 50, 2_000);
    let ordered = sorted(
        GOAL,
        60,
        Criterion::ExpectedProfit,
        &[baseline, same_work, other_work],
    );
    assert_eq!(
        ordered.iter().map(|item| item.action).collect::<Vec<_>>(),
        [baseline.action, same_work.action, other_work.action]
    );
    assert_eq!(
        ordered,
        sorted(
            GOAL,
            60,
            Criterion::ExpectedProfit,
            &[other_work, same_work, baseline],
        )
    );
    assert_eq!(
        PriorityOrder::new([Criterion::Continuity; 6]),
        Err(RepeatedCriterion)
    );
}

#[test]
fn priorities_only_return_ready_actions_with_matching_current_work_permission() {
    let allowed = candidate(1, 1, 35, 1_000);
    let mut revoked = candidate(2, 1, 5, 99_000);
    revoked.current_grant = None;
    let mut other_purpose = candidate(3, 1, 5, 99_000);
    other_purpose.action.scope.purpose = Purpose::Exploration;
    other_purpose.current_grant = Some(grant(session(), other_purpose.action.scope));
    let mut other_business = candidate(1, 1, 5, 99_000);
    other_business.action.scope.business_id = id(21);
    other_business.current_grant = Some(grant(session(), other_business.action.scope));
    let mut other_work = candidate(4, 1, 5, 99_000);
    other_work.current_grant = allowed.current_grant;
    let mut wrong_entry = candidate(5, 1, 5, 99_000);
    wrong_entry.current_grant.as_mut().unwrap().entry = Entry::Mcp;
    let mut write_only = candidate(6, 1, 5, 99_000);
    write_only.current_grant.as_mut().unwrap().operation = Operation::SaveDraft;
    let mut waiting = candidate(7, 1, 5, 99_000);
    waiting.status = ActionStatus::Waiting(WaitingKind::Unfinished);
    let mut completed = candidate(8, 1, 5, 99_000);
    completed.status = ActionStatus::Completed;

    let result = sorted(
        GOAL,
        60,
        Criterion::ExpectedProfit,
        &[
            allowed,
            revoked,
            other_purpose,
            other_business,
            other_work,
            wrong_entry,
            write_only,
            waiting,
            completed,
        ],
    );
    assert_eq!(result.len(), 1);
    assert_eq!(result[0].action, allowed.action);
}
