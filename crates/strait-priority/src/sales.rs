//! 同じ営業の仕事で、実工数を反映した行動順位と待ちの再提示を確認する。

use std::collections::{BTreeMap, BTreeSet};

use strait_policy::{Purpose, Session, WorkScope};
use strait_profit::proposal::{Error, Link, OrderVersion, SalesWork, SavedProposal, WithProposals};
use strait_profit::{Basis, Fraction, Query, Report};

use crate::priority::{self, Candidate, Goal, PreviousEffort, Priority, PriorityOrder, RankReason};
use crate::revisit::{self, Checkpoint, CurrentReview, Observation, Review, ReviewError, Wait};
use crate::{ActionStatus, can_read};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct SalesCandidate {
    pub candidate: Candidate,
    /// この行動と比較すると利用者が選んだ注文版と保存提案版。
    pub comparison: Option<Link>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct EffortSource<'a> {
    pub order: OrderVersion,
    pub proposal: &'a SavedProposal,
    pub basis: Basis,
    /// 選択基準の金額から得た過去の粗利。順位に使う見込利益とは別の値。
    pub gross_profit_yen: Option<Fraction>,
}

/// 営業の順位で実工数を使ったか、計画時間に戻った理由は何かを示す。
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum EffortUse<'a> {
    Measured(EffortSource<'a>),
    /// 利用者が比較する版を指定していない。
    NoComparison,
    /// 指定した注文版と保存提案版の対応を現在の採算から確認できない。
    ComparisonUnconfirmed,
    /// 指定した版の対応は確認したが、採算から提案工数を得られない。
    EffortUnavailable,
}

impl<'a> EffortUse<'a> {
    pub fn source(self) -> Option<EffortSource<'a>> {
        match self {
            Self::Measured(source) => Some(source),
            _ => None,
        }
    }
}

#[derive(Debug, Eq, PartialEq)]
pub struct Ranked<'a> {
    pub priority: Priority,
    pub effort_use: EffortUse<'a>,
}

fn sales_scope(work: &SalesWork<'_>) -> WorkScope {
    WorkScope {
        business_id: work.scope.business_id,
        purpose: Purpose::Sales,
        work_id: work.scope.work_id,
    }
}

/// 現在の許諾がある営業の仕事で、選択した注文・提案の対応を確認して順位を返す。
/// 呼出側は同一版の不変性、入力の帰属、訂正を含む必要な版の網羅、
/// および出典の現在の閲覧許可を確認し、各行動の現行版を一つずつ渡す。
/// 工数はここで対応を照合したものを使う。照合できなければ計画値に基づく。
pub fn rank<'a>(
    session: Session,
    work: &SalesWork<'a>,
    query: Query,
    goal: Goal,
    available_minutes: u32,
    order: PriorityOrder,
    candidates: &[SalesCandidate],
) -> Result<Vec<Ranked<'a>>, Error> {
    let scope = sales_scope(work);
    let candidates: Vec<_> = candidates
        .iter()
        .filter(|input| input.candidate.action.scope == scope)
        .filter_map(|input| {
            input
                .candidate
                .next_action(session, Purpose::Sales)
                .map(|next_action| (input, next_action))
        })
        .collect();
    if candidates.is_empty() {
        return Ok(Vec::new());
    }
    if query.business_id != scope.business_id {
        return Err(Error::ScopeMismatch);
    }

    let report = work.calculate(query)?;
    let mut prepared = Vec::with_capacity(candidates.len());
    for (input, next_action) in candidates {
        let mut candidate = input.candidate;
        let (effort, effort_use) = resolve_effort(session, work, &report, input.comparison)?;
        candidate.history.previous_effort = effort;
        prepared.push((candidate, next_action, effort_use));
    }

    Ok(
        priority::rank_eligible(goal, available_minutes, order, prepared)
            .into_iter()
            .map(|(priority, effort_use)| Ranked {
                priority,
                effort_use,
            })
            .collect(),
    )
}

fn resolve_effort<'a>(
    session: Session,
    work: &SalesWork<'a>,
    report: &WithProposals<'a, Report<'a>>,
    comparison: Option<Link>,
) -> Result<(Option<PreviousEffort>, EffortUse<'a>), Error> {
    let Some(comparison) = comparison else {
        return Ok((None, EffortUse::NoComparison));
    };
    if comparison.scope != work.scope {
        return Err(Error::ScopeMismatch);
    }
    let Some(proposal) = report
        .proposals
        .get(&comparison.order)
        .copied()
        .filter(|proposal| proposal.version == comparison.proposal)
    else {
        return Ok((None, EffortUse::ComparisonUnconfirmed));
    };
    let Ok(index) = report
        .result
        .details
        .binary_search_by_key(&comparison.order.order_id, |detail| detail.source.order_id)
    else {
        return Ok((None, EffortUse::ComparisonUnconfirmed));
    };
    let detail = &report.result.details[index];
    let Some(effort) = PreviousEffort::proposal(session, detail).map_err(Error::Profit)? else {
        return Ok((None, EffortUse::EffortUnavailable));
    };
    let source = EffortSource {
        order: comparison.order,
        proposal,
        basis: report.result.query.basis,
        gross_profit_yen: detail
            .metrics
            .as_ref()
            .and_then(|metrics| metrics.gross_profit.value()),
    };
    Ok((Some(effort), EffortUse::Measured(source)))
}

#[derive(Debug, Eq, PartialEq)]
pub struct Explained<'a> {
    pub ranked: Ranked<'a>,
    /// この行動が直後の行動より先になる決め手。同値または末尾では None。
    pub reason_vs_next: Option<RankReason>,
}

/// [rank] の隣接する行同士を、整列と同じ規則で説明する。
pub fn rank_with_reasons<'a>(
    session: Session,
    work: &SalesWork<'a>,
    query: Query,
    goal: Goal,
    available_minutes: u32,
    order: PriorityOrder,
    candidates: &[SalesCandidate],
) -> Result<Vec<Explained<'a>>, Error> {
    let ranked = rank(
        session,
        work,
        query,
        goal,
        available_minutes,
        order,
        candidates,
    )?;
    Ok(explain_order(ranked, order, |row| &row.priority)
        .map(|(ranked, reason_vs_next)| Explained {
            ranked,
            reason_vs_next,
        })
        .collect())
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct CurrentAction<'a> {
    pub sales: SalesCandidate,
    /// 現行版が待ち状態のときだけ、対応する種類の待ちを指定する。
    pub waiting: Option<Wait>,
    /// 同じ待ちの比較条件に対応する未処理の観測をまとめて渡す。
    pub observations: &'a [Observation],
    pub previous: Option<Checkpoint>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct PlanCriteria {
    pub query: Query,
    pub goal: Goal,
    pub available_minutes: u32,
    pub order: PriorityOrder,
    /// UTC の Unix 時刻（マイクロ秒）。
    pub now: i64,
}

#[derive(Debug, Eq, PartialEq)]
pub struct Plan<'a> {
    /// 順位の対象になる Ready の行動。待ちの再提示から自動では移らない。
    pub ranked: Vec<Explained<'a>>,
    /// 計画時間だけの場合と実工数を反映した場合を、実工数反映後の順位順で比べる。
    pub effort_comparisons: Vec<EffortComparison<'a>>,
    /// 閲覧できる全行動の照合結果を入力順で返す。再提示は再接触の指示ではない。
    pub reviews: Vec<Review>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum PlanError {
    RepeatedAction,
    InconsistentWait,
    Review(ReviewError),
    Sales(Error),
}

/// [rank] と [revisit::check] の入力条件を満たす現行版を行動ごとに一つ渡す。
/// 呼出側は全件の成功後、許可と各版を再確認し、進捗と再提示をまとめて確定する。
pub fn plan<'a>(
    session: Session,
    work: &SalesWork<'a>,
    criteria: PlanCriteria,
    actions: &[CurrentAction<'_>],
) -> Result<Plan<'a>, PlanError> {
    let scope = sales_scope(work);
    let mut seen = BTreeSet::new();
    let mut candidates = Vec::new();
    let mut reviews = Vec::new();
    for input in actions {
        let candidate = input.sales.candidate;
        let action = candidate.action;
        if action.scope != scope
            || !can_read(session, scope.purpose, scope, candidate.current_grant)
        {
            continue;
        }
        if criteria.query.business_id != scope.business_id {
            return Err(PlanError::Sales(Error::ScopeMismatch));
        }
        if !seen.insert(action.action_id) {
            return Err(PlanError::RepeatedAction);
        }
        let kind = match candidate.status {
            ActionStatus::Waiting(kind) => Some(kind),
            ActionStatus::Ready | ActionStatus::Completed => None,
        };
        if input.waiting.map(|wait| wait.kind) != kind
            || (!input.observations.is_empty() && input.waiting.and_then(|w| w.condition).is_none())
        {
            return Err(PlanError::InconsistentWait);
        }
        let current = CurrentReview {
            action,
            waiting: input.waiting,
            current_grant: candidate.current_grant,
        };
        let review = revisit::check(
            session,
            scope.purpose,
            current,
            criteria.now,
            input.observations,
            input.previous,
        )
        .map_err(PlanError::Review)?;
        reviews.push(review);
        candidates.push(input.sales);
    }
    let ranked = rank_with_reasons(
        session,
        work,
        criteria.query,
        criteria.goal,
        criteria.available_minutes,
        criteria.order,
        &candidates,
    )
    .map_err(PlanError::Sales)?;
    let effort_comparisons =
        compare_ranked(&ranked, criteria.order).ok_or(PlanError::RepeatedAction)?;
    Ok(Plan {
        ranked,
        effort_comparisons,
        reviews,
    })
}

fn explain_order<T>(
    ranked: Vec<T>,
    order: PriorityOrder,
    priority: impl Fn(&T) -> &Priority,
) -> impl Iterator<Item = (T, Option<RankReason>)> {
    let mut ranked = ranked.into_iter().peekable();
    std::iter::from_fn(move || {
        let row = ranked.next()?;
        let reason_vs_next = ranked
            .peek()
            .and_then(|next| priority(&row).compare(priority(next), order).1);
        Some((row, reason_vs_next))
    })
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Standing {
    /// 順位は1から始まる。
    pub position: usize,
    pub priority: Priority,
    pub reason_vs_next: Option<RankReason>,
}

impl Standing {
    fn new(index: usize, priority: Priority, reason_vs_next: Option<RankReason>) -> Self {
        Self {
            position: index + 1,
            priority,
            reason_vs_next,
        }
    }
}

#[derive(Debug, Eq, PartialEq)]
pub struct EffortComparison<'a> {
    pub planned: Standing,
    pub with_effort: Standing,
    /// 実工数反映側の採否と根拠。
    pub effort_use: EffortUse<'a>,
}

impl EffortComparison<'_> {
    /// この行動の必要時間が変わったか。順位の変動は他の行動にも依存する。
    pub fn own_time_changed(&self) -> bool {
        self.planned.priority.required_minutes != self.with_effort.priority.required_minutes
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum EffortComparisonError {
    Sales(Error),
    /// 現在の許諾と行動の判定を通った同じ行動が複数回指定された。
    RepeatedAction,
}

/// 同じ候補を計画だけの場合と実工数を反映した場合で比較し、反映後の順位順に返す。
/// 認可・採算の照合は [rank_with_reasons] で行う。計画側は、その結果から実工数だけを外す。
pub fn compare_effort<'a>(
    session: Session,
    work: &SalesWork<'a>,
    query: Query,
    goal: Goal,
    available_minutes: u32,
    order: PriorityOrder,
    candidates: &[SalesCandidate],
) -> Result<Vec<EffortComparison<'a>>, EffortComparisonError> {
    let with_effort = rank_with_reasons(
        session,
        work,
        query,
        goal,
        available_minutes,
        order,
        candidates,
    )
    .map_err(EffortComparisonError::Sales)?;
    compare_ranked(&with_effort, order).ok_or(EffortComparisonError::RepeatedAction)
}

fn compare_ranked<'a>(
    with_effort: &[Explained<'a>],
    order: PriorityOrder,
) -> Option<Vec<EffortComparison<'a>>> {
    let mut planned: Vec<_> = with_effort
        .iter()
        .map(|row| row.ranked.priority.planned_only())
        .collect();
    planned.sort_by(|left, right| left.compare(right, order).0);

    // 両側とも同じ営業の仕事の行から作った。順位や名称から対応を推定しない。
    let mut planned_by_action = BTreeMap::new();
    for (index, (row, reason_vs_next)) in explain_order(planned, order, |row| row).enumerate() {
        let action_id = row.action.action_id;
        let standing = Standing::new(index, row, reason_vs_next);
        if planned_by_action.insert(action_id, standing).is_some() {
            return None;
        }
    }

    Some(
        with_effort
            .iter()
            .enumerate()
            .map(|(index, row)| EffortComparison {
                planned: planned_by_action[&row.ranked.priority.action.action_id],
                with_effort: Standing::new(index, row.ranked.priority, row.reason_vs_next),
                effort_use: row.ranked.effort_use,
            })
            .collect(),
    )
}
