//! 現在の仕事の許可を照合し、行動の優先順位と再提示を決める。

use std::num::{NonZeroU32, NonZeroU128};
use strait_policy::{Grant, Operation, Purpose, Session, WorkScope, authorize};

pub mod priority;
pub mod revisit;
pub mod sales;

/// 同じ仕事の中で行動を識別し、その現行版を指す。
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct ActionVersion {
    pub scope: WorkScope,
    pub action_id: NonZeroU128,
    pub revision: NonZeroU32,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WaitingKind {
    OnHold,
    Unfinished,
    AwaitingMeasurement,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ActionStatus {
    Ready,
    Waiting(WaitingKind),
    Completed,
}

fn can_read(session: Session, purpose: Purpose, scope: WorkScope, current: Option<Grant>) -> bool {
    scope.purpose == purpose && authorize(session, scope, Operation::ReadWork, current).is_ok()
}
