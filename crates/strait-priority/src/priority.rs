//! 検索の順位と独立に、同じ目的の行動候補を比較する。

use crate::{ActionStatus, ActionVersion, can_read};
use std::{
    cmp::Ordering,
    num::{NonZeroU32, NonZeroU128},
};
use strait_policy::{Grant, Purpose, Session};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Goal {
    pub target: u64,
    pub actual: Option<u64>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Criterion {
    GoalContribution,
    ExpectedProfit,
    WinLikelihood,
    Continuity,
    Confidence,
    RequiredTime,
}

/// 隣り合う候補の順位を決めた、優先順の最初の違い。
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum RankReason {
    Capacity,
    Criterion(Criterion),
    /// この評価軸では入力のある値が不明な値より先になる。
    KnownValue(Criterion),
    /// 業務上の評価が一致した後の仕事ID、行動IDによる順序。
    StableOrder,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct PriorityOrder([Criterion; 6]);

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct RepeatedCriterion;

impl PriorityOrder {
    pub fn new(criteria: [Criterion; 6]) -> Result<Self, RepeatedCriterion> {
        for (index, criterion) in criteria.iter().enumerate() {
            if criteria[..index].contains(criterion) {
                return Err(RepeatedCriterion);
            }
        }
        Ok(Self(criteria))
    }
}

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub enum Assessment {
    Low,
    Medium,
    High,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Outlook {
    /// 同じ期間・単位で比較する目標指標の見込増分。
    pub goal_contribution: Option<u64>,
    /// 同じ通貨・原価の範囲で比較する最小通貨単位の見込利益。
    pub profit_minor: Option<i64>,
    pub win_likelihood: Option<Assessment>,
    pub continuity: Option<Assessment>,
    pub confidence: Option<Assessment>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct PreviousEffort {
    /// 実際にかかった時間を記録した出典の ID と版。受付数や訪問数の観測は含まない。
    pub effort_record_id: NonZeroU128,
    pub effort_record_revision: NonZeroU32,
    pub minutes: u32,
}

impl PreviousEffort {
    /// 呼出側が比較可能と確認した案件版の、全担当者の提案工数。制作などは足さない。
    pub fn proposal(
        session: Session,
        detail: &strait_profit::Detail<'_>,
    ) -> Result<Option<Self>, strait_profit::Error> {
        let entry = detail.source;
        if entry.business_id != session.selected_business_id {
            return Err(strait_profit::Error::BusinessMismatch);
        }
        let (Some(_), Some(work)) = (&detail.metrics, &entry.work) else {
            return Ok(None);
        };
        let minutes = work.values().try_fold(0_u32, |sum, person| {
            sum.checked_add(person.proposal)
                .ok_or(strait_profit::Error::Overflow)
        })?;
        Ok(Some(Self {
            effort_record_id: entry.order_id,
            effort_record_revision: entry.revision,
            minutes,
        }))
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Contact {
    NotContacted,
    AwaitingReply,
    NoReply,
    Replied,
    Lost,
    Unknown,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct History {
    pub planned_minutes: Option<u32>,
    /// 次の行動と比較できる実績だけを渡す。
    pub previous_effort: Option<PreviousEffort>,
    pub declined_decision_id: Option<NonZeroU128>,
    pub contact: Contact,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Candidate {
    pub action: ActionVersion,
    pub status: ActionStatus,
    pub outlook: Outlook,
    pub history: History,
    pub current_grant: Option<Grant>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum NextAction {
    Start,
    CheckContactHistory,
    WaitForReply,
    ReviewNoReply,
    ReviewReply,
    ReassessDeclined { decision_id: NonZeroU128 },
}

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub enum Capacity {
    Fits,
    TimeUnknown,
    OverAvailableTime,
    WaitingForReply,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Priority {
    pub action: ActionVersion,
    pub next_action: NextAction,
    pub capacity: Capacity,
    pub required_minutes: Option<u32>,
    pub available_minutes: u32,
    pub goal: Goal,
    pub remaining_goal: Option<u64>,
    pub contribution_to_remaining_goal: Option<u64>,
    pub outlook: Outlook,
    pub history: History,
}

impl Candidate {
    pub(crate) fn next_action(&self, session: Session, purpose: Purpose) -> Option<NextAction> {
        if self.status != ActionStatus::Ready
            || !can_read(session, purpose, self.action.scope, self.current_grant)
        {
            return None;
        }
        let action = match self.history.contact {
            Contact::Lost => return None,
            Contact::AwaitingReply => NextAction::WaitForReply,
            Contact::NoReply => NextAction::ReviewNoReply,
            Contact::Replied => NextAction::ReviewReply,
            Contact::Unknown => NextAction::CheckContactHistory,
            Contact::NotContacted => match self.history.declined_decision_id {
                Some(decision_id) => NextAction::ReassessDeclined { decision_id },
                None => NextAction::Start,
            },
        };
        Some(action)
    }
}

impl Priority {
    fn from_candidate(
        candidate: &Candidate,
        next_action: NextAction,
        goal: Goal,
        available_minutes: u32,
    ) -> Self {
        let history = candidate.history;
        let (required_minutes, capacity) =
            effort_and_capacity(history, next_action, available_minutes);
        let remaining_goal = goal.actual.map(|actual| goal.target.saturating_sub(actual));
        let contribution_to_remaining_goal = match remaining_goal {
            Some(0) => Some(0),
            Some(remaining) => candidate
                .outlook
                .goal_contribution
                .map(|value| value.min(remaining)),
            None => None,
        };
        Self {
            action: candidate.action,
            next_action,
            capacity,
            required_minutes,
            available_minutes,
            goal,
            remaining_goal,
            contribution_to_remaining_goal,
            outlook: candidate.outlook,
            history,
        }
    }

    pub(crate) fn planned_only(mut self) -> Self {
        self.history.previous_effort = None;
        (self.required_minutes, self.capacity) =
            effort_and_capacity(self.history, self.next_action, self.available_minutes);
        self
    }

    pub(crate) fn compare(
        &self,
        other: &Self,
        order: PriorityOrder,
    ) -> (Ordering, Option<RankReason>) {
        let capacity = self.capacity.cmp(&other.capacity);
        if capacity != Ordering::Equal {
            return (capacity, Some(RankReason::Capacity));
        }

        for criterion in order.0 {
            let (ordering, reason) = match criterion {
                Criterion::GoalContribution => compare_values(
                    criterion,
                    self.contribution_to_remaining_goal,
                    other.contribution_to_remaining_goal,
                ),
                Criterion::ExpectedProfit => compare_values(
                    criterion,
                    self.outlook.profit_minor,
                    other.outlook.profit_minor,
                ),
                Criterion::WinLikelihood => compare_values(
                    criterion,
                    self.outlook.win_likelihood,
                    other.outlook.win_likelihood,
                ),
                Criterion::Continuity => {
                    compare_values(criterion, self.outlook.continuity, other.outlook.continuity)
                }
                Criterion::Confidence => {
                    compare_values(criterion, self.outlook.confidence, other.outlook.confidence)
                }
                Criterion::RequiredTime => {
                    compare_values(criterion, self.required_minutes, other.required_minutes)
                }
            };
            if ordering != Ordering::Equal {
                return (ordering, Some(reason));
            }
        }

        let stable = self
            .action
            .scope
            .work_id
            .cmp(&other.action.scope.work_id)
            .then_with(|| self.action.action_id.cmp(&other.action.action_id));
        (
            stable,
            (stable != Ordering::Equal).then_some(RankReason::StableOrder),
        )
    }
}

fn effort_and_capacity(
    history: History,
    next_action: NextAction,
    available_minutes: u32,
) -> (Option<u32>, Capacity) {
    let required_minutes = history
        .previous_effort
        .map(|effort| effort.minutes)
        .or(history.planned_minutes);
    let capacity = match (next_action, required_minutes) {
        (NextAction::WaitForReply, _) => Capacity::WaitingForReply,
        (_, None) => Capacity::TimeUnknown,
        (_, Some(minutes)) if minutes <= available_minutes => Capacity::Fits,
        _ => Capacity::OverAvailableTime,
    };
    (required_minutes, capacity)
}

fn compare_values<T: Ord>(
    criterion: Criterion,
    left: Option<T>,
    right: Option<T>,
) -> (Ordering, RankReason) {
    match (left, right) {
        (Some(left), Some(right)) => {
            let ordering = if criterion == Criterion::RequiredTime {
                left.cmp(&right)
            } else {
                right.cmp(&left)
            };
            (ordering, RankReason::Criterion(criterion))
        }
        (left, right) => (right.cmp(&left), RankReason::KnownValue(criterion)),
    }
}

/// 呼出側が選択目的内の許可された資料・工数を対応付け、各行動の現行版を一つずつ渡す。
/// 各候補は別々に使える時間と照合する。複数候補をまとめた実行枠は割り当てない。
pub fn rank(
    session: Session,
    purpose: Purpose,
    goal: Goal,
    available_minutes: u32,
    order: PriorityOrder,
    candidates: &[Candidate],
) -> Vec<Priority> {
    let eligible = candidates.iter().filter_map(|candidate| {
        candidate
            .next_action(session, purpose)
            .map(|next_action| (*candidate, next_action, ()))
    });
    rank_eligible(goal, available_minutes, order, eligible)
        .into_iter()
        .map(|(priority, ())| priority)
        .collect()
}

pub(crate) fn rank_eligible<T>(
    goal: Goal,
    available_minutes: u32,
    order: PriorityOrder,
    candidates: impl IntoIterator<Item = (Candidate, NextAction, T)>,
) -> Vec<(Priority, T)> {
    let mut ranked: Vec<_> = candidates
        .into_iter()
        .map(|(candidate, next_action, evidence)| {
            (
                Priority::from_candidate(&candidate, next_action, goal, available_minutes),
                evidence,
            )
        })
        .collect();
    ranked.sort_by(|(left, _), (right, _)| left.compare(right, order).0);
    ranked
}
