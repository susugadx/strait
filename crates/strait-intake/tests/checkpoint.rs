use serde_json::{Value, json};
use strait_contract::{Finality::*, Id, Purpose, Revision, SourceRef, WorkScope};
use strait_intake::{
    Current,
    Decision::*,
    Definition, Entry, Error, Intake, Metric, Observation, Receipt, Target,
    checkpoint::{restore, save},
};

const INITIAL: &[u8] = include_bytes!("initial.json");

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

fn plan() -> [Definition; 2] {
    let cost = Definition {
        source_id: id(3),
        metric: Metric::Cost,
        subject_id: id(5),
        usage_terms_id: id(6),
        period: serde_json::from_value(json!({
            "start_at":"2026-12-01T00:00:00+09:00",
            "end_at":"2026-12-08T00:00:00+09:00",
            "time_zone":"+09:00"
        }))
        .unwrap(),
    };
    [
        cost,
        Definition {
            source_id: id(4),
            metric: Metric::Receptions,
            ..cost
        },
    ]
}

fn initial() -> Intake {
    let mut intake = Intake::new(scope(), &plan()).unwrap();
    assert_eq!(
        intake
            .import(scope(), &[id(3), id(4)], INITIAL)
            .unwrap()
            .rows,
        [First, First]
    );
    intake
}

fn resume(intake: &Intake) -> Intake {
    let [cost, count] = plan();
    let bytes = save(intake, scope(), &[count, cost]).unwrap();
    let restored = restore(scope(), &plan(), &bytes).unwrap();
    assert_eq!(save(&restored, scope(), &plan()).unwrap(), bytes);
    restored
}

fn source(n: u8, revision: i32) -> SourceRef {
    SourceRef {
        source_id: id(n),
        revision: Revision::try_from(revision).unwrap(),
    }
}

fn report(n: u8) -> Target {
    Target::Report {
        id: id(n),
        revision: Revision::try_from(1).unwrap(),
    }
}

fn count(revision: i32, value: u64) -> Value {
    json!({"source_id":id(4), "revision":revision,"unit":"件",
        "acquired_at":"2026-12-09T10:00:00+09:00",
        "observation":{"state":"measured","value":value.to_string(),"finality":"final"}})
}

fn submit(intake: &mut Intake, row: Value) -> Receipt {
    let bytes = serde_json::to_vec(&json!({"scope":scope(), "rows":[row]})).unwrap();
    intake.import(scope(), &[id(4)], &bytes).unwrap()
}

fn current(intake: &Intake, n: u8) -> Entry {
    let Current::Available(entry) = intake.current(scope(), id(n)).unwrap() else {
        panic!("明細が利用できない");
    };
    entry
}

#[test]
fn acquisition_time_must_be_readable_in_utc_on_import_and_restore() {
    for (outside, boundary) in [
        ("0001-01-01T00:00:00+09:00", "0001-01-01T09:00:00+09:00"),
        (
            "9999-12-31T23:59:59-01:00",
            "9999-12-31T22:59:59.999999-01:00",
        ),
    ] {
        let mut intake = Intake::new(scope(), &plan()).unwrap();
        let mut file: Value = serde_json::from_slice(INITIAL).unwrap();
        file["rows"][1]["acquired_at"] = json!(outside);
        let receipt = intake
            .import(
                scope(),
                &[id(3), id(4)],
                &serde_json::to_vec(&file).unwrap(),
            )
            .unwrap();
        assert_eq!(receipt.rows, [First, Invalid]);
        let mut intake = resume(&intake);
        assert_eq!(current(&intake, 3).source, source(3, 1));
        assert!(matches!(
            intake.current(scope(), id(4)),
            Ok(Current::Held { last: None })
        ));

        let mut fixed = file["rows"][1].take();
        fixed["acquired_at"] = json!(boundary);
        assert_eq!(submit(&mut intake, fixed).rows, [First]);
        let restored = resume(&intake);
        let saved = String::from_utf8(save(&restored, scope(), &plan()).unwrap()).unwrap();
        assert!(saved.contains(boundary));
        let invalid = saved.replace(boundary, outside);
        assert!(matches!(
            restore(scope(), &plan(), invalid.as_bytes()),
            Err(Error::Format)
        ));
    }
}

#[test]
fn corrections_keep_originals_and_consume_each_sources_citations_in_order() {
    let mut intake = resume(&initial());
    let cost = current(&intake, 3);
    assert_eq!(
        cost.observation,
        Observation::Measured {
            value: 12000,
            finality: Final
        }
    );
    assert_eq!(
        current(&intake, 4).observation,
        Observation::Measured {
            value: 6,
            finality: Provisional
        }
    );
    intake.track(scope(), report(9), &[source(4, 1)]).unwrap();
    let confirmed = submit(&mut resume(&intake), count(2, 8));
    assert_eq!(confirmed.recheck, [report(9)]);
    assert_eq!(submit(&mut intake, count(2, 8)), confirmed);
    let original = current(&intake, 4);
    assert_eq!(
        original.observation,
        Observation::Measured {
            value: 8,
            finality: Final
        }
    );
    let total = Target::Aggregate {
        id: id(8),
        revision: original.source.revision,
    };
    let refs = [original.source, cost.source];
    intake.track(scope(), total, &refs).unwrap();
    intake
        .track(scope(), report(7), &[original.source])
        .unwrap();
    intake.track(scope(), report(6), &[cost.source]).unwrap();

    let mut intake = resume(&intake);
    intake.track(scope(), report(9), &[source(4, 1)]).unwrap();
    assert_eq!(
        submit(&mut intake, count(3, 5)),
        Receipt {
            rows: vec![Updated],
            absent: vec![],
            recheck: vec![total, report(7)]
        }
    );
    let corrected = current(&intake, 4);
    assert_eq!(
        corrected.observation,
        Observation::Measured {
            value: 5,
            finality: Final
        }
    );
    let mut intake = resume(&intake);
    assert_eq!(intake.cited(scope(), original.source), Ok(original));
    assert_eq!(
        intake.track(scope(), total, &[corrected.source]),
        Err(Error::Citation)
    );
    intake
        .track(scope(), total, &[cost.source, original.source])
        .unwrap();
    let mut retry = count(3, 5);
    retry["acquired_at"] = json!("2026-12-10T12:00:00Z");
    assert_eq!(submit(&mut intake, retry).rows, [Replay]);
    assert_eq!(current(&resume(&intake), 4), corrected);
    assert!(submit(&mut intake, count(4, 6)).recheck.is_empty());

    let mut file: Value = serde_json::from_slice(INITIAL).unwrap();
    file["rows"][0]["revision"] = json!(2);
    file["rows"][1] = count(5, 7);
    intake
        .track(scope(), report(5), &[cost.source, source(4, 4)])
        .unwrap();
    let receipt = resume(&intake)
        .import(
            scope(),
            &[id(4), id(3)],
            &serde_json::to_vec(&file).unwrap(),
        )
        .unwrap();
    assert_eq!(receipt.recheck, [total, report(6), report(5)]);
}

#[test]
fn late_arrivals_and_holds_survive_in_both_orders() {
    let mut intake = initial();
    assert_eq!(submit(&mut intake, count(3, 5)).rows, [Updated]);
    let mut intake = resume(&intake);
    assert_eq!(submit(&mut intake, count(2, 8)).rows, [Late]);
    intake
        .track(scope(), report(7), &[source(4, 1), source(4, 2)])
        .unwrap();
    let mut intake = resume(&intake);
    assert_eq!(current(&intake, 4).source, source(4, 3));
    assert_eq!(submit(&mut intake, count(2, 8)).rows, [Replay]);
    assert_eq!(submit(&mut intake, count(3, 998877)).rows, [Conflict]);
    let bytes = save(&intake, scope(), &plan()).unwrap();
    assert!(!String::from_utf8(bytes).unwrap().contains("998877"));
    let mut intake = resume(&intake);
    assert_eq!(
        intake.current(scope(), id(4)),
        Ok(Current::Held {
            last: Some(source(4, 3))
        })
    );
    assert_eq!(submit(&mut intake, count(3, 5)).rows, [Replay]);
    assert_eq!(current(&resume(&intake), 4).source, source(4, 3));
    assert_eq!(submit(&mut intake, count(4, 6)).recheck, [report(7)]);
    assert!(submit(&mut resume(&intake), count(5, 7)).recheck.is_empty());
}

#[test]
fn unknown_floor_without_a_head_and_high_floor_with_or_without_a_head() {
    let empty = Intake::new(scope(), &plan()).unwrap();
    let mut held = resume(&empty);
    assert_eq!(held.current(scope(), id(4)), Ok(Current::Empty));
    let absent = serde_json::to_vec(&json!({"scope":scope(),"rows":[]})).unwrap();
    held.import(scope(), &[id(4)], &absent).unwrap();
    let mut held = resume(&held);
    assert_eq!(
        held.current(scope(), id(4)),
        Ok(Current::Held { last: None })
    );
    assert_eq!(submit(&mut held, count(1, 0)).rows, [First]);

    for (mut intake, last, decision) in [
        (empty, None, First),
        (initial(), Some(source(4, 1)), Updated),
    ] {
        let mut bad = count(4, 998877);
        bad["unit"] = json!("架空単位");
        assert_eq!(submit(&mut intake, bad).rows, [WrongUnit]);
        let bytes = String::from_utf8(save(&intake, scope(), &plan()).unwrap()).unwrap();
        assert!(!bytes.contains("架空単位") && !bytes.contains("998877"));
        let mut intake = resume(&intake);
        assert_eq!(submit(&mut intake, count(3, 5)).rows, [Late]);
        intake.track(scope(), report(7), &[source(4, 3)]).unwrap();
        let mut intake = resume(&intake);
        assert_eq!(submit(&mut intake, count(2, 8)).rows, [Late]);
        assert_eq!(submit(&mut intake, count(3, 5)).rows, [Replay]);
        if last.is_some() {
            assert_eq!(
                intake
                    .import(scope(), &[id(3), id(4)], INITIAL)
                    .unwrap()
                    .rows,
                [Replay, Replay]
            );
        }
        let mut intake = resume(&intake);
        assert_eq!(intake.current(scope(), id(4)), Ok(Current::Held { last }));
        assert_eq!(
            submit(&mut intake, count(4, 7)),
            Receipt {
                rows: vec![decision],
                absent: vec![],
                recheck: vec![report(7)]
            }
        );
        assert!(submit(&mut resume(&intake), count(5, 6)).recheck.is_empty());
    }
}

#[test]
fn observations_include_unsigned_limits_and_non_numeric_states() {
    let mut intake = initial();
    let mut row = count(i32::MAX, u64::MAX);
    for (n, state) in ["missing", "not_acquired", "failed", "imputed", "measured"]
        .into_iter()
        .enumerate()
    {
        let mut input = row.clone();
        input["revision"] = json!(i32::MAX - 4 + n as i32);
        if n < 3 {
            input["observation"] = json!({"state":state});
        } else {
            input["observation"]["state"] = json!(state);
        }
        assert_eq!(submit(&mut intake, input).rows, [Updated]);
        let entry = current(&intake, 4);
        intake = resume(&intake);
        assert_eq!(current(&intake, 4), entry);
    }
    row["acquired_at"] = json!("2026-12-11T00:00:00Z");
    assert_eq!(submit(&mut intake, row).rows, [Replay]);
}

#[test]
fn save_and_restore_require_the_current_scope_and_complete_definitions() {
    let intake = initial();
    let bytes = save(&intake, scope(), &plan()).unwrap();
    for other in [
        WorkScope {
            business_id: id(9),
            ..scope()
        },
        WorkScope {
            work_id: id(9),
            ..scope()
        },
        WorkScope {
            purpose: Purpose::Sales,
            ..scope()
        },
    ] {
        assert_eq!(save(&intake, other, &plan()), Err(Error::Scope));
        assert!(matches!(restore(other, &plan(), &bytes), Err(Error::Scope)));
    }
    let [cost, count] = plan();
    let mut changed = serde_json::to_value(count.period).unwrap();
    changed["end_at"] = json!("2026-12-09T00:00:00+09:00");
    for other in [
        vec![cost],
        vec![cost, cost],
        vec![
            cost,
            Definition {
                source_id: id(9),
                ..count
            },
        ],
        vec![
            cost,
            Definition {
                subject_id: id(9),
                ..count
            },
        ],
        vec![
            cost,
            Definition {
                usage_terms_id: id(9),
                ..count
            },
        ],
        vec![
            cost,
            Definition {
                metric: Metric::Cost,
                ..count
            },
        ],
        vec![
            cost,
            Definition {
                period: serde_json::from_value(changed).unwrap(),
                ..count
            },
        ],
    ] {
        assert_eq!(save(&intake, scope(), &other), Err(Error::Plan));
        assert!(matches!(restore(scope(), &other, &bytes), Err(Error::Plan)));
    }
}

#[test]
fn invalid_state_is_rejected_even_with_the_right_plan() {
    let mut intake = initial();
    intake.track(scope(), report(7), &[source(4, 1)]).unwrap();
    let saved = String::from_utf8(save(&intake, scope(), &plan()).unwrap()).unwrap();
    assert!(restore(scope(), &plan(), saved.as_bytes()).is_ok());
    for (from, to) in [
        (r#""format":1"#, r#""format":2"#),
        (r#""head":1"#, r#""head":2"#),
        (r#""head":1"#, r#""head":null"#),
        (r#""held_until":null"#, r#""held_until":0"#),
        (r#""held_until":null,"#, ""),
        (r#""first_pending":0"#, r#""first_pending":null"#),
        (r#""first_pending":0"#, r#""first_pending":1"#),
        (r#""first_pending":null"#, r#""first_pending":0"#),
        (r#""revision":1}]}]}"#, r#""revision":2}]}]}"#),
        (r#""format":1"#, r#""format":1,"extra":1"#),
        (r#""format":1"#, r#""format":1,"format":1"#),
    ] {
        let changed = saved.replacen(from, to, 1);
        assert_ne!(changed, saved);
        assert!(restore(scope(), &plan(), changed.as_bytes()).is_err());
    }
}
