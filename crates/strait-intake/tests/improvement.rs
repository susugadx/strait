use serde_json::{Value, json};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use strait_contract::{Finality, Id, Purpose, Revision, SourceRef, Timestamp, WorkScope};
use strait_intake::improvement::resume::{Claim, Pending, Verification, VerificationStart};
use strait_intake::{
    Current, Decision, Definition, Entry, Intake, Metric, Observation, Target,
    improvement::{Error, Improvement, Report, Request, RequestKey, Started, Status, resume},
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

fn recorded_missing() -> (Source, Intake, Target, String) {
    let (source, mut intake) = existing();
    let review = review();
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
    (source, intake, report, missing)
}

#[test]
fn recorded_missing_requires_a_separately_authorized_correction() {
    let (mut source, mut intake, report, missing) = recorded_missing();
    let (review, key) = (review(), key());
    let scope = review.scope;
    let id_source = review.definition.source_id;
    let previous = expected(4, 0).source;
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

fn interrupted() -> Vec<u8> {
    let (mut source, mut intake) = existing();
    let permission = review();
    let report = Target::Report {
        id: id(6),
        revision: rev(1),
    };
    intake
        .track(permission.scope, report, &[expected(3, 5).source])
        .unwrap();
    let next = sample(RENAMED, 4, 0);
    source
        .rename(
            permission,
            RENAMED,
            sample(COLUMN, 4, 0).as_bytes(),
            next.as_bytes(),
            expected(4, 0),
        )
        .unwrap();
    let bad = next.replace("件", "件／日");
    let mut case = request_for(&mut source, &mut intake, bad.as_bytes());
    resume::save(&mut case, permission, &[permission.definition]).unwrap()
}

fn collect_after_interrupt(report: Report) -> Vec<u8> {
    collect_saved(&interrupted(), report)
}

fn collect_saved(bytes: &[u8], report: Report) -> Vec<u8> {
    let empty = Review {
        exploration_remaining: Some(0),
        ..review()
    };
    let definitions = &[empty.definition];
    resume::restore(empty, definitions, key(), deadline(), bytes, |case| {
        assert_eq!(
            case.request(empty),
            Ok(Request {
                key: key(),
                handoff: Fault::Unit.handoff(),
            })
        );
        assert_eq!(
            case.status(empty, key(), before()),
            Ok(Status::AwaitingReport)
        );
        case.receive(empty, key(), before(), report).unwrap();
        if report == Report::Fixed {
            assert_no_direct_verification(case);
        }
        resume::save(case, empty, definitions).unwrap()
    })
    .unwrap()
}

fn pending(bytes: &[u8]) -> Pending<'_> {
    Pending {
        key: key(),
        deadline: deadline(),
        generation: 2,
        bytes,
    }
}

// 架空の信頼側。保存世代が変わっても同じ依頼の開始記録は一つ。
struct Journal<'a> {
    current: Pending<'a>,
    started: AtomicBool,
}

impl<'a> Journal<'a> {
    fn new(bytes: &'a [u8]) -> Self {
        Self {
            current: pending(bytes),
            started: AtomicBool::new(false),
        }
    }

    fn claim(&self, start: VerificationStart<'_>) -> Claim {
        if start.scope != review().scope
            || start.definition != review().definition
            || start.request.key != self.current.key
            || start.request.deadline != self.current.deadline
            || start.request.generation != self.current.generation
            || start.request.bytes != self.current.bytes
            || start.received_at != before()
            || self.started.swap(true, Ordering::SeqCst)
        {
            return Claim::Hold;
        }
        Claim::Recorded
    }
}

fn verify_unit(bytes: &[u8], passed: bool) -> Vec<u8> {
    let journal = Journal::new(bytes);
    let (result, saved) = resume::verify(
        review(),
        &[review().definition],
        pending(bytes),
        |start| journal.claim(start),
        |_, _| {
            assert!(journal.started.load(Ordering::SeqCst));
            passed
        },
    )
    .unwrap();
    let expected = if passed {
        Verification::Passed { correction: None }
    } else {
        Verification::Failed
    };
    assert_eq!(result, expected);
    saved
}

fn assert_no_direct_verification(case: &mut Improvement<'_>) {
    let (review, key) = (review(), key());
    assert_eq!(
        case.verify(review, key, |_, _| panic!("開始記録のない追試")),
        Err(Error::SavedRequest)
    );
    assert_eq!(
        case.authorize_correction(review, key, rev(5)),
        Err(Error::VerificationRequired)
    );
    assert_eq!(
        case.recover(review, key, sample(RENAMED, 4, 0).as_bytes()),
        Err(Error::VerificationRequired)
    );
    assert!(resume::save_verified(case, review, &[review.definition]).is_err());
}

#[test]
fn saving_before_or_after_receipt_blocks_the_original_direct_path() {
    let (review, key) = (review(), key());
    for before_receipt in [true, false] {
        let (mut source, mut intake) = existing();
        let bad = sample(COLUMN, 4, 0).replace("件", "件／日");
        let mut case = request_for(&mut source, &mut intake, bad.as_bytes());
        if before_receipt {
            resume::save(&mut case, review, &[review.definition]).unwrap();
        }
        case.receive(review, key, before(), Report::Fixed).unwrap();
        if !before_receipt {
            resume::save(&mut case, review, &[review.definition]).unwrap();
        }
        assert_no_direct_verification(&mut case);
    }
}

#[test]
fn a_trial_requires_current_permission_and_a_matching_fixed_report_before_claim() {
    let review = review();
    let refuse = |permission: Review, request: Pending<'_>| {
        resume::verify(
            permission,
            &[permission.definition],
            request,
            |_| panic!("照合前に開始を記録しない"),
            |_, _| panic!("照合前に追試しない"),
        )
        .unwrap_err()
    };
    for bytes in [
        interrupted(),
        collect_after_interrupt(Report::Unresolved),
        verified_missing(true),
    ] {
        assert_eq!(refuse(review, pending(&bytes)), resume::Error::Invalid);
    }
    let bytes = collect_after_interrupt(Report::Fixed);
    let request = pending(&bytes);
    let mut other = review;
    other.scope.work_id = id(8);
    let mut source = review;
    source.definition.source_id = id(8);
    for permission in [other, source] {
        assert_eq!(refuse(permission, request), resume::Error::Invalid);
    }
    let mut revision = request;
    revision.key.revision = rev(5);
    let mut correlation = request;
    correlation.key.request_id = id(8);
    let mut due = request;
    due.deadline = before();
    for wrong in [revision, correlation, due] {
        assert_eq!(refuse(review, wrong), resume::Error::Invalid);
    }
    let mut revoked = review;
    revoked.active = false;
    let mut unchecked = review;
    unchecked.meaning_verified = false;
    let mut empty = review;
    empty.exploration_remaining = Some(0);
    let mut unknown = review;
    unknown.exploration_remaining = None;
    for (permission, reason) in [
        (revoked, Unresolved::Held(Hold::Revoked)),
        (unchecked, Unresolved::Quarantined(Fault::Meaning)),
        (empty, Unresolved::Held(Hold::Quota)),
        (unknown, Unresolved::Held(Hold::Quota)),
    ] {
        assert_eq!(
            refuse(permission, request),
            resume::Error::Collection(reason)
        );
    }
}

fn assert_held(request: Pending<'_>, claim: impl FnOnce(VerificationStart<'_>) -> Claim) {
    assert!(matches!(
        resume::verify(review(), &[review().definition], request, claim, |_, _| {
            panic!("開始が確認できない追試")
        }),
        Err(resume::Error::StartUnconfirmed)
    ));
}

#[test]
fn one_trial_for_two_readers_even_after_losing_the_result_and_resaving() {
    let bytes = collect_after_interrupt(Report::Fixed);
    let mut journal = Journal::new(&bytes);
    let mut stale = pending(&bytes);
    stale.generation -= 1;
    assert_held(stale, |start| journal.claim(start));
    let trials = AtomicUsize::new(0);
    let barrier = std::sync::Barrier::new(2);
    std::thread::scope(|scope| {
        let attempt = || {
            barrier.wait();
            resume::verify(
                review(),
                &[review().definition],
                pending(&bytes),
                |start| journal.claim(start),
                |_, _| {
                    assert!(journal.started.load(Ordering::SeqCst));
                    trials.fetch_add(1, Ordering::SeqCst);
                    true
                },
            )
        };
        let first = scope.spawn(attempt);
        let second = attempt();
        let results = [first.join().unwrap(), second];
        assert_eq!(results.iter().filter(|r| r.is_ok()).count(), 1);
        assert!(results.contains(&Err(resume::Error::StartUnconfirmed)));
    });
    assert_eq!(trials.load(Ordering::SeqCst), 1);
    assert_held(pending(&bytes), |start| journal.claim(start));
    let saved = resend_after_interruption(&bytes);
    journal.current.generation += 1;
    journal.current.bytes = &saved;
    assert_held(journal.current, |start| journal.claim(start));
}

fn resend_after_interruption(bytes: &[u8]) -> Vec<u8> {
    let (review, key) = (review(), key());
    let definitions = &[review.definition];
    resume::restore(review, definitions, key, deadline(), bytes, |case| {
        case.receive(review, key, deadline(), Report::Fixed)
            .unwrap();
        assert_no_direct_verification(case);
        let saved = resume::save(case, review, definitions).unwrap();
        assert!(saved == bytes);
        saved
    })
    .unwrap()
}

#[test]
fn lost_claim_response_and_unknown_records_do_not_run_a_trial() {
    let bytes = collect_after_interrupt(Report::Fixed);
    let journal = Journal::new(&bytes);
    assert_held(pending(&bytes), |start| {
        assert!(matches!(journal.claim(start), Claim::Recorded));
        Claim::Hold
    });
    assert_held(pending(&bytes), |start| journal.claim(start));
    assert_held(pending(&resend_after_interruption(&bytes)), |_| Claim::Hold);
}

#[test]
fn resume_twice_keeps_the_first_answer_tested_settings_and_one_recheck() {
    recover_saved(&collect_after_interrupt(Report::Fixed));
}

fn recover_saved(bytes: &[u8]) {
    let (review, key) = (review(), key());
    let definitions = &[review.definition];
    let unknown = Review {
        exploration_remaining: None,
        ..review
    };
    let later = time("2026-12-10T13:00:00Z");
    let next = sample(RENAMED, 4, 0);
    resume::restore(unknown, definitions, key, deadline(), bytes, |case| {
        assert_eq!(
            case.status(unknown, key, later),
            Ok(Status::AwaitingVerification)
        );
        case.receive(unknown, key, later, Report::Fixed).unwrap();
        assert_eq!(
            case.receive(unknown, key, later, Report::Unresolved),
            Err(Error::ConflictingReport)
        );
        assert!(resume::save(case, unknown, definitions).unwrap() == bytes);
        let quota = || Error::Collection(Unresolved::Held(Hold::Quota));
        assert_eq!(
            case.verify(unknown, key, |_, _| panic!("探索不可")),
            Err(quota())
        );
        assert_no_direct_verification(case);
    })
    .unwrap();

    let saved = verify_unit(bytes, true);
    let passed = Verification::Passed { correction: None };
    let (mut source, mut intake, ()) = with_verified(&saved, passed, |case| {
        let quota = || Error::Collection(Unresolved::Held(Hold::Quota));
        assert!(matches!(
            resume::save(case, review, definitions),
            Err(resume::Error::AfterVerification)
        ));
        assert_eq!(case.recover(unknown, key, next.as_bytes()), Err(quota()));
        assert_eq!(
            case.recover(review, key, sample(RENAMED, 4, 1).as_bytes()),
            Err(Error::Collection(Unresolved::Quarantined(Fault::Mismatch)))
        );
        let receipt = case.recover(review, key, next.as_bytes()).unwrap().unwrap();
        assert_eq!(receipt.rows, [Decision::Updated]);
        assert_eq!(
            receipt.recheck,
            [Target::Report {
                id: id(6),
                revision: rev(1)
            }]
        );
        assert_eq!(case.recover(unknown, key, next.as_bytes()), Ok(None));
        assert!(matches!(
            resume::save(case, review, definitions),
            Err(resume::Error::AfterVerification)
        ));
    });
    let old = expected(3, 5);
    assert_eq!(intake.cited(review.scope, old.source), Ok(old));
    assert_eq!(
        intake.current(review.scope, review.definition.source_id),
        Ok(Current::Available(expected(4, 0)))
    );
    source.restore(review).unwrap();
    let replay = source
        .recover(review, &mut intake, rev(4), sample(COLUMN, 4, 0).as_bytes())
        .unwrap();
    assert_eq!(replay.rows, [Decision::Replay]);
    assert!(replay.recheck.is_empty());
}

fn verified_missing(passed: bool) -> Vec<u8> {
    let (mut source, mut intake, _, missing) = recorded_missing();
    let mut case = request_for(&mut source, &mut intake, missing.as_bytes());
    let (review, key) = (review(), key());
    case.receive(review, key, before(), Report::Fixed).unwrap();
    assert_eq!(
        case.verify(review, key, |trial, review| {
            trial
                .rename(
                    review,
                    RENAMED,
                    sample(COLUMN, 5, 0).as_bytes(),
                    sample(RENAMED, 5, 0).as_bytes(),
                    expected(5, 0),
                )
                .unwrap();
            passed
        }),
        Ok(passed)
    );
    resume::save_verified(&case, review, &[review.definition]).unwrap()
}

fn with_verified<R>(
    bytes: &[u8],
    expected: Verification,
    next: impl FnOnce(&mut Improvement<'_>) -> R,
) -> (Source, Intake, R) {
    let empty = Review {
        exploration_remaining: None,
        ..review()
    };
    let definitions = &[empty.definition];
    let key = key();
    resume::restore_verified(
        empty,
        definitions,
        key,
        deadline(),
        expected,
        bytes,
        |case| {
            let later = time("2026-12-10T13:00:00Z");
            let passed = expected != Verification::Failed;
            let status = if passed {
                Status::AwaitingRecovery
            } else {
                Status::Unresolved
            };
            assert_eq!(case.request(empty).unwrap().key, key);
            assert_eq!(case.status(empty, key, later), Ok(status));
            case.receive(empty, key, later, Report::Fixed).unwrap();
            assert_eq!(
                case.receive(empty, key, later, Report::Unresolved),
                Err(Error::ConflictingReport)
            );
            assert_eq!(
                case.verify(empty, key, |_, _| panic!("追試を繰り返さない")),
                Ok(passed)
            );
            assert_eq!(
                resume::save(case, empty, definitions),
                Err(resume::Error::AfterVerification)
            );
            assert!(resume::save_verified(case, empty, definitions).unwrap() == bytes);
            next(case)
        },
    )
    .unwrap()
}

fn selected(n: i32) -> Verification {
    Verification::Passed {
        correction: Some(rev(n)),
    }
}

fn select_correction(bytes: &[u8], n: i32) -> Vec<u8> {
    let (review, key) = (review(), key());
    let (_, _, saved) = with_verified(bytes, Verification::Passed { correction: None }, |case| {
        let empty = Review {
            exploration_remaining: Some(0),
            ..review
        };
        assert_eq!(
            case.authorize_correction(empty, key, rev(n)),
            Err(Error::Collection(Unresolved::Held(Hold::Quota)))
        );
        case.authorize_correction(review, key, rev(n)).unwrap();
        resume::save_verified(case, review, &[review.definition]).unwrap()
    });
    saved
}

fn quarantine_correction(bytes: &[u8]) -> Vec<u8> {
    let (review, key) = (review(), key());
    let (_, _, saved) = with_verified(bytes, selected(5), |case| {
        let wrong_unit = sample(RENAMED, 5, 0).replace("件", "件／日");
        assert_eq!(
            case.recover(review, key, wrong_unit.as_bytes()),
            Err(Error::Collection(Unresolved::Quarantined(Fault::Unit)))
        );
        resume::save_verified(case, review, &[review.definition]).unwrap()
    });
    saved
}

fn recover_correction(bytes: &[u8]) {
    let (review, key) = (review(), key());
    let (mut source, mut intake, ()) = with_verified(bytes, selected(5), |case| {
        let empty = Review {
            exploration_remaining: Some(0),
            ..review
        };
        case.authorize_correction(empty, key, rev(5)).unwrap();
        assert_eq!(
            case.authorize_correction(review, key, rev(6)),
            Err(Error::WrongRevision)
        );
        for n in [4, 6] {
            assert_eq!(
                case.recover(review, key, sample(RENAMED, n, 0).as_bytes()),
                Err(Error::WrongRevision)
            );
        }
        let zero = sample(RENAMED, 5, 0);
        assert_eq!(
            case.recover(empty, key, zero.as_bytes()),
            Err(Error::Collection(Unresolved::Held(Hold::Quota)))
        );
        assert_eq!(
            case.recover(review, key, sample(RENAMED, 5, 1).as_bytes()),
            Err(Error::Collection(Unresolved::Quarantined(Fault::Mismatch)))
        );
        let first = case.recover(review, key, zero.as_bytes()).unwrap().unwrap();
        assert_eq!(first.rows, [Decision::Updated]);
        assert_eq!(
            first.recheck,
            [Target::Report {
                id: id(6),
                revision: rev(1),
            }]
        );
        assert_eq!(case.recover(empty, key, zero.as_bytes()), Ok(None));
        assert_eq!(case.receipt(empty, key).unwrap().unwrap().recheck.len(), 1);
        assert_eq!(case.status(empty, key, deadline()), Ok(Status::Resolved));
        assert!(resume::save_verified(case, review, &[review.definition]).is_err());
    });
    assert_eq!(
        intake
            .cited(review.scope, expected(4, 0).source)
            .unwrap()
            .observation,
        Observation::Missing
    );
    assert_eq!(
        intake.current(review.scope, review.definition.source_id),
        Ok(Current::Available(expected(5, 0)))
    );
    source.restore(review).unwrap();
    let replay = source
        .recover(review, &mut intake, rev(5), sample(COLUMN, 5, 0).as_bytes())
        .unwrap();
    assert_eq!(replay.rows, [Decision::Replay]);
    assert!(replay.recheck.is_empty());
}

fn resume_failed(bytes: &[u8]) {
    let (review, key) = (review(), key());
    let (mut source, intake, ()) = with_verified(bytes, Verification::Failed, |case| {
        assert_eq!(
            case.authorize_correction(review, key, rev(5)),
            Err(Error::VerificationRequired)
        );
        assert_eq!(
            case.recover(review, key, sample(COLUMN, 4, 0).as_bytes()),
            Err(Error::VerificationRequired)
        );
    });
    assert_eq!(
        source.restore(review),
        Err(Unresolved::Held(Hold::NoPreviousSetting))
    );
    assert_eq!(
        intake.current(review.scope, review.definition.source_id),
        Ok(Current::Held {
            last: Some(expected(4, 0).source)
        })
    );
}

#[test]
fn resume_in_new_processes_before_and_after_receipt() {
    use std::env;
    use std::io::{Read, Write};
    use std::process::{Command, Stdio};

    const TEST: &str = "resume_in_new_processes_before_and_after_receipt";
    const STAGE: &str = "STRAIT_IMPROVEMENT_TEST_STAGE";
    const ARGS: [&str; 3] = ["--exact", TEST, "--nocapture"];
    const LIMIT: usize = 16 * 1024;

    fn run(stage: &str, bytes: &[u8]) {
        assert!(bytes.len() <= LIMIT);
        let mut child = Command::new(env::current_exe().unwrap())
            .args(ARGS)
            .env(STAGE, stage)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let sent = child.stdin.take().unwrap().write_all(bytes);
        let output = child.wait_with_output().unwrap();
        sent.unwrap();
        assert!(output.status.success(), "再開試験の失敗 {stage}");
        // --exact の対象が0件でも終了値は成功になり得る。試験本体の完了を確かめる。
        let marker = format!("improvement-resumed-{stage}");
        assert!(
            output
                .stdout
                .split(|&b| b == b'\n')
                .any(|line| line == marker.as_bytes())
        );
    }

    let stage = match env::var(STAGE) {
        Err(env::VarError::NotPresent) => {
            run("before", &interrupted());
            let bytes = collect_after_interrupt(Report::Fixed);
            // 合否と形式2の確定前に中断し、開始済みの記録と元の形式1だけが残る。
            let _ = verify_unit(&bytes, true);
            run("started", &bytes);
            run("failed", &verified_missing(false));
            return run("passed", &verified_missing(true));
        }
        Ok(stage) => stage,
        _ => panic!("再開段階が不正"),
    };
    assert!(
        env::args_os()
            .skip(1)
            .eq(ARGS.map(std::ffi::OsString::from))
    );
    let read = || {
        let mut bytes = Vec::new();
        std::io::stdin()
            .take(LIMIT as u64 + 1)
            .read_to_end(&mut bytes)
            .unwrap();
        assert!(!bytes.is_empty() && bytes.len() <= LIMIT);
        bytes
    };
    match stage.as_str() {
        "before" => run("after", &collect_saved(&read(), Report::Fixed)),
        "after" => recover_saved(&read()),
        "started" => {
            let bytes = resend_after_interruption(&read());
            let journal = Journal::new(&bytes);
            journal.started.store(true, Ordering::SeqCst);
            assert_held(pending(&bytes), |start| journal.claim(start));
        }
        "failed" => resume_failed(&read()),
        "passed" => run("selected", &select_correction(&read(), 5)),
        "selected" => run("held", &quarantine_correction(&read())),
        "held" => recover_correction(&read()),
        _ => panic!("再開段階が不正"),
    }
    println!("\nimprovement-resumed-{stage}");
}

#[test]
fn verified_resume_keeps_the_original_revision_without_a_correction() {
    let (review, key) = (review(), key());
    let definitions = &[review.definition];
    let bytes = collect_after_interrupt(Report::Fixed);
    let saved = verify_unit(&bytes, true);
    let passed = Verification::Passed { correction: None };
    resume::restore_verified(
        review,
        definitions,
        key,
        deadline(),
        passed,
        &saved,
        |case| {
            assert_eq!(case.verify(review, key, |_, _| panic!()), Ok(true));
            assert_eq!(
                case.authorize_correction(review, key, rev(5)),
                Err(Error::WrongRevision)
            );
            let zero = sample(RENAMED, 4, 0);
            assert_eq!(
                case.recover(review, key, zero.as_bytes())
                    .unwrap()
                    .unwrap()
                    .rows,
                [Decision::Updated]
            );
        },
    )
    .unwrap();
}

#[test]
fn verified_resume_requires_the_same_phase_decision_and_authorization() {
    let (review, key) = (review(), key());
    let definitions = &[review.definition];
    let revoked = Review {
        active: false,
        ..review
    };
    let mut other = review;
    other.scope.work_id = id(8);
    let other_key = RequestKey {
        request_id: id(8),
        ..key
    };
    let mut other_terms = review;
    other_terms.definition.usage_terms_id = id(8);
    let reject = |permission, plan: &[Definition], key, due, expected, bytes: &[u8]| {
        assert!(
            resume::restore_verified(permission, plan, key, due, expected, bytes, |_| {
                panic!("照合に失敗した状態を使わない")
            })
            .is_err()
        );
    };
    let passed = Verification::Passed { correction: None };
    for bytes in [
        interrupted(),
        collect_after_interrupt(Report::Fixed),
        collect_after_interrupt(Report::Unresolved),
    ] {
        reject(review, definitions, key, deadline(), passed, &bytes);
        reject(
            review,
            definitions,
            key,
            deadline(),
            Verification::Failed,
            &bytes,
        );
        resume::restore(review, definitions, key, deadline(), &bytes, |case| {
            assert!(resume::save_verified(case, review, definitions).is_err());
        })
        .unwrap();
    }
    let pending = verified_missing(true);
    let bytes = select_correction(&pending, 5);
    let expected = selected(5);
    for permission in [revoked, other, other_terms] {
        reject(permission, definitions, key, deadline(), expected, &bytes);
    }
    reject(
        review,
        &[other_terms.definition],
        key,
        deadline(),
        expected,
        &bytes,
    );
    reject(review, definitions, other_key, deadline(), expected, &bytes);
    reject(review, definitions, key, before(), expected, &bytes);
    reject(review, definitions, key, deadline(), expected, &pending);
    reject(
        review,
        definitions,
        key,
        deadline(),
        passed,
        &verified_missing(false),
    );
    for mismatch in [Verification::Failed, passed, selected(6)] {
        reject(review, definitions, key, deadline(), mismatch, &bytes);
    }
    assert!(resume::restore(review, definitions, key, deadline(), &bytes, |_| panic!()).is_err());
    with_verified(&bytes, expected, |case| {
        assert_eq!(
            resume::save_verified(case, revoked, definitions),
            Err(resume::Error::Collection(Unresolved::Held(Hold::Revoked)))
        );
        assert!(resume::save_verified(case, review, &[other_terms.definition]).is_err());
    });
}

#[test]
fn verified_resume_checks_first_receipt_and_only_the_two_possible_hold_limits() {
    let review = review();
    let definitions = &[review.definition];
    let pending = verified_missing(true);
    let saved = select_correction(&pending, 6);
    let original = std::str::from_utf8(&saved).unwrap();
    assert!(original.contains(r#""received_at":"2026-12-09T12:00:00Z""#));
    with_verified(&saved, selected(6), |_| ());
    for (from, to, expected) in [
        (r#""format":2"#, r#""format":1"#, selected(6)),
        ("12:00:00Z", "13:00:00Z", selected(6)),
        (r#""held_until":4"#, r#""held_until":5"#, selected(6)),
        (r#""correction":6"#, r#""correction":4"#, selected(4)),
        (RENAMED, COLUMN, selected(6)),
    ] {
        let changed = original.replace(from, to);
        assert!(changed != original);
        assert!(
            resume::restore_verified(
                review,
                definitions,
                key(),
                deadline(),
                expected,
                changed.as_bytes(),
                |_| panic!("不整合のある保存物を使わない"),
            )
            .is_err()
        );
    }
}

#[test]
fn resumed_overdue_and_negative_answers_stay_distinct_from_a_failed_check() {
    let (review, key) = (review(), key());
    let definitions = &[review.definition];
    for report in [None, Some(Report::Unresolved), Some(Report::Fixed)] {
        let bytes = report.map_or_else(interrupted, collect_after_interrupt);
        resume::restore(review, definitions, key, deadline(), &bytes, |case| {
            let later = time("2026-12-10T13:00:00Z");
            match report {
                None => {
                    assert_eq!(case.status(review, key, deadline()), Ok(Status::Overdue));
                    assert_eq!(
                        case.receive(review, key, deadline(), Report::Fixed),
                        Err(Error::Deadline)
                    );
                }
                Some(Report::Unresolved) => {
                    assert_eq!(case.status(review, key, later), Ok(Status::Unresolved));
                    case.receive(review, key, later, Report::Unresolved)
                        .unwrap();
                    assert_eq!(
                        case.receive(review, key, later, Report::Fixed),
                        Err(Error::ConflictingReport)
                    );
                }
                Some(Report::Fixed) => assert_no_direct_verification(case),
            }
            assert!(resume::save(case, review, definitions).unwrap() == bytes);
        })
        .unwrap();
        let intake = if report == Some(Report::Fixed) {
            let saved = verify_unit(&bytes, false);
            with_verified(&saved, Verification::Failed, |_| ()).1
        } else {
            #[derive(serde::Deserialize)]
            struct Snapshot<'a> {
                #[serde(borrow)]
                intake: &'a serde_json::value::RawValue,
            }
            let state: Snapshot = serde_json::from_slice(&bytes).unwrap();
            let raw = state.intake.get().as_bytes();
            strait_intake::checkpoint::restore(review.scope, definitions, raw).unwrap()
        };
        assert_eq!(
            intake.current(review.scope, review.definition.source_id),
            Ok(Current::Held {
                last: Some(expected(3, 5).source)
            })
        );
    }
}

#[test]
fn resume_rejects_another_source_held_at_the_same_revision() {
    let (a, mut b) = (review(), review());
    b.definition.source_id = id(8);
    let definitions = &[a.definition, b.definition];
    let mut intake = Intake::new(a.scope, definitions).unwrap();
    let (mut source, _) = existing();
    source
        .recover(a, &mut intake, rev(3), sample(COLUMN, 3, 5).as_bytes())
        .unwrap();

    let mut row: Value = serde_json::from_str(&sample("observation", 4, 0)).unwrap();
    row["rows"][0]["source_id"] = json!(b.definition.source_id);
    row["rows"][0]["unit"] = json!("件／日");
    let receipt = intake
        .import(
            b.scope,
            &[b.definition.source_id],
            row.to_string().as_bytes(),
        )
        .unwrap();
    assert_eq!(receipt.rows, [Decision::WrongUnit]);
    assert_eq!(
        intake.current(b.scope, b.definition.source_id),
        Ok(Current::Held { last: None })
    );

    let bad = sample(RENAMED, 4, 0);
    let mut case = request_for(&mut source, &mut intake, bad.as_bytes());
    let request = case.request(a).unwrap();
    let bytes = resume::save(&mut case, a, definitions).unwrap();
    assert_eq!(
        resume::restore(b, definitions, key(), deadline(), &bytes, |_| {
            panic!("別出典に保存した依頼を渡さない")
        }),
        Err(resume::Error::Invalid)
    );
    resume::restore(a, definitions, key(), deadline(), &bytes, |case| {
        assert_eq!(case.request(a), Ok(request));
    })
    .unwrap();
}

#[test]
fn resume_rejects_another_request_with_the_same_revision_and_inconsistent_state() {
    let (review, key) = (review(), key());
    let definitions = &[review.definition];
    let bytes = collect_after_interrupt(Report::Fixed);
    let revoked = Review {
        active: false,
        ..review
    };
    let other_work = Review {
        scope: WorkScope {
            work_id: id(8),
            ..review.scope
        },
        ..review
    };
    let other_terms = Review {
        definition: Definition {
            usage_terms_id: id(8),
            ..review.definition
        },
        ..review
    };
    let other_key = RequestKey {
        request_id: id(8),
        ..key
    };
    let reject = |permission, plan: &[Definition], target, due, data: &[u8]| {
        assert!(
            resume::restore(permission, plan, target, due, data, |_| {
                panic!("照合前に内容を渡さない")
            })
            .is_err()
        );
    };
    for permission in [revoked, other_work, other_terms] {
        reject(permission, definitions, key, deadline(), &bytes);
    }
    reject(review, &[other_terms.definition], key, deadline(), &bytes);
    reject(review, definitions, other_key, deadline(), &bytes);
    reject(review, definitions, key, before(), &bytes);
    let original = std::str::from_utf8(&bytes).unwrap();
    for (from, to) in [
        ("12:00:00Z", "13:00:00Z"),
        (r#""held_until":4"#, r#""held_until":3"#),
        (RENAMED, COLUMN),
        (COLUMN, "unit"),
    ] {
        let changed = original.replace(from, to);
        assert!(changed != original);
        reject(review, definitions, key, deadline(), changed.as_bytes());
    }
    resume::restore(review, definitions, key, deadline(), &bytes, |case| {
        assert_eq!(
            resume::save(case, revoked, definitions),
            Err(resume::Error::Collection(Unresolved::Held(Hold::Revoked)))
        );
        assert_eq!(
            case.receive(revoked, key, before(), Report::Fixed),
            Err(Error::Collection(Unresolved::Held(Hold::Revoked)))
        );
        assert!(resume::save(case, review, definitions).unwrap() == bytes);
    })
    .unwrap();
}
