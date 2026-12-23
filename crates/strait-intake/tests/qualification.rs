use serde_json::{Value, json};
use strait_contract::{Finality, Id, Purpose, Revision, SourceRef, WorkScope};
use strait_intake::{
    Current, Decision, Definition, Entry, Error, Intake, Metric, Observation, Target,
    qualification::{
        Access, Fault, Hold, Review, Source,
        Unresolved::{Held, Quarantined},
    },
};

const OLD: &str = "inquiries";
const NEW: &str = "received_total";

fn id(n: u8) -> Id {
    format!("10000000-0000-0000-0000-{n:012}")
        .try_into()
        .unwrap()
}

fn scope() -> WorkScope {
    WorkScope {
        business_id: id(1),
        purpose: Purpose::ClientOperations,
        work_id: id(2),
    }
}

fn definition() -> Definition {
    Definition {
        source_id: id(4),
        subject_id: id(5),
        usage_terms_id: id(6),
        metric: Metric::Receptions,
        period: serde_json::from_value(json!({
            "start_at":"2026-12-01T00:00:00+09:00",
            "end_at":"2026-12-08T00:00:00+09:00",
            "time_zone":"+09:00"
        }))
        .unwrap(),
    }
}

fn allowed() -> Review {
    Review {
        scope: scope(),
        definition: definition(),
        active: true,
        automatic_collection: true,
        storage: true,
        processing: true,
        aggregation: true,
        display: true,
        redistribution: true,
        access: Access::ExistingFree,
        quality_verified: true,
        exploration_remaining: Some(1),
        meaning_verified: true,
    }
}

fn rev(n: i32) -> Revision {
    n.try_into().unwrap()
}

fn expected(n: i32, value: u64) -> Entry {
    Entry {
        source: SourceRef {
            source_id: id(4),
            revision: rev(n),
        },
        acquired_at: "2026-12-09T01:00:00Z".to_owned().try_into().unwrap(),
        observation: Observation::Measured {
            value,
            finality: Finality::Final,
        },
    }
}

fn sample(column: &str, n: i32, value: u64) -> String {
    json!({"scope":scope(),"rows":[{
        "source_id":id(4),"revision":n,"unit":"件","acquired_at":"2026-12-09T10:00:00+09:00",
        (column):{"state":"measured","value":value.to_string(),"finality":"final"}
    }]})
    .to_string()
}

fn qualified() -> Source {
    Source::qualify(
        scope(),
        definition(),
        allowed(),
        OLD,
        sample(OLD, 3, 5).as_bytes(),
        expected(3, 5),
    )
    .unwrap()
}

fn empty() -> Intake {
    Intake::new(scope(), &[definition()]).unwrap()
}

#[test]
fn adoption_rename_and_restore_are_separate_from_recovery() {
    let mut source = qualified();
    let mut intake = empty();
    let old = sample(OLD, 3, 5);
    let new = sample(NEW, 3, 5);
    assert_eq!(
        source.recover(allowed(), &mut intake, rev(3), new.as_bytes()),
        Err(Quarantined(Fault::Column))
    );
    source
        .rename(
            allowed(),
            NEW,
            old.as_bytes(),
            new.as_bytes(),
            expected(3, 5),
        )
        .unwrap();
    assert_eq!(
        intake.current(scope(), id(4)),
        Ok(Current::Held { last: None })
    );
    assert_eq!(
        intake.cited(scope(), expected(3, 5).source),
        Err(Error::Citation)
    );
    assert_eq!(
        source
            .recover(allowed(), &mut intake, rev(3), new.as_bytes())
            .unwrap()
            .rows,
        [Decision::First]
    );
    let later = new.replace("10:00:00", "11:00:00");
    assert_eq!(
        source
            .recover(allowed(), &mut intake, rev(3), later.as_bytes())
            .unwrap()
            .rows,
        [Decision::Replay]
    );
    assert_eq!(
        intake.current(scope(), id(4)),
        Ok(Current::Available(expected(3, 5)))
    );
    let revoked = Review {
        active: false,
        ..allowed()
    };
    assert_eq!(source.restore(revoked), Err(Held(Hold::Revoked)));
    source.restore(allowed()).unwrap();
    assert_eq!(
        source.restore(allowed()),
        Err(Held(Hold::NoPreviousSetting))
    );
    assert_eq!(
        source
            .recover(allowed(), &mut intake, rev(3), old.as_bytes())
            .unwrap()
            .rows,
        [Decision::Replay]
    );
}

#[test]
fn every_operation_checks_current_permissions_before_reading_input() {
    let ok = allowed();
    let mut cases = vec![
        (
            Review {
                active: false,
                ..ok
            },
            Hold::Revoked,
        ),
        (
            Review {
                automatic_collection: false,
                ..ok
            },
            Hold::Rights,
        ),
        (
            Review {
                storage: false,
                ..ok
            },
            Hold::Rights,
        ),
        (
            Review {
                processing: false,
                ..ok
            },
            Hold::Rights,
        ),
        (
            Review {
                aggregation: false,
                ..ok
            },
            Hold::Rights,
        ),
        (
            Review {
                display: false,
                ..ok
            },
            Hold::Rights,
        ),
        (
            Review {
                redistribution: false,
                ..ok
            },
            Hold::Rights,
        ),
        (
            Review {
                exploration_remaining: None,
                ..ok
            },
            Hold::Quota,
        ),
        (
            Review {
                exploration_remaining: Some(0),
                ..ok
            },
            Hold::Quota,
        ),
        (
            Review {
                quality_verified: false,
                ..ok
            },
            Hold::Quality,
        ),
    ];
    for access in [
        Access::NewAuthentication,
        Access::NewContract,
        Access::Paid,
        Access::Unsupported,
        Access::Unknown,
    ] {
        cases.push((Review { access, ..ok }, Hold::Access(access)));
    }
    for other in [
        WorkScope {
            business_id: id(11),
            ..scope()
        },
        WorkScope {
            purpose: Purpose::Sales,
            ..scope()
        },
        WorkScope {
            work_id: id(22),
            ..scope()
        },
    ] {
        cases.push((Review { scope: other, ..ok }, Hold::Scope));
    }
    for other in [
        Definition {
            source_id: id(9),
            ..definition()
        },
        Definition {
            subject_id: id(7),
            ..definition()
        },
        Definition {
            usage_terms_id: id(8),
            ..definition()
        },
        Definition {
            metric: Metric::Cost,
            ..definition()
        },
    ] {
        cases.push((
            Review {
                definition: other,
                ..ok
            },
            Hold::Scope,
        ));
    }
    let mut source = qualified();
    let mut intake = empty();
    for (review, reason) in cases {
        assert_eq!(
            Source::qualify(
                scope(),
                definition(),
                review,
                OLD,
                b"invalid",
                expected(3, 5)
            )
            .err(),
            Some(Held(reason))
        );
        assert_eq!(
            source.rename(review, NEW, b"", b"", expected(3, 5)),
            Err(Held(reason))
        );
        assert_eq!(source.restore(review), Err(Held(reason)));
        assert_eq!(
            source.recover(review, &mut intake, rev(3), b""),
            Err(Held(reason))
        );
    }
    assert_eq!(intake.current(scope(), id(4)), Ok(Current::Empty));
    source
        .recover(ok, &mut intake, rev(3), sample(OLD, 3, 5).as_bytes())
        .unwrap();
}

#[test]
fn unrelated_or_unidentifiable_input_cannot_put_a_source_on_hold() {
    let source = qualified();
    let other = Definition {
        usage_terms_id: id(8),
        ..definition()
    };
    let mut destination = Intake::new(scope(), &[other]).unwrap();
    assert_eq!(
        source.recover(
            Review {
                active: false,
                ..allowed()
            },
            &mut destination,
            rev(3),
            b""
        ),
        Err(Held(Hold::Revoked))
    );
    assert_eq!(
        source.recover(allowed(), &mut destination, rev(3), b""),
        Err(Held(Hold::Scope))
    );
    let mut intake = empty();
    let wrong = sample(NEW, 3, 5);
    for changed in [
        wrong.replace("client_operations", "sales"),
        wrong.replace("000004", "000009"),
    ] {
        assert_eq!(
            source.recover(allowed(), &mut intake, rev(3), changed.as_bytes()),
            Err(Held(Hold::Scope))
        );
    }
    let mut doubled: Value = serde_json::from_str(&wrong).unwrap();
    let duplicate = doubled["rows"][0].clone();
    doubled["rows"].as_array_mut().unwrap().push(duplicate);
    for malformed in [wrong.replace("source_id", "other"), doubled.to_string()] {
        assert_eq!(
            source.recover(allowed(), &mut intake, rev(3), malformed.as_bytes()),
            Err(Quarantined(Fault::Format))
        );
    }
    assert_eq!(intake.current(scope(), id(4)), Ok(Current::Empty));
}

#[test]
fn both_samples_must_match_the_same_independent_observation() {
    let mut source = qualified();
    let old = sample(OLD, 3, 5);
    let new = sample(NEW, 3, 5);
    for (left, right, entry) in [
        (sample(OLD, 3, 6), new.clone(), expected(3, 5)),
        (old.clone(), sample(NEW, 3, 6), expected(3, 5)),
        (old.clone(), sample(NEW, 4, 5), expected(3, 5)),
        (
            old.clone(),
            new.replace("10:00:00", "11:00:00"),
            expected(3, 5),
        ),
        (sample(OLD, 3, 6), sample(NEW, 3, 6), expected(3, 6)),
        (
            old.replace("final\"", "provisional\""),
            new.replace("final\"", "provisional\""),
            Entry {
                observation: Observation::Measured {
                    value: 5,
                    finality: Finality::Provisional,
                },
                ..expected(3, 5)
            },
        ),
    ] {
        assert_eq!(
            source.rename(allowed(), NEW, left.as_bytes(), right.as_bytes(), entry),
            Err(Quarantined(Fault::Mismatch))
        );
    }
    let changed = Review {
        meaning_verified: false,
        ..allowed()
    };
    assert_eq!(
        source.rename(changed, NEW, old.as_bytes(), new.as_bytes(), expected(3, 5)),
        Err(Quarantined(Fault::Meaning))
    );
    assert_eq!(
        source.rename(
            allowed(),
            NEW,
            old.as_bytes(),
            new.replace("件", "件／日").as_bytes(),
            expected(3, 5)
        ),
        Err(Quarantined(Fault::Unit))
    );
    let mut intake = empty();
    assert_eq!(
        source.recover(
            allowed(),
            &mut intake,
            rev(3),
            sample(OLD, 3, 99).as_bytes()
        ),
        Err(Quarantined(Fault::Mismatch))
    );
    assert_eq!(
        intake.cited(scope(), expected(3, 5).source),
        Err(Error::Citation)
    );
    source
        .recover(allowed(), &mut intake, rev(3), old.as_bytes())
        .unwrap();
}

#[test]
fn ambiguous_and_invalid_rows_are_rejected_without_echoing_content() {
    let raw = sample(OLD, 3, 5);
    for name in [
        "",
        " ",
        "source_id",
        "revision",
        "acquired_at",
        "unit",
        "observation",
    ] {
        assert_eq!(
            Source::qualify(
                scope(),
                definition(),
                allowed(),
                name,
                raw.as_bytes(),
                expected(3, 5)
            )
            .err(),
            Some(Quarantined(Fault::Column))
        );
    }
    for (bad, reason) in [
        (
            raw.replace(r#""inquiries":"#, r#""inquiries":0,"inqu\u0069ries":"#),
            Fault::Column,
        ),
        (
            raw.replace(r#""inquiries":"#, r#""observation":{},"inquiries":"#),
            Fault::Column,
        ),
        (
            raw.replace(r#""unit":"#, r#""unit":"件","unit":"#),
            Fault::Column,
        ),
        (
            raw.replace(r#""value":"#, r#""value":"6","value":"#),
            Fault::Format,
        ),
        (raw.replace(r#""5""#, "5"), Fault::Format),
        (raw.replace(OLD, "sensitive-example"), Fault::Column),
        (raw.replace("measured", "imputed"), Fault::Missing),
    ] {
        let failure = Source::qualify(
            scope(),
            definition(),
            allowed(),
            OLD,
            bad.as_bytes(),
            expected(3, 5),
        )
        .err()
        .unwrap();
        assert_eq!(failure, Quarantined(reason));
        assert!(!format!("{failure:?} {:?}", reason.handoff()).contains("sensitive-example"));
    }
    for fault in [
        Fault::Column,
        Fault::Unit,
        Fault::Meaning,
        Fault::Format,
        Fault::Missing,
        Fault::Mismatch,
        Fault::NotCurrent,
    ] {
        let task = fault.handoff();
        assert!(!task.reproduce.is_empty() && !task.expected.is_empty() && !task.verify.is_empty());
    }
}

#[test]
fn recovery_quarantines_unseen_older_rows_without_adding_history() {
    for (held, prior) in [(false, false), (true, true), (true, false)] {
        let mut intake = empty();
        let source = qualified();
        let now = sample(OLD, 5, 7);
        if prior {
            source
                .recover(allowed(), &mut intake, rev(3), sample(OLD, 3, 5).as_bytes())
                .unwrap();
        }
        if held {
            assert_eq!(
                source.recover(
                    allowed(),
                    &mut intake,
                    rev(5),
                    now.replace("件", "円").as_bytes()
                ),
                Err(Quarantined(Fault::Unit))
            );
        } else {
            source
                .recover(allowed(), &mut intake, rev(5), now.as_bytes())
                .unwrap();
        }
        let before = intake.current(scope(), id(4)).unwrap();
        let late = expected(4, 0);
        assert_eq!(
            source.recover(
                allowed(),
                &mut intake,
                rev(4),
                sample(OLD, 4, 99).as_bytes()
            ),
            Err(Quarantined(Fault::NotCurrent))
        );
        assert_eq!(intake.cited(scope(), late.source), Err(Error::Citation));
        assert_eq!(intake.current(scope(), id(4)), Ok(before));

        let valid = sample("observation", 4, 0);
        let receipt = intake.import(scope(), &[id(4)], valid.as_bytes()).unwrap();
        assert_eq!(receipt.rows, [Decision::Late]);
        assert_eq!(
            source.recover(
                allowed(),
                &mut intake,
                rev(4),
                sample(OLD, 4, 99).as_bytes()
            ),
            Err(Quarantined(Fault::Mismatch))
        );
        assert_eq!(intake.cited(scope(), late.source), Ok(late));
        assert_eq!(intake.current(scope(), id(4)), Ok(before));
    }
}

#[test]
fn input_size_is_checked_before_normalizing_the_column() {
    let limit = 1024 * 1024;
    let pad = |mut input: String| {
        let at = input.find(r#""value":"#).unwrap();
        input.insert_str(at, &" ".repeat(limit - input.len()));
        input
    };
    let raw = sample("x", 3, 5);
    let bytes = pad(raw.clone());
    let adopt = |text: &str| {
        Source::qualify(
            scope(),
            definition(),
            allowed(),
            "x",
            text.as_bytes(),
            expected(3, 5),
        )
    };
    assert_eq!(bytes.len(), limit);
    let source = adopt(&bytes).unwrap();
    let mut intake = empty();
    source
        .recover(allowed(), &mut intake, rev(3), bytes.as_bytes())
        .unwrap();
    assert_eq!(
        intake.current(scope(), id(4)),
        Ok(Current::Available(expected(3, 5)))
    );
    let duplicate = pad(raw.replace(r#""value":"#, r#""value":"6","value":"#));
    assert!(matches!(adopt(&duplicate), Err(Quarantined(Fault::Format))));
    let over = bytes + " ";
    assert!(matches!(adopt(&over), Err(Quarantined(Fault::Format))));
    let mut fresh = empty();
    assert_eq!(
        source.recover(allowed(), &mut fresh, rev(3), over.as_bytes()),
        Err(Quarantined(Fault::Format))
    );
    assert_eq!(fresh.current(scope(), id(4)), Ok(Current::Empty));
}

#[test]
fn an_old_replay_does_not_close_a_gap_and_recovery_keeps_citations() {
    let source = qualified();
    let mut intake = empty();
    let old = sample(OLD, 3, 5);
    source
        .recover(allowed(), &mut intake, rev(3), old.as_bytes())
        .unwrap();
    let report = Target::Report {
        id: id(7),
        revision: rev(1),
    };
    let cited = expected(3, 5).source;
    intake.track(scope(), report, &[cited]).unwrap();
    let next = sample(OLD, 4, 0);
    let mut missing: Value = serde_json::from_str(&next).unwrap();
    missing["rows"][0][OLD] = json!({"state":"missing"});
    for (review, bytes, reason) in [
        (allowed(), next.replace("件", "件／日"), Fault::Unit),
        (
            Review {
                meaning_verified: false,
                ..allowed()
            },
            next.clone(),
            Fault::Meaning,
        ),
        (allowed(), missing.to_string(), Fault::Missing),
        (allowed(), old.clone(), Fault::Mismatch),
    ] {
        assert_eq!(
            source.recover(review, &mut intake, rev(4), bytes.as_bytes()),
            Err(Quarantined(reason))
        );
        assert_eq!(
            source.recover(allowed(), &mut intake, rev(3), old.as_bytes()),
            Err(Quarantined(Fault::NotCurrent))
        );
        assert_eq!(
            intake.current(scope(), id(4)),
            Ok(Current::Held { last: Some(cited) })
        );
        assert_eq!(intake.cited(scope(), cited), Ok(expected(3, 5)));
    }
    let result = source
        .recover(allowed(), &mut intake, rev(4), next.as_bytes())
        .unwrap();
    assert_eq!(result.rows, [Decision::Updated]);
    assert_eq!(result.recheck, [report]);
    assert_eq!(
        intake.current(scope(), id(4)),
        Ok(Current::Available(expected(4, 0)))
    );
    assert_eq!(
        source.recover(
            allowed(),
            &mut intake,
            rev(4),
            sample(OLD, 4, 99).as_bytes()
        ),
        Err(Quarantined(Fault::Mismatch))
    );
    assert_eq!(
        intake.cited(scope(), expected(4, 0).source),
        Ok(expected(4, 0))
    );
    let replay = source
        .recover(allowed(), &mut intake, rev(4), next.as_bytes())
        .unwrap();
    assert_eq!(replay.rows, [Decision::Replay]);
    assert!(replay.recheck.is_empty());
    assert_eq!(
        source.recover(allowed(), &mut intake, rev(3), old.as_bytes()),
        Err(Quarantined(Fault::NotCurrent))
    );
    assert_eq!(
        intake.current(scope(), id(4)),
        Ok(Current::Available(expected(4, 0)))
    );
}
