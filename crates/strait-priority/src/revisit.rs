//! 現行の待ちだけを対象に、期日の到来と測定値の悪化を検出する。

use crate::{ActionVersion, WaitingKind, can_read};
use std::num::{NonZeroU32, NonZeroU64, NonZeroU128};
use strait_policy::{Grant, Purpose, Session};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct ObservationKey {
    /// 同じ指標の系列内で独立観測ごとに固定する連続した位置。訂正時も変えない。
    pub position: NonZeroU64,
    pub outcome_id: NonZeroU128,
    pub revision: NonZeroU32,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Measured {
    pub key: ObservationKey,
    pub value: i64,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Observation {
    pub key: ObservationKey,
    pub value: Option<i64>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WorseWhen {
    Lower,
    Higher,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Condition {
    pub baseline: Measured,
    pub worse_when: WorseWhen,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Wait {
    pub kind: WaitingKind,
    /// 待ちの開始または再設定時の行動版。期限・状態・比較条件の変更時に更新する。
    pub started_revision: NonZeroU32,
    /// UTC の Unix 時刻（マイクロ秒）。
    pub due_at: Option<i64>,
    pub condition: Option<Condition>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct CurrentReview {
    pub action: ActionVersion,
    /// 現在は待ち状態でない場合に None を渡す。
    pub waiting: Option<Wait>,
    pub current_grant: Option<Grant>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct ObservationsSeen {
    pub latest: ObservationKey,
    pub last_measured: Measured,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct WaitProgress {
    pub waiting: Wait,
    pub due_presented: bool,
    pub observations: Option<ObservationsSeen>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Checkpoint {
    pub action: ActionVersion,
    pub progress: Option<WaitProgress>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Worsening {
    pub before: Measured,
    pub after: Measured,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Reminder {
    pub action: ActionVersion,
    pub kind: WaitingKind,
    pub started_revision: NonZeroU32,
    pub due_at: Option<i64>,
    pub worsenings: Vec<Worsening>,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Review {
    pub checkpoint: Checkpoint,
    pub reminder: Option<Reminder>,
    /// この位置から未着。後続は未処理なので正本から再度取得する。
    pub missing_position: Option<NonZeroU64>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ReviewError {
    Denied,
    CheckpointTarget,
    StaleOrConflictingAction,
    ConflictingObservation,
}

impl WaitProgress {
    fn resume(waiting: Wait, previous: Option<Checkpoint>) -> Result<Self, ReviewError> {
        if let Some(previous) = previous {
            if let Some(saved) = previous.progress
                && saved.waiting.started_revision == waiting.started_revision
            {
                return if saved.waiting == waiting {
                    Ok(saved)
                } else {
                    Err(ReviewError::StaleOrConflictingAction)
                };
            }
            if waiting.started_revision <= previous.action.revision {
                return Err(ReviewError::StaleOrConflictingAction);
            }
        }
        Ok(Self {
            waiting,
            due_presented: false,
            observations: waiting.condition.map(|condition| ObservationsSeen {
                latest: condition.baseline.key,
                last_measured: condition.baseline,
            }),
        })
    }

    fn take_due(&mut self, now: i64) -> Option<i64> {
        let due = self.waiting.due_at?;
        if now < due || self.due_presented {
            return None;
        }
        self.due_presented = true;
        Some(due)
    }

    fn take_worsening(&mut self, current: Observation) -> Result<Option<Worsening>, ReviewError> {
        let (Some(condition), Some(seen)) = (self.waiting.condition, self.observations.as_mut())
        else {
            return Ok(None);
        };
        for known in [seen.latest, seen.last_measured.key, condition.baseline.key] {
            let same_position = known.position == current.key.position;
            let same_observation = known.outcome_id == current.key.outcome_id;
            if same_position != same_observation {
                return Err(ReviewError::ConflictingObservation);
            }
        }
        let latest = seen.latest;
        if current.key.position < latest.position
            || (current.key.position == latest.position && current.key.revision <= latest.revision)
        {
            return Ok(None);
        }
        seen.latest = current.key;
        let Some(value) = current.value else {
            return Ok(None);
        };
        let after = Measured {
            key: current.key,
            value,
        };
        let before = std::mem::replace(&mut seen.last_measured, after);
        let worsened = match condition.worse_when {
            WorseWhen::Lower => after.value < before.value,
            WorseWhen::Higher => after.value > before.value,
        };
        Ok(worsened.then_some(Worsening { before, after }))
    }
}

/// 仕事に対する最新の許可と行動の現行版を毎回読み、時刻を UTC の Unix 時刻（マイクロ秒）で渡す。
/// 同じ待ちの未処理の観測を一括で渡す。最新の一件だけでは途中の悪化を見落とす。
/// 再提示と返されたチェックポイントは呼出側で一緒に確定する。
pub fn check(
    session: Session,
    purpose: Purpose,
    current: CurrentReview,
    now: i64,
    observations: &[Observation],
    previous: Option<Checkpoint>,
) -> Result<Review, ReviewError> {
    let action = current.action;
    if !can_read(session, purpose, action.scope, current.current_grant) {
        return Err(ReviewError::Denied);
    }
    if let Some(previous) = previous {
        if previous.action.scope != action.scope || previous.action.action_id != action.action_id {
            return Err(ReviewError::CheckpointTarget);
        }
        if action.revision < previous.action.revision
            || (action.revision == previous.action.revision
                && current.waiting.is_some() != previous.progress.is_some())
        {
            return Err(ReviewError::StaleOrConflictingAction);
        }
    }
    let Some(waiting) = current.waiting else {
        return Ok(Review {
            checkpoint: Checkpoint {
                action,
                progress: None,
            },
            reminder: None,
            missing_position: None,
        });
    };
    if waiting.started_revision > action.revision {
        return Err(ReviewError::StaleOrConflictingAction);
    }
    let mut progress = WaitProgress::resume(waiting, previous)?;
    let due_at = progress.take_due(now);
    let mut worsenings = Vec::new();
    let mut missing_position = None;
    if waiting.condition.is_some() {
        let mut pending = observations.to_vec();
        pending.sort_unstable_by_key(|o| (o.key.position, o.key.revision));
        for observation in pending {
            // 訂正版の欠番は待たず、未着の独立観測だけを待つ。
            if let Some(seen) = progress.observations
                && let Some(next) = seen.latest.position.checked_add(1)
                && observation.key.position > next
            {
                missing_position = Some(next);
                break;
            }
            if let Some(change) = progress.take_worsening(observation)? {
                worsenings.push(change);
            }
        }
    }
    Ok(Review {
        checkpoint: Checkpoint {
            action,
            progress: Some(progress),
        },
        missing_position,
        reminder: (due_at.is_some() || !worsenings.is_empty()).then_some(Reminder {
            action,
            kind: waiting.kind,
            started_revision: waiting.started_revision,
            due_at,
            worsenings,
        }),
    })
}
