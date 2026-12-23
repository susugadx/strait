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

impl Priority {
    fn from_candidate(candidate: &Candidate, goal: Goal, available_minutes: u32) -> Option<Self> {
        let history = candidate.history;
        let required_minutes = history
            .previous_effort
            .map(|effort| effort.minutes)
            .or(history.planned_minutes);
        let next_action = match history.contact {
            Contact::Lost => return None,
            Contact::AwaitingReply => NextAction::WaitForReply,
            Contact::NoReply => NextAction::ReviewNoReply,
            Contact::Replied => NextAction::ReviewReply,
            Contact::Unknown => NextAction::CheckContactHistory,
            Contact::NotContacted => match history.declined_decision_id {
                Some(decision_id) => NextAction::ReassessDeclined { decision_id },
                None => NextAction::Start,
            },
        };
        let capacity = match (next_action, required_minutes) {
            (NextAction::WaitForReply, _) => Capacity::WaitingForReply,
            (_, None) => Capacity::TimeUnknown,
            (_, Some(minutes)) if minutes <= available_minutes => Capacity::Fits,
            _ => Capacity::OverAvailableTime,
        };
        let remaining_goal = goal.actual.map(|actual| goal.target.saturating_sub(actual));
        let contribution_to_remaining_goal = match remaining_goal {
            Some(0) => Some(0),
            Some(remaining) => candidate
                .outlook
                .goal_contribution
                .map(|value| value.min(remaining)),
            None => None,
        };
        Some(Self {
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
        })
    }

    fn compare(&self, other: &Self, order: PriorityOrder) -> Ordering {
        let mut result = self.capacity.cmp(&other.capacity);
        for criterion in order.0 {
            result = result.then_with(|| match criterion {
                Criterion::GoalContribution => other
                    .contribution_to_remaining_goal
                    .cmp(&self.contribution_to_remaining_goal),
                Criterion::ExpectedProfit => {
                    other.outlook.profit_minor.cmp(&self.outlook.profit_minor)
                }
                Criterion::WinLikelihood => other
                    .outlook
                    .win_likelihood
                    .cmp(&self.outlook.win_likelihood),
                Criterion::Continuity => other.outlook.continuity.cmp(&self.outlook.continuity),
                Criterion::Confidence => other.outlook.confidence.cmp(&self.outlook.confidence),
                Criterion::RequiredTime => match (self.required_minutes, other.required_minutes) {
                    (Some(left), Some(right)) => left.cmp(&right),
                    _ => other.required_minutes.cmp(&self.required_minutes),
                },
            });
        }
        result
            .then_with(|| self.action.scope.work_id.cmp(&other.action.scope.work_id))
            .then_with(|| self.action.action_id.cmp(&other.action.action_id))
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
    let mut ranked: Vec<_> = candidates
        .iter()
        .filter(|candidate| {
            candidate.status == ActionStatus::Ready
                && can_read(
                    session,
                    purpose,
                    candidate.action.scope,
                    candidate.current_grant,
                )
        })
        .filter_map(|candidate| Priority::from_candidate(candidate, goal, available_minutes))
        .collect();
    ranked.sort_by(|left, right| left.compare(right, order));
    ranked
}
