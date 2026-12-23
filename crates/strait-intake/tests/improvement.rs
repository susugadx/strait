use serde_json::{Value, json};
use strait_contract::{Finality, Id, Purpose, Revision, SourceRef, Timestamp, WorkScope};
use strait_intake::{
    Current, Decision, Definition, Entry, Intake, Metric, Observation, Target,
    improvement::{Error, Improvement, Report, Request, RequestKey, Started, Status},
    qualification::{Access, Fault, Hold, Review, Source, Unresolved},
};

const COLUMN: &str = "original_internal_column";
const RENAMED: &str = "renamed_internal_column";

fn id(n: u8) -> Id {
    format!("20000000-0000-0000-0000-{n:012}")
        .try_into()
        .unwrap()
}

fn rev(n: i32) -> Revision {
    n.try_into().unwrap()
}

fn time(value: &str) -> Timestamp {
    value.to_owned().try_into().unwrap()
}

fn before() -> Timestamp {
    time("2026-12-09T12:00:00Z")
}

fn deadline() -> Timestamp {
    time("2026-12-09T13:00:00Z")
}

fn key() -> RequestKey {
    RequestKey {
        request_id: id(9),
        revision: rev(4),
    }
}

fn review() -> Review {
    Review {
        scope: WorkScope {
            business_id: id(1),
            purpose: Purpose::ClientOperations,
            work_id: id(2),
        },
        definition: Definition {
            source_id: id(3),
            subject_id: id(4),
            usage_terms_id: id(5),
            metric: Metric::Receptions,
            period: serde_json::from_value(json!({
                "start_at":"2026-12-01T00:00:00+09:00",
                "end_at":"2026-12-08T00:00:00+09:00",
                "time_zone":"+09:00"
            }))
            .unwrap(),
        },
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

fn expected(n: i32, value: u64) -> Entry {
    Entry {
        source: SourceRef {
            source_id: review().definition.source_id,
            revision: rev(n),
        },
        acquired_at: time("2026-12-09T10:00:00Z"),
        observation: Observation::Measured {
            value,
            finality: Finality::Final,
        },
    }
}

fn sample(column: &str, n: i32, value: u64) -> String {
    let review = review();
    json!({"scope":review.scope,"rows":[{
        "source_id":review.definition.source_id,"revision":n,"unit":"件",
        "acquired_at":"2026-12-09T10:00:00Z",
        (column):{"state":"measured","value":value.to_string(),"finality":"final"}
    }]})
    .to_string()
}

fn existing() -> (Source, Intake) {
    let review = review();
    let old = sample(COLUMN, 3, 5);
    let source = Source::qualify(
        review.scope,
        review.definition,
        review,
        COLUMN,
        old.as_bytes(),
        expected(3, 5),
    )
    .unwrap();
    let mut intake = Intake::new(review.scope, &[review.definition]).unwrap();
    source
        .recover(review, &mut intake, rev(3), old.as_bytes())
        .unwrap();
    (source, intake)
}

fn request_for<'a>(
    source: &'a mut Source,
    intake: &'a mut Intake,
    bytes: &[u8],
) -> Improvement<'a> {
    let Started::AwaitingImprovement(case) =
        Improvement::start(source, intake, review(), key(), before(), deadline(), bytes).unwrap()
    else {
        panic!("対象版に改善依頼が必要");
    };
    case
}

#[test]
fn unit_fault_waits_for_verified_fix_and_reimports_zero_as_current() {
    let (mut source, mut intake) = existing();
    let (review, key) = (review(), key());
    let old = expected(3, 5);
    let report = Target::Report {
        id: id(6),
        revision: rev(1),
    };
    intake.track(review.scope, report, &[old.source]).unwrap();
    let next = sample(COLUMN, 4, 0);
    let bad_unit = next.replace("件", "件／日");
    {
        let mut case = request_for(&mut source, &mut intake, bad_unit.as_bytes());
        let request = case.request(review).unwrap();
        assert_eq!(
            request,
            Request {
                key,
                handoff: Fault::Unit.handoff(),
            }
        );
        let outbound = format!("{request:?}");
        for n in 1..=6 {
            assert!(!outbound.contains(&String::from(id(n))));
        }
        assert!(!outbound.contains(COLUMN));
        assert_eq!(case.request(review), Ok(request));
        assert_eq!(
            case.status(review, key, before()),
            Ok(Status::AwaitingReport)
        );
        assert_eq!(
            case.verify(review, key, |_, _| panic!("返答前に追試しない")),
            Err(Error::ReportRequired)
        );
        case.receive(review, key, before(), Report::Fixed).unwrap();
        assert_eq!(
            case.status(review, key, deadline()),
            Ok(Status::AwaitingVerification)
        );
        assert_eq!(
            case.recover(review, key, next.as_bytes()),
            Err(Error::VerificationRequired)
        );
        // 信頼側の確認は、開発側の返答と別に実行する。
        assert_eq!(case.verify(review, key, |_, _| true), Ok(true));
        assert_eq!(
            case.verify(review, key, |_, _| panic!("追試の結果を再利用")),
            Ok(true)
        );
        let mut missing: Value = serde_json::from_str(&next).unwrap();
        missing["rows"][0][COLUMN] = json!({"state":"missing"});
        for (bytes, expected_error) in [
            (
                bad_unit,
                Error::Collection(Unresolved::Quarantined(Fault::Unit)),
            ),
            (
                missing.to_string(),
                Error::Collection(Unresolved::Quarantined(Fault::Missing)),
            ),
            (sample(COLUMN, 3, 5), Error::WrongRevision),
            (sample(COLUMN, 5, 0), Error::WrongRevision),
        ] {
            assert_eq!(
                case.recover(review, key, bytes.as_bytes()),
                Err(expected_error)
            );
            assert_eq!(
                case.status(review, key, deadline()),
                Ok(Status::AwaitingRecovery)
            );
        }
        let receipt = case.recover(review, key, next.as_bytes()).unwrap().unwrap();
        assert_eq!(receipt.rows, [Decision::Updated]);
        assert_eq!(receipt.recheck, [report]);
        assert_eq!(case.status(review, key, deadline()), Ok(Status::Resolved));
        assert_eq!(case.recover(review, key, next.as_bytes()), Ok(None));
        assert_eq!(case.receive(review, key, deadline(), Report::Fixed), Ok(()));
        assert_eq!(
            case.receive(review, key, deadline(), Report::Unresolved),
            Err(Error::ConflictingReport)
        );
    }
    assert_eq!(
        intake.current(review.scope, review.definition.source_id),
        Ok(Current::Available(expected(4, 0)))
    );
    assert_eq!(intake.cited(review.scope, old.source), Ok(old));
}

#[test]
fn recovery_receipt_survives_response_loss_but_replay_must_match_the_measurement() {
    let (mut source, mut intake) = existing();
    let (review, key) = (review(), key());
    let report = Target::Report {
        id: id(6),
        revision: rev(1),
    };
    intake
        .track(review.scope, report, &[expected(3, 5).source])
        .unwrap();
    let next = sample(COLUMN, 4, 0);
    let wrong_unit = next.replace("件", "件／日");
    {
        let mut case = request_for(&mut source, &mut intake, wrong_unit.as_bytes());
        case.receive(review, key, before(), Report::Fixed).unwrap();
        case.verify(review, key, |_, _| true).unwrap();
        assert_eq!(case.receipt(review, key), Ok(None));
        // 応答が届かなかった。再取込せず、現在の利用条件で初回の判定を再読する。
        let _ = case.recover(review, key, next.as_bytes()).unwrap();
        assert_eq!(
            case.receipt(
                Review {
                    active: false,
                    ..review
                },
                key
            ),
            Err(Error::Collection(Unresolved::Held(Hold::Revoked)))
        );
        assert_eq!(
            case.receipt(
                review,
                RequestKey {
                    request_id: id(7),
                    ..key
                }
            ),
            Err(Error::WrongRequest)
        );
        let receipt = case.receipt(review, key).unwrap().unwrap();
        assert_eq!(receipt.rows, [Decision::Updated]);
        assert_eq!(receipt.recheck, [report]);

        let again = next.replace("T10:00:00Z", "T11:00:00Z");
        assert_ne!(again, next);
        assert_eq!(case.recover(review, key, again.as_bytes()), Ok(None));
        let mut missing: Value = serde_json::from_str(&next).unwrap();
        missing["rows"][0][COLUMN] = json!({"state":"missing"});
        for (changed, fault) in [
            (sample(COLUMN, 4, 99), Fault::Mismatch),
            (next.replace("final\"", "provisional\""), Fault::Mismatch),
            (wrong_unit, Fault::Unit),
            (missing.to_string(), Fault::Missing),
        ] {
            assert_eq!(
                case.recover(review, key, changed.as_bytes()),
                Err(Error::Collection(Unresolved::Quarantined(fault)))
            );
            assert_eq!(case.status(review, key, deadline()), Ok(Status::Resolved));
        }
        assert_eq!(
            case.receipt(review, key).unwrap().unwrap().recheck,
            [report]
        );
    }
    assert_eq!(
        intake.current(review.scope, review.definition.source_id),
        Ok(Current::Available(expected(4, 0)))
    );
    let replay = source
        .recover(review, &mut intake, rev(4), next.as_bytes())
        .unwrap();
    assert_eq!(replay.rows, [Decision::Replay]);
    assert!(replay.recheck.is_empty());
}

#[test]
fn may_collect_the_report_without_new_exploration_but_cannot_start_a_check_or_reimport() {
    let (mut source, mut intake) = existing();
    let (review, key) = (review(), key());
    let next = sample(COLUMN, 4, 0);
    let wrong_unit = next.replace("件", "人");
    let mut case = request_for(&mut source, &mut intake, wrong_unit.as_bytes());
    let empty = Review {
        exploration_remaining: Some(0),
        ..review
    };
    let unknown = Review {
        exploration_remaining: None,
        ..review
    };
    let no_quota = || Error::Collection(Unresolved::Held(Hold::Quota));
    assert_eq!(case.request(empty), case.request(review));
    case.receive(empty, key, before(), Report::Fixed).unwrap();
    for stop in [empty, unknown] {
        assert_eq!(
            case.status(stop, key, deadline()),
            Ok(Status::AwaitingVerification)
        );
        assert_eq!(
            case.verify(stop, key, |_, _| panic!("枠なしで試験しない")),
            Err(no_quota())
        );
    }
    assert_eq!(case.verify(review, key, |_, _| true), Ok(true));
    for stop in [empty, unknown] {
        assert_eq!(case.recover(stop, key, next.as_bytes()), Err(no_quota()));
        assert_eq!(case.receipt(stop, key), Ok(None));
        assert_eq!(
            case.status(stop, key, deadline()),
            Ok(Status::AwaitingRecovery)
        );
    }
    assert!(
        case.recover(review, key, next.as_bytes())
            .unwrap()
            .is_some()
    );
    assert_eq!(
        case.receipt(empty, key).unwrap().unwrap().rows,
        [Decision::Updated]
    );
    assert_eq!(case.status(unknown, key, deadline()), Ok(Status::Resolved));
    for stop in [empty, unknown] {
        assert_eq!(case.recover(stop, key, next.as_bytes()), Ok(None));
        assert_eq!(
            case.recover(stop, key, sample(COLUMN, 4, 1).as_bytes()),
            Err(Error::Collection(Unresolved::Quarantined(Fault::Mismatch)))
        );
        assert_eq!(
            case.recover(stop, key, sample(COLUMN, 5, 0).as_bytes()),
            Err(Error::WrongRevision)
        );
        let unchecked = Review {
            meaning_verified: false,
            ..stop
        };
        assert_eq!(
            case.recover(unchecked, key, next.as_bytes()),
            Err(Error::Collection(Unresolved::Quarantined(Fault::Meaning)))
        );
        assert_eq!(
            case.receipt(stop, key).unwrap().unwrap().rows,
            [Decision::Updated]
        );
    }
    let revoked = Review {
        active: false,
        ..empty
    };
    assert_eq!(
        case.recover(revoked, key, next.as_bytes()),
        Err(Error::Collection(Unresolved::Held(Hold::Revoked)))
    );
    assert_eq!(
        case.receipt(revoked, key),
        Err(Error::Collection(Unresolved::Held(Hold::Revoked)))
    );
}

#[test]
fn exact_deadline_preserves_uncollected_request_and_the_gap() {
    let (mut source, mut intake) = existing();
    let (review, key) = (review(), key());
    let bad = sample(RENAMED, 4, 0);
    {
        let mut case = request_for(&mut source, &mut intake, bad.as_bytes());
        let saved = case.request(review).unwrap();
        let same_instant = time("2026-12-09T22:00:00+09:00");
        assert_eq!(case.status(review, key, same_instant), Ok(Status::Overdue));
        for now in [same_instant, time("2026-12-10T13:00:00Z")] {
            assert_eq!(
                case.receive(review, key, now, Report::Fixed),
                Err(Error::Deadline)
            );
            assert_eq!(case.status(review, key, now), Ok(Status::Overdue));
        }
        assert_eq!(case.request(review), Ok(saved));
        assert_eq!(
            case.recover(review, key, sample(COLUMN, 4, 0).as_bytes()),
            Err(Error::VerificationRequired)
        );
    }
    assert_eq!(
        intake.current(review.scope, review.definition.source_id),
        Ok(Current::Held {
            last: Some(expected(3, 5).source),
        })
    );
}

#[test]
fn wrong_targets_and_revocation_cannot_collect_verify_or_reimport() {
    let (mut source, mut intake) = existing();
    let (review, key) = (review(), key());
    let next = sample(COLUMN, 4, 0);
    let bad = next.replace("件", "件／日");
    let mut case = request_for(&mut source, &mut intake, bad.as_bytes());
    let revoked = Review {
        active: false,
        ..review
    };
    for (given, reason) in [
        (revoked, Hold::Revoked),
        (
            Review {
                scope: WorkScope {
                    work_id: id(8),
                    ..review.scope
                },
                ..review
            },
            Hold::Scope,
        ),
        (
            Review {
                definition: Definition {
                    source_id: id(8),
                    ..review.definition
                },
                ..review
            },
            Hold::Scope,
        ),
        (
            Review {
                storage: false,
                ..review
            },
            Hold::Rights,
        ),
    ] {
        let error = || Error::Collection(Unresolved::Held(reason));
        assert_eq!(case.request(given), Err(error()));
        assert_eq!(case.status(given, key, before()), Err(error()));
        assert_eq!(
            case.receive(given, key, before(), Report::Fixed),
            Err(error())
        );
        assert_eq!(
            case.verify(given, key, |_, _| panic!("追試不可")),
            Err(error())
        );
        assert_eq!(case.recover(given, key, next.as_bytes()), Err(error()));
    }
    for other in [
        RequestKey {
            request_id: id(8),
            ..key
        },
        RequestKey {
            revision: rev(8),
            ..key
        },
    ] {
        assert_eq!(
            case.status(review, other, before()),
            Err(Error::WrongRequest)
        );
        assert_eq!(
            case.receive(review, other, before(), Report::Fixed),
            Err(Error::WrongRequest)
        );
        assert_eq!(
            case.verify(review, other, |_, _| panic!("追試不可")),
            Err(Error::WrongRequest)
        );
        assert_eq!(
            case.recover(review, other, next.as_bytes()),
            Err(Error::WrongRequest)
        );
    }
    assert_eq!(
        case.status(review, key, before()),
        Ok(Status::AwaitingReport)
    );
    case.receive(review, key, before(), Report::Fixed).unwrap();
    assert_eq!(
        case.verify(revoked, key, |_, _| panic!("撤回後に追試しない")),
        Err(Error::Collection(Unresolved::Held(Hold::Revoked)))
    );
    assert_eq!(
        case.status(review, key, before()),
        Ok(Status::AwaitingVerification)
    );
    assert_eq!(case.verify(review, key, |_, _| true), Ok(true));
    assert_eq!(
        case.recover(revoked, key, next.as_bytes()),
        Err(Error::Collection(Unresolved::Held(Hold::Revoked)))
    );
    for other in [
        next.replace(&String::from(review.scope.work_id), &String::from(id(8))),
        next.replace(
            &String::from(review.definition.source_id),
            &String::from(id(8)),
        ),
    ] {
        assert_eq!(
            case.recover(review, key, other.as_bytes()),
            Err(Error::Collection(Unresolved::Held(Hold::Scope)))
        );
    }
    assert_eq!(
        case.status(review, key, before()),
        Ok(Status::AwaitingRecovery)
    );
    assert!(
        case.recover(review, key, next.as_bytes())
            .unwrap()
            .is_some()
    );
}

#[test]
fn negative_report_and_failed_verification_keep_the_gap() {
    for report in [Report::Unresolved, Report::Fixed] {
        let (mut source, mut intake) = existing();
        let (review, key) = (review(), key());
        let bad = sample(RENAMED, 4, 0);
        {
            let mut case = request_for(&mut source, &mut intake, bad.as_bytes());
            case.receive(review, key, before(), report).unwrap();
            if report == Report::Fixed {
                assert_eq!(case.verify(review, key, |_, _| false), Ok(false));
                assert_eq!(
                    case.verify(review, key, |_, _| panic!("追試結果を維持")),
                    Ok(false)
                );
            } else {
                assert_eq!(
                    case.verify(review, key, |_, _| panic!("未修正")),
                    Err(Error::ReportRequired)
                );
            }
            assert_eq!(case.receive(review, key, before(), report), Ok(()));
            assert_eq!(case.status(review, key, before()), Ok(Status::Unresolved));
            assert_eq!(
                case.recover(review, key, sample(COLUMN, 4, 0).as_bytes()),
                Err(Error::VerificationRequired)
            );
        }
        assert_eq!(
            intake.current(review.scope, review.definition.source_id),
            Ok(Current::Held {
                last: Some(expected(3, 5).source)
            })
        );
    }
}

#[test]
fn failed_verification_discards_even_a_successful_rename() {
    let (mut source, mut intake) = existing();
    let (review, key) = (review(), key());
    let old = sample(COLUMN, 4, 0);
    let new = sample(RENAMED, 4, 0);
    {
        let mut case = request_for(&mut source, &mut intake, new.as_bytes());
        case.receive(review, key, before(), Report::Fixed).unwrap();
        assert_eq!(
            case.verify(review, key, |trial, permission| {
                trial
                    .rename(
                        permission,
                        RENAMED,
                        old.as_bytes(),
                        new.as_bytes(),
                        expected(4, 0),
                    )
                    .unwrap();
                false
            }),
            Ok(false)
        );
        assert_eq!(case.status(review, key, before()), Ok(Status::Unresolved));
        assert_eq!(
            case.recover(review, key, new.as_bytes()),
            Err(Error::VerificationRequired)
        );
    }
    assert_eq!(
        source.restore(review),
        Err(Unresolved::Held(Hold::NoPreviousSetting))
    );
    let receipt = source
        .recover(review, &mut intake, rev(4), old.as_bytes())
        .unwrap();
    assert_eq!(receipt.rows, [Decision::Updated]);
    assert_eq!(
        intake.current(review.scope, review.definition.source_id),
        Ok(Current::Available(expected(4, 0)))
    );
}

#[test]
fn expired_requests_never_open_even_for_a_column_fault() {
    for held in [true, false] {
        let (mut source, mut intake) = existing();
        let review = review();
        let id = review.definition.source_id;
        let mut fifth = sample(COLUMN, 5, 7);
        if held {
            fifth = fifth.replace("件", "件／日");
        }
        let result = source.recover(review, &mut intake, rev(5), fifth.as_bytes());
        assert_eq!(result.is_err(), held);
        let before_state = intake.current(review.scope, id).unwrap();
        for column in [COLUMN, RENAMED] {
            assert!(matches!(
                Improvement::start(
                    &mut source,
                    &mut intake,
                    review,
                    key(),
                    before(),
                    deadline(),
                    sample(column, 4, 0).as_bytes()
                ),
                Err(Error::Collection(Unresolved::Quarantined(
                    Fault::NotCurrent
                )))
            ));
        }
        assert_eq!(intake.current(review.scope, id), Ok(before_state));
        assert!(intake.cited(review.scope, expected(4, 0).source).is_err());
    }
}

#[test]
fn stored_non_measurement_controls_correction_even_when_a_unit_changed() {
    for observation in [
        json!({"state":"missing"}),
        json!({"state":"failed"}),
        json!({"state":"not_acquired"}),
        json!({"state":"imputed","value":"7","finality":"provisional"}),
    ] {
        let (mut source, mut intake) = existing();
        let (review, key) = (review(), key());
        let mut data: Value = serde_json::from_str(&sample("observation", 4, 0)).unwrap();
        data["rows"][0]["observation"] = observation;
        let id = review.definition.source_id;
        let receipt = intake
            .import(review.scope, &[id], data.to_string().as_bytes())
            .unwrap();
        assert_eq!(receipt.rows, [Decision::Updated]);
        let old = intake.cited(review.scope, expected(4, 0).source).unwrap();
        let broken = sample(COLUMN, 4, 0).replace("件", "件／日");
        {
            let mut case = request_for(&mut source, &mut intake, broken.as_bytes());
            assert_eq!(case.request(review).unwrap().handoff, Fault::Unit.handoff());
            case.receive(review, key, before(), Report::Fixed).unwrap();
            assert_eq!(case.verify(review, key, |_, _| true), Ok(true));
            case.authorize_correction(review, key, rev(5)).unwrap();
            case.recover(review, key, sample(COLUMN, 5, 0).as_bytes())
                .unwrap()
                .unwrap();
        }
        assert_eq!(intake.cited(review.scope, old.source), Ok(old));
        assert_eq!(
            intake.current(review.scope, id),
            Ok(Current::Available(expected(5, 0)))
        );
    }
}

#[test]
fn last_possible_revision_can_be_retried_but_not_corrected() {
    let (mut source, mut intake) = existing();
    let review = review();
    let key = RequestKey {
        revision: rev(i32::MAX),
        ..key()
    };
    let bad = sample(COLUMN, i32::MAX, 0).replace("件", "件／日");
    assert!(matches!(
        Improvement::start(
            &mut source,
            &mut intake,
            review,
            key,
            before(),
            deadline(),
            bad.as_bytes()
        ),
        Ok(Started::AwaitingImprovement(_))
    ));
    let mut data: Value = serde_json::from_str(&sample("observation", i32::MAX, 0)).unwrap();
    data["rows"][0]["observation"] = json!({"state":"missing"});
    let id = review.definition.source_id;
    intake
        .import(review.scope, &[id], data.to_string().as_bytes())
        .unwrap();
    let stored = intake.current(review.scope, id).unwrap();
    assert!(matches!(
        stored,
        Current::Available(Entry {
            observation: Observation::Missing,
            ..
        })
    ));
    assert!(matches!(
        Improvement::start(
            &mut source,
            &mut intake,
            review,
            key,
            before(),
            deadline(),
            bad.as_bytes()
        ),
        Err(Error::WrongRevision)
    ));
    assert_eq!(intake.current(review.scope, id), Ok(stored));
}

#[test]
fn recovered_measurement_is_not_permission_to_publish_with_a_gap() {
    use strait_intake::publication::{Plan, plan};

    let (review, key) = (review(), key());
    let scope = review.scope;
    let receptions = review.definition.source_id;
    let cost = Definition {
        source_id: id(8),
        metric: Metric::Cost,
        ..review.definition
    };
    let mut intake = Intake::new(scope, &[review.definition, cost]).unwrap();
    let mut cost_row: Value = serde_json::from_str(&sample("observation", 1, 300)).unwrap();
    cost_row["rows"][0]["source_id"] = json!(cost.source_id);
    cost_row["rows"][0]["unit"] = json!("円");
    intake
        .import(scope, &[cost.source_id], cost_row.to_string().as_bytes())
        .unwrap();
    for n in 1..=3 {
        intake
            .import(scope, &[receptions], sample("observation", n, 5).as_bytes())
            .unwrap();
    }
    let mut data: Value = serde_json::from_str(&sample("observation", 4, 0)).unwrap();
    data["rows"][0]["observation"] = json!({"state":"missing"});
    intake
        .import(scope, &[receptions], data.to_string().as_bytes())
        .unwrap();
    let (mut source, _) = existing();
    {
        let mut case = request_for(
            &mut source,
            &mut intake,
            data.to_string().replace("observation", COLUMN).as_bytes(),
        );
        case.receive(review, key, before(), Report::Fixed).unwrap();
        case.verify(review, key, |_, _| true).unwrap();
        case.authorize_correction(review, key, rev(6)).unwrap();
        case.recover(review, key, sample(COLUMN, 6, 0).as_bytes())
            .unwrap()
            .unwrap();
        assert_eq!(case.status(review, key, before()), Ok(Status::Resolved));
    }
    assert_eq!(
        plan(&intake, scope, cost.source_id, receptions, None),
        Ok(Plan::Waiting)
    );
    let fifth = sample("observation", 5, 1);
    let receipt = intake
        .import(scope, &[receptions], fifth.as_bytes())
        .unwrap();
    assert_eq!(receipt.rows, [Decision::Late]);
    assert_eq!(
        intake.current(scope, receptions),
        Ok(Current::Available(expected(6, 0)))
    );
    let Plan::Publish {
        receptions: history,
        ..
    } = plan(&intake, scope, cost.source_id, receptions, None).unwrap()
    else {
        panic!("履歴がそろったので発行できる");
    };
    assert_eq!(history.len(), 6);
    assert_eq!(history[3].observation, Observation::Missing);
    assert_eq!(history[4], expected(5, 1));
    assert_eq!(history[5], expected(6, 0));
}

#[test]
fn recorded_missing_requires_a_separately_authorized_correction() {
    let (mut source, mut intake) = existing();
    let (review, key) = (review(), key());
    let scope = review.scope;
    let id_source = review.definition.source_id;
    let mut data: Value = serde_json::from_str(&sample("observation", 4, 0)).unwrap();
    data["rows"][0]["observation"] = json!({"state":"missing"});
    intake
        .import(scope, &[id_source], data.to_string().as_bytes())
        .unwrap();
    let previous = expected(4, 0).source;
    let report = Target::Report {
        id: id(6),
        revision: rev(1),
    };
    intake.track(scope, report, &[previous]).unwrap();
    let missing = data.to_string().replace("observation", COLUMN);
    let zero = sample(COLUMN, 5, 0);
    {
        let mut case = request_for(&mut source, &mut intake, missing.as_bytes());
        case.receive(review, key, before(), Report::Fixed).unwrap();
        assert_eq!(
            case.authorize_correction(review, key, rev(5)),
            Err(Error::VerificationRequired)
        );
        assert_eq!(case.verify(review, key, |_, _| true), Ok(true));
        assert_eq!(
            case.recover(review, key, zero.as_bytes()),
            Err(Error::WrongRevision)
        );
        assert_eq!(
            case.authorize_correction(review, key, rev(4)),
            Err(Error::WrongRevision)
        );
        let revoked = Review {
            active: false,
            ..review
        };
        assert!(case.authorize_correction(revoked, key, rev(5)).is_err());
        case.authorize_correction(review, key, rev(5)).unwrap();
        let wrong_unit = zero.replace("件", "件／日");
        assert_eq!(
            case.recover(review, key, wrong_unit.as_bytes()),
            Err(Error::Collection(Unresolved::Quarantined(Fault::Unit)))
        );
        case.authorize_correction(review, key, rev(5)).unwrap();
        assert_eq!(
            case.authorize_correction(review, key, rev(6)),
            Err(Error::WrongRevision)
        );
        for n in [4, 6] {
            assert_eq!(
                case.recover(review, key, sample(COLUMN, n, 0).as_bytes()),
                Err(Error::WrongRevision)
            );
        }
        let first = case.recover(review, key, zero.as_bytes()).unwrap().unwrap();
        assert_eq!(first.rows, [Decision::Updated]);
        assert_eq!(first.recheck, [report]);
        assert_eq!(case.recover(review, key, zero.as_bytes()), Ok(None));
        assert_eq!(
            case.receipt(review, key).unwrap().unwrap().recheck,
            [report]
        );
        assert_eq!(case.status(review, key, before()), Ok(Status::Resolved));
        assert_eq!(case.request(review).unwrap().key, key);
    }
    assert_eq!(
        intake.cited(scope, previous).unwrap().observation,
        Observation::Missing
    );
    assert_eq!(
        intake.current(scope, id_source),
        Ok(Current::Available(expected(5, 0)))
    );
}

#[test]
fn unreceived_gap_stays_on_the_requested_version_and_needs_verified_meaning() {
    let (mut source, mut intake) = existing();
    let (review, key) = (review(), key());
    let next = sample(COLUMN, 4, 0);
    let mut missing: Value = serde_json::from_str(&next).unwrap();
    missing["rows"][0][COLUMN] = json!({"state":"missing"});
    let mut case = request_for(&mut source, &mut intake, missing.to_string().as_bytes());
    case.receive(review, key, before(), Report::Fixed).unwrap();
    let unchecked = Review {
        meaning_verified: false,
        ..review
    };
    assert_eq!(
        case.verify(unchecked, key, |_, _| panic!("意味確認前は追試しない")),
        Err(Error::Collection(Unresolved::Quarantined(Fault::Meaning)))
    );
    assert_eq!(
        case.status(review, key, before()),
        Ok(Status::AwaitingVerification)
    );
    assert_eq!(case.verify(review, key, |_, _| true), Ok(true));
    assert_eq!(
        case.authorize_correction(review, key, rev(5)),
        Err(Error::WrongRevision)
    );
    assert_eq!(
        case.recover(review, key, next.as_bytes())
            .unwrap()
            .unwrap()
            .rows,
        [Decision::Updated]
    );
}

#[test]
fn failed_column_check_cannot_be_overridden_by_the_verifier() {
    for known in [true, false] {
        let (mut source, mut intake) = existing();
        let (permission, key) = (review(), key());
        let old = sample(COLUMN, 4, if known { 1 } else { 0 });
        let new = sample(RENAMED, 4, 0);
        let check = Review {
            meaning_verified: known,
            ..permission
        };
        {
            let mut case = request_for(&mut source, &mut intake, new.as_bytes());
            case.receive(permission, key, before(), Report::Fixed)
                .unwrap();
            assert_eq!(
                case.verify(permission, key, |trial, _| {
                    let result = trial.rename(
                        check,
                        RENAMED,
                        old.as_bytes(),
                        new.as_bytes(),
                        expected(4, 0),
                    );
                    assert!(result.is_err());
                    true
                }),
                Ok(false)
            );
            assert_eq!(
                case.status(permission, key, before()),
                Ok(Status::Unresolved)
            );
        }
        assert_eq!(
            source.restore(permission),
            Err(Unresolved::Held(Hold::NoPreviousSetting))
        );
        source
            .recover(
                permission,
                &mut intake,
                rev(4),
                sample(COLUMN, 4, 0).as_bytes(),
            )
            .unwrap();
    }
}

#[test]
fn verified_rename_is_applied_to_the_same_source_before_recovery() {
    let (mut source, mut intake) = existing();
    let (review, key) = (review(), key());
    let old = sample(COLUMN, 4, 0);
    let new = sample(RENAMED, 4, 0);
    {
        let mut case = request_for(&mut source, &mut intake, new.as_bytes());
        assert_eq!(
            case.request(review).unwrap().handoff,
            Fault::Column.handoff()
        );
        case.receive(review, key, before(), Report::Fixed).unwrap();
        assert_eq!(
            case.verify(review, key, |source, review| source
                .rename(
                    review,
                    RENAMED,
                    old.as_bytes(),
                    new.as_bytes(),
                    expected(4, 0)
                )
                .is_ok()),
            Ok(true)
        );
        assert_eq!(
            case.status(review, key, before()),
            Ok(Status::AwaitingRecovery)
        );
        assert_eq!(
            case.recover(review, key, old.as_bytes()),
            Err(Error::Collection(Unresolved::Quarantined(Fault::Column)))
        );
        assert_eq!(
            case.recover(review, key, new.as_bytes())
                .unwrap()
                .unwrap()
                .rows,
            [Decision::Updated]
        );
    }
    assert_eq!(
        intake.current(review.scope, review.definition.source_id),
        Ok(Current::Available(expected(4, 0)))
    );
}

#[test]
fn wrong_revision_at_start_does_not_hold_current_and_valid_input_needs_no_request() {
    let (mut source, mut intake) = existing();
    let (review, key) = (review(), key());
    let wrong = sample(COLUMN, 5, 0);
    let next = sample(COLUMN, 4, 0);
    assert!(matches!(
        Improvement::start(
            &mut source,
            &mut intake,
            review,
            key,
            before(),
            deadline(),
            wrong.as_bytes()
        ),
        Err(Error::WrongRevision)
    ));
    assert!(matches!(
        Improvement::start(
            &mut source,
            &mut intake,
            review,
            key,
            deadline(),
            deadline(),
            next.as_bytes()
        ),
        Err(Error::Deadline)
    ));
    assert!(matches!(
        Improvement::start(
            &mut source,
            &mut intake,
            review,
            RequestKey {
                request_id: review.definition.source_id,
                ..key
            },
            before(),
            deadline(),
            next.as_bytes(),
        ),
        Err(Error::CorrelationId)
    ));
    assert_eq!(
        intake.current(review.scope, review.definition.source_id),
        Ok(Current::Available(expected(3, 5)))
    );
    let Started::Recovered(receipt) = Improvement::start(
        &mut source,
        &mut intake,
        review,
        key,
        before(),
        deadline(),
        next.as_bytes(),
    )
    .unwrap() else {
        panic!("正常な再取得に依頼は不要");
    };
    assert_eq!(receipt.rows, [Decision::Updated]);
}
