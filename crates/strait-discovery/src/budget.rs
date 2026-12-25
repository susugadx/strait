//! 選択された名簿の取得を、同じ時点の媒体別の無料枠で試算する。

use std::{
    collections::HashMap,
    mem::{Discriminant, discriminant},
    num::NonZeroU32,
};

use strait_contract::Id;
use strait_policy::{Grant, Session};

use crate::{
    AttemptBudget, CollectionMethod, MonitorBlocked, MonitorRequest,
    directory::{DirectoryDiscovery, DirectoryPermission},
};

/// 同じ単位で数えた残量。不明と使い切った場合を分ける。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Period {
    pub total: Option<u32>,
    pub mandatory: Option<u32>,
    pub exploration: Option<u32>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MediumBudget {
    pub medium_id: Id,
    pub day: Period,
    pub month: Period,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Purpose {
    Mandatory,
    Exploration,
}

/// 直近の失敗について信頼する呼出側が確認した条件。時刻は計画内で同じ起点を使う。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RetryWindow {
    pub failed_at_secs: u64,
    pub wait_secs: u64,
    pub max_wait_secs: u64,
}

impl RetryWindow {
    fn ready_at(self) -> Result<u64, Hold> {
        if self.wait_secs > self.max_wait_secs {
            return Err(Hold::WaitLimit);
        }
        self.failed_at_secs
            .checked_add(self.wait_secs)
            .ok_or(Hold::InvalidTiming)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Progress {
    Initial,
    Failed {
        /// 今回の操作で失敗が確定した試行数。初回を含む。
        count: NonZeroU32,
        /// 失敗時刻・待ち時間・上限のどれかが不明なら None。
        retry: Option<RetryWindow>,
    },
    OutcomeUnknown,
    Completed,
}

/// 信頼する呼出側が、選択した対象・方法について現在の条件を解決する。
#[derive(Debug, Clone, Copy)]
pub struct Selection<'a> {
    pub request: MonitorRequest,
    pub permission: Option<DirectoryPermission<'a>>,
    pub medium_id: Id,
    pub purpose: Purpose,
    pub quality_verified: bool,
    pub required: NonZeroU32,
    pub progress: Progress,
    /// 初回を含む試行回数の上限。取得に必要な量とは独立。
    pub attempt_limit: Option<u32>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Hold {
    Monitoring(MonitorBlocked),
    DuplicateSelection,
    QualityUnverified,
    OutcomeUnknown,
    Completed,
    UnknownLimit,
    AttemptLimit,
    UnknownTiming,
    InvalidTiming,
    WaitLimit,
    Waiting,
}

impl Period {
    fn available(self, purpose: Purpose) -> Option<u32> {
        let total = self.total?;
        let mandatory = self.mandatory?;
        Some(match purpose {
            Purpose::Mandatory => total.min(mandatory),
            Purpose::Exploration => total.saturating_sub(mandatory).min(self.exploration?),
        })
    }
}

impl MediumBudget {
    fn available(self, purpose: Purpose) -> Option<u32> {
        Some(
            self.day
                .available(purpose)?
                .min(self.month.available(purpose)?),
        )
    }
}

impl Selection<'_> {
    fn check_attempt(&self) -> Result<u32, Hold> {
        if !self.quality_verified {
            return Err(Hold::QualityUnverified);
        }
        let used = match self.progress {
            Progress::Initial => 0,
            Progress::Failed { count, .. } => count.get(),
            Progress::OutcomeUnknown => return Err(Hold::OutcomeUnknown),
            Progress::Completed => return Err(Hold::Completed),
        };
        if used >= self.attempt_limit.ok_or(Hold::UnknownLimit)? {
            return Err(Hold::AttemptLimit);
        }
        Ok(used)
    }
}

type TargetMethod = (Id, Id, Discriminant<CollectionMethod>);

fn key(request: MonitorRequest) -> TargetMethod {
    (
        request.target.candidate_id,
        request.target.site_id,
        discriminant(&request.method),
    )
}

#[derive(Default)]
struct Balance {
    mandatory: Option<u32>,
    exploration: Option<u32>,
}

#[derive(Default)]
enum Outcome {
    #[default]
    Open,
    Unknown,
    Completed,
}

#[derive(Default, PartialEq)]
enum Timing {
    #[default]
    Unreported,
    Missing,
    Known(RetryWindow),
    // 以前の待機を確認できないまま、次の失敗が申告された。
    UnresolvedPrior,
}

#[derive(Default)]
struct Attempts {
    // 申告済みの失敗数にも、割当済みの試行番号にも届かない再試行は認めない。
    minimum_failures: u32,
    outcome: Outcome,
    earliest_failure_secs: Option<u64>,
    timing: Timing,
}

impl Attempts {
    fn observe_failure(&mut self, count: u32, retry: Option<RetryWindow>, now_secs: Option<u64>) {
        if count < self.minimum_failures {
            return;
        }
        if count > self.minimum_failures {
            self.minimum_failures = count;
            // 別の試行に進んでも、前の待機を飛ばして失敗したことにはできない。
            self.timing = match self.timing {
                Timing::Unreported => Timing::Unreported,
                Timing::Known(previous) => match previous.ready_at() {
                    Ok(ready) => {
                        self.earliest_failure_secs = Some(ready);
                        Timing::Unreported
                    }
                    Err(_) => Timing::UnresolvedPrior,
                },
                Timing::Missing | Timing::UnresolvedPrior => Timing::UnresolvedPrior,
            };
        }
        if matches!(self.timing, Timing::Unreported | Timing::Missing) {
            self.timing = match retry {
                Some(window)
                    if self
                        .earliest_failure_secs
                        .is_none_or(|start| start <= window.failed_at_secs)
                        && now_secs.is_none_or(|now| window.failed_at_secs <= now) =>
                {
                    Timing::Known(window)
                }
                _ => Timing::Missing,
            };
        }
    }

    fn observe(&mut self, progress: Progress, now_secs: Option<u64>) {
        match progress {
            Progress::Initial => {}
            Progress::Failed { count, retry } => {
                self.observe_failure(count.get(), retry, now_secs);
            }
            Progress::OutcomeUnknown if !matches!(self.outcome, Outcome::Completed) => {
                self.minimum_failures = self.minimum_failures.max(1);
                self.outcome = Outcome::Unknown;
            }
            Progress::OutcomeUnknown => {}
            Progress::Completed => self.outcome = Outcome::Completed,
        }
    }

    fn reserve(&mut self, item: &Selection<'_>, now_secs: Option<u64>) -> Result<(), Hold> {
        let failed = item.check_attempt()?;
        if matches!(self.outcome, Outcome::Completed) {
            return Err(Hold::Completed);
        }
        if failed < self.minimum_failures {
            return Err(match self.outcome {
                Outcome::Unknown => Hold::OutcomeUnknown,
                _ => Hold::DuplicateSelection,
            });
        }
        let now = now_secs.ok_or(Hold::UnknownTiming)?;
        if let Progress::Failed { retry, .. } = item.progress {
            let window = retry.ok_or(Hold::UnknownTiming)?;
            if self.timing != Timing::Known(window) || now < window.failed_at_secs {
                return Err(Hold::InvalidTiming);
            }
            if now < window.ready_at()? {
                return Err(Hold::Waiting);
            }
        }
        // check_attempt で failed が上限未満と確認済み。
        self.minimum_failures = failed + 1;
        self.outcome = Outcome::Open;
        self.earliest_failure_secs = Some(now);
        self.timing = Timing::Unreported;
        Ok(())
    }
}

/// 同じ仕事・名簿・期間の計画を分けて行う間、残枠と試行履歴を保持する。
/// 入力の真正性、期間の切替、別計画や別プロセスとの調整は呼出側で扱う。
pub struct Planner<'a> {
    directory: &'a DirectoryDiscovery<'a>,
    balances: HashMap<Id, Balance>,
    attempts: HashMap<TargetMethod, Attempts>,
}

impl<'a> Planner<'a> {
    pub fn new(directory: &'a DirectoryDiscovery<'a>, budgets: &[MediumBudget]) -> Self {
        // 各期間の総残を必須優先で分けてから日・月の小さい方を使う。
        let mut balances = HashMap::new();
        for budget in budgets {
            balances
                .entry(budget.medium_id)
                .and_modify(|balance| *balance = Balance::default())
                .or_insert_with(|| Balance {
                    mandatory: budget.available(Purpose::Mandatory),
                    exploration: budget.available(Purpose::Exploration),
                });
        }
        Self {
            directory,
            balances,
            attempts: HashMap::new(),
        }
    }

    /// 入力順に各1試行を判定し、通過した分だけこの計画の残枠を減らす。
    /// now_secs は全選択に共通の現在時刻。不明なら初回も割り当てない。
    pub fn plan(
        &mut self,
        session: Session,
        current_read: Option<Grant>,
        current_research: Option<Grant>,
        now_secs: Option<u64>,
        selections: &[Selection<'_>],
    ) -> Vec<Result<(), Hold>> {
        let mut repeated = HashMap::new();
        for item in selections {
            repeated
                .entry(key(item.request))
                .and_modify(|duplicate| *duplicate = true)
                .or_insert(false);
        }

        selections
            .iter()
            .map(|item| {
                let balance = self
                    .balances
                    .get_mut(&item.medium_id)
                    .and_then(|balance| match item.purpose {
                        Purpose::Mandatory => balance.mandatory.as_mut(),
                        Purpose::Exploration => balance.exploration.as_mut(),
                    });
                let budget = balance.as_deref().map(|&remaining| AttemptBudget {
                    remaining,
                    required: item.required,
                });
                let checked = self.directory.check_monitoring(
                    session,
                    current_read,
                    current_research,
                    item.request,
                    item.permission,
                    budget,
                );
                // 枠の判定まで進んだ対象だけ、枠不足や重複でも進捗を保持する。
                match checked {
                    Ok(()) | Err(MonitorBlocked::UnknownBudget | MonitorBlocked::OverBudget) => {}
                    Err(reason) => return Err(Hold::Monitoring(reason)),
                }
                let target = key(item.request);
                let attempts = self.attempts.entry(target).or_default();
                attempts.observe(item.progress, now_secs);
                checked.map_err(Hold::Monitoring)?;
                if repeated[&target] {
                    return Err(Hold::DuplicateSelection);
                }
                attempts.reserve(item, now_secs)?;
                if let Some(remaining) = balance {
                    *remaining -= item.required.get();
                }
                Ok(())
            })
            .collect()
    }
}

/// この呼出しだけの試算。残枠を引き継ぐには同じ Planner を使う。
pub fn plan(
    session: Session,
    current_read: Option<Grant>,
    current_research: Option<Grant>,
    directory: &DirectoryDiscovery<'_>,
    budgets: &[MediumBudget],
    now_secs: Option<u64>,
    selections: &[Selection<'_>],
) -> Vec<Result<(), Hold>> {
    Planner::new(directory, budgets).plan(
        session,
        current_read,
        current_research,
        now_secs,
        selections,
    )
}
