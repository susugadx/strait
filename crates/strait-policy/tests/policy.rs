use std::num::NonZeroU128;
use strait_policy::{Denied, Entry, Grant, Operation, Purpose, Session, WorkScope, authorize};

fn id(n: u128) -> NonZeroU128 {
    NonZeroU128::new(n).unwrap()
}

fn example(entry: Entry, operation: Operation) -> (Session, WorkScope, Grant) {
    let session = Session {
        actor_id: id(8),
        selected_business_id: id(1),
        entry,
    };
    let scope = WorkScope {
        business_id: id(1),
        purpose: Purpose::Sales,
        work_id: id(3),
    };
    let grant = Grant {
        actor_id: session.actor_id,
        entry,
        scope,
        operation,
    };
    (session, scope, grant)
}

#[test]
fn each_entry_requires_its_own_current_permission() {
    use Operation::*;
    for entry in [Entry::Web, Entry::Worker, Entry::Mcp] {
        for operation in [ReadWork, SaveDraft, RequestResearch] {
            let (session, scope, grant) = example(entry, operation);
            let expected = if entry == Entry::Mcp && operation != ReadWork {
                Err(Denied)
            } else {
                Ok(())
            };
            assert_eq!(authorize(session, scope, operation, Some(grant)), expected);
            assert_eq!(authorize(session, scope, operation, None), Err(Denied));
        }
    }
}

#[test]
fn matching_grant_cannot_enable_external_or_unrecognized_operations() {
    use Operation::*;
    for entry in [Entry::Web, Entry::Worker, Entry::Mcp] {
        for operation in [ExternalSend, CrossBusinessAggregate, SharedTraining, Other] {
            let (session, scope, grant) = example(entry, operation);
            assert_eq!(
                authorize(session, scope, operation, Some(grant)),
                Err(Denied)
            );
        }
    }
}

#[test]
fn permission_is_bound_to_all_six_attributes_and_the_selected_business() {
    let (session, scope, grant) = example(Entry::Web, Operation::SaveDraft);
    let other_business = WorkScope {
        business_id: id(2),
        ..scope
    };
    let check = |target, current| authorize(session, target, grant.operation, Some(current));
    assert_eq!(check(scope, grant), Ok(()));
    for changed in [
        Grant {
            actor_id: id(9),
            ..grant
        },
        Grant {
            entry: Entry::Worker,
            ..grant
        },
        Grant {
            operation: Operation::RequestResearch,
            ..grant
        },
        Grant {
            scope: other_business,
            ..grant
        },
        Grant {
            scope: WorkScope {
                purpose: Purpose::Exploration,
                ..scope
            },
            ..grant
        },
        Grant {
            scope: WorkScope {
                work_id: id(10),
                ..scope
            },
            ..grant
        },
    ] {
        assert_eq!(check(scope, changed), Err(Denied));
    }
    let other_grant = Grant {
        scope: other_business,
        ..grant
    };
    assert_eq!(check(other_business, other_grant), Err(Denied));
    let selected = Session {
        selected_business_id: id(2),
        ..session
    };
    assert_eq!(
        authorize(selected, other_business, grant.operation, Some(other_grant)),
        Ok(())
    );
}
