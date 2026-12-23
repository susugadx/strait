use std::num::{NonZeroU32, NonZeroU128};
use strait_policy::{Entry, Grant, Operation, Purpose, Session, WorkScope};
use strait_priority::ActionVersion;

pub fn id(value: u128) -> NonZeroU128 {
    NonZeroU128::new(value).unwrap()
}

pub fn revision(value: u32) -> NonZeroU32 {
    NonZeroU32::new(value).unwrap()
}

pub fn session() -> Session {
    Session {
        actor_id: id(10),
        selected_business_id: id(20),
        entry: Entry::Web,
    }
}

pub fn action(work_id: u128, action_id: u128, version: u32) -> ActionVersion {
    ActionVersion {
        scope: WorkScope {
            business_id: id(20),
            purpose: Purpose::Sales,
            work_id: id(work_id),
        },
        action_id: id(action_id),
        revision: revision(version),
    }
}

pub fn grant(session: Session, scope: WorkScope) -> Grant {
    Grant {
        actor_id: session.actor_id,
        entry: session.entry,
        scope,
        operation: Operation::ReadWork,
    }
}
