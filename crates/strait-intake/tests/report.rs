use serde_json::{Value, from_str, from_value, json, to_value};
use strait_contract::{
    Evidence, Id, Period, Purpose, Revision, SourceRef, Text, WorkScope,
    report::{Observation, unit_cost::Sources},
};
use strait_intake::{
    Decision::{self, First, Late, Replay, Updated, WrongUnit},
    Definition, Intake, Metric, Receipt, Target,
    report::{Detail, Plan, Prepared, compose},
};

const EVENT: &str = "問い合わせフォームの送信完了イベント数";
const RECEPTION: &str = "受付台帳に登録した問い合わせ件数";
const TERMS: &str = "架空資料の比較用";

fn id(n: u16) -> Id {
    format!("00000000-0000-4000-8000-{n:012}")
        .try_into()
        .unwrap()
}

fn source(n: u16, revision: i32) -> SourceRef {
    SourceRef {
        source_id: id(n),
        revision: Revision::try_from(revision).unwrap(),
    }
}

fn text(value: &str) -> Text {
    value.to_owned().try_into().unwrap()
}

fn period(start_at: &str, end_at: &str, time_zone: &str) -> Period {
    from_value(json!({"start_at": start_at, "end_at": end_at, "time_zone": time_zone})).unwrap()
}

fn before() -> Observation {
    from_str(include_str!(
        "../../strait-contract/tests/fixtures/report/before.json"
    ))
    .unwrap()
}

fn plan(revision: i32) -> Plan {
    Plan {
        scope: WorkScope {
            business_id: id(310),
            purpose: Purpose::ClientOperations,
            work_id: id(311),
        },
        subject_id: id(301),
        usage_terms_id: id(306),
        cost_id: id(304),
        receptions_id: id(305),
        cost_locator: text("架空の費用明細"),
        receptions_locator: text("架空の実受付明細"),
        after: Evidence {
            source: source(303, revision),
            acquired_at: "2026-12-20T09:00:00+09:00".to_owned().try_into().unwrap(),
            locator: text("架空の受付集計"),
            published_at: None,
            period: Some(period(
                "2026-12-08T00:00:00+09:00",
                "2026-12-15T00:00:00+09:00",
                "+09:00",
            )),
            usage_terms: text(TERMS),
        },
        event_definition: text(EVENT),
        reception_definition: text(RECEPTION),
        events: Some(10),
    }
}

fn definitions(plan: &Plan) -> [Definition; 2] {
    [
        (plan.cost_id, Metric::Cost),
        (plan.receptions_id, Metric::Receptions),
    ]
    .map(|(source_id, metric)| Definition {
        source_id,
        metric,
        subject_id: plan.subject_id,
        period: plan.after.period.unwrap(),
        usage_terms_id: plan.usage_terms_id,
    })
}

fn measured(value: &str, finality: &str) -> Value {
    json!({"state": "measured", "value": value, "finality": finality})
}

fn row(source: SourceRef, unit: &str, acquired_at: &str, observation: Value) -> Value {
    json!({
        "source_id": source.source_id, "revision": source.revision,
        "acquired_at": acquired_at, "unit": unit, "observation": observation
    })
}

fn cost(revision: i32, value: &str) -> Value {
    row(
        source(304, revision),
        "円",
        "2026-12-16T10:00:00+09:00",
        measured(value, "final"),
    )
}

fn reception(revision: i32, value: &str, finality: &str) -> Value {
    row(
        source(305, revision),
        "件",
        "2026-12-17T10:00:00+09:00",
        measured(value, finality),
    )
}

fn import(intake: &mut Intake, scope: WorkScope, rows: &[Value]) -> Receipt {
    let ids: Vec<Id> = rows
        .iter()
        .map(|row| from_value(row["source_id"].clone()).unwrap())
        .collect();
    let file = serde_json::to_vec(&json!({"scope": scope, "rows": rows})).unwrap();
    let receipt = intake.import(scope, &ids, &file).unwrap();
    assert!(receipt.absent.is_empty());
    receipt
}

fn submit(intake: &mut Intake, scope: WorkScope, row: Value, expected: Decision) -> Receipt {
    let receipt = import(intake, scope, &[row]);
    assert_eq!(receipt.rows, [expected]);
    receipt
}

fn initial(plan: &Plan, definitions: &[Definition; 2]) -> Intake {
    let mut intake = Intake::new(plan.scope, definitions).unwrap();
    assert_eq!(
        import(
            &mut intake,
            plan.scope,
            &[cost(1, "12000"), reception(1, "6", "provisional")]
        )
        .rows,
        [First, First]
    );
    intake
}

fn result(report: &Prepared) -> Value {
    to_value(&report.unit_cost).unwrap()["result"].clone()
}

fn calculated(yen: &str, finality: &str) -> Value {
    json!({"state": "calculated", "quotient_yen": yen, "remainder_yen": "0", "finality": finality})
}

fn assert_detail(
    detail: &Detail,
    source: SourceRef,
    locator: &Text,
    after: &Evidence,
    row: &Value,
) {
    assert_eq!(detail.evidence.source, source);
    assert_eq!(&detail.evidence.locator, locator);
    assert_eq!(detail.evidence.period, after.period);
    assert_eq!(detail.evidence.usage_terms, after.usage_terms);
    assert_eq!(
        to_value(detail.evidence.acquired_at).unwrap(),
        row["acquired_at"]
    );
    assert_eq!(
        to_value(&detail.content).unwrap(),
        json!({
            "subject_id": id(301), "reception_definition": RECEPTION,
            "unit": row["unit"], "observation": row["observation"]
        })
    );
}

#[test]
fn report_uses_current_versions_and_keeps_confirmed_details_after_corrections() {
    let initial_plan = plan(1);
    let mut intake = initial(&initial_plan, &definitions(&initial_plan));
    let scope = initial_plan.scope;
    let before = before();
    let provisional = compose(&intake, &initial_plan, &before).unwrap();
    assert_eq!(result(&provisional), calculated("2000", "provisional"));

    let mut confirmed_row = reception(2, "8", "final");
    submit(&mut intake, scope, confirmed_row.clone(), Updated);
    confirmed_row["acquired_at"] = json!("2026-12-19T10:00:00+09:00");
    submit(&mut intake, scope, confirmed_row, Replay);
    let confirmed_plan = plan(2);
    let confirmed = compose(&intake, &confirmed_plan, &before).unwrap();
    assert_eq!(
        to_value(&confirmed.comparison).unwrap(),
        json!({"events": "decreased", "receptions": "unchanged", "assessment": "check_measurement"})
    );
    let confirmed_sources = Sources {
        cost: source(304, 1),
        receptions: source(305, 2),
    };
    assert_eq!(confirmed.after.unit_cost_sources(), Some(confirmed_sources));
    assert_eq!(
        confirmed.after.period(),
        confirmed_plan.after.period.unwrap()
    );
    let aggregate = Target::Aggregate {
        id: confirmed_plan.after.source.source_id,
        revision: confirmed_plan.after.source.revision,
    };
    intake
        .track(
            scope,
            aggregate,
            &[confirmed_sources.cost, confirmed_sources.receptions],
        )
        .unwrap();

    let correction = submit(&mut intake, scope, reception(3, "5", "final"), Updated);
    assert_eq!(correction.recheck, [aggregate]);
    let corrected = compose(&intake, &plan(3), &before).unwrap();
    assert_eq!(result(&corrected), calculated("2400", "final"));
    assert_eq!(
        to_value(&corrected.comparison).unwrap(),
        json!({"events": "decreased", "receptions": "decreased", "assessment": "both_decreased_cause_unknown"})
    );

    submit(&mut intake, scope, cost(2, "12500"), Updated);
    let latest = compose(&intake, &plan(4), &before).unwrap();
    assert_eq!(result(&latest), calculated("2500", "final"));
    assert_eq!(
        latest.after.unit_cost_sources(),
        Some(Sources {
            cost: source(304, 2),
            receptions: source(305, 3)
        })
    );
    assert_eq!(
        to_value(&latest.comparison).unwrap(),
        to_value(&corrected.comparison).unwrap()
    );
    assert_eq!(result(&confirmed), calculated("1500", "final"));
    assert_detail(
        &confirmed.cost,
        confirmed_sources.cost,
        &confirmed_plan.cost_locator,
        &confirmed_plan.after,
        &cost(1, "12000"),
    );
    assert_detail(
        &confirmed.receptions,
        confirmed_sources.receptions,
        &confirmed_plan.receptions_locator,
        &confirmed_plan.after,
        &reception(2, "8", "final"),
    );
    let basis = to_value(&confirmed.unit_cost).unwrap();
    assert_eq!(
        basis["cost"],
        json!({"evidence": confirmed.cost.evidence, "content": confirmed.cost.content})
    );
    assert_eq!(
        basis["receptions"],
        json!({"evidence": confirmed.receptions.evidence, "content": confirmed.receptions.content})
    );
}

#[test]
fn report_waits_for_held_details_and_ignores_an_intermediate_late_version() {
    let initial_plan = plan(1);
    let before = before();
    let mut intake = initial(&initial_plan, &definitions(&initial_plan));
    assert!(compose(&intake, &initial_plan, &before).is_ok());
    let plan = plan(2);
    let mut wrong_unit = reception(3, "5", "final");
    wrong_unit["unit"] = json!("件／日");
    submit(&mut intake, plan.scope, wrong_unit, WrongUnit);
    submit(&mut intake, plan.scope, reception(2, "8", "final"), Late);
    assert!(compose(&intake, &plan, &before).is_err());
    submit(&mut intake, plan.scope, reception(3, "5", "final"), Updated);
    let ready = compose(&intake, &plan, &before).unwrap();
    assert_eq!(ready.receptions.evidence.source, source(305, 3));
    assert_eq!(result(&ready), calculated("2400", "final"));
}

#[test]
fn report_distinguishes_not_acquired_and_measured_zero() {
    let mut plan = plan(1);
    let mut intake = initial(&plan, &definitions(&plan));
    let before = before();
    let mut not_acquired = reception(2, "0", "final");
    not_acquired["observation"] = json!({"state": "not_acquired"});
    submit(&mut intake, plan.scope, not_acquired, Updated);
    let pending = compose(&intake, &plan, &before).unwrap();
    assert_eq!(result(&pending), json!({"state": "not_acquired"}));
    assert_eq!(
        to_value(&pending.after).unwrap()["receptions"],
        json!({"state": "not_acquired"})
    );
    assert_eq!(
        to_value(&pending.comparison).unwrap(),
        json!({"events": "decreased", "receptions": "unknown", "assessment": "pending"})
    );

    submit(&mut intake, plan.scope, reception(3, "0", "final"), Updated);
    plan.events = None;
    let zero = compose(&intake, &plan, &before).unwrap();
    assert_eq!(result(&zero), json!({"state": "zero_receptions"}));
    assert_eq!(
        to_value(&zero.after).unwrap()["receptions"],
        json!({"state": "measured", "value": "0"})
    );
    assert_eq!(
        to_value(&zero.comparison).unwrap(),
        json!({"events": "unknown", "receptions": "decreased", "assessment": "pending"})
    );
}

#[test]
fn report_rejects_empty_and_unusable_details() {
    let plan = plan(1);
    let before = before();
    let mut intake = Intake::new(plan.scope, &definitions(&plan)).unwrap();
    submit(
        &mut intake,
        plan.scope,
        reception(1, "6", "provisional"),
        First,
    );
    assert!(compose(&intake, &plan, &before).is_err());
    submit(&mut intake, plan.scope, cost(1, "12000"), First);
    assert!(compose(&intake, &plan, &before).is_ok());
    for (revision, observation) in [
        (2, json!({"state": "missing"})),
        (3, json!({"state": "failed"})),
        (
            4,
            json!({"state": "imputed", "value": "0", "finality": "provisional"}),
        ),
    ] {
        let mut row = cost(revision, "12000");
        row["observation"] = observation;
        submit(&mut intake, plan.scope, row, Updated);
        assert!(
            compose(&intake, &plan, &before).is_err(),
            "費用明細の版 {revision}"
        );
    }
}

#[test]
fn report_rejects_mismatched_work_definitions_and_comparison_inputs() {
    let mut plan = plan(1);
    let before = before();
    let [cost_def, receptions_def] = definitions(&plan);
    let intake = initial(&plan, &[cost_def, receptions_def]);
    assert!(compose(&intake, &plan, &before).is_ok());

    for (label, changed) in [
        (
            "対象",
            [
                Definition {
                    subject_id: id(319),
                    ..cost_def
                },
                receptions_def,
            ],
        ),
        (
            "利用条件",
            [
                cost_def,
                Definition {
                    usage_terms_id: id(319),
                    ..receptions_def
                },
            ],
        ),
        (
            "同じ時刻で異なる UTC オフセット",
            [
                cost_def,
                Definition {
                    period: period("2026-12-07T15:00:00Z", "2026-12-14T15:00:00Z", "+00:00"),
                    ..receptions_def
                },
            ],
        ),
    ] {
        let intake = initial(&plan, &changed);
        assert!(compose(&intake, &plan, &before).is_err(), "{label}");
    }
    let original_scope = plan.scope;
    for scope in [
        WorkScope {
            business_id: id(319),
            ..original_scope
        },
        WorkScope {
            work_id: id(319),
            ..original_scope
        },
    ] {
        plan.scope = scope;
        assert!(compose(&intake, &plan, &before).is_err());
    }
    plan.scope = WorkScope {
        purpose: Purpose::Sales,
        ..original_scope
    };
    let sales = initial(&plan, &[cost_def, receptions_def]);
    assert!(compose(&sales, &plan, &before).is_err());
    plan.scope = original_scope;

    plan.cost_id = id(305);
    assert!(
        compose(&intake, &plan, &before).is_err(),
        "明細の出典が同一"
    );
    plan.receptions_id = id(304);
    assert!(
        compose(&intake, &plan, &before).is_err(),
        "費用と受付の割当が逆"
    );
    plan.cost_id = id(304);
    plan.receptions_id = id(305);
    plan.after.source = source(304, 2);
    assert!(
        compose(&intake, &plan, &before).is_err(),
        "後期集計と明細の出典が同一"
    );

    plan.after.source = source(303, 1);
    let mut first = to_value(&before).unwrap();
    let mut overlapping = first.clone();
    overlapping["period"] = to_value(plan.after.period).unwrap();
    assert!(
        compose(&intake, &plan, &from_value(overlapping).unwrap()).is_err(),
        "前後期の重複"
    );
    first["unit_cost_sources"] = json!({"cost": source(304, 1), "receptions": source(305, 1)});
    assert!(
        compose(&intake, &plan, &from_value(first).unwrap()).is_err(),
        "前期の単価参照"
    );
}
