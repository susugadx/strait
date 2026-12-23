//! 列名の変更1件だけを扱う架空試験。依頼は標準出力、信頼側の経過は標準エラー。
use std::{
    io::{self, Read, Write},
    process::ExitCode,
};

use serde::Deserialize;
use serde_json::{Value, json};
use strait_contract::{Finality, Id, Purpose, Revision, SourceRef, Timestamp, WorkScope};
use strait_intake::{
    Current, Decision, Definition, Entry, Intake, Metric, Observation, Target,
    improvement::{Error, Improvement, Report, RequestKey, Started, Status},
    qualification::{Access, Fault, Review, Source, Unresolved},
};

const OLD: &str = "prior_count";
const NEW: &str = "revised_count";
const LIMIT: u64 = 512;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reply {
    request_id: Id,
    revision: Revision,
    report: String,
}

// 返答と任意の再送をまとめて確かめる。途中まで正しくても先に受領しない。
fn replies(key: RequestKey) -> Option<Vec<Report>> {
    let mut input = String::new();
    let size = io::stdin()
        .lock()
        .take(LIMIT + 1)
        .read_to_string(&mut input)
        .ok()?;
    if size as u64 > LIMIT || !input.ends_with('\n') {
        return None;
    }
    let mut reports = Vec::new();
    for line in input.lines() {
        if reports.len() == 2 || !line.trim_start().starts_with('{') {
            return None;
        }
        let reply: Reply = serde_json::from_str(line).ok()?;
        if reply.request_id != key.request_id || reply.revision != key.revision {
            return None;
        }
        let report = match reply.report.as_str() {
            "Fixed" => Report::Fixed,
            "Unresolved" => Report::Unresolved,
            _ => return None,
        };
        if reports.first().is_some_and(|first| *first != report) {
            return None;
        }
        reports.push(report);
    }
    Some(reports)
}

fn id(n: u8) -> Id {
    format!("30000000-0000-0000-0000-{n:012}")
        .try_into()
        .unwrap()
}

fn time(s: &str) -> Timestamp {
    s.to_owned().try_into().unwrap()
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
        exploration_remaining: Some(10),
        meaning_verified: true,
    }
}

fn expected(n: i32, value: u64) -> Entry {
    Entry {
        source: SourceRef {
            source_id: id(3),
            revision: n.try_into().unwrap(),
        },
        acquired_at: time("2026-12-09T10:00:00Z"),
        observation: Observation::Measured {
            value,
            finality: Finality::Final,
        },
    }
}

fn sample(column: &str, revision: i32, value: Option<u64>) -> Vec<u8> {
    let observation: Value = match value {
        Some(n) => json!({"state":"measured","value":n.to_string(),"finality":"final"}),
        None => json!({"state":"missing"}),
    };
    serde_json::to_vec(&json!({"scope":review().scope,"rows":[{
        "source_id":id(3),"revision":revision,"unit":"件",
        "acquired_at":"2026-12-09T10:00:00Z",(column):observation
    }]}))
    .unwrap()
}

fn exchange(
    case: &mut Improvement<'_>,
    key: RequestKey,
    candidate: &str,
    now: Timestamp,
    deadline: Timestamp,
    target: Target,
) -> io::Result<bool> {
    let review = review();
    assert!(case.status(review, key, now) == Ok(Status::AwaitingReport));
    let request = case.request(review).unwrap();
    assert!(request.handoff == Fault::Column.handoff());
    let message = json!({
        "request_id":request.key.request_id, "revision":request.key.revision,
        "reproduce":request.handoff.reproduce, "expected":request.handoff.expected,
        "verify":request.handoff.verify
    });
    let mut out = io::stdout().lock();
    writeln!(out, "{message}")?;
    out.flush()?;

    let Some(reports) = replies(key) else {
        assert!(case.status(review, key, deadline) == Ok(Status::Overdue));
        eprintln!("Overdue");
        return Ok(false);
    };
    for report in reports {
        case.receive(review, key, now, report).unwrap();
    }
    match case.status(review, key, now).unwrap() {
        Status::Unresolved => {
            eprintln!("Unresolved");
            return Ok(false);
        }
        Status::AwaitingVerification => eprintln!("AwaitingVerification"),
        _ => panic!("返答後の状態が不正"),
    }

    let passed = case
        .verify(review, key, |trial, review| {
            let old = sample(OLD, 4, Some(0));
            let new = sample(NEW, 4, Some(0));
            let target = expected(4, 0);
            if candidate == OLD {
                let inspect = |bytes: &[u8]| {
                    Source::qualify(review.scope, review.definition, review, OLD, bytes, target)
                };
                assert!(inspect(&old).is_ok());
                assert!(matches!(
                    inspect(&new),
                    Err(Unresolved::Quarantined(Fault::Column))
                ));
                eprintln!("OldColumnRejected");
                return false;
            }
            trial.rename(review, candidate, &old, &new, target).is_ok()
        })
        .unwrap();
    if !passed {
        assert!(case.status(review, key, now) == Ok(Status::Unresolved));
        eprintln!("Unresolved");
        return Ok(false);
    }
    assert!(case.status(review, key, now) == Ok(Status::AwaitingRecovery));
    eprintln!("AwaitingRecovery");
    for (bytes, error) in [
        (sample(NEW, 5, Some(0)), Error::WrongRevision),
        (
            sample(NEW, 4, None),
            Error::Collection(Unresolved::Quarantined(Fault::Missing)),
        ),
    ] {
        assert!(case.recover(review, key, &bytes) == Err(error));
        assert!(case.status(review, key, now) == Ok(Status::AwaitingRecovery));
        assert!(case.receipt(review, key) == Ok(None));
    }
    let recovered = sample(NEW, 4, Some(0));
    let receipt = case.recover(review, key, &recovered).unwrap().unwrap();
    assert!(receipt.rows == [Decision::Updated] && receipt.recheck == [target]);
    assert!(case.recover(review, key, &recovered) == Ok(None));
    assert!(case.status(review, key, now) == Ok(Status::Resolved));
    Ok(true)
}

fn run() -> io::Result<bool> {
    let mut args = std::env::args_os().skip(1);
    let invalid = || io::Error::from(io::ErrorKind::InvalidInput);
    let candidate = match args.next().as_deref().and_then(|v| v.to_str()) {
        Some("new") => NEW,
        Some("old") => OLD,
        _ => return Err(invalid()),
    };
    let request_id = args
        .next()
        .and_then(|v| v.into_string().ok())
        .and_then(|v| Id::try_from(v).ok())
        .ok_or_else(invalid)?;
    if args.next().is_some() {
        return Err(invalid());
    }

    let review = review();
    let old = expected(3, 5);
    let prior = sample(OLD, 3, Some(5));
    let mut source =
        Source::qualify(review.scope, review.definition, review, OLD, &prior, old).unwrap();
    let mut intake = Intake::new(review.scope, &[review.definition]).unwrap();
    source
        .recover(review, &mut intake, old.source.revision, &prior)
        .unwrap();
    let target = Target::Report {
        id: id(6),
        revision: 1.try_into().unwrap(),
    };
    intake.track(review.scope, target, &[old.source]).unwrap();

    let key = RequestKey {
        request_id,
        revision: 4.try_into().unwrap(),
    };
    let now = time("2026-12-09T12:00:00Z");
    let deadline = time("2026-12-09T13:00:00Z");
    let resolved = {
        let Started::AwaitingImprovement(mut case) = Improvement::start(
            &mut source,
            &mut intake,
            review,
            key,
            now,
            deadline,
            &sample(NEW, 4, Some(0)),
        )
        .map_err(|_| invalid())?
        else {
            panic!("改善依頼が必要");
        };
        exchange(&mut case, key, candidate, now, deadline, target)?
    };
    assert!(intake.cited(review.scope, old.source) == Ok(old));
    let current = intake.current(review.scope, old.source.source_id).unwrap();
    if resolved {
        assert!(current == Current::Available(expected(4, 0)));
        eprintln!("Resolved");
    } else {
        assert!(
            current
                == Current::Held {
                    last: Some(old.source)
                }
        );
    }
    Ok(resolved)
}

fn main() -> ExitCode {
    match run() {
        Ok(true) => ExitCode::SUCCESS,
        Ok(false) => ExitCode::FAILURE,
        Err(_) => ExitCode::from(2),
    }
}
