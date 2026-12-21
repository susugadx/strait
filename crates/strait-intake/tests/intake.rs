use serde_json::{Value, json};
use strait_contract::{
    Finality::{self, Final, Provisional},
    Id, Purpose, Revision, SourceRef, WorkScope,
};
use strait_intake::{
    Current, Decision::*, Definition, Entry, Error, Intake, MAX_ROWS, Metric, Observation, Receipt,
    Target,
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

fn source(n: u8, revision: i32) -> SourceRef {
    SourceRef {
        source_id: id(n),
        revision: Revision::try_from(revision).unwrap(),
    }
}

fn definition(n: u8, metric: Metric) -> Definition {
    Definition {
        source_id: id(n),
        metric,
        subject_id: id(5),
        usage_terms_id: id(6),
        period: serde_json::from_value(json!({
            "start_at":"2026-12-01T00:00:00+09:00",
            "end_at":"2026-12-08T00:00:00+09:00",
            "time_zone":"+09:00"
        }))
        .unwrap(),
    }
}

fn empty() -> Intake {
    Intake::new(
        scope(),
        &[
            definition(3, Metric::Cost),
            definition(4, Metric::Receptions),
        ],
    )
    .unwrap()
}

fn initial() -> Intake {
    let mut intake = empty();
    assert_eq!(
        intake.import(scope(), &[id(3), id(4)], INITIAL).unwrap(),
        Receipt {
            rows: vec![First, First],
            absent: vec![],
            recheck: vec![]
        }
    );
    intake
}

fn count(revision: i32, value: u64) -> Value {
    json!({"source_id":id(4), "revision":revision,"unit":"件",
        "acquired_at":"2026-12-09T10:00:00+09:00",
        "observation":{"state":"measured","value":value.to_string(),"finality":"final"}})
}

fn file(rows: Value) -> Vec<u8> {
    serde_json::to_vec(&json!({"scope":scope(), "rows":rows})).unwrap()
}

fn submit(intake: &mut Intake, row: Value) -> Receipt {
    intake
        .import(scope(), &[id(4)], &file(json!([row])))
        .unwrap()
}

fn current(intake: &Intake, n: u8) -> Entry {
    let Current::Available(entry) = intake.current(scope(), id(n)).unwrap() else {
        panic!("明細が利用できない");
    };
    entry
}

fn measured(value: u64, finality: Finality) -> Observation {
    Observation::Measured { value, finality }
}

#[test]
fn corrections_keep_citations_and_recheck_only_affected_versions() {
    let mut intake = initial();
    assert_eq!(
        intake.definition(scope(), id(4)),
        Ok(definition(4, Metric::Receptions))
    );
    let cost = current(&intake, 3);
    assert_eq!(cost.observation, measured(12000, Final));
    assert_eq!(current(&intake, 4).observation, measured(6, Provisional));
    let v1 = source(4, 1);
    let v2 = source(4, 2);
    let v3 = source(4, 3);
    let report = |revision| Target::Report {
        id: id(7),
        revision,
    };
    let total = Target::Aggregate {
        id: id(8),
        revision: v1.revision,
    };
    intake.track(scope(), report(v1.revision), &[v1]).unwrap();
    let confirmed = submit(&mut intake, count(2, 8));
    assert_eq!(confirmed.rows, [Updated]);
    assert_eq!(confirmed.recheck, [report(v1.revision)]);
    let saved = current(&intake, 4);
    assert_eq!((saved.source, saved.observation), (v2, measured(8, Final)));
    intake.track(scope(), total, &[cost.source, v2]).unwrap();
    intake.track(scope(), report(v2.revision), &[v2]).unwrap();
    intake
        .track(scope(), report(v3.revision), &[cost.source])
        .unwrap();
    let correction = submit(&mut intake, count(3, 5));
    assert_eq!(correction.rows, [Updated]);
    assert_eq!(correction.recheck, [total, report(v2.revision)]);
    assert_eq!(current(&intake, 4).observation, measured(5, Final));
    assert_eq!(
        intake.import(scope(), &[id(3), id(4)], INITIAL).unwrap(),
        Receipt {
            rows: vec![Replay, Replay],
            absent: vec![],
            recheck: vec![]
        }
    );
    let original = current(&intake, 4);
    let mut retry = count(3, 5);
    retry["acquired_at"] = json!("2026-12-10T00:00:00Z");
    assert_eq!(submit(&mut intake, retry).rows, [Replay]);
    assert_eq!(current(&intake, 4), original);
    assert!(!original.is_older_than(original.acquired_at));
    assert!(original.is_older_than("2026-12-09T01:00:01Z".to_string().try_into().unwrap()));
    assert_eq!(
        submit(&mut intake, count(3, 99)),
        Receipt {
            rows: vec![Conflict],
            absent: vec![],
            recheck: vec![]
        }
    );
    assert_eq!(
        intake.current(scope(), id(4)),
        Ok(Current::Held { last: Some(v3) })
    );
    assert_eq!(intake.cited(scope(), v3), Ok(original));
    assert_eq!(intake.cited(scope(), v2), Ok(saved));
    assert_eq!(submit(&mut intake, count(3, 5)).rows, [Replay]);
    assert_eq!(current(&intake, 4), original);
}

#[test]
fn old_revisions_do_not_replace_or_block_a_newer_one() {
    let mut intake = empty();
    assert_eq!(submit(&mut intake, count(3, 5)).rows, [First]);
    assert_eq!(submit(&mut intake, count(2, 8)).rows, [Late]);
    assert_eq!(submit(&mut intake, count(2, 99)).rows, [Conflict]);
    assert_eq!(submit(&mut intake, count(2, 8)).rows, [Replay]);
    assert_eq!(
        intake.cited(scope(), source(4, 2)).unwrap().observation,
        measured(8, Final)
    );
    assert_eq!(current(&intake, 4).source, source(4, 3));
    let mut changed = count(3, 5);
    changed["observation"]["finality"] = json!("provisional");
    assert_eq!(submit(&mut intake, changed).rows, [Conflict]);
    assert_eq!(
        intake.cited(scope(), source(4, 3)).unwrap().observation,
        measured(5, Final)
    );
}

#[test]
fn late_citations_trigger_once_per_source_after_registration() {
    let mut intake = initial();
    let report = |n| Target::Report {
        id: id(n),
        revision: source(4, 1).revision,
    };
    let old = source(4, 1);
    let late = source(4, 2);
    let cost = source(3, 1);
    intake.track(scope(), report(7), &[old]).unwrap();
    assert_eq!(submit(&mut intake, count(3, 5)).recheck, [report(7)]);
    assert_eq!(submit(&mut intake, count(2, 8)).rows, [Late]);
    intake
        .track(scope(), report(8), &[late, old, cost])
        .unwrap();
    intake.track(scope(), report(9), &[cost]).unwrap();
    intake.track(scope(), report(7), &[old]).unwrap();
    assert!(submit(&mut intake, count(3, 5)).recheck.is_empty());
    assert_eq!(submit(&mut intake, count(4, 7)).recheck, [report(8)]);
    assert_eq!(
        intake.cited(scope(), late).unwrap().observation,
        measured(8, Final)
    );
    assert!(submit(&mut intake, count(5, 8)).recheck.is_empty());
    let mut rows: Value = serde_json::from_slice(INITIAL).unwrap();
    rows["rows"][0]["revision"] = json!(2);
    let bytes = serde_json::to_vec(&rows).unwrap();
    assert_eq!(
        intake.import(scope(), &[id(3)], &bytes).unwrap().recheck,
        [report(8), report(9)]
    );
}

#[test]
fn citation_while_held_is_rechecked_on_first_current_version() {
    let mut intake = empty();
    let mut invalid = count(3, 5);
    invalid["unit"] = json!("件／日");
    assert_eq!(submit(&mut intake, invalid).rows, [WrongUnit]);
    assert_eq!(submit(&mut intake, count(2, 8)).rows, [Late]);
    let late = source(4, 2);
    let target = Target::Aggregate {
        id: id(7),
        revision: late.revision,
    };
    intake.track(scope(), target, &[late]).unwrap();
    assert!(submit(&mut intake, count(2, 8)).recheck.is_empty());
    assert_eq!(submit(&mut intake, count(3, 5)).recheck, [target]);
}

#[test]
fn holds_survive_older_replays_and_intermediate_late_data() {
    let mut intake = initial();
    let mut bad = count(4, 5);
    bad["unit"] = json!("件／日");
    assert_eq!(submit(&mut intake, bad).rows, [WrongUnit]);
    assert_eq!(intake.cited(scope(), source(4, 4)), Err(Error::Citation));
    assert_eq!(submit(&mut intake, count(2, 8)).rows, [Late]);
    assert_eq!(
        intake
            .import(scope(), &[id(3), id(4)], INITIAL)
            .unwrap()
            .rows,
        [Replay, Replay]
    );
    assert_eq!(
        intake.current(scope(), id(4)),
        Ok(Current::Held {
            last: Some(source(4, 1))
        })
    );
    assert_eq!(submit(&mut intake, count(4, 5)).rows, [Updated]);
    assert_eq!(current(&intake, 4).observation, measured(5, Final));
}

#[test]
fn absences_and_duplicates_are_isolated_before_any_row_wins() {
    for pair in [
        [count(2, 8), count(3, 5)],
        [count(3, 5), count(2, 8)],
        [count(3, 5), count(3, 5)],
    ] {
        let mut intake = empty();
        let cost = &serde_json::from_slice::<Value>(INITIAL).unwrap()["rows"][0];
        let rows = file(json!([pair[0], cost, pair[1]]));
        let receipt = intake.import(scope(), &[id(3), id(4)], &rows).unwrap();
        assert_eq!(receipt.rows, [Duplicate, First, Duplicate]);
        assert_eq!(current(&intake, 3).observation, measured(12000, Final));
        assert_eq!(intake.cited(scope(), source(4, 3)), Err(Error::Citation));
        assert_eq!(submit(&mut intake, count(2, 8)).rows, [Late]);
        assert_eq!(
            intake.current(scope(), id(4)),
            Ok(Current::Held { last: None })
        );
        let receipt = intake
            .import(scope(), &[id(3), id(4)], &file(json!([count(3, 5)])))
            .unwrap();
        assert_eq!(receipt.absent, [id(3)]);
        assert_eq!(
            intake.current(scope(), id(3)),
            Ok(Current::Held {
                last: Some(source(3, 1))
            })
        );
        assert_eq!(current(&intake, 4).observation, measured(5, Final));
    }
}

#[test]
fn recorded_states_do_not_substitute_for_each_other() {
    let mut intake = initial();
    for (i, (input, expected)) in [
        (
            json!({"state":"measured","value":"0","finality":"final"}),
            measured(0, Final),
        ),
        (json!({"state":"missing"}), Observation::Missing),
        (json!({"state":"not_acquired"}), Observation::NotAcquired),
        (json!({"state":"failed"}), Observation::Failed),
        (
            json!({"state":"imputed","value":"0","finality":"provisional"}),
            Observation::Imputed {
                value: 0,
                finality: Provisional,
            },
        ),
    ]
    .into_iter()
    .enumerate()
    {
        let mut row = count(i as i32 + 2, 0);
        row["observation"] = input;
        assert_eq!(submit(&mut intake, row).rows, [Updated]);
        assert_eq!(current(&intake, 4).observation, expected);
    }
}

#[test]
fn scope_is_checked_on_input_and_each_history_operation() {
    let mut intake = initial();
    let version = source(4, 1);
    let report = Target::Report {
        id: id(7),
        revision: version.revision,
    };
    for other in [
        WorkScope {
            business_id: id(10),
            ..scope()
        },
        WorkScope {
            purpose: Purpose::Sales,
            ..scope()
        },
        WorkScope {
            work_id: id(11),
            ..scope()
        },
    ] {
        let foreign = serde_json::to_vec(&json!({"scope":other,"rows":[count(2,8)]})).unwrap();
        assert_eq!(
            intake.import(scope(), &[id(4)], &foreign),
            Err(Error::Scope)
        );
        assert_eq!(intake.import(other, &[id(4)], &foreign), Err(Error::Scope));
        assert_eq!(intake.cited(other, version), Err(Error::Scope));
        assert_eq!(intake.current(other, id(4)), Err(Error::Scope));
        assert_eq!(intake.definition(other, id(4)), Err(Error::Scope));
        assert_eq!(intake.track(other, report, &[version]), Err(Error::Scope));
    }
    assert_eq!(current(&intake, 4).source, version);
    let mut untrusted = count(2, 8);
    untrusted["source_id"] = json!(id(99));
    let result = intake
        .import(scope(), &[id(4)], &file(json!([untrusted, count(2, 8)])))
        .unwrap();
    assert_eq!(
        result,
        Receipt {
            rows: vec![Unexpected, Updated],
            absent: vec![],
            recheck: vec![]
        }
    );
    assert_eq!(
        intake.import(scope(), &[id(3)], INITIAL).unwrap().rows,
        [Replay, Unexpected]
    );
    assert_eq!(current(&intake, 4).source, source(4, 2));
}

#[test]
fn plans_and_citations_reject_ambiguous_or_incomplete_references() {
    let mut intake = initial();
    let def = definition(4, Metric::Receptions);
    assert!(matches!(
        Intake::new(scope(), &[def, def]),
        Err(Error::Plan)
    ));
    assert!(matches!(Intake::new(scope(), &[]), Err(Error::Plan)));
    for expected in [vec![], vec![id(4), id(4)], vec![id(99)]] {
        assert_eq!(intake.import(scope(), &expected, INITIAL), Err(Error::Plan));
    }
    let v = source(4, 1);
    let cost = source(3, 1);
    let target = Target::Aggregate {
        id: id(7),
        revision: v.revision,
    };
    for refs in [vec![], vec![v, v], vec![source(4, 2)], vec![source(99, 1)]] {
        assert_eq!(intake.track(scope(), target, &refs), Err(Error::Citation));
    }
    intake.track(scope(), target, &[v, cost]).unwrap();
    intake.track(scope(), target, &[cost, v]).unwrap();
    assert_eq!(intake.track(scope(), target, &[cost]), Err(Error::Citation));
    let mut rows: Value = serde_json::from_slice(INITIAL).unwrap();
    rows["rows"][0]["revision"] = json!(2);
    rows["rows"][1] = count(2, 8);
    assert_eq!(
        intake
            .import(
                scope(),
                &[id(3), id(4)],
                &serde_json::to_vec(&rows).unwrap()
            )
            .unwrap()
            .recheck,
        [target]
    );
}

#[test]
fn invalid_shapes_and_duplicate_fields_do_not_discard_valid_siblings() {
    let good = r#"{"state":"measured","value":"6","finality":"provisional"}"#;
    let sample = std::str::from_utf8(INITIAL).unwrap();
    for bad in [
        r#"{"state":"measured","value":"6","value":"7","finality":"provisional"}"#,
        r#"{"state":"measured","state":"missing"}"#,
        r#"{"state":"missing","value":"0"}"#,
        r#"{"state":"measured","value":"01","finality":"final"}"#,
        r#"{"state":"measured","value":"18446744073709551616","finality":"final"}"#,
        r#"{"state":"measured","value":6,"finality":"final"}"#,
        r#"{"state":"measured","value":"6","finality":{"final":null}}"#,
        r#"{"state":"measured","value":"6"}"#,
        r#"{"state":"not_acquired","extra":"sensitive-example"}"#,
        r#"["measured","6","final"]"#,
    ] {
        let mut intake = empty();
        let raw = sample.replace(good, bad);
        assert_eq!(
            intake
                .import(scope(), &[id(3), id(4)], raw.as_bytes())
                .unwrap(),
            Receipt {
                rows: vec![First, Invalid],
                absent: vec![],
                recheck: vec![]
            }
        );
        assert_eq!(
            intake.current(scope(), id(4)),
            Ok(Current::Held { last: None })
        );
        assert_eq!(current(&intake, 3).observation, measured(12000, Final));
    }
    for bad in [
        r#""unit":"件","unit":"件""#,
        r#""unit":"件","revision":2"#,
        r#""unit":"件","scope":"sensitive-example""#,
    ] {
        let raw = sample.replace(r#""unit": "件""#, bad);
        assert_eq!(
            empty()
                .import(scope(), &[id(3), id(4)], raw.as_bytes())
                .unwrap()
                .rows,
            [First, Invalid]
        );
    }
}

#[test]
fn invalid_files_or_limits_are_atomic() {
    let mut intake = initial();
    let raw = std::str::from_utf8(INITIAL).unwrap();
    for bytes in [
        vec![0xff],
        b"[]".to_vec(),
        raw.replace(r#""rows":"#, r#""rows":[],"rows":"#)
            .into_bytes(),
        raw.replace(r#""scope":"#, r#""extra":"sensitive-example","scope":"#)
            .into_bytes(),
        raw.replace(r#""business_id":"#, r#""purpose":"sales","business_id":"#)
            .into_bytes(),
        raw.replace(r#""scope":"#, r#""scope":[],"other":"#)
            .into_bytes(),
        raw.trim_end().trim_end_matches('}').as_bytes().to_vec(),
    ] {
        assert_eq!(intake.import(scope(), &[id(4)], &bytes), Err(Error::Format));
    }
    let nested = |n: usize| {
        format!(
            r#"{{"scope":{},"rows":{}0{}}}"#,
            serde_json::to_string(&scope()).unwrap(),
            "[".repeat(n),
            "]".repeat(n)
        )
        .into_bytes()
    };
    for bytes in [
        vec![b' '; 1024 * 1024 + 1],
        file(json!(vec![0; MAX_ROWS + 1])),
        nested(8),
    ] {
        assert_eq!(intake.import(scope(), &[id(4)], &bytes), Err(Error::Limit));
    }
    assert_eq!(current(&intake, 4).source, source(4, 1));
    assert_eq!(
        empty().import(scope(), &[id(4)], &nested(7)).unwrap().rows,
        [Invalid]
    );
    let mut exact = INITIAL.to_vec();
    exact.resize(1024 * 1024, b' ');
    assert_eq!(
        intake
            .import(scope(), &[id(3), id(4)], &exact)
            .unwrap()
            .rows,
        [Replay, Replay]
    );
    let receipt = intake
        .import(scope(), &[id(4)], &file(json!(vec![0; MAX_ROWS])))
        .unwrap();
    assert_eq!(receipt.rows, vec![Invalid; MAX_ROWS]);
    assert_eq!(receipt.absent, [id(4)]);
}
