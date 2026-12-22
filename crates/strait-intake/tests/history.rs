use serde_json::{Value, json};
use strait_contract::{Finality::Final, Id, Purpose, Revision, SourceRef, Timestamp, WorkScope};
use strait_intake::{
    Current::{Available, Empty, Held},
    Decision::*,
    Definition, Entry, Error, Intake, Metric,
    Observation::{Measured, Missing},
    Receipt, Target, checkpoint, history,
};

const ACQUIRED: &str = "2026-12-20T10:00:00+09:00";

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

fn definition(source: u8, subject: u8, first_day: u8, next_day: u8) -> Definition {
    Definition {
        source_id: id(source),
        subject_id: id(subject),
        usage_terms_id: id(99),
        metric: Metric::Receptions,
        period: serde_json::from_value(json!({
            "start_at": format!("2026-11-{first_day:02}T00:00:00+09:00"),
            "end_at": format!("2026-11-{next_day:02}T00:00:00+09:00"),
            "time_zone": "+09:00"
        }))
        .unwrap(),
    }
}

fn row(definition: Definition, revision: i32, count: Option<u64>) -> Value {
    let observation = count.map_or_else(
        || json!({"state": "missing"}),
        |count| json!({"state": "measured", "value": count.to_string(), "finality": "final"}),
    );
    json!({
        "source_id": definition.source_id,
        "revision": revision,
        "acquired_at": ACQUIRED,
        "unit": definition.metric.unit(),
        "observation": observation
    })
}

fn file(scope: WorkScope, rows: &[Value]) -> Vec<u8> {
    serde_json::to_vec(&json!({"scope": scope, "rows": rows})).unwrap()
}

fn submit(intake: &mut Intake, expected: &[Definition], rows: &[Value]) -> Receipt {
    history::import(intake, scope(), expected, &file(scope(), rows)).unwrap()
}

fn source(definition: Definition, revision: i32) -> SourceRef {
    SourceRef {
        source_id: definition.source_id,
        revision: Revision::try_from(revision).unwrap(),
    }
}

fn entry(definition: Definition, revision: i32, count: u64) -> Entry {
    Entry {
        source: source(definition, revision),
        acquired_at: Timestamp::try_from(ACQUIRED.to_owned()).unwrap(),
        observation: Measured {
            value: count,
            finality: Final,
        },
    }
}

#[test]
fn imports_past_periods_and_preserves_other_periods_and_original_citations() {
    let early = definition(10, 3, 1, 2);
    let missing = definition(11, 3, 2, 3);
    let zero = definition(12, 3, 3, 4);
    let other = definition(13, 4, 1, 2);
    let plan = [zero, early, other, missing];
    let mut intake = Intake::new(scope(), &plan).unwrap();
    let rows = [
        row(missing, 1, None),
        row(early, 1, Some(6)),
        row(zero, 1, Some(0)),
        row(other, 1, Some(2)),
    ];
    assert_eq!(submit(&mut intake, &plan, &rows).rows, [First; 4]);

    let periods = history::current(&intake, scope(), &plan).unwrap();
    assert_eq!(
        periods.iter().map(|p| p.definition).collect::<Vec<_>>(),
        [early, other, missing, zero]
    );
    assert_eq!(periods[0].current, Available(entry(early, 1, 6)));
    assert_eq!(periods[1].current, Available(entry(other, 1, 2)));
    assert!(matches!(
        periods[2].current,
        Available(Entry {
            observation: Missing,
            ..
        })
    ));
    assert_eq!(periods[3].current, Available(entry(zero, 1, 0)));

    let original = source(early, 1);
    let report = Target::Report {
        id: id(5),
        revision: Revision::try_from(1).unwrap(),
    };
    intake.track(scope(), report, &[original]).unwrap();
    let receipt = submit(&mut intake, &[early], &[row(early, 3, Some(8))]);
    assert_eq!(receipt.rows, [Updated]);
    assert_eq!(receipt.recheck, [report]);

    assert_eq!(
        submit(&mut intake, &[early], &[row(early, 2, Some(5))]).rows,
        [Late]
    );
    assert_eq!(
        submit(&mut intake, &plan, &rows),
        Receipt {
            rows: vec![Replay; 4],
            absent: vec![],
            recheck: vec![],
        }
    );
    let current = history::current(&intake, scope(), &plan).unwrap();
    assert_eq!(current[0].current, Available(entry(early, 3, 8)));
    assert_eq!(current[1..], periods[1..]);
    assert_eq!(intake.cited(scope(), original).unwrap(), entry(early, 1, 6));
    assert_eq!(
        intake.cited(scope(), source(early, 2)).unwrap(),
        entry(early, 2, 5)
    );
}

#[test]
fn restores_holds_and_continues_generated_periods_like_an_uninterrupted_import() {
    let plan: [Definition; 12] =
        std::array::from_fn(|i| definition(20 + i as u8, 3, 1 + i as u8, 2 + i as u8));
    let initial = plan.map(|period| row(period, 1, Some(1)));
    let mut intake = Intake::new(scope(), &plan).unwrap();
    assert_eq!(
        submit(&mut intake, &plan[..6], &initial[..6]).rows,
        [First; 6]
    );

    let damaged = [plan[0], plan[1], plan[6]];
    let mut wrong_unit = row(plan[0], 2, Some(2));
    wrong_unit["unit"] = json!("件／日");
    let mut renamed = row(plan[1], 2, Some(2));
    let object = renamed.as_object_mut().unwrap();
    let reading = object.remove("observation").unwrap();
    object.insert("reading".into(), reading);
    assert_eq!(
        submit(
            &mut intake,
            &damaged,
            &[wrong_unit, renamed, initial[6].clone()]
        )
        .rows,
        [WrongUnit, Invalid, First]
    );

    let saved = checkpoint::save(&intake, scope(), &plan).unwrap();
    let mut restored = checkpoint::restore(scope(), &plan, &saved).unwrap();
    for state in [&mut intake, &mut restored] {
        assert_eq!(submit(state, &plan[..2], &initial[..2]).rows, [Replay; 2]);
        let periods = history::current(state, scope(), &plan).unwrap();
        for (period, &definition) in periods[..2].iter().zip(&plan) {
            assert_eq!(
                period.current,
                Held {
                    last: Some(source(definition, 1)),
                }
            );
        }
        assert_eq!(periods[6].current, Available(entry(plan[6], 1, 1)));
        assert_eq!(periods[7].current, Empty);
        assert_eq!(submit(state, &plan[7..], &initial[7..]).rows, [First; 5]);
        let correction = [row(plan[0], 2, Some(2)), row(plan[1], 2, Some(0))];
        assert_eq!(submit(state, &plan[..2], &correction).rows, [Updated; 2]);
        let periods = history::current(state, scope(), &plan).unwrap();
        assert_eq!(periods[0].current, Available(entry(plan[0], 2, 2)));
        assert_eq!(periods[1].current, Available(entry(plan[1], 2, 0)));
        assert_eq!(
            periods[2..]
                .iter()
                .filter(|p| matches!(p.current, Available(_)))
                .count(),
            10
        );
    }
    assert_eq!(
        checkpoint::save(&intake, scope(), &plan).unwrap(),
        checkpoint::save(&restored, scope(), &plan).unwrap()
    );
}

#[test]
fn rejects_mismatched_definitions_and_overlaps_without_mutation() {
    let baseline = definition(10, 3, 1, 3);
    let overlap = definition(11, 3, 2, 4);
    let adjacent = definition(12, 3, 4, 5);
    let changed = Definition {
        period: adjacent.period,
        ..baseline
    };
    let plan = [baseline, overlap, adjacent];
    let mut intake = Intake::new(scope(), &plan).unwrap();
    let bytes = file(scope(), &[row(baseline, 1, Some(6))]);
    let snapshot = checkpoint::save(&intake, scope(), &plan).unwrap();
    for expected in [&[][..], &[baseline], &[overlap], &[changed], &[adjacent; 2]] {
        assert_eq!(
            history::import(&mut intake, scope(), expected, &bytes),
            Err(Error::Plan)
        );
        assert_eq!(
            history::current(&intake, scope(), expected),
            Err(Error::Plan)
        );
    }

    let foreign = WorkScope {
        business_id: id(6),
        ..scope()
    };
    assert_eq!(
        history::import(&mut intake, foreign, &[adjacent], &bytes),
        Err(Error::Scope)
    );
    assert_eq!(
        history::current(&intake, foreign, &[adjacent]),
        Err(Error::Scope)
    );
    assert_eq!(
        history::import(
            &mut intake,
            scope(),
            &[adjacent],
            &file(foreign, &[row(adjacent, 1, Some(1))])
        ),
        Err(Error::Scope)
    );
    assert_eq!(checkpoint::save(&intake, scope(), &plan).unwrap(), snapshot);

    let receipt = submit(
        &mut intake,
        &[adjacent],
        &[row(adjacent, 1, Some(1)), row(baseline, 1, Some(6))],
    );
    assert_eq!(receipt.rows, [First, Unexpected]);
    let periods = history::current(&intake, scope(), &[adjacent]).unwrap();
    assert_eq!(periods.len(), 1);
    assert_eq!(periods[0].current, Available(entry(adjacent, 1, 1)));
    assert_eq!(intake.current(scope(), baseline.source_id), Ok(Empty));
}

#[test]
fn restores_47_regions_across_20_days_without_losing_counts_or_versions() {
    let plan: Vec<Definition> = (0..940)
        .map(|i| Definition {
            source_id: Id::try_from(format!("20000000-0000-0000-0000-{:012}", 1000 + i)).unwrap(),
            ..definition(
                10,
                3 + (i % 47) as u8,
                1 + (i / 47) as u8,
                2 + (i / 47) as u8,
            )
        })
        .collect();
    let initial: Vec<Value> = plan
        .iter()
        .enumerate()
        .map(|(i, &period)| {
            let region = i % 47;
            let count = match region {
                0 => Some(0),
                1 => None,
                _ => Some((region + i / 47) as u64),
            };
            row(period, 1, count)
        })
        .collect();
    let mut uninterrupted = Intake::new(scope(), &plan).unwrap();
    assert_eq!(
        submit(&mut uninterrupted, &plan[..470], &initial[..470]).rows,
        vec![First; 470]
    );
    let saved = checkpoint::save(&uninterrupted, scope(), &plan).unwrap();
    let mut restored = checkpoint::restore(scope(), &plan, &saved).unwrap();

    for state in [&mut uninterrupted, &mut restored] {
        assert_eq!(
            submit(state, &plan[..470], &initial[..470]).rows,
            vec![Replay; 470]
        );
        assert_eq!(
            submit(state, &plan[470..], &initial[470..]).rows,
            vec![First; 470]
        );
        let indices = [2, 202, 939];
        let corrected: Vec<Definition> = indices.iter().map(|&i| plan[i]).collect();
        let corrections: Vec<Value> = corrected
            .iter()
            .enumerate()
            .map(|(i, &period)| row(period, 2, Some(900 + i as u64)))
            .collect();
        assert_eq!(submit(state, &corrected, &corrections).rows, [Updated; 3]);
        assert_eq!(submit(state, &plan, &initial).rows, vec![Replay; 940]);

        let periods = history::current(state, scope(), &plan).unwrap();
        assert_eq!(periods.len(), 940);
        let mut missing = 0;
        let mut zero = 0;
        let mut total = 0;
        for (i, period) in periods.iter().enumerate() {
            assert_eq!(period.definition, plan[i]);
            if i % 47 == 1 {
                missing += 1;
                let missing_entry = Entry {
                    observation: Missing,
                    ..entry(plan[i], 1, 0)
                };
                assert_eq!(period.current, Available(missing_entry));
            } else {
                let (revision, count) = match i {
                    2 => (2, 900),
                    202 => (2, 901),
                    939 => (2, 902),
                    i if i % 47 == 0 => (1, 0),
                    _ => (1, (i % 47 + i / 47) as u64),
                };
                if count == 0 {
                    zero += 1;
                }
                total += count;
                assert_eq!(period.current, Available(entry(plan[i], revision, count)));
            }
        }
        assert_eq!((missing, zero, total), (20, 20, 32768));
        for (index, original) in [(2, 2), (202, 18), (939, 65)] {
            assert_eq!(
                state.cited(scope(), source(plan[index], 1)).unwrap(),
                entry(plan[index], 1, original)
            );
        }
    }
    assert_eq!(
        checkpoint::save(&uninterrupted, scope(), &plan).unwrap(),
        checkpoint::save(&restored, scope(), &plan).unwrap()
    );
}
