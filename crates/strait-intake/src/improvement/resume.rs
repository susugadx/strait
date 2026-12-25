//! 改善依頼を信頼側だけで保存・復元する。保存先の保護と世代管理は呼出側が担う。
use serde::{Deserialize, Serialize};
use serde_json::value::RawValue;
use strait_contract::{Id, Revision, Timestamp, WorkScope};

use super::{Fault, Improvement, Progress, Report, RequestKey, Review, Source, Unresolved};
use crate::{
    Definition, Intake, checkpoint,
    qualification::{RenameTrial, SavedSource},
};

const BEFORE_VERIFICATION: u8 = 1;
const AFTER_VERIFICATION: u8 = 2;

/// 信頼側で特定した依頼と保存世代。世代は依頼の再発行を意味しない。
#[derive(Clone, Copy)]
pub struct Pending<'a> {
    pub key: RequestKey,
    pub deadline: Timestamp,
    pub generation: u64,
    pub bytes: &'a [u8],
}

/// 開始を確定する際、信頼側の最新記録と照合する対象。保存物をログに出さない。
pub struct VerificationStart<'a> {
    pub scope: WorkScope,
    pub definition: Definition,
    pub request: Pending<'a>,
    pub received_at: Timestamp,
}

pub enum Claim {
    /// 今回初めて開始を原子的に確定し、その応答を受け取った。
    Recorded,
    /// 開始済み、世代の不一致、記録不明、確定応答の消失を含む。
    Hold,
}

/// 信頼側で確定した追試結果と訂正先。返答や保存物からは指定しない。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Verification {
    Failed,
    Passed { correction: Option<Revision> },
}

#[derive(Debug, PartialEq, Eq)]
pub enum Error {
    Collection(Unresolved),
    Invalid,
    AfterVerification,
    StartUnconfirmed,
}

#[derive(Serialize, Deserialize)]
struct Snapshot<'a> {
    format: u8,
    request_id: Id,
    revision: Revision,
    deadline: Timestamp,
    #[serde(with = "SavedFault")]
    fault: Fault,
    answer: Answer,
    source: SavedSource,
    #[serde(borrow)]
    intake: &'a RawValue,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "Fault")]
enum SavedFault {
    Meaning,
    Unit,
    Column,
    Format,
    Missing,
    Mismatch,
    NotCurrent,
}

#[derive(Serialize, Deserialize)]
enum Answer {
    Awaiting,
    Fixed(Timestamp),
    Unresolved(Timestamp),
    Verified {
        received_at: Timestamp,
        result: Verification,
    },
}

impl Answer {
    fn format(&self) -> u8 {
        match self {
            Self::Verified { .. } => AFTER_VERIFICATION,
            _ => BEFORE_VERIFICATION,
        }
    }

    fn restore(
        self,
        deadline: Timestamp,
        expected: Option<Verification>,
    ) -> Result<(Progress, Option<Revision>), Error> {
        let progress = match (self, expected) {
            (Self::Awaiting, None) => Progress::AwaitingReport,
            (Self::Fixed(at), None) if !super::due(at, deadline) => {
                Progress::Reported(Report::Fixed, at)
            }
            (Self::Unresolved(at), None) if !super::due(at, deadline) => {
                Progress::Reported(Report::Unresolved, at)
            }
            (
                Self::Verified {
                    received_at,
                    result,
                },
                Some(trusted),
            ) if result == trusted && !super::due(received_at, deadline) => {
                let (passed, correction) = match trusted {
                    Verification::Failed => (false, None),
                    Verification::Passed { correction } => (true, correction),
                };
                return Ok((
                    Progress::Verified {
                        passed,
                        received_at,
                    },
                    correction,
                ));
            }
            _ => return Err(Error::Invalid),
        };
        Ok((progress, None))
    }
}

/// 依頼直後か、初回の返答を受領して追試する前に保存する。
/// 全出典について現在許可された定義を指定し、受付記録と同時に確定すること。
/// 成功後は元の依頼でも直接の追試を禁止する。
pub fn save(
    case: &mut Improvement<'_>,
    review: Review,
    definitions: &[Definition],
) -> Result<Vec<u8>, Error> {
    review
        .check_existing(case.scope, case.definition)
        .map_err(Error::Collection)?;
    let answer = match case.progress {
        Progress::AwaitingReport => Answer::Awaiting,
        Progress::Reported(Report::Fixed, at) => Answer::Fixed(at),
        Progress::Reported(Report::Unresolved, at) => Answer::Unresolved(at),
        Progress::Verified { .. } | Progress::Resolved(_) => return Err(Error::AfterVerification),
    };
    let bytes = encode(case, definitions, answer)?;
    case.saved = true;
    Ok(bytes)
}

/// 追試の成否が確定してから、実測を受領するまでの状態を保存する。
pub fn save_verified(
    case: &Improvement<'_>,
    review: Review,
    definitions: &[Definition],
) -> Result<Vec<u8>, Error> {
    review
        .check_existing(case.scope, case.definition)
        .map_err(Error::Collection)?;
    verified_snapshot(case, definitions).map(|(_, bytes)| bytes)
}

fn verified_snapshot(
    case: &Improvement<'_>,
    definitions: &[Definition],
) -> Result<(Verification, Vec<u8>), Error> {
    let Progress::Verified {
        passed,
        received_at,
    } = case.progress
    else {
        return Err(Error::Invalid);
    };
    let result = if passed {
        Verification::Passed {
            correction: case.correction,
        }
    } else {
        Verification::Failed
    };
    let bytes = encode(
        case,
        definitions,
        Answer::Verified {
            received_at,
            result,
        },
    )?;
    Ok((result, bytes))
}

fn encode(
    case: &Improvement<'_>,
    definitions: &[Definition],
    answer: Answer,
) -> Result<Vec<u8>, Error> {
    let intake =
        checkpoint::save(case.intake, case.scope, definitions).map_err(|_| Error::Invalid)?;
    serde_json::to_vec(&Snapshot {
        format: answer.format(),
        request_id: case.key.request_id,
        revision: case.key.revision,
        deadline: case.deadline,
        fault: case.fault,
        answer,
        source: SavedSource::capture(case.source).ok_or(Error::Invalid)?,
        intake: serde_json::from_slice(&intake).map_err(|_| Error::Invalid)?,
    })
    .map_err(|_| Error::Invalid)
}

/// 最新かつ真正な保存物に限る。依頼と期限は保存物とは別に指定する。
/// 受領と照会、再保存に限り、設定と取込先は取り出さない。
pub fn restore<R>(
    review: Review,
    definitions: &[Definition],
    key: RequestKey,
    deadline: Timestamp,
    bytes: &[u8],
    resume: impl FnOnce(&mut Improvement<'_>) -> R,
) -> Result<R, Error> {
    load(review, definitions, key, deadline, None, bytes, resume).map(|(_, _, result)| result)
}

/// 最新の形式1と未開始を信頼側で一括照合し、開始を確定した一度だけ追試する。
/// 再保存で開始済みの記録を消さない。結果と形式2を一括で確定できなければ保留する。
pub fn verify(
    review: Review,
    definitions: &[Definition],
    request: Pending<'_>,
    claim: impl FnOnce(VerificationStart<'_>) -> Claim,
    check_fix: impl FnOnce(RenameTrial<'_>, Review) -> bool,
) -> Result<(Verification, Vec<u8>), Error> {
    restore(
        review,
        definitions,
        request.key,
        request.deadline,
        request.bytes,
        |case| {
            let Progress::Reported(Report::Fixed, received_at) = case.progress else {
                return Err(Error::Invalid);
            };
            super::check_verification(review).map_err(Error::Collection)?;
            let start = VerificationStart {
                scope: case.scope,
                definition: case.definition,
                request,
                received_at,
            };
            match claim(start) {
                Claim::Recorded => {
                    case.run_verification(review, received_at, check_fix);
                    verified_snapshot(case, definitions)
                }
                Claim::Hold => Err(Error::StartUnconfirmed),
            }
        },
    )?
}

/// 追試後専用。最新かつ真正な保存物と、別途確定した判定・訂正指定を照合する。
pub fn restore_verified<R>(
    review: Review,
    definitions: &[Definition],
    key: RequestKey,
    deadline: Timestamp,
    expected: Verification,
    bytes: &[u8],
    resume: impl FnOnce(&mut Improvement<'_>) -> R,
) -> Result<(Source, Intake, R), Error> {
    load(
        review,
        definitions,
        key,
        deadline,
        Some(expected),
        bytes,
        resume,
    )
}

fn load<R>(
    review: Review,
    definitions: &[Definition],
    key: RequestKey,
    deadline: Timestamp,
    expected: Option<Verification>,
    bytes: &[u8],
    resume: impl FnOnce(&mut Improvement<'_>) -> R,
) -> Result<(Source, Intake, R), Error> {
    let Review {
        scope, definition, ..
    } = review;
    review
        .check_existing(scope, definition)
        .map_err(Error::Collection)?;
    super::check_id(scope, definition, key).map_err(|_| Error::Invalid)?;
    let saved: Snapshot = serde_json::from_slice(bytes).map_err(|_| Error::Invalid)?;
    if saved.format != saved.answer.format()
        || saved.request_id != key.request_id
        || saved.revision != key.revision
        || saved.deadline != deadline
        || saved.fault == Fault::NotCurrent
        || serde_json::to_vec(&saved).map_err(|_| Error::Invalid)? != bytes
    {
        return Err(Error::Invalid);
    }
    let (progress, correction) = saved.answer.restore(deadline, expected)?;
    let mut intake = checkpoint::restore(scope, definitions, saved.intake.get().as_bytes())
        .map_err(|_| Error::Invalid)?;
    let series = intake
        .series(scope, definition.source_id)
        .map_err(|_| Error::Invalid)?;
    if series.definition != definition {
        return Err(Error::Invalid);
    }
    // 訂正指定だけでは保留下限は動かず、訂正版を隔離したときに初めて上がる。
    let held = series.held_until.ok_or(Error::Invalid)?;
    if let Some(target) = correction {
        if !super::can_correct(series, key.revision, target)
            || ![i32::from(key.revision), i32::from(target)].contains(&held)
        {
            return Err(Error::Invalid);
        }
    } else {
        if held != i32::from(key.revision) {
            return Err(Error::Invalid);
        }
        super::check_revision(series, key.revision).map_err(|_| Error::Invalid)?;
    }
    let mut source = saved.source.load(scope, definition).ok_or(Error::Invalid)?;
    let result = resume(&mut Improvement {
        source: &mut source,
        intake: &mut intake,
        scope,
        definition,
        key,
        deadline: saved.deadline,
        fault: saved.fault,
        correction,
        progress,
        saved: true,
    });
    Ok((source, intake, result))
}
