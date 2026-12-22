use serde_json::{Value, json};
use strait_contract::{Id, Purpose, Revision, SourceRef, WorkScope, report::unit_cost::Sources};
use strait_intake::{
    Decision, Definition, Entry, Error, Intake, Metric, Receipt,
    publication::{Plan, plan},
};

const COST: u8 = 3;
const RECEPTIONS: u8 = 4;

fn id(n: u8) -> Id {
    Id::try_from(format!("10000000-0000-0000-0000-{n:012}")).unwrap()
}

fn scope() -> WorkScope {
    WorkScope {
        business_id: id(1),
        purpose: Purpose::ClientOperations,
        work_id: id(2),
    }
}

fn definition(n: u8, metric: Metric) -> Definition {
    Definition {
        source_id: id(n),
        metric,
        subject_id: id(5),
        usage_terms_id: id(6),
        period: serde_json::from_value(json!({
            "start_at": "2026-12-01T00:00:00+09:00",
            "end_at": "2026-12-08T00:00:00+09:00",
            "time_zone": "+09:00"
        }))
        .unwrap(),
    }
}

fn empty() -> Intake {
    Intake::new(
        scope(),
        &[
            definition(COST, Metric::Cost),
            definition(RECEPTIONS, Metric::Receptions),
        ],
    )
    .unwrap()
}

fn initial() -> Intake {
    let mut intake = empty();
    let receipt = intake
        .import(
            scope(),
            &[id(COST), id(RECEPTIONS)],
            include_bytes!("initial.json"),
        )
        .unwrap();
    assert_eq!(receipt.rows, [Decision::First, Decision::First]);
    intake
}

fn source(n: u8, revision: i32) -> SourceRef {
    SourceRef {
        source_id: id(n),
        revision: Revision::try_from(revision).unwrap(),
    }
}

fn previous(cost: i32, receptions: i32) -> Sources {
    Sources {
        cost: source(COST, cost),
        receptions: source(RECEPTIONS, receptions),
    }
}

fn entry(intake: &Intake, n: u8, revision: i32) -> Entry {
    intake.cited(scope(), source(n, revision)).unwrap()
}

fn measured(value: u64) -> Value {
    json!({"state": "measured", "value": value.to_string(), "finality": "final"})
}

fn submit(intake: &mut Intake, n: u8, revision: i32, unit: &str, observation: Value) -> Receipt {
    let bytes = serde_json::to_vec(&json!({
        "scope": scope(),
        "rows": [{
            "source_id": id(n),
            "revision": revision,
            "unit": unit,
            "acquired_at": "2026-12-09T10:00:00+09:00",
            "observation": observation
        }]
    }))
    .unwrap();
    intake.import(scope(), &[id(n)], &bytes).unwrap()
}

fn publication(intake: &Intake, previous: Option<Sources>) -> Result<Plan, Error> {
    plan(intake, scope(), id(COST), id(RECEPTIONS), previous)
}

#[test]
fn late_arrival_publishes_only_contiguous_new_entries_in_version_order() {
    let mut intake = initial();
    let first_cost = entry(&intake, COST, 1);
    let first_receptions = entry(&intake, RECEPTIONS, 1);
    assert_eq!(
        publication(&intake, None),
        Ok(Plan::Publish {
            cost: vec![first_cost],
            receptions: vec![first_receptions],
        })
    );
    let last = previous(1, 1);

    assert_eq!(
        submit(&mut intake, RECEPTIONS, 3, "件", measured(5)).rows,
        [Decision::Updated]
    );
    assert_eq!(publication(&intake, Some(last)), Ok(Plan::Waiting));
    assert_eq!(publication(&intake, None), Ok(Plan::Waiting));
    assert_eq!(
        publication(&intake, Some(previous(1, 3))),
        Ok(Plan::Waiting)
    );

    assert_eq!(
        submit(&mut intake, RECEPTIONS, 2, "件", measured(8)).rows,
        [Decision::Late]
    );
    let second = entry(&intake, RECEPTIONS, 2);
    let third = entry(&intake, RECEPTIONS, 3);
    assert_eq!(
        publication(&intake, Some(last)),
        Ok(Plan::Publish {
            cost: vec![],
            receptions: vec![second, third],
        })
    );
    assert_eq!(
        publication(&intake, None),
        Ok(Plan::Publish {
            cost: vec![first_cost],
            receptions: vec![first_receptions, second, third],
        })
    );

    assert_eq!(
        submit(&mut intake, COST, 2, "円", measured(15000)).rows,
        [Decision::Updated]
    );
    let second_cost = entry(&intake, COST, 2);
    assert_eq!(
        submit(&mut intake, RECEPTIONS, 3, "件", measured(5)).rows,
        [Decision::Replay]
    );
    assert_eq!(
        publication(&intake, Some(previous(1, 3))),
        Ok(Plan::Publish {
            cost: vec![second_cost],
            receptions: vec![],
        })
    );
    assert_eq!(
        publication(&intake, Some(previous(2, 3))),
        Ok(Plan::Unchanged)
    );
}

#[test]
fn unavailable_current_values_block_publication_but_are_retained_in_later_history() {
    let mut intake = empty();
    submit(&mut intake, COST, 1, "円", measured(12000));
    assert_eq!(publication(&intake, None), Ok(Plan::Waiting));
    for (revision, observation) in [
        (1, json!({"state": "missing"})),
        (2, json!({"state": "failed"})),
        (
            3,
            json!({"state": "imputed", "value": "6", "finality": "provisional"}),
        ),
    ] {
        submit(&mut intake, RECEPTIONS, revision, "件", observation);
        assert_eq!(publication(&intake, None), Ok(Plan::Waiting));
        assert_eq!(
            publication(&intake, Some(previous(1, revision))),
            Err(Error::Citation)
        );
    }

    submit(
        &mut intake,
        RECEPTIONS,
        4,
        "件",
        json!({"state": "not_acquired"}),
    );
    assert_eq!(
        publication(&intake, None),
        Ok(Plan::Publish {
            cost: vec![entry(&intake, COST, 1)],
            receptions: vec![
                entry(&intake, RECEPTIONS, 1),
                entry(&intake, RECEPTIONS, 2),
                entry(&intake, RECEPTIONS, 3),
                entry(&intake, RECEPTIONS, 4),
            ],
        })
    );
    submit(&mut intake, RECEPTIONS, 5, "件", measured(0));
    assert_eq!(
        publication(&intake, Some(previous(1, 4))),
        Ok(Plan::Publish {
            cost: vec![],
            receptions: vec![entry(&intake, RECEPTIONS, 5)],
        })
    );
}

#[test]
fn a_hold_blocks_both_sides_and_still_validates_previous_citations() {
    let mut intake = initial();
    let last = previous(1, 1);
    assert_eq!(
        submit(&mut intake, RECEPTIONS, 3, "件／日", measured(5)).rows,
        [Decision::WrongUnit]
    );
    submit(&mut intake, COST, 2, "円", measured(15000));
    assert_eq!(publication(&intake, Some(last)), Ok(Plan::Waiting));
    assert_eq!(
        publication(&intake, Some(previous(1, 3))),
        Err(Error::Citation)
    );

    assert_eq!(
        submit(&mut intake, RECEPTIONS, 2, "件", measured(8)).rows,
        [Decision::Late]
    );
    assert_eq!(publication(&intake, Some(last)), Ok(Plan::Waiting));
    assert_eq!(
        publication(&intake, Some(previous(1, 2))),
        Err(Error::Citation)
    );

    submit(&mut intake, RECEPTIONS, 3, "件", measured(5));
    assert_eq!(
        publication(&intake, Some(last)),
        Ok(Plan::Publish {
            cost: vec![entry(&intake, COST, 2)],
            receptions: vec![entry(&intake, RECEPTIONS, 2), entry(&intake, RECEPTIONS, 3)],
        })
    );
}

#[test]
fn a_changed_source_requires_a_new_plan_and_cannot_publish_without_its_first_current_version() {
    let replacement = 7;
    let mut intake = Intake::new(
        scope(),
        &[
            definition(COST, Metric::Cost),
            definition(RECEPTIONS, Metric::Receptions),
            definition(replacement, Metric::Receptions),
        ],
    )
    .unwrap();
    intake
        .import(
            scope(),
            &[id(COST), id(RECEPTIONS)],
            include_bytes!("initial.json"),
        )
        .unwrap();
    assert_eq!(
        submit(&mut intake, RECEPTIONS, 2, "件／日", measured(8)).rows,
        [Decision::WrongUnit]
    );
    assert_eq!(
        submit(&mut intake, replacement, 2, "件／日", measured(8)).rows,
        [Decision::WrongUnit]
    );
    assert_eq!(
        submit(&mut intake, replacement, 1, "件", measured(6)).rows,
        [Decision::Late]
    );
    let replacement_plan =
        |intake: &Intake, previous| plan(intake, scope(), id(COST), id(replacement), previous);
    assert_eq!(replacement_plan(&intake, None), Ok(Plan::Waiting));
    assert_eq!(
        replacement_plan(
            &intake,
            Some(Sources {
                cost: source(COST, 1),
                receptions: source(replacement, 1),
            }),
        ),
        Err(Error::Citation)
    );

    submit(&mut intake, replacement, 2, "件", measured(8));
    assert_eq!(
        publication(&intake, Some(previous(1, 1))),
        Ok(Plan::Waiting)
    );
    assert_eq!(
        replacement_plan(&intake, Some(previous(1, 1))),
        Err(Error::Plan)
    );
    assert_eq!(
        publication(
            &intake,
            Some(Sources {
                cost: source(RECEPTIONS, 1),
                receptions: source(COST, 1),
            }),
        ),
        Err(Error::Plan)
    );
    assert_eq!(
        replacement_plan(&intake, None),
        Ok(Plan::Publish {
            cost: vec![entry(&intake, COST, 1)],
            receptions: vec![
                entry(&intake, replacement, 1),
                entry(&intake, replacement, 2),
            ],
        })
    );
}

#[test]
fn incompatible_definitions_are_rejected_before_checking_availability() {
    let intake = empty();
    let foreign = WorkScope {
        work_id: id(8),
        ..scope()
    };
    assert_eq!(
        plan(&intake, foreign, id(COST), id(RECEPTIONS), None),
        Err(Error::Scope)
    );
    for (cost, receptions) in [(COST, COST), (RECEPTIONS, COST), (COST, 99)] {
        assert_eq!(
            plan(&intake, scope(), id(cost), id(receptions), None),
            Err(Error::Plan)
        );
    }

    let cost = definition(COST, Metric::Cost);
    let receptions = definition(RECEPTIONS, Metric::Receptions);
    let other_period = serde_json::from_value(json!({
        "start_at": "2026-12-02T00:00:00+09:00",
        "end_at": "2026-12-08T00:00:00+09:00",
        "time_zone": "+09:00"
    }))
    .unwrap();
    for other_receptions in [
        Definition {
            subject_id: id(8),
            ..receptions
        },
        Definition {
            usage_terms_id: id(8),
            ..receptions
        },
        Definition {
            period: other_period,
            ..receptions
        },
    ] {
        let intake = Intake::new(scope(), &[cost, other_receptions]).unwrap();
        assert_eq!(publication(&intake, None), Err(Error::Plan));
    }
    let sales = WorkScope {
        purpose: Purpose::Sales,
        ..scope()
    };
    let intake = Intake::new(sales, &[cost, receptions]).unwrap();
    assert_eq!(
        plan(&intake, sales, id(COST), id(RECEPTIONS), None),
        Err(Error::Plan)
    );
}

#[test]
fn a_sparse_maximum_revision_leaves_the_pair_waiting() {
    let mut intake = initial();
    assert_eq!(
        submit(&mut intake, COST, i32::MAX, "円", measured(15000)).rows,
        [Decision::Updated]
    );
    assert_eq!(
        publication(&intake, Some(previous(1, 1))),
        Ok(Plan::Waiting)
    );
    assert_eq!(publication(&intake, None), Ok(Plan::Waiting));
}
